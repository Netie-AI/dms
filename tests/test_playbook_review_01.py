"""Playbook-agent review, dialect, documents, rewrite, and provider status.

Invented mill Space only. No eval questions and no dataset column names.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_core.ov_chat import OvCallError
from dms_core.people_map import InplaceSourceConfig
from dms_executor.envelope import assert_envelope_valid
from dms_executor.playbook_agent import take_playbook

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "playbook_mill"


def _db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE lots (lot_code TEXT, bin_id INTEGER, qty INTEGER);
        CREATE TABLE bins (bin_id INTEGER, hall TEXT);
        INSERT INTO lots VALUES
            ('44110', 1, 4),
            ('44110B', 1, 6),
            ('77881', 2, 3),
            ('HOLD', 2, 1);
        INSERT INTO bins VALUES (1, 'North'), (2, 'South');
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
        if isinstance(step, BaseException):
            raise step
        return step(messages) if callable(step) else step


@pytest.fixture
def mill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "mill.sqlite"
    _db(db)
    monkeypatch.setenv("DMS_PLAYBOOK_DIR", str(FIXTURE_DIR))
    monkeypatch.setenv("DMS_PLAYBOOK_AGENT", "1")
    monkeypatch.setenv("DMS_PLAIN_PATH", "0")
    return db


def _ask(mill: Path, chat: Script, question: str = "How many lots are held?") -> dict[str, Any]:
    env = take_playbook(
        question,
        warehouse=mill,
        grantable={"lots", "bins"},
        dialect="sqlite",
        space_id="millbrook",
        session_id="s",
        chat=chat,
    )
    assert env is not None
    return env


def test_prefix_names_the_engine_and_its_regex_and_dates(mill: Path) -> None:
    from dms_executor.playbook_agent import dialect_block

    sqlite = dialect_block("sqlite")
    assert 'engine="sqlite"' in sqlite
    assert "LIKE" in sqlite
    assert "strftime" in sqlite
    duck = dialect_block("duckdb")
    assert 'engine="duckdb"' in duck
    assert "full-string match" in duck
    assert "regexp_matches" in duck
    assert "date_diff" in duck

    chat = Script(
        [
            _call("run_sql", {"sql": "SELECT COUNT(*) AS n FROM lots"}),
            _call("return_answer", {"text": "4"}),
        ]
    )
    env = _ask(mill, chat, "How many lots are there?")
    assert env["abstained"] is False
    prefix = chat.seen[0][0]["content"][0]["text"]
    assert "<sql_dialect" in prefix
    assert "regexp_matches" in prefix or "LIKE" in prefix
    assert "strftime" in prefix or "date_diff" in prefix


def test_self_review_sees_sql_count_rows_and_a_large_filter_drop(mill: Path) -> None:
    sql = "SELECT lot_code, qty FROM lots WHERE lot_code = 'HOLD'"

    def review(messages: list[dict[str, Any]]) -> dict[str, Any]:
        blob = json.dumps(messages)
        assert "<review>" in blob
        assert sql in blob
        assert "row_count: 1" in blob
        assert "HOLD" in blob
        assert "filter_kept: 1 of 4" in blob
        assert "large share" in blob
        return _call("return_answer", {"text": "1"})

    chat = Script([_call("run_sql", {"sql": sql}), review])
    env = _ask(mill, chat)
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert env["rows"][0]["lot_code"] == "HOLD"
    assert env["model_calls"] == 2


def test_company_document_reaches_the_prefix(
    mill: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor.company_rules import _ensure
    from dms_executor.demo_warehouse import connect_file

    store = tmp_path / "rules.duckdb"
    monkeypatch.setenv("DMS_COMPANY_RULES", "1")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(store))
    con = connect_file(store, write=True)
    try:
        _ensure(con)
        con.execute(
            """
            INSERT INTO main._rule_documents
            (doc_id, space_id, filename, version, kind, sha256, size_bytes, content)
            VALUES ('d1', 'millbrook', 'mill-sop.txt', 1, 'docx', 'abc', 12, ?)
            """,
            [b"sop"],
        )
        con.execute(
            """
            INSERT INTO main._rule_passages (doc_id, idx, page, section, kind, text)
            VALUES ('d1', 1, 1, 'Lots', 'paragraph', ?)
            """,
            ["A lot whose code is HOLD is reported on its own line."],
        )
    finally:
        con.close()

    chat = Script(
        [
            _call("run_sql", {"sql": "SELECT COUNT(*) AS n FROM lots"}),
            _call("return_answer", {"text": "4"}),
        ]
    )
    _ask(mill, chat, "How many lots are there?")
    prefix = chat.seen[0][0]["content"][0]["text"]
    assert "HOLD is reported on its own line" in prefix
    assert "mill-sop.txt" in prefix
    assert "How many lots are there?" not in prefix


def test_qualified_columns_follow_the_rewritten_table() -> None:
    import sqlglot
    from dms_executor.inplace_query import _rewrite_for_single_source

    cfg = InplaceSourceConfig(
        source_id="src_mill",
        space_id="millbrook",
        alias="mill_db",
        name="Millbrook",
        kind="sqlite",
        database="mill.sqlite",
    )
    source_tables = {
        "mill.lots": {
            "name": "mill_db.lots",
            "bare_name": "lots",
            "remote_schema": "main",
            "remote_table": "lots",
        },
        "mill.bins": {
            "name": "mill_db.bins",
            "bare_name": "bins",
            "remote_schema": "main",
            "remote_table": "bins",
        },
    }
    tree = sqlglot.parse_one(
        "SELECT mill.lots.lot_code FROM mill.lots "
        "JOIN mill.bins ON mill.lots.bin_id = mill.bins.bin_id",
        read="duckdb",
    )
    pushed, touched = _rewrite_for_single_source(tree, cfg, source_tables, "sqlite")
    assert "mill.lots" not in pushed
    assert "mill.bins" not in pushed
    assert "lots" in pushed and "bins" in pushed
    assert touched


def test_database_error_returns_to_the_model(mill: Path) -> None:
    bad = "SELECT missing_col FROM lots"
    good = "SELECT COUNT(*) AS n FROM lots"

    def repair(messages: list[dict[str, Any]]) -> dict[str, Any]:
        tool = messages[-2] if messages[-1].get("role") == "user" else messages[-1]
        blob = str(tool.get("content"))
        assert "missing_col" in blob or "no such column" in blob.lower() or "Binder" in blob
        return _call("run_sql", {"sql": good})

    chat = Script(
        [
            _call("run_sql", {"sql": bad}),
            repair,
            _call("return_answer", {"text": "4"}),
        ]
    )
    env = _ask(mill, chat, "How many lots are there?")
    assert env["abstained"] is False
    assert env["rows"][0]["n"] == 4


def test_provider_credit_failure_is_not_a_missing_data_abstain(mill: Path) -> None:
    chat = Script([OvCallError("credit", status=400)])
    env = _ask(mill, chat, "How many lots are there?")
    assert env["status"] == "provider_failed"
    assert env["route"] == "provider_failed"
    assert "does not answer this question" not in env["text"]
    assert env["rows"] == []


def test_provider_5xx_is_the_same_status(mill: Path) -> None:
    chat = Script([OvCallError("upstream", status=503)])
    env = _ask(mill, chat, "How many lots are there?")
    assert env["status"] == "provider_failed"
    assert env["route"] != "abstain"
