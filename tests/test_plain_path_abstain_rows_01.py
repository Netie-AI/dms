"""PLAIN-ABSTAIN-ROWS-01 (#939). A plain-path abstain after a query serves no rows.

The query ran, then the answer failed: a figure not in the rows, a mask
token left in the text, or a model error at compose. The abstain must not
carry the executed rows, and the envelope must pass ``assert_envelope_valid``
(rule 10a, E13). Synthetic files, scripted model.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import FLAG, reset_cache, run_plain


def _sqlite(path: Path) -> Path:
    db = path / "w.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table people (qty integer)")
    con.execute("insert into people values (2), (5)")
    con.commit()
    con.close()
    return db


def _duckdb(path: Path) -> Path:
    db = path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("create table people (qty integer)")
    con.execute("insert into people values (2), (5)")
    con.close()
    return db


WAREHOUSES: dict[str, Callable[[Path], Path]] = {"sqlite": _sqlite, "duckdb": _duckdb}


def _use(name: str, args: dict[str, Any], tool_id: str = "t") -> dict[str, Any]:
    return {"content": [{"type": "tool_use", "id": tool_id, "name": name, "input": args}]}


def _answer(text: str) -> dict[str, Any]:
    return _use(
        "return_answer",
        {"direct_answer": text, "explanation": "none", "chart_hint": "none", "caveats": "none"},
        "ans",
    )


QUERY = _use("run_sql", {"sql": "select qty from people"}, "1")
CASES: dict[str, list[Any]] = {
    "figure_not_in_rows": [QUERY, _answer("The total is 7."), _answer("The total is 7.")],
    "mask_token_left": [QUERY, _answer("DMSMASK_name_01"), _answer("DMSMASK_name_01")],
    "model_error_at_compose": [QUERY, RuntimeError("provider down")],
}


class Script:
    def __init__(self, steps: list[Any]) -> None:
        self.steps = steps
        self.calls = 0

    def __call__(
        self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]], timeout: float
    ) -> dict[str, Any]:
        self.calls += 1
        step = self.steps[min(self.calls - 1, len(self.steps) - 1)]
        if isinstance(step, Exception):
            raise step
        reply = dict(step)
        reply.setdefault("cost_usd", 0.0)
        return reply


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    reset_cache()


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
@pytest.mark.parametrize("case", sorted(CASES))
def test_abstain_after_a_query_serves_no_rows(tmp_path: Path, dialect: str, case: str) -> None:
    db = WAREHOUSES[dialect](tmp_path)
    result = run_plain(
        "how many", warehouse=db, grantable={"people"}, dialect=dialect, chat=Script(CASES[case])
    )
    env = result["envelope"]
    assert result["abstained"] is True
    assert env["badge"] == "ABSTAIN"
    assert env["plain_executes"] == 1
    assert result["rows"] == []
    assert env["rows"] == []
    for figure in ("2", "5", "7"):
        assert figure not in str(result["text"])
    assert "DMSMASK_" not in str(result["text"])
    assert_envelope_valid(env)


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
def test_served_answer_keeps_its_rows(tmp_path: Path, dialect: str) -> None:
    db = WAREHOUSES[dialect](tmp_path)
    result = run_plain(
        "how many",
        warehouse=db,
        grantable={"people"},
        dialect=dialect,
        chat=Script([QUERY, _answer("The largest is 5.")]),
    )
    assert result["abstained"] is False
    assert {row["qty"] for row in result["rows"]} == {2, 5}
    assert "5" in str(result["text"])
    assert_envelope_valid(result["envelope"])
