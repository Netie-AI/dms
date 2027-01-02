
"""Regression tests for round 5: shim JSON repair, playbook time budget, completeness checks."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from dms_executor import playbook_agent as pa
from dms_executor.playbook_agent import (
    _dropped_listed_ids,
    _missing_question_part,
    run_playbook,
)

from tools.cli_shim import server as shim

TOOLS = [{"type": "function", "function": {"name": "run_sql", "parameters": {}}}]


def _reply(name: str, args: dict) -> dict:
    tc = {
        "id": "c1",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }
    return {
        "served_model": "claude-sonnet-5-6",
        "served_provider": "claude-code",
        "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [tc]}}],
    }


def test_shim_repairs_extra_closing_brace_in_tool_call() -> None:
    raw = (
        '{"tool_calls":[{"id":"call_5",'
        '"name":"run_sql","arguments":{"sql":'
        '"SELECT supplier_id FROM sales_orders '
        'WHERE order_status IN (\'Open\', \'In Production\') ORDER BY supplier_id"}}}]}'
    )
    with pytest.raises(json.JSONDecodeError):
        json.loads(raw)
    msg = shim.parse_cli_output(raw, had_tools=True, tools=TOOLS)
    assert msg is not None and msg["tool_calls"][0]["function"]["name"] == "run_sql"
    args = json.loads(msg["tool_calls"][0]["function"]["arguments"])
    assert "In Production" in args["sql"]


def test_shim_repairs_backslash_single_quote_and_keeps_valid_replies() -> None:
    bs = chr(92)
    raw = (
        '{"tool_calls":[{"id":"call_1","name":"run_sql","arguments":{"sql":"SELECT '
        + bs + "'x" + bs + "'" + '"}}]}'
    )
    msg = shim.parse_cli_output(raw, had_tools=True, tools=TOOLS)
    assert msg is not None
    assert json.loads(msg["tool_calls"][0]["function"]["arguments"])["sql"] == "SELECT 'x'"
    good = (
        '{"tool_calls":[{"id":"call_1","name":"run_sql'
        '","arguments":{"sql":"SELECT \'a}\' AS x"}}]}'
    )
    assert shim._repair_tool_json(good) is None
    assert json.loads(
        shim.parse_cli_output(good, had_tools=True, tools=TOOLS)["tool_calls"][0][
            "function"
        ]["arguments"]
    )["sql"] == "SELECT 'a}' AS x"
    truncated = '{"tool_calls": [{"name": "run_sql", "arguments": {"sql": "SELECT 1"}}, {"name":'
    assert shim.parse_cli_output(truncated, had_tools=True, tools=TOOLS) is None


def test_missing_question_part_flags_one_part_answers_only() -> None:
    q = "Which suppliers are running late, and which of our open orders does that hit?"
    only_suppliers = (
        "SELECT supplier_id, supplier_name FROM suppliers "
        "WHERE actual > contracted * 1.2 ORDER BY supplier_id"
    )
    rows = [{"supplier_id": "SUP-03", "supplier_name": "A"}]
    c = _missing_question_part(q, only_suppliers, rows, "I found 1 result.")
    assert c is not None and c.startswith("missing_question_part:")
    both = (
        "SELECT s.supplier_id, o.sales_order_id, o.order_value_myr FROM suppliers s "
        "LEFT JOIN sales_orders o ON o.material_supplier_id = s.supplier_id"
    )
    rows2 = [{"supplier_id": "SUP-03", "sales_order_id": "SO-1", "order_value_myr": 10.0}]
    assert _missing_question_part(q, both, rows2, "Late suppliers and their open orders.") is None
    # Single-part questions are not checked
    assert _missing_question_part("Which suppliers are late?", only_suppliers, rows, "") is None


def test_dropped_listed_ids_flags_ids_missing_from_result() -> None:
    sql = (
        'SELECT material_supplier_id, sales_order_id FROM sales_orders WHERE '
        "material_supplier_id IN ('SUP-06', 'SUP-03', 'SUP-08', 'SUP-04')"
    )
    rows = [
        {"material_supplier_id": "SUP-06"},
        {"material_supplier_id": "SUP-03"},
        {"material_supplier_id": "SUP-04"},
    ]
    c = _dropped_listed_ids(sql, rows)
    assert c is not None and "SUP-08" in c
    rows_all = rows + [{"material_supplier_id": "SUP-08", "sales_order_id": None}]
    assert _dropped_listed_ids(sql, rows_all) is None
    # Status lists are not ids
    status_sql = "SELECT 1 FROM t WHERE s IN ('Open', 'In Production')"
    assert _dropped_listed_ids(status_sql, [{"a": 1}]) is None


def _warehouse(tmp_path: Path) -> Path:
    import duckdb

    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE ledger (region VARCHAR, rev DOUBLE)")
    con.execute("INSERT INTO ledger VALUES ('North', 1250.00), ('South', 980.00)")
    con.close()
    return db


def test_time_budget_serves_best_checked_result_before_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _warehouse(tmp_path)
    clock = {"left": 200.0}
    monkeypatch.setattr(pa, "_time_left_s", lambda: clock["left"])
    calls = {"n": 0}

    def fake_caller(messages, tools=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return _reply(
                "run_sql",
                {"sql": "SELECT region, rev FROM ledger ORDER BY rev DESC"},
            )
        # The review turn would run past the deadline; the budget must stop before it.
        raise AssertionError("model called after the time budget was spent")

    original = fake_caller

    def caller(messages, tools=None):
        out = original(messages, tools)
        clock["left"] = 15.0  # less than reserve + minimum next call
        return out

    env = run_playbook(
        "Revenue by region?",
        warehouse=db,
        grantable={"ledger"},
        dialect="duckdb",
        space_id="sp_test",
        session_id="sess_test",
        chat=caller,
    )
    assert env is not None
    assert not env.get("abstained")
    assert calls["n"] == 1
    assert any(abs(float(r.get("rev", 0)) - 1250.0) < 0.01 for r in env["rows"])


def test_provider_failure_after_checked_result_serves_that_result(
    tmp_path: Path,
) -> None:
    db = _warehouse(tmp_path)
    calls = {"n": 0}

    def caller(messages, tools=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return _reply("run_sql", {"sql": "SELECT region, rev FROM ledger ORDER BY rev DESC"})
        raise RuntimeError("ov_http_502")

    env = run_playbook(
        "Revenue by region?",
        warehouse=db,
        grantable={"ledger"},
        dialect="duckdb",
        space_id="sp_test",
        session_id="sess_test",
        chat=caller,
    )
    assert env is not None
    assert not env.get("abstained")
    assert len(env["rows"]) == 2


def test_model_timeout_leaves_budget_reserve(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_PLAYBOOK_MODEL_TIMEOUT_S", "120")
    monkeypatch.setattr(pa, "_time_left_s", lambda: 30.0)
    assert pa._model_timeout_s() == pytest.approx(30.0 - pa._budget_reserve_s())
    monkeypatch.setattr(pa, "_time_left_s", lambda: None)
    assert pa._model_timeout_s() == pytest.approx(120.0)
