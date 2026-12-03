"""PLAIN-ROW-CAP-01 (#950, sibling of #940). A cut result is never served as whole.

The plain path fetches ROW_LIMIT + 1 rows. More than ROW_LIMIT means the rows
are a head, not the result: an extreme or a count read from them can be
wrong while every figure is "in the rows". The scripted model states the top
of the head; the envelope must not serve it (rule 13), the model must be told
``result_truncated``, and a bounded retry must serve the true figure (rule 10a).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import FLAG, RESULT_TRUNCATED, ROW_LIMIT, reset_cache, run_plain

GROUPS = ROW_LIMIT + 100
ROWS = [(f"r{i:03d}", 1000 + i) for i in range(GROUPS)]
UNBOUNDED = "select region, sum(amount) as total from sales group by region order by region"
BOUNDED = (
    "select region, sum(amount) as total from sales group by region order by total desc limit 1"
)
HEAD_TOP = f"The top region is r{ROW_LIMIT - 1:03d} with {1000 + ROW_LIMIT - 1}."
TRUE_TOP = f"r{GROUPS - 1:03d}"
TRUE_FIGURE = str(1000 + GROUPS - 1)


def _sqlite(path: Path, rows: list[tuple[str, int]]) -> Path:
    db = path / "w.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table sales (region text, amount integer)")
    con.executemany("insert into sales values (?, ?)", rows)
    con.commit()
    con.close()
    return db


def _duckdb(path: Path, rows: list[tuple[str, int]]) -> Path:
    db = path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("create table sales (region varchar, amount integer)")
    con.executemany("insert into sales values (?, ?)", rows)
    con.close()
    return db


WAREHOUSES: dict[str, Callable[[Path, list[tuple[str, int]]], Path]] = {
    "sqlite": _sqlite,
    "duckdb": _duckdb,
}


class Script:
    def __init__(self, steps: list[dict[str, Any]]) -> None:
        self.steps = steps
        self.sent: list[str] = []

    def __call__(
        self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]], timeout: float
    ) -> dict[str, Any]:
        self.sent.append(json.dumps(messages, default=str))
        step = dict(self.steps[min(len(self.sent) - 1, len(self.steps) - 1)])
        step.setdefault("cost_usd", 0.0)
        return step


def _use(name: str, args: dict[str, Any], tool_id: str) -> dict[str, Any]:
    return {"content": [{"type": "tool_use", "id": tool_id, "name": name, "input": args}]}


def _answer(text: str) -> dict[str, Any]:
    return _use(
        "return_answer",
        {"direct_answer": text, "explanation": "none", "chart_hint": "none", "caveats": "none"},
        "ans",
    )


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    reset_cache()


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
def test_cut_result_is_not_served(tmp_path: Path, dialect: str) -> None:
    db = WAREHOUSES[dialect](tmp_path, ROWS)
    script = Script(
        [
            _use("run_sql", {"sql": UNBOUNDED}, "1"),
            _use("run_sql", {"sql": UNBOUNDED + " desc"}, "2"),
            _answer(HEAD_TOP),
        ]
    )
    result = run_plain(
        "top region", warehouse=db, grantable={"sales"}, dialect=dialect, chat=script
    )
    env = result["envelope"]
    assert result["abstained"] is True
    assert env["badge"] == "ABSTAIN"
    assert result["rows"] == []
    assert HEAD_TOP not in str(result["text"])
    assert str(1000 + ROW_LIMIT - 1) not in str(result["text"])
    assert RESULT_TRUNCATED in json.dumps(env, default=str)
    assert RESULT_TRUNCATED in script.sent[1]
    assert_envelope_valid(env)


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
def test_bounded_retry_serves_the_true_figure(tmp_path: Path, dialect: str) -> None:
    db = WAREHOUSES[dialect](tmp_path, ROWS)
    script = Script(
        [
            _use("run_sql", {"sql": UNBOUNDED}, "1"),
            _use("run_sql", {"sql": BOUNDED}, "2"),
            _answer(f"The top region is {TRUE_TOP} with {TRUE_FIGURE}."),
        ]
    )
    result = run_plain(
        "top region", warehouse=db, grantable={"sales"}, dialect=dialect, chat=script
    )
    assert result["abstained"] is False
    assert RESULT_TRUNCATED in script.sent[1]
    assert result["rows"] == [{"region": TRUE_TOP, "total": int(TRUE_FIGURE)}]
    assert TRUE_FIGURE in str(result["text"])
    assert_envelope_valid(result["envelope"])


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
def test_a_result_of_exactly_the_cap_is_served(tmp_path: Path, dialect: str) -> None:
    db = WAREHOUSES[dialect](tmp_path, ROWS[:ROW_LIMIT])
    top = f"The top region is r{ROW_LIMIT - 1:03d} with {1000 + ROW_LIMIT - 1}."
    script = Script([_use("run_sql", {"sql": UNBOUNDED}, "1"), _answer(top)])
    result = run_plain(
        "top region", warehouse=db, grantable={"sales"}, dialect=dialect, chat=script
    )
    assert result["abstained"] is False
    assert len(result["rows"]) == ROW_LIMIT
    assert str(1000 + ROW_LIMIT - 1) in str(result["text"])
    assert_envelope_valid(result["envelope"])
