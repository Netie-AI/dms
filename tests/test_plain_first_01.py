"""Plain-first path: one SQL call, checks, at most one repair. Invented data only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from dms_executor import plain_first as pf
from dms_executor import playbook_agent as pa


def _warehouse(tmp_path: Path) -> Path:
    import duckdb

    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE ledger (region VARCHAR, rev DOUBLE)")
    con.execute("INSERT INTO ledger VALUES ('North', 1250.00), ('South', 980.00)")
    con.close()
    return db


def _text(body: str) -> dict[str, Any]:
    return {"choices": [{"message": {"content": body}}], "served_model": "claude-sonnet-5-6"}


def _ask(db: Path, question: str, caller: Any) -> dict[str, Any]:
    env = pa.take_playbook(
        question,
        warehouse=db,
        grantable={"ledger"},
        dialect="duckdb",
        space_id="sp_plain_first",
        session_id="s",
        chat=caller,
    )
    assert env is not None
    return env


def test_flag_off_keeps_the_playbook_loop(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("DMS_PLAIN_FIRST", raising=False)
    monkeypatch.setenv("DMS_PLAYBOOK_AGENT", "1")
    seen = {"loop": 0}

    def loop(*_a: Any, **_k: Any) -> dict[str, Any]:
        seen["loop"] += 1
        return {"text": "loop"}

    monkeypatch.setattr(pa, "run_playbook", loop)
    env = _ask(_warehouse(tmp_path), "What is revenue by region?", None)
    assert seen["loop"] == 1
    assert env["text"] == "loop"


def test_one_call_when_checks_pass(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DMS_PLAIN_FIRST", "1")
    monkeypatch.setenv("DMS_PLAYBOOK_AGENT", "1")
    calls: list[Any] = []

    def caller(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        calls.append(tools)
        assert tools is None
        assert "output ONLY one valid read-only" in messages[0]["content"]
        assert messages[1]["content"].startswith("Database:")
        assert "\nSchema:\nTABLE ledger" in messages[1]["content"]
        return _text("```sql\nSELECT region, rev FROM ledger ORDER BY region\n```")

    env = _ask(_warehouse(tmp_path), "What is revenue by region?", caller)
    assert len(calls) == 1
    assert env.get("plain_first") is True
    assert env.get("abstained") is not True
    assert {row["region"] for row in env["rows"]} == {"North", "South"}
    assert "Check not passed" not in env["text"]


def test_failed_sql_gets_one_repair(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DMS_PLAIN_FIRST", "1")
    replies = [
        "```sql\nSELECT region, missing_col FROM ledger\n```",
        "```sql\nSELECT region, rev FROM ledger\n```",
    ]
    calls = {"n": 0}

    def caller(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] == 2:
            assert "did not pass a check" in messages[-1]["content"]
        return _text(replies[calls["n"] - 1])

    env = _ask(_warehouse(tmp_path), "What is revenue by region?", caller)
    assert calls["n"] == 2
    assert env.get("abstained") is not True
    assert len(env["rows"]) == 2


def test_repair_that_still_fails_serves_plain_with_the_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DMS_PLAIN_FIRST", "1")
    calls = {"n": 0}

    def caller(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        calls["n"] += 1
        return _text("```sql\nSELECT region FROM ledger\n```")

    monkeypatch.setattr(
        pf,
        "checks",
        lambda *_a, **_k: ["missing_question_part: the result has nothing for 'revenue'"],
    )
    env = _ask(_warehouse(tmp_path), "Which regions, and what is revenue?", caller)
    assert calls["n"] == 2
    assert env.get("abstained") is not True
    assert "Check not passed:" in env["text"]
    assert "missing_question_part" in env["text"]
    assert {row["region"] for row in env["rows"]} == {"North", "South"}


def test_extract_sql_reads_fence_and_refusal() -> None:
    assert pf.extract_sql("```sql\nSELECT 1;\n```") == ("SELECT 1", None)
    sql, refusal = pf.extract_sql("REFUSE: cost is not stored")
    assert sql is None and refusal == "cost is not stored"


def test_refusal_is_served_without_a_repair(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DMS_PLAIN_FIRST", "1")
    calls = {"n": 0}

    def caller(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        calls["n"] += 1
        return _text("REFUSE: cost is not stored")

    env = _ask(_warehouse(tmp_path), "What is the margin by region?", caller)
    assert calls["n"] == 1
    assert env.get("abstained") is True


def test_unverified_join_is_not_marked_verified() -> None:
    env = pf._serve(
        "Which regions have revenue?",
        {
            "sql": "SELECT region, rev FROM ledger",
            "rows": [{"region": "North", "rev": 1250.0}],
            "text": "North 1250",
            "join": "unverified_join:row_generator",
        },
        "sp_plain_first",
        "s",
        None,
    )
    assert env["join_verified"] is False
    assert env["judged"] is False
    assert "Join not verified: unverified_join:row_generator" in env["text"]
    assert env.get("abstained") is not True


def test_join_check_still_runs_on_plain_first() -> None:
    from pathlib import Path

    source = Path(pf.__file__).with_name("inplace_query.py").read_text()
    assert "join_err = _check_cross_source_joins(" in source
    assert "and not _plain_first_execute.get()\n    ):" not in source


def test_failed_check_sets_judged_false(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DMS_PLAIN_FIRST", "1")

    def caller(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        return _text("```sql\nSELECT region FROM ledger\n```")

    monkeypatch.setattr(
        pf,
        "checks",
        lambda *_a, **_k: ["missing_question_part: the result has nothing for 'revenue'"],
    )
    env = _ask(_warehouse(tmp_path), "Which regions, and what is revenue?", caller)
    assert env.get("abstained") is not True
    assert env["judged"] is False
    assert "Check not passed:" in env["text"]
    assert len(env["rows"]) == 2


def test_derived_figure_is_not_withheld() -> None:
    import duckdb

    rows = [{"kpi": f"k{i}", "actual": float(i)} for i in range(8)]
    text = (
        "I found 8 results; the table lists all of them. "
        "Across all of them, actual averages 12345.67."
    )
    env = pf._serve(
        "scorecard",
        {
            "sql": "SELECT kpi, actual FROM scorecard",
            "rows": rows,
            "text": text,
            "join": "",
            "repeat": "",
        },
        "sp_plain_first",
        "s",
        None,
    )
    if env.get("abstained"):
        raise AssertionError(env.get("assumptions"))
    assert len(env["rows"]) == 8
    _ = duckdb


def test_shape_join_warning_is_not_flagged() -> None:
    from dms_executor.plain_first_joins import unsupported_join_reason

    catalog = {
        "tables": {
            "orders": {
                "name": "orders",
                "columns": [{"name": "id"}, {"name": "customer_id"}],
            },
            "customers": {
                "name": "customers",
                "columns": [{"name": "id"}, {"name": "name"}],
            },
        }
    }
    supported = (
        "SELECT * FROM orders o JOIN customers c ON o.customer_id = c.id "
        "UNION ALL SELECT * FROM orders o JOIN customers c ON o.customer_id = c.id"
    )
    assert unsupported_join_reason(supported, catalog, "unverified_join:set_operation") == ""
    undeclared = "SELECT * FROM orders o JOIN customers c ON o.customer_id = c.id"
    assert (
        unsupported_join_reason(
            undeclared, catalog, "unverified_join:orders x customers has no declared link"
        )
        == ""
    )
    missing = "SELECT * FROM orders o JOIN customers c ON o.missing = c.id"
    assert "missing" in unsupported_join_reason(
        missing, catalog, "unverified_join:derived_table_over_join"
    )
    cross = "SELECT * FROM orders o, customers c"
    assert "cross_product" in unsupported_join_reason(
        cross, catalog, "unverified_join:set_operation"
    )


def test_repeated_input_is_recorded() -> None:
    source = Path(pf.__file__).with_name("inplace_query.py").read_text()
    assert "_plain_first_repeat.set(str(rep_why))" in source
