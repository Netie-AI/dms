"""SQLite STRFTIME arg order vs DuckDB, and all-NULL computed-column repair.

SQLite is STRFTIME('%Y', date). DuckDB serving is STRFTIME(date, '%Y').
A format-first call on a string date binds as NULL or fails to bind.
Native DuckDB (date first) must stay byte-identical.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.sql_loop import (
    AskCallBudget,
    all_null_computed_reason,
    rewrite_sqlite_strftime,
    run_model_loop,
    run_readonly,
)

SQLITE_YEAR = "SELECT STRFTIME('%Y', '2020-05-01') AS y"
DUCKDB_YEAR = "SELECT STRFTIME(DATE '2020-05-01', '%Y') AS y"
NULL_AGE = "SELECT CAST(NULL AS INTEGER) AS age"
FIXED_AGE = "SELECT 1 AS age"


def _warehouse(tmp_path: Path) -> Path:
    path = tmp_path / "strftime.duckdb"
    con = duckdb.connect(str(path))
    con.close()
    return path


def _model_sql(body: dict[str, Any] | None) -> str | None:
    if not isinstance(body, dict):
        return None
    sql = body.get("query_sql")
    return sql if isinstance(sql, str) and sql.strip() else None


def _submit(box: list[str]):
    def submit(sql: str, _attempts: list[dict[str, Any]]) -> dict[str, Any]:
        box.append(sql)
        return {
            "badge": "L2_VALIDATED",
            "abstained": False,
            "rows": [{"age": 1}],
            "values": [],
            "sql_used": sql,
            "served_route": "model",
            "route": "generated",
            "text": "served",
        }

    return submit


def _abstain(
    reason: str,
    _attempts: list[dict[str, Any]],
    *,
    sql: str | None = None,
    retries: int = 0,
) -> dict[str, Any]:
    return {
        "badge": "ABSTAIN",
        "abstained": True,
        "rows": [],
        "values": [],
        "sql_used": None,
        "served_route": "abstain",
        "route": "generated",
        "text": reason,
        "assumptions": [f"GEN-01: {reason}"],
        "retries": retries,
        "held_sql": sql,
    }


def test_sqlite_strftime_order_executes_year_not_null(tmp_path: Path) -> None:
    path = _warehouse(tmp_path)
    rewritten = rewrite_sqlite_strftime(SQLITE_YEAR, SERVING_DIALECT)
    assert rewritten != SQLITE_YEAR
    assert "'%Y'" in rewritten
    rows, err = run_readonly(SQLITE_YEAR, path)
    assert err is None
    assert rows is not None
    assert rows[0]["y"] == "2020"
    assert rows[0]["y"] is not None


def test_duckdb_strftime_order_stays_intact(tmp_path: Path) -> None:
    path = _warehouse(tmp_path)
    assert rewrite_sqlite_strftime(DUCKDB_YEAR, SERVING_DIALECT) == DUCKDB_YEAR
    rows, err = run_readonly(DUCKDB_YEAR, path)
    assert err is None
    assert rows is not None
    assert rows[0]["y"] == "2020"


def test_all_null_computed_column_triggers_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_INSIGHTS_CALL_CAP", "4")
    path = _warehouse(tmp_path)
    submitted: list[str] = []
    attempts: list[dict[str, Any]] = []
    feedback: list[dict[str, Any]] = []

    def compute(ctx: dict[str, Any]) -> dict[str, Any]:
        item = ctx.get("sql_loop_feedback") or {}
        feedback.append(item if isinstance(item, dict) else {})
        return {"query_sql": FIXED_AGE}

    env = run_model_loop(
        question="how old",
        ctx={},
        payload={"query_sql": NULL_AGE},
        compute=compute,
        warehouse=path,
        dialect=SERVING_DIALECT,
        model_sql=_model_sql,
        check=lambda _sql: None,
        submit_sql=_submit(submitted),
        abstain=_abstain,
        empty_answer=lambda sql, _attempts: _submit(submitted)(sql, _attempts),
        attempts=attempts,
        budget=AskCallBudget(),
    )
    assert env.get("abstained") is not True
    assert submitted == [FIXED_AGE]
    assert env.get("sql_used") == FIXED_AGE
    assert feedback, "sql_loop must call compute for a repair turn"
    reason = str(feedback[0].get("reason") or "")
    assert "computed column `age`" in reason
    assert "NULL on every row" in reason
    assert "date/cast dialect syntax" in reason
    outcomes = [str(item.get("outcome") or "") for item in attempts]
    assert any("computed column `age`" in item for item in outcomes)


def test_bare_null_column_is_not_a_computed_repair() -> None:
    why = all_null_computed_reason(
        "SELECT Birthday FROM people",
        [{"Birthday": None}],
        SERVING_DIALECT,
    )
    assert why is None
    why = all_null_computed_reason(
        NULL_AGE,
        [{"age": None}],
        SERVING_DIALECT,
    )
    assert why is not None
    assert "`age`" in why
