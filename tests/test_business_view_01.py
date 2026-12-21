"""BUSINESS-VIEW-01: a fixed template fitted to a Space, re-read without a model call."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import business_view as bv
from dms_executor.plain_path import reset_cache
from fastapi.testclient import TestClient

GRANTS = {"bronze.bills", "bronze.firms"}
BY_MONTH = "select month, sum(amount) as sales from bronze.bills group by month order by month"


@pytest.fixture
def db(tmp_path: Path) -> Path:
    reset_cache()
    path = tmp_path / "w" / "lake.duckdb"
    path.parent.mkdir()
    con = duckdb.connect(str(path))
    con.execute(
        "create schema bronze;"
        "create table bronze.bills (month varchar, amount double, firm_id bigint);"
        "insert into bronze.bills values ('2031-01', 100, 1), ('2031-02', 250, 2);"
        "create table bronze.firms (firm_id bigint, firm varchar);"
        "insert into bronze.firms values (1, 'Alpha'), (2, 'Beta');"
        "create table bronze.private (pay double); insert into bronze.private values (9999);"
    )
    con.close()
    return path


def _reply(name: str, args: dict[str, Any]) -> dict[str, Any]:
    fn = {"name": name, "arguments": json.dumps(args)}
    message = {"role": "assistant", "tool_calls": [{"id": "1", "type": "function", "function": fn}]}
    return {"choices": [{"message": message, "finish_reason": "tool_calls"}]}


class Writer:
    """Writes one SQL for a tile and a plain answer over its rows."""

    def __init__(self, sql: str) -> None:
        self.sql, self.n = sql, 0

    def __call__(self, messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        self.n += 1
        names = [t["function"]["name"] for t in tools]
        if names == ["list_quantities"]:
            return _reply("list_quantities", {"quantities": []})
        if names == ["return_answer"]:
            args = {"direct_answer": "Here are sales for each month.", "explanation": "none"}
            args |= {"chart_hint": "none", "caveats": "none", "figures": []}
            return _reply("return_answer", args)
        return _reply("run_sql", {"sql": self.sql})


def _scope(db: Path) -> dict[str, Any]:
    return {"space_id": "s1", "warehouse": db, "grantable": GRANTS, "dialect": "duckdb"}


def _tile(db: Path, tile_id: str, **over: Any) -> dict[str, Any]:
    seen = bv.view(**{**_scope(db), **over})
    return next(t for t in seen["tiles"] if t["id"] == tile_id)


def _keep(db: Path, tile_id: str, sql: str) -> None:
    kept = {"status": "ok", "sql": sql}
    bv._save(bv._store(db, "s1"), {"tiles": {tile_id: kept}})


def test_a_new_space_shows_the_template_and_no_figures(db: Path) -> None:
    seen = bv.view(**_scope(db))
    assert len(seen["tiles"]) == len(bv.TEMPLATE)
    assert {t["status"] for t in seen["tiles"]} == {"unfitted"}
    assert all(t["rows"] == [] and t["needs"] for t in seen["tiles"])


def test_fit_keeps_sql_and_view_reads_new_rows_without_a_model(db: Path) -> None:
    writer = Writer(BY_MONTH)
    assert bv.fit_tile("sales_by_month", chat=writer, **_scope(db))["status"] == "ok"
    calls = writer.n
    assert [r["sales"] for r in _tile(db, "sales_by_month")["rows"]] == [100, 250]
    con = duckdb.connect(str(db))
    con.execute("insert into bronze.bills values ('2031-03', 400, 1)")
    con.close()
    assert [r["sales"] for r in _tile(db, "sales_by_month")["rows"]] == [100, 250, 400]
    assert writer.n == calls


def test_a_question_the_data_cannot_answer_is_missing_not_invented(db: Path) -> None:
    def _no_sql(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        message = {"role": "assistant", "content": "There is no deals table."}
        return {"choices": [{"message": message, "finish_reason": "stop"}]}

    assert bv.fit_tile("pipeline", chat=_no_sql, **_scope(db))["status"] == "missing"
    tile = _tile(db, "pipeline")
    assert (tile["status"], tile["rows"], tile["sql"]) == ("missing", [], "")
    assert "CRM" in tile["needs"]


def test_a_dead_model_leaves_the_tile_unfitted(db: Path) -> None:
    def _dead(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise TimeoutError("no model")

    got = bv.fit_tile("sales_by_month", chat=_dead, **_scope(db))
    assert got["status"] == "model_unavailable"
    assert _tile(db, "sales_by_month")["status"] == "unfitted"


def test_kept_sql_is_checked_against_the_grants_of_now(db: Path) -> None:
    _keep(db, "sales_by_month", BY_MONTH)
    assert _tile(db, "sales_by_month")["status"] == "ok"
    lost = _tile(db, "sales_by_month", grantable={"bronze.firms"})
    assert (lost["status"], lost["rows"], lost["sql"]) == ("refit", [], "")


@pytest.mark.parametrize(
    "sql", ["select 'x' as a, pay from bronze.private", "delete from bronze.bills", "select 1; x"]
)
def test_a_tampered_file_cannot_read_or_write_more(db: Path, sql: str) -> None:
    _keep(db, "sales_by_month", sql)
    tile = _tile(db, "sales_by_month")
    assert (tile["status"], tile["rows"]) == ("refit", [])
    con = duckdb.connect(str(db), read_only=True)
    assert con.execute("select count(*) from bronze.bills").fetchone() == (2,)
    con.close()


@pytest.mark.parametrize("space_id", ["../x", "a/b", "", "x" * 200])
def test_a_space_id_cannot_leave_the_folder(db: Path, space_id: str) -> None:
    with pytest.raises(ValueError, match="space_id"):
        bv._store(db, space_id)


@pytest.mark.parametrize(
    ("kind", "rows", "problem"),
    [
        ("series", [{"m": "2031-01", "v": 1.0}], None),
        ("series", [{"v": 1.0, "w": 2}], "needs_a_name_and_a_figure"),
        ("rank", [{"a": "x", "b": "y"}], "needs_a_name_and_a_figure"),
        ("totals", [{"a": 1, "b": 2}], None),
        ("totals", [{"a": 1}, {"a": 2}], "not_one_row_of_figures"),
        ("table", [{"a": "x"}], "needs_two_columns"),
        ("table", [], "no_rows"),
    ],
)
def test_shape(kind: str, rows: list[dict[str, Any]], problem: str | None) -> None:
    assert bv.shape_problem(kind, rows) == problem


def _point(
    because: str, do_next: str = "Call them this week.", tile: str = "sales_by_month"
) -> Any:
    return {
        "headline": "Sales are up",
        "because": because,
        "do_next": do_next,
        "tile": tile,
        "tone": "chance",
    }


def _advise(db: Path, *points: Any) -> dict[str, Any]:
    _keep(db, "sales_by_month", BY_MONTH)

    def chat(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        return _reply("give_insights", {"insights": list(points)})

    return bv.insights(chat=chat, **_scope(db))


def test_insight_with_figures_from_its_tile_is_kept_and_saved(db: Path) -> None:
    out = _advise(db, _point("2031-02 brought 250, against 100 in 2031-01."))
    assert [p["tile"] for p in out["points"]] == ["sales_by_month"]
    assert out["dropped"] == 0
    assert bv.view(**_scope(db))["insights"]["points"] == out["points"]


@pytest.mark.parametrize(
    "bad",
    [
        _point("Sales reached 777."),
        _point("Sales reached 250.", "Win back the lost 48,000."),
        _point("Sales reached 250.", tile="pipeline"),
        _point(""),
        "not a point",
    ],
)
def test_insight_with_a_made_up_figure_is_dropped(db: Path, bad: Any) -> None:
    out = _advise(db, bad, _point("The best month was 250."))
    assert len(out["points"]) == 1
    assert out["dropped"] == 1


def test_no_fitted_tile_means_no_advice_and_no_call(db: Path) -> None:
    def _never(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise AssertionError("model was called")

    assert bv.insights(chat=_never, **_scope(db))["failed"] == "no_tiles"


def _client(monkeypatch: pytest.MonkeyPatch, flag: str) -> TestClient:
    monkeypatch.setenv("DMS_BUSINESS_VIEW", flag)
    from dms_api.app import create_app

    return TestClient(create_app())


@pytest.mark.parametrize("flag", ["0", "true", "01"])
def test_routes_are_absent_unless_the_flag_is_one(
    monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    assert _client(monkeypatch, flag).get("/v1/business/x").status_code == 404


def test_routes_refuse_unknown_space_tile_and_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.routes import business_view as routes
    from fastapi import HTTPException

    client = _client(monkeypatch, "1")
    assert client.get("/v1/business/nope").json()["detail"] == "space_not_found"
    space = client.get("/v1/spaces").json()["spaces"][0]["id"]
    bad = client.post(f"/v1/business/{space}/tiles/nope/fit")
    assert (bad.status_code, bad.json()["detail"]) == (404, "tile_not_found")
    ran: list[int] = []

    def _refuse(_decision: Any) -> None:
        raise HTTPException(status_code=503, detail="gate_unavailable")

    monkeypatch.setattr(routes, "compliance_gate", lambda **_k: None)
    monkeypatch.setattr(routes, "enforce", _refuse)
    monkeypatch.setattr(routes, "business_fit", lambda *_a, **_k: ran.append(1))
    monkeypatch.setattr(routes, "business_insights", lambda *_a, **_k: ran.append(1))
    assert client.post(f"/v1/business/{space}/tiles/pipeline/fit").status_code == 503
    assert client.post(f"/v1/business/{space}/insights").status_code == 503
    assert ran == []
