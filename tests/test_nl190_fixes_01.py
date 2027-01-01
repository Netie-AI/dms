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
from tools.eval_guard import ProviderFailureGuard, is_provider_failed


def test_effective_serving_deadline_honors_configured_and_logs_cap(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("DMS_SERVING_DEADLINE_S", "240")
    assert effective_serving_deadline_s() == pytest.approx(240.0)

    caplog.set_level(logging.WARNING)
    monkeypatch.setenv("DMS_SERVING_DEADLINE_S", "900")
    assert effective_serving_deadline_s() == pytest.approx(ASK_DEADLINE_HARD_CAP_S)
    assert any("serving_deadline_capped" in r.message for r in caplog.records)


def test_shim_parse_cli_output_handles_prose_fenced_and_aliases() -> None:
    fence = "```"
    fenced = (
        "Sure, running SQL now.\n"
        + fence
        + 'json\n{"name": "run_sql", "parameters": {"sql": "SELECT 1"}}\n'
        + fence
    )
    msg = shim.parse_cli_output(fenced, had_tools=True)
    assert msg is not None and msg["tool_calls"][0]["function"]["name"] == "run_sql"
    assert json.loads(msg["tool_calls"][0]["function"]["arguments"]) == {"sql": "SELECT 1"}

    arr = '[{"id": "c1", "name": "sample_values", "args": {"table": "t", "column": "c"}}]'
    msg2 = shim.parse_cli_output(arr, had_tools=True)
    assert msg2 is not None and msg2["tool_calls"][0]["function"]["name"] == "sample_values"

    plain_prose = "Revenue grew by 12% because {a} exceeded {b}."
    msg3 = shim.parse_cli_output(plain_prose, had_tools=True)
    assert msg3 == {"role": "assistant", "content": plain_prose}

    broken = '{"tool_calls": [{"name": "run_sql"'
    assert shim.parse_cli_output(broken, had_tools=True) is None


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
            "modelUsage": {"claude-sonnet-5-6": {"outputTokens": 12}},
        }
        return 200, json.dumps(env)

    monkeypatch.setattr(shim, "run_cli", fake_run_cli)
    cfg = shim.ShimConfig(timeout_s=10.0, concurrency=1, queue_size=4)
    caplog.set_level(logging.INFO)
    status, payload, _backend = shim.handle_chat(
        {
            "model": "claude-sonnet-5-6",
            "messages": [{"role": "user", "content": "ask"}],
            "tools": [{"type": "function", "function": {"name": "run_sql", "parameters": {}}}],
        },
        cfg,
    )
    assert status == 502
    assert isinstance(payload, dict)
    assert payload.get("served_model") == "claude-sonnet-5-6"
    assert payload.get("served_provider") == "claude-code"
    assert len(prompts_seen) == 2
    assert "could not be parsed" in prompts_seen[1]
    assert "last turn was empty" not in prompts_seen[1]
    lines = [json.loads(line) for line in fail_log.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert all(line["served_model"] == "claude-sonnet-5-6" for line in lines)
    assert "tool_calls" in lines[0]["raw_preview"]
    assert any(
        "cli_call" in r.message and "served_model=claude-sonnet-5-6" in r.message
        for r in caplog.records
    )


def test_review_text_includes_budget_and_skips_row_duplication(tmp_path: Path) -> None:
    text = _review_text(
        "SELECT country, rev FROM sales",
        [{"country": "UK", "rev": 100.0}],
        ["country", "rev"],
        warehouse=tmp_path / "w.duckdb",
        dialect="duckdb",
        mapped={},
        turns_left=4,
        seconds_left=95.0,
    )
    assert "turns_left=4" in text
    assert "seconds_left=95" in text
    assert "SELECT country, rev" not in text


def test_answer_quality_concern_catches_entity_only_and_inconsistent_rows() -> None:
    c1 = _answer_quality_concern(
        "Which countries have to be marked Investigate for November revenue drop?",
        "SELECT country_name FROM t",
        [{"country_name": "Australia"}, {"country_name": "Netherlands"}],
        "Mark Australia and Netherlands.",
    )
    assert c1 is not None and c1.startswith("incomplete_result:")

    c2 = _answer_quality_concern(
        "Compare revenue per customer",
        "SELECT total_revenue, customer_count, avg_per_customer FROM t",
        [{"total_revenue": 1000.0, "customer_count": 10, "avg_per_customer": 50.0}],
        "Total is 1000 across 10 customers at 50 each.",
    )
    assert c2 is not None and c2.startswith("inconsistent_figures:")

    ok = _answer_quality_concern(
        "Compare revenue per customer",
        "SELECT total_revenue, customer_count, avg_per_customer FROM t",
        [{"total_revenue": 1000.0, "customer_count": 10, "avg_per_customer": 100.0}],
        "Total is 1000 across 10 customers at 100 each.",
    )
    assert ok is None


def test_playbook_refuses_honestly_instead_of_returning_partial_rows(tmp_path: Path) -> None:
    import duckdb

    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE sales (country VARCHAR, rev DOUBLE)")
    con.execute("INSERT INTO sales VALUES ('Australia', 7068.72), ('Netherlands', 25640.01)")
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
                    "arguments": json.dumps({"sql": "SELECT country FROM sales"}),
                },
            }
        else:
            tc = {
                "id": f"c{calls['n']}",
                "type": "function",
                "function": {
                    "name": "return_answer",
                    "arguments": json.dumps({"text": "Australia and Netherlands fell."}),
                },
            }
        return {
            "served_model": "claude-sonnet-5-6",
            "served_provider": "claude-code",
            "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [tc]}}],
        }

    env = run_playbook(
        "Which countries fell in revenue?",
        warehouse=db,
        grantable={"sales"},
        dialect="duckdb",
        space_id="sp_test",
        session_id="sess_test",
        chat=fake_caller,
    )
    assert env["abstained"] is True
    assert env.get("abstain_reason") == "incomplete_or_inconsistent_result"


def test_eval_guard_stops_above_five_percent(tmp_path: Path) -> None:
    stop = tmp_path / "STOP_SHIM"
    guard = ProviderFailureGuard(max_rate=0.05, min_samples=10, planned_total=30, stop_file=stop)
    assert guard.record(failed=False, item_id="Q1") is False
    assert guard.record(failed=True, item_id="Q2") is False
    assert guard.record(failed=True, item_id="Q3") is True
    assert guard.stopped is True
    assert stop.exists()
    env_fail = {"abstained": True, "text": "The model provider did not return a reply."}
    assert is_provider_failed(env_fail) is True
    assert is_provider_failed({"abstained": False, "text": "OK"}) is False
