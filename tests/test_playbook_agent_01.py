"""DMS_PLAYBOOK_AGENT is off unless the digit 1. Invented mill company only."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.playbook import enabled, load, pack_rules, render
from dms_executor.playbook_agent import take_playbook

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "playbook_mill"


def _db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE customers (customer_id INTEGER, name TEXT, city TEXT);
        CREATE TABLE orders (
            order_id INTEGER, customer_id INTEGER, status TEXT, ordered_on TEXT
        );
        CREATE TABLE order_lines (line_id INTEGER, order_id INTEGER, line_amount REAL);
        CREATE TABLE staff (staff_id INTEGER, email TEXT, full_name TEXT);
        INSERT INTO customers VALUES (1, 'North Mill', 'Ipoh'), (2, 'South Mill', 'Johor');
        INSERT INTO orders VALUES
            (10, 1, 'shipped', '2026-01-04'),
            (11, 1, 'cancelled', '2026-01-05'),
            (12, 2, 'shipped', '2026-02-01'),
            (13, 2, 'open', '2026-02-02');
        INSERT INTO order_lines VALUES (1, 10, 100.0), (2, 11, 40.0), (3, 12, 25.5), (4, 13, 10.0);
        INSERT INTO staff VALUES
            (1, 'ada.mill@example.com', 'Ada Mill'),
            (2, 'bea.mill@example.com', 'Bea Mill');
        """
    )
    con.commit()
    con.close()


def _call(name: str, args: dict[str, Any], call_id: str = "c1") -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ]
                }
            }
        ]
    }


class Script:
    def __init__(self, steps: list[Any]) -> None:
        self.steps = list(steps)
        self.seen: list[list[dict[str, Any]]] = []

    def __call__(self, messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        self.seen.append(messages)
        if not self.steps:
            raise AssertionError("script exhausted")
        step = self.steps.pop(0)
        return step(messages) if callable(step) else step


@pytest.fixture
def mill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "mill.sqlite"
    _db(db)
    monkeypatch.setenv("DMS_PLAYBOOK_DIR", str(FIXTURE_DIR))
    monkeypatch.setenv("DMS_PLAIN_PATH", "0")
    return db


def test_flag_off_returns_none_and_does_not_need_a_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DMS_PLAYBOOK_AGENT", raising=False)
    assert enabled() is False
    assert (
        take_playbook(
            "How many orders have shipped?",
            warehouse=None,
            grantable=set(),
            dialect="sqlite",
            space_id="millbrook",
            session_id="s",
        )
        is None
    )


def test_flag_on_only_for_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_PLAYBOOK_AGENT", "true")
    assert enabled() is False
    monkeypatch.setenv("DMS_PLAYBOOK_AGENT", "1")
    assert enabled() is True


def test_playbook_prefix_holds_rules_and_examples(
    mill: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_PLAYBOOK_AGENT", "1")
    book = load("millbrook", schema_text="orders (status:TEXT)")
    text = render(book)
    assert "Net sales exclude" in text
    assert "How many orders have shipped?" in text
    packed, left = pack_rules(
        [{"id": f"R{n}", "text": f"Rule {n} about widgets."} for n in range(1, 40)]
    )
    assert left == 0
    assert len(packed) == 39


def test_shipped_count_answers_from_rows(mill: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_PLAYBOOK_AGENT", "1")
    sql = "SELECT COUNT(*) AS n FROM orders WHERE status = 'shipped'"
    chat = Script([_call("run_sql", {"sql": sql}), _call("return_answer", {"text": "2"})])
    env = take_playbook(
        "How many orders have shipped?",
        warehouse=mill,
        grantable={"customers", "orders", "order_lines", "staff"},
        dialect="sqlite",
        space_id="millbrook",
        session_id="s",
        chat=chat,
    )
    assert env is not None
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert env["rows"][0]["n"] == 2
    assert "2" in env["text"]
    system = chat.seen[0][0]["content"]
    assert isinstance(system, list)
    assert system[0]["cache_control"] == {"type": "ephemeral"}
    assert "Net sales exclude" in system[0]["text"]


def test_email_aggregate_is_not_refused(mill: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_PLAYBOOK_AGENT", "1")
    sql = "SELECT COUNT(*) AS n FROM staff WHERE email IS NOT NULL"
    chat = Script([_call("run_sql", {"sql": sql}), _call("return_answer", {"text": "2"})])
    env = take_playbook(
        "How many staff have an email on file?",
        warehouse=mill,
        grantable={"customers", "orders", "order_lines", "staff"},
        dialect="sqlite",
        space_id="millbrook",
        session_id="s",
        chat=chat,
    )
    assert env is not None
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert env["rows"][0]["n"] == 2
    from dms_executor.reconfirm import direct_abstain_reason

    assert direct_abstain_reason(env, "How many staff have an email on file?") is None


def test_listed_email_is_masked(mill: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_PLAYBOOK_AGENT", "1")
    sql = "SELECT email FROM staff"
    chat = Script(
        [
            _call("run_sql", {"sql": sql}),
            _call("return_answer", {"text": "Staff emails are masked."}),
        ]
    )
    env = take_playbook(
        "List staff emails",
        warehouse=mill,
        grantable={"customers", "orders", "order_lines", "staff"},
        dialect="sqlite",
        space_id="millbrook",
        session_id="s",
        chat=chat,
    )
    assert env is not None
    values = [str(row.get("email") or "") for row in env.get("rows") or []]
    assert values
    assert all(v.startswith("DMSMASK_") for v in values)
    assert "ada.mill@example.com" not in json.dumps(env)


def test_write_sql_is_a_repair_error_not_a_silent_gate(
    mill: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_PLAYBOOK_AGENT", "1")
    good = "SELECT COUNT(*) AS n FROM orders WHERE status = 'shipped'"

    def repair(messages: list[dict[str, Any]]) -> dict[str, Any]:
        tool = messages[-1]
        assert tool["role"] == "tool"
        assert "error" in str(tool.get("content"))
        return _call("run_sql", {"sql": good})

    chat = Script(
        [
            _call("run_sql", {"sql": "DELETE FROM orders"}),
            repair,
            _call("return_answer", {"text": "2"}),
        ]
    )
    env = take_playbook(
        "How many orders have shipped?",
        warehouse=mill,
        grantable={"customers", "orders", "order_lines", "staff"},
        dialect="sqlite",
        space_id="millbrook",
        session_id="s",
        chat=chat,
    )
    assert env is not None
    assert env["abstained"] is False
    assert env["rows"][0]["n"] == 2


def test_unverified_join_is_a_repair_error(mill: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_PLAYBOOK_AGENT", "1")
    bad = "SELECT SUM(l.line_amount) AS n FROM order_lines l JOIN orders o ON o.status = l.line_id"
    good = (
        "SELECT SUM(l.line_amount) AS n FROM order_lines l "
        "JOIN orders o ON o.order_id = l.order_id "
        "WHERE o.status <> 'cancelled'"
    )

    def repair(messages: list[dict[str, Any]]) -> dict[str, Any]:
        tool = messages[-1]
        assert tool["role"] == "tool"
        assert "unverified_join" in str(tool.get("content"))
        return _call("run_sql", {"sql": good})

    chat = Script(
        [
            _call("run_sql", {"sql": bad}),
            repair,
            _call("return_answer", {"text": "135.5"}),
        ]
    )
    env = take_playbook(
        "What are net sales?",
        warehouse=mill,
        grantable={"customers", "orders", "order_lines", "staff"},
        dialect="sqlite",
        space_id="millbrook",
        session_id="s",
        chat=chat,
    )
    assert env is not None
    assert env["abstained"] is False
    assert float(next(iter(env["rows"][0].values()))) == 135.5


def test_loop_end_without_rows_is_an_abstain_not_none(
    mill: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_PLAYBOOK_AGENT", "1")
    chat = Script([{"choices": [{"message": {"content": ""}}]}])
    env = take_playbook(
        "How many orders have shipped?",
        warehouse=mill,
        grantable={"customers", "orders", "order_lines", "staff"},
        dialect="sqlite",
        space_id="millbrook",
        session_id="s",
        chat=chat,
    )
    assert env is not None
    assert env["abstained"] is True
    assert env["status"] == "provider_failed"
    assert "does not answer this question" not in env["text"]
    assert env["playbook_agent"] is True
    assert env["plan_origin"] == "playbook_agent"


def test_model_calls_counts_each_loop_turn(mill: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from cortex_client.compute import begin_answer_model_calls

    monkeypatch.setenv("DMS_PLAYBOOK_AGENT", "1")
    begin_answer_model_calls()
    sql = "SELECT COUNT(*) AS n FROM orders WHERE status = 'shipped'"
    chat = Script([_call("run_sql", {"sql": sql}), _call("return_answer", {"text": "2"})])
    env = take_playbook(
        "How many orders have shipped?",
        warehouse=mill,
        grantable={"customers", "orders", "order_lines", "staff"},
        dialect="sqlite",
        space_id="millbrook",
        session_id="s",
        chat=chat,
    )
    assert env is not None
    assert env["abstained"] is False
    assert env["model_calls"] == 2
    assert env["plan_origin"] == "playbook_agent"
