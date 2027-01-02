"""Regression tests for NL190 fixes."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from dms_executor import ASK_DEADLINE_HARD_CAP_S, effective_serving_deadline_s
from dms_executor.playbook_agent import (
    _answer_quality_concern,
    _review_text,
    run_playbook,
)

from tools.cli_shim import server as shim
from tools.eval_guard import (
    ProviderFailureGuard,
    StaleHeadError,
    is_provider_failed,
    verify_pr_head_fresh,
)


def test_effective_serving_deadline_honors_configured_and_logs_cap(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("DMS_SERVING_DEADLINE_S", "240")
    assert effective_serving_deadline_s() == pytest.approx(240.0)

    caplog.set_level(logging.WARNING)
    monkeypatch.setenv("DMS_SERVING_DEADLINE_S", "900")
    assert effective_serving_deadline_s() == pytest.approx(ASK_DEADLINE_HARD_CAP_S)
    assert any("serving_deadline_capped" in r.message for r in caplog.records)


def test_shim_parse_cli_output_handles_fenced_aliases_and_rejects_unknown_tools() -> None:
    offered = [{"type": "function", "function": {"name": "run_sql", "parameters": {}}}]
    fence = "```"
    fenced = (
        "Running query.\n"
        + fence
        + 'json\n{"name": "run_sql", "parameters": {"sql": "SELECT 1"}}\n'
        + fence
    )
    msg = shim.parse_cli_output(fenced, had_tools=True, tools=offered)
    assert msg is not None and msg["tool_calls"][0]["function"]["name"] == "run_sql"
    assert json.loads(msg["tool_calls"][0]["function"]["arguments"]) == {"sql": "SELECT 1"}

    # Unknown tool name in fenced JSON is ignored rather than executed
    unknown = fence + 'json\n{"name": "unknown_tool", "args": {"x": 1}}\n' + fence
    msg_u = shim.parse_cli_output(unknown, had_tools=True, tools=offered)
    assert msg_u is not None and "tool_calls" not in msg_u

    # Prose with inline JSON when had_tools=False stays plain content
    prose = 'Example: {"name": "run_sql", "arguments": {"sql": "SELECT 1"}}'
    msg_p = shim.parse_cli_output(prose, had_tools=False)
    assert msg_p == {"role": "assistant", "content": prose}

    # Truncated tool_calls batch returns None for retry rather than partial execution
    broken = '{"tool_calls": [{"name": "run_sql", "arguments": {"sql": "SELECT 1"}}, {"name":'
    assert shim.parse_cli_output(broken, had_tools=True, tools=offered) is None


def test_shim_logs_served_model_and_captures_raw_parse_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fail_log = tmp_path / "parse_fails.jsonl"
    monkeypatch.setenv("DMS_SHIM_PARSE_FAIL_LOG", str(fail_log))
    monkeypatch.setenv("DMS_SHIM_MODEL", "claude-sonnet-5-6")
    prompts_seen: list[str] = []

    def fake_run_cli(backend, prompt, config, **kwargs):
        prompts_seen.append(prompt)
        env = {
            "session_id": "s1",
            "result": '{"tool_calls": [{"name": "run_sql"',
            "modelUsage": {"claude-sonnet-actual": {"outputTokens": 12}},
        }
        return 200, json.dumps(env)

    monkeypatch.setattr(shim, "run_cli", fake_run_cli)
    cfg = shim.ShimConfig(timeout_s=10.0, concurrency=1, queue_size=4)
    caplog.set_level(logging.INFO)
    status, payload, _backend = shim.handle_chat(
        {
            "model": "claude-sonnet-requested",
            "messages": [{"role": "user", "content": "ask"}],
            "tools": [{"type": "function", "function": {"name": "run_sql", "parameters": {}}}],
        },
        cfg,
    )
    assert status == 502
    assert isinstance(payload, dict)
    assert payload.get("served_model") == "claude-sonnet-actual"
    assert payload.get("served_provider") == "claude-code"
    assert len(prompts_seen) == 2
    assert "could not be parsed" in prompts_seen[1]
    assert "last turn was empty" not in prompts_seen[1]
    lines = [json.loads(line) for line in fail_log.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert all(line["served_model"] == "claude-sonnet-actual" for line in lines)
    assert any(
        "cli_call" in r.message and "served_model=claude-sonnet-actual" in r.message
        for r in caplog.records
    )


def test_review_text_includes_budget_and_skips_row_duplication(tmp_path: Path) -> None:
    _ = tmp_path
    text = _review_text(
        [{"region": "North", "rev": 120.5}],
        ["region", "rev"],
        turns_left=4,
        seconds_left=95.0,
    )
    assert "turns_left=4" in text
    assert "seconds_left=95." in text
    assert "SELECT region, rev" not in text
    assert "120.5" not in text


def test_answer_quality_concern_checks_completeness_and_consistency() -> None:
    # Entity-only rows with no cited figures are allowed
    assert (
        _answer_quality_concern(
            "Which regions have active sites?",
            "SELECT region FROM sites",
            [{"region": "North"}, {"region": "South"}],
            "North and South have active sites.",
        )
        is None
    )
    # Entity-only rows when answer text cites computed metrics are flagged
    c1 = _answer_quality_concern(
        "Which regions fell?",
        "SELECT region FROM ledger",
        [{"region": "North"}],
        "North fell by 24.5% to USD 1,250.00.",
    )
    assert c1 is not None and c1.startswith("incomplete_result:")

    # Inconsistent count * avg vs total is flagged; consistent or rounded passes
    c2 = _answer_quality_concern(
        "Compare revenue per account",
        "SELECT total_revenue, customer_count, avg_per_customer FROM t",
        [{"total_revenue": 1000.0, "customer_count": 10, "avg_per_customer": 50.0}],
        "Total 1000 across 10 at 50.",
    )
    assert c2 is not None and c2.startswith("inconsistent_figures:")
    assert (
        _answer_quality_concern(
            "Compare revenue per account",
            "SELECT total_revenue, customer_count, avg_per_customer FROM t",
            [{"total_revenue": 1000.0, "customer_count": 30, "avg_per_customer": 33.33}],
            "Total 1000 across 30 at 33.33.",
        )
        is None
    )


def test_playbook_refuses_honestly_instead_of_returning_partial_rows(tmp_path: Path) -> None:
    import duckdb

    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE ledger (region VARCHAR, rev DOUBLE)")
    con.execute("INSERT INTO ledger VALUES ('North', 1250.00), ('South', 980.00)")
    con.close()

    calls = {"n": 0}

    def fake_caller(messages, tools=None):
        calls["n"] += 1
        if calls["n"] == 1:
            tc = {
                "id": "c1",
                "type": "function",
                "function": {
                    "name": "run_sql",
                    "arguments": json.dumps({"sql": "SELECT region FROM ledger"}),
                },
            }
        else:
            tc = {
                "id": f"c{calls['n']}",
                "type": "function",
                "function": {
                    "name": "return_answer",
                    "arguments": json.dumps({"text": "North had USD 1,250.00 in revenue."}),
                },
            }
        return {
            "served_model": "claude-sonnet-5-6",
            "served_provider": "claude-code",
            "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [tc]}}],
        }

    env = run_playbook(
        "Which regions had revenue?",
        warehouse=db,
        grantable={"ledger"},
        dialect="duckdb",
        space_id="sp_test",
        session_id="sess_test",
        chat=fake_caller,
    )
    assert env["abstained"] is True
    assert env.get("abstain_reason") == "incomplete_or_inconsistent_result"


def test_eval_guard_stops_above_five_percent_and_handles_missing_envelope(tmp_path: Path) -> None:
    stop = tmp_path / "STOP_SHIM"
    guard = ProviderFailureGuard(max_rate=0.05, min_samples=10, planned_total=30, stop_file=stop)
    assert guard.record(failed=False, item_id="Q1") is False
    assert guard.record(failed=True, item_id="Q2") is False
    assert guard.record(failed=True, item_id="Q3") is True
    # Subsequent calls short-circuit without duplicating stop lines
    assert guard.record(failed=True, item_id="Q4") is True
    assert len(stop.read_text(encoding="utf-8").splitlines()) == 1
    assert is_provider_failed(None) is True
    env_fail = {"abstained": True, "text": "The model provider did not return a reply."}
    assert is_provider_failed(env_fail) is True
    assert is_provider_failed({"abstained": False, "text": "OK"}) is False


def test_verify_pr_head_fresh_refuses_stale_sha() -> None:
    assert verify_pr_head_fresh("6d864e4", "6d864e4abcdef123") == "6d864e4abcdef123"
    with pytest.raises(StaleHeadError):
        verify_pr_head_fresh("d9d50286", "6d864e4abcdef123")
