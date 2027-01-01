"""Round 6: bounded review loop, unanswered parts marked, as-of year, prose figures.

Invented tables only. No eval questions and no gold answers.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
from dms_executor import playbook_agent as pa
from dms_executor.envelope import _all_time_year_pad, _grounded_prose_figures, orphan_money_figures

ROOT = Path(__file__).resolve().parents[1]


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ]
                }
            }
        ]
    }


def _warehouse(tmp_path: Path) -> Path:
    import duckdb

    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE ledger (region VARCHAR, rev DOUBLE)")
    con.execute("INSERT INTO ledger VALUES ('North', 1250.00), ('South', 980.00)")
    con.close()
    return db


def _run(db: Path, question: str, caller: Any) -> dict[str, Any]:
    env = pa.run_playbook(
        question,
        warehouse=db,
        grantable={"ledger"},
        dialect="duckdb",
        space_id="sp_round6",
        session_id="s",
        chat=caller,
    )
    assert env is not None
    return env


def test_repeated_sql_cannot_keep_the_loop_open(tmp_path: Path) -> None:
    db = _warehouse(tmp_path)
    calls = {"n": 0}

    def caller(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] > 20:
            raise RuntimeError("loop did not stop")
        return _call("run_sql", {"sql": "SELECT region, rev FROM ledger ORDER BY rev DESC"})

    env = _run(db, "Which regions have revenue, and how many ledger rows are there?", caller)
    assert calls["n"] <= pa.MAX_TURNS + 1
    assert "Not answered:" in env["text"]
    assert "ledger rows" in env["text"]


def test_table_name_does_not_cover_a_question_part() -> None:
    q = "Which regions have revenue, and how many ledger rows are there?"
    sql = "SELECT region, rev FROM ledger ORDER BY rev DESC"
    rows = [{"region": "North", "rev": 1250.0}]
    concern = pa._missing_question_part(q, sql, rows, "")
    assert concern is not None and "ledger rows" in concern
    both = "SELECT region, rev, COUNT(*) OVER () AS ledger_rows FROM ledger"
    rows2 = [{"region": "North", "rev": 1250.0, "ledger_rows": 2}]
    assert pa._missing_question_part(q, both, rows2, "") is None


def test_return_answer_does_not_serve_a_missing_part(tmp_path: Path) -> None:
    db = _warehouse(tmp_path)
    steps = [
        _call("run_sql", {"sql": "SELECT region, rev FROM ledger"}),
        _call("return_answer", {"text": "North 1250.00 and South 980.00."}),
    ]

    def caller(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        if steps:
            return steps.pop(0)
        return _call("run_sql", {"sql": "SELECT region, rev FROM ledger"})

    env = _run(db, "Which regions have revenue, and how many ledger rows are there?", caller)
    assert "Not answered:" in env["text"]


def test_as_of_state_does_not_require_a_year_filter() -> None:
    sql = "SELECT tier, COUNT(*) AS n FROM holds GROUP BY tier"
    as_of = "As of 31 Dec 2026, how many accounts are on hold in each tier?"
    assert _all_time_year_pad(as_of, sql) is None
    assert _all_time_year_pad("截至2026年12月31日，各等级有多少账户被冻结？", sql) is None
    assert _all_time_year_pad("sales in 2023", sql) == "2023"
    assert _all_time_year_pad("As of 31 Dec 2026, what were sales in 2025?", sql) == "2025"


def test_prose_percent_and_rounding_match_row_figures() -> None:
    rows = [{"month": "m1", "shortfall": 524930.01, "shortfall_ratio": 0.103439489}]
    text = "Shortfall 524,930.01, which is 10.34% of budget."
    grounded = _grounded_prose_figures(text, [], rows)
    values = [{"value": 524930.01}] + grounded
    assert orphan_money_figures(text, values, rows) == []

    rounded = "The shortfall is 524,930."
    # bare integers are not money-like; a one-decimal rounding of a ratio percent is
    pct = "About 10.3% of budget."
    grounded_pct = _grounded_prose_figures(pct, [], rows)
    assert orphan_money_figures(pct, grounded_pct, rows) == []
    _ = rounded

    invented = "The shortfall is 12.00% of budget."
    grounded_bad = _grounded_prose_figures(invented, [], rows)
    assert orphan_money_figures(invented, grounded_bad, rows) == [12.0]


def _shim() -> Any:
    shim_path = ROOT / "tools" / "cli_shim" / "server.py"
    spec = importlib.util.spec_from_file_location("cli_shim_server_r6", shim_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_shim_passes_full_model_names_and_rejects_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    shim = _shim()
    monkeypatch.setenv("DMS_SHIM_MODEL", "claude-sonnet-5-6")
    assert shim.pick_model("claude-opus-5-6") == "claude-opus-5-6"
    assert shim.pick_model("opus") == "opus"
    assert shim.pick_model("claude") == "claude-sonnet-5-6"
    assert shim.model_recognised("claude-opus-5-6")
    assert not shim.model_recognised("gpt-4o")
    status, payload, _ = shim.handle_chat(
        {"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
        None,
    )
    assert status == 400
    assert payload is not None and "unrecognised model" in payload["error"]["message"]
