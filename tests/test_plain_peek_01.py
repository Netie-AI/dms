"""PLAIN-PEEK-01: a lookup must not become the answer.

``run_sql`` ends the loop on its first rows. A model that read a definitions
table first had that table composed as the answer, and the ask was refused as
"not filtered to that year". ``peek_sql`` looks something up and stays out of
the answer. The model is scripted; the SQL runs on a real DuckDB file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.plain_path import MAX_PEEKS, PEEK_ROWS, reset_cache, run_plain

NOTES = "select note from notes"
TOTAL = "select sum(amount) as total from sales where status <> 'VOID' and year = 2031"


def _call(name: str, args: dict[str, Any], n: int) -> dict[str, Any]:
    fn = {"name": name, "arguments": json.dumps(args)}
    message = {
        "role": "assistant",
        "tool_calls": [{"id": f"c{n}", "type": "function", "function": fn}],
    }
    return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}


class Model:
    """Plays ``steps`` as tool calls, then answers with ``figure``."""

    def __init__(self, steps: list[tuple[str, str]], figure: float) -> None:
        self.steps, self.figure = steps, figure
        self.n = 0
        self.seen: list[str] = []

    def __call__(self, messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        names = [t["function"]["name"] for t in tools]
        if names == ["list_quantities"]:
            return _call("list_quantities", {"quantities": [self.figure]}, 98)
        if names == ["return_answer"]:
            args = {
                "direct_answer": "Sales came to {f1}.",
                "explanation": "none",
                "chart_hint": "none",
                "caveats": "none",
                "figures": [self.figure],
            }
            return _call("return_answer", args, 99)
        self.seen = [str(m["content"]) for m in messages if m["role"] == "tool"]
        name, sql = self.steps[min(self.n, len(self.steps) - 1)]
        self.n += 1
        return _call(name, {"sql": sql}, self.n)


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("DMS_PLAIN_PATH", raising=False)
    reset_cache()
    path = tmp_path / "shop.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        "create table notes (note text);"
        "insert into notes values ('Sales leave out VOID rows.');"
        "create table sales (amount integer, status text, year integer);"
        "insert into sales values (700, 'OK', 2031), (90, 'VOID', 2031), (11, 'OK', 2030);"
        "create table secrets (secret text); insert into secrets values ('hidden');"
        "create table many as select range::integer as k from range(1, 81);"
    )
    con.close()
    return path


def _ask(db: Path, model: Model) -> dict[str, Any]:
    return run_plain(
        "What were total sales in 2031?",
        warehouse=db,
        grantable={"notes", "sales", "many"},
        dialect="duckdb",
        space_id="s",
        session_id="a",
        chat=model,
    )


def test_lookup_then_answer_serves_the_second_query(db: Path) -> None:
    model = Model([("peek_sql", NOTES), ("run_sql", TOTAL)], 700)
    out = _ask(db, model)
    assert out["abstained"] is False, out["text"]
    assert out["rows"] == [{"total": 700}]
    assert "700" in out["text"]
    assert "VOID" in model.seen[0]


def test_lookup_alone_is_never_served(db: Path) -> None:
    out = _ask(db, Model([("peek_sql", "select sum(amount) as total from sales")], 801))
    assert out["abstained"] is True
    assert not out["rows"]
    assert "801" not in out["text"]


def test_figure_from_a_lookup_is_refused(db: Path) -> None:
    steps = [("peek_sql", "select sum(amount) as t from sales"), ("run_sql", TOTAL)]
    out = _ask(db, Model(steps, 801))
    assert "801" not in out["text"]


def test_same_sql_can_be_looked_up_then_answered(db: Path) -> None:
    out = _ask(db, Model([("peek_sql", TOTAL), ("run_sql", TOTAL)], 700))
    assert out["abstained"] is False, out["text"]
    assert out["rows"] == [{"total": 700}]


@pytest.mark.parametrize("sql", ["delete from sales", "select secret from secrets"])
def test_lookup_keeps_the_run_sql_checks(db: Path, sql: str) -> None:
    out = _ask(db, Model([("peek_sql", sql), ("run_sql", TOTAL)], 700))
    assert "hidden" not in json.dumps(out, default=str)
    con = duckdb.connect(str(db), read_only=True)
    assert con.execute("select count(*) from sales").fetchone() == (3,)
    con.close()


def test_lookups_are_capped_and_short(db: Path) -> None:
    peeks = [("peek_sql", f"select k from many where k > {i}") for i in range(MAX_PEEKS + 1)]
    model = Model([*peeks, ("run_sql", TOTAL)], 700)
    out = _ask(db, model)
    assert json.loads(model.seen[0])["preview_rows"] == PEEK_ROWS
    assert json.loads(model.seen[0])["row_count"] == 80
    assert "peek_cap" in model.seen[MAX_PEEKS]
    assert out["abstained"] is False, out["text"]
