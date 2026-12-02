"""F-TBD-106 invariant: a served pick reproduces on the serving file (rules 10a, 11, 12).

Any DMS-local path that runs SQL and serves rows under a non-ABSTAIN badge must
serve the rows that ``sql_used`` returns on the file the ask resolved
(``ask_lake_default()`` when the Executor carries no warehouse). Live VM at
4637a174: 17 of 17 figure-serving card clicks did not reproduce, because the
card path read the 7-row DMS fixture under L2_VALIDATED.

Two DuckDB files that disagree on one value and one column name, with the
engine lake on and off. Asserted on the envelopes from POST /v1/chat/ask and
POST /v1/chat/clarify/pick with ``assert_envelope_valid``, on the rows and
values (rule 10). Self-contained: a protected test leans on no helper outside
this file.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[2]
EXEC = ROOT / "packages" / "executor" / "dms_executor"
Q = "which product category do we hold the most kg of?"
TOP = "SELECT category, SUM(kg) AS kg FROM stock GROUP BY category ORDER BY kg DESC LIMIT 1"


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from dms_executor.clarify import _PENDING
    from dms_executor.reconfirm import _reset_reconfirm

    monkeypatch.setenv("DMS_ASKBACK_PICK", "1")
    for name in ("DMS_ASKBACK_CARDS", "DMS_ASKBACK_CHOICES", "DMS_REPLY_HYGIENE"):
        monkeypatch.delenv(name, raising=False)
    _reset_reconfirm()
    _PENDING.clear()
    yield
    _reset_reconfirm()
    _PENDING.clear()


def _files(tmp_path: Path) -> tuple[Path, Path]:
    fixture, serving = tmp_path / "fixture.duckdb", tmp_path / "serving.duckdb"
    for path, rows, column in (
        (fixture, "('PACKAGING', 4300.0), ('ELECTRONICS', 900.0)", "name"),
        (serving, "('ELECTRONICS', 164273.0), ('PACKAGING', 5200.0)", "location_name"),
    ):
        con = duckdb.connect(str(path))
        con.execute("CREATE TABLE stock (category VARCHAR, kg DOUBLE)")
        con.execute(f"INSERT INTO stock VALUES {rows}")
        con.execute(f"CREATE TABLE locations ({column} VARCHAR)")
        con.execute("INSERT INTO locations VALUES ('North')")
        con.close()
    return fixture, serving


def _rerun(path: Path, sql: str) -> list[dict[str, Any]]:
    con = duckdb.connect(str(path), read_only=True)
    try:
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
    finally:
        con.close()


def _reply(body: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
    """The ``reason`` chat: one reading for cards, two choices for NL61."""
    if body.get("tools"):
        choices = [
            {"kind": "reading", "text": "Most kg", "uses": "stock.kg", "sql": TOP},
            {
                "kind": "reading",
                "text": "Least kg",
                "uses": "stock.kg",
                "sql": TOP.replace("DESC", "ASC"),
            },
        ]
        args = json.dumps({"choices": choices})
        call = {"function": {"name": "offer_choices", "arguments": args}}
        return {"choices": [{"message": {"tool_calls": [call]}}]}
    readings = {"readings": [{"text": "Most kg", "sql": TOP}]}
    return {"choices": [{"message": {"content": json.dumps(readings)}}]}


def _client(monkeypatch: pytest.MonkeyPatch, fixture: Path, serving: Path, lake: str) -> Any:
    from dms_api import deps
    from dms_api.app import create_app
    from dms_api.routes import chat
    from dms_api.settings import get_settings
    from dms_executor import Executor
    from dms_executor.abstain import build_abstain
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_ASK_ENGINE_LAKE", lake)
    monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(serving))
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(fixture))
    monkeypatch.setattr(
        "dms_api.routes.chat.compliance_gate",
        lambda **_kwargs: SimpleNamespace(allowed=True, reason="allowed"),
    )
    refused = build_abstain(
        reason="unverified_join:fan_trap",
        question=Q,
        stage="generative",
        answer_id="ans_reproduce_invariant",
        text="I cannot certify that, so I am not stating a figure.",
        rows=[],
        sql_used=None,
        values=[],
        assumptions=["reconfirm: unverified_join:fan_trap"],
        as_of="2026-12-02T00:00:00Z",
        space_id=None,
        session_id=None,
        ask_mode="live",
        route="abstain",
    )
    monkeypatch.setattr(chat, "_answer_ask", lambda *_a, **_k: dict(refused))
    monkeypatch.setattr("dms_executor.qualifier_ai.default_transport", _reply)
    monkeypatch.setattr("dms_executor.generative_ask.validated_sql_reason", lambda *_a, **_k: None)
    monkeypatch.setattr("dms_executor.maybe_save_checked_sql", lambda **_k: None)
    get_settings.cache_clear()
    cortex = SimpleNamespace(compute_insights=lambda *_a, **_k: None, complete=lambda _p: "")
    executor = Executor(cortex=None, dialect="duckdb")
    executor.grantable_tables = lambda space_id=None: ["stock", "locations"]  # type: ignore[method-assign]
    executor._cortex = cortex
    app = create_app()
    app.dependency_overrides[deps.get_ask_service] = lambda: executor
    app.dependency_overrides[deps.get_cortex_client] = lambda: cortex
    return TestClient(app)


@pytest.mark.parametrize("lake", ["1", "0"])
@pytest.mark.parametrize("flag", ["DMS_ASKBACK_CARDS", "DMS_ASKBACK_CHOICES"])
def test_a_clicked_pick_reproduces_on_the_serving_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, lake: str, flag: str
) -> None:
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.generative_ask import ask_lake_default

    fixture, serving = _files(tmp_path)
    monkeypatch.setenv(flag, "1")
    client = _client(monkeypatch, fixture, serving, lake)
    resp = client.post("/v1/chat/ask", json={"question": Q})
    assert resp.status_code == 200, resp.text
    env = resp.json()
    assert_envelope_valid(env)
    assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
    body = {"clarify_id": env["clarify"]["clarify_id"], "reading_id": "r1"}
    resp = client.post("/v1/chat/clarify/pick", json=body)
    assert resp.status_code == 200, resp.text
    ran = resp.json()
    assert_envelope_valid(ran)
    assert ran["badge"] != "ABSTAIN", ran
    served_on = ask_lake_default()
    assert served_on == (serving if lake == "1" else fixture)
    assert ran["rows"] == _rerun(served_on, ran["sql_used"]), ran
    figures = [v["value"] for v in ran["values"]]
    expected = [row["kg"] for row in _rerun(served_on, ran["sql_used"])]
    assert figures == expected, (figures, expected)
    if lake == "1":
        assert "4300" not in json.dumps(ran), "a fixture figure on the engine lake"


#: The card, choice and pick code may not fall back to the DMS fixture.
_GUARDED = {
    "__init__.py": {"offer_reconfirm", "_run_specific_reading"},
    "askback_cards.py": None,
    "askback_choices.py": None,
    "askback_specific.py": None,
}


def _falls_back_to_fixture(node: ast.AST) -> bool:
    """``<x> or warehouse_path()``: the shape that served the fixture under a green badge."""
    if not (isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or)):
        return False
    last = node.values[-1]
    return (
        isinstance(last, ast.Call)
        and isinstance(last.func, ast.Name)
        and last.func.id == "warehouse_path"
    )


def test_ask_back_code_has_no_fixture_fallback() -> None:
    hits: list[str] = []
    for name, functions in _GUARDED.items():
        tree = ast.parse((EXEC / name).read_text(encoding="utf-8"))
        scopes: list[ast.AST] = [tree]
        if functions is not None:
            scopes = [
                node
                for node in ast.walk(tree)
                if isinstance(node, ast.FunctionDef) and node.name in functions
            ]
            assert {n.name for n in scopes if isinstance(n, ast.FunctionDef)} == functions, name
        for scope in scopes:
            for node in ast.walk(scope):
                if _falls_back_to_fixture(node):
                    hits.append(f"{name}:{getattr(node, 'lineno', '?')}")
    assert not hits, hits
