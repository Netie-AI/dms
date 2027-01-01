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
        assert "filter_kept" not in blob
        assert "large share" not in blob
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


def test_usage_limit_is_not_a_missing_data_abstain(mill: Path) -> None:
    chat = Script(
        [OvCallError("ov_busy", status=429), OvCallError("ov_busy", status=429)]
    )
    env = _ask(mill, chat, "How many lots are there?")
    assert env["status"] == "usage_limited"
    assert env["route"] == "usage_limited"
    assert "does not answer this question" not in env["text"]


def test_duckdb_prompt_says_tilde_is_a_full_match_and_sql_is_not_rewritten() -> None:
    from dms_executor import playbook_agent
    from dms_executor.playbook_agent import dialect_block

    duck = dialect_block("duckdb")
    assert "full-string match" in duck
    assert "regexp_matches" in duck
    assert not hasattr(playbook_agent, "rewrite_duckdb_prefix_regex")


def test_review_turn_does_not_spend_the_turn_budget(mill: Path) -> None:
    from dms_executor.playbook_agent import MAX_TURNS

    steps: list[Any] = [_call("list_tables", {}) for _ in range(MAX_TURNS - 1)]
    steps.append(_call("run_sql", {"sql": "SELECT COUNT(*) AS n FROM lots"}))

    def review(messages: list[dict[str, Any]]) -> dict[str, Any]:
        assert "<review>" in json.dumps(messages)
        reply = _call("return_answer", {"text": "4 lots."})
        reply["served_model"] = "scripted-mill"
        return reply

    steps.append(review)
    chat = Script(steps)
    env = _ask(mill, chat, "How many lots are there?")
    assert env["abstained"] is False
    assert env["text"] == "4 lots."
    assert env["served_model"] == "scripted-mill"
    assert len(chat.seen) == MAX_TURNS + 1


def test_fallback_sentence_states_the_returned_values(mill: Path) -> None:
    sql = "SELECT lot_code, qty FROM lots WHERE lot_code = 'HOLD'"
    chat = Script(
        [
            _call("run_sql", {"sql": sql}),
            {"choices": [{"message": {"content": ""}}]},
            {"choices": [{"message": {"content": ""}}]},
        ]
    )
    env = _ask(mill, chat)
    assert env["abstained"] is False
    assert "HOLD" in env["text"]
    assert env["text"] != "1 rows."


def _docx(paragraphs: list[str]) -> bytes:
    import io
    import zipfile

    body = "".join(
        f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        archive.writestr(
            "word/document.xml",
            '<?xml version="1.0"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{body}</w:body></w:document>",
        )
    return buf.getvalue()


def test_generated_complement_rule_is_flagged_not_rewritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor.company_rules import approve_rule, list_rules, propose_from_document

    store = tmp_path / "rules.duckdb"
    monkeypatch.setenv("DMS_COMPANY_RULES", "1")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(store))
    quote = "Export = every country except UK."

    def extractor(passages: list[dict[str, Any]]) -> dict[str, Any]:
        return {"rules": [{"passage": 0, "quote": quote}]}

    proposed = propose_from_document(
        space_id="millbrook",
        filename="groups.docx",
        data=_docx([quote, "Unspecified reported separately."]),
        path=store,
        extractor=extractor,
    )
    assert proposed["rule_flags"]
    assert proposed["rule_flags"][0]["rule"] == quote
    listed = list_rules(space_id="millbrook", path=store)
    pending = [row for row in listed["rules"] if row["status"] == "proposed"]
    assert pending and pending[0]["quote"] == quote
    assert pending[0]["flag"]
    approve_rule(rule_id=pending[0]["rule_id"], actor="steward", path=store, checker=None)
    after = list_rules(space_id="millbrook", path=store)
    approved = [row for row in after["rules"] if row["status"] == "approved"]
    assert approved and approved[0]["quote"] == quote
    assert approved[0]["flag"] == ""


def test_every_other_rule_is_flagged_and_not_rewritten() -> None:
    from dms_executor.playbook import group_rule_flags

    rule = {"id": "R9", "text": "Export = every country except UK."}
    flags = group_rule_flags(
        [rule],
        [{"file": "sop.txt", "text": "Unspecified reported separately."}],
    )
    assert flags
    assert flags[0]["rule"] == rule["text"]
    assert "Unspecified" in flags[0]["document"]
    assert rule["text"] == "Export = every country except UK."


def test_model_failure_retries_once_and_keeps_prior_rows(mill: Path) -> None:
    calls = {"n": 0}

    def chat(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("run_sql", {"sql": "SELECT COUNT(*) AS n FROM lots"})
        if calls["n"] == 2:
            raise OvCallError("upstream", status=503)
        return _call("return_answer", {"text": "4 lots."})

    env = _ask(mill, chat, "How many lots are there?")  # type: ignore[arg-type]
    assert env["abstained"] is False
    assert env["text"] == "4 lots."
    assert calls["n"] == 3


def test_timeout_is_not_provider_failed(mill: Path) -> None:
    chat = Script([OvCallError("timeout", timed_out=True), OvCallError("timeout", timed_out=True)])
    env = _ask(mill, chat, "How many lots are there?")
    assert env["status"] == "model_timeout"
    assert env["route"] == "model_timeout"
    assert "does not answer this question" not in env["text"]


def test_simple_sql_can_answer_in_the_same_turn(mill: Path) -> None:
    chat = Script(
        [_call("run_sql", {"sql": "SELECT COUNT(*) AS n FROM lots", "answer": "4 lots."})]
    )
    env = _ask(mill, chat, "How many lots are there?")
    assert env["abstained"] is False
    assert env["text"] == "4 lots."
    assert len(chat.seen) == 1


def test_return_answer_can_serve_an_earlier_narrow_result(mill: Path) -> None:
    chat = Script(
        [
            _call("run_sql", {"sql": "SELECT lot_code FROM lots WHERE lot_code = 'HOLD'"}),
            _call(
                "run_sql",
                {"sql": "SELECT lot_code, qty, bin_id FROM lots"},
            ),
            _call(
                "return_answer",
                {"text": "HOLD", "result": 0, "columns": ["lot_code"]},
            ),
        ]
    )
    env = _ask(mill, chat, "Which lot is held?")
    assert env["abstained"] is False
    assert env["rows"] == [{"lot_code": "HOLD"}]
    assert list(env["rows"][0]) == ["lot_code"]


def test_year_bound_concern_is_a_repairable_tool_error(mill: Path) -> None:
    seen: list[str] = []

    def chat(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        blob = json.dumps(messages)
        seen.append(blob)
        if "year_unfiltered" in blob:
            return _call(
                "run_sql",
                {
                    "sql": (
                        "SELECT COUNT(*) AS n FROM lots "
                        "WHERE lot_code >= '1992-01-01'"
                    )
                },
            )
        if len(seen) == 1:
            return _call("run_sql", {"sql": "SELECT COUNT(*) AS n FROM lots"})
        return _call("return_answer", {"text": "4"})

    env = take_playbook(
        "How many lots after 1991?",
        warehouse=mill,
        grantable={"lots", "bins"},
        dialect="sqlite",
        space_id="millbrook",
        session_id="s",
        chat=chat,
    )
    assert env is not None
    assert any("year_unfiltered" in blob for blob in seen)


def test_currency_group_is_not_a_conversion_block() -> None:
    from dms_executor.sql_currency import currency_mismatch_reason

    grouped = currency_mismatch_reason(
        "How many lots are billed in USD and EUR, by currency?",
        "SELECT currency, COUNT(*) AS n FROM lots GROUP BY currency",
        warehouse=None,
    )
    combined = currency_mismatch_reason(
        "What is the sum of amount in USD and EUR?",
        "SELECT SUM(amount) AS n FROM lots",
        warehouse=None,
    )
    assert grouped is None
    assert combined is not None and "currency_mismatch" in combined


def test_column_mask_uses_the_whole_column_not_one_cell(mill: Path) -> None:
    import sqlite3

    con = sqlite3.connect(mill)
    con.execute("ALTER TABLE lots ADD COLUMN paid_on TEXT")
    con.execute("ALTER TABLE lots ADD COLUMN contact_email TEXT")
    con.execute("UPDATE lots SET paid_on = '2026-01-04', contact_email = 'hold@example.com'")
    con.commit()
    con.close()
    chat = Script(
        [
            _call(
                "run_sql",
                {
                    "sql": (
                        "SELECT lot_code, paid_on, contact_email FROM lots "
                        "WHERE lot_code = 'HOLD'"
                    )
                },
            ),
            _call("return_answer", {"text": "HOLD"}),
        ]
    )
    env = _ask(mill, chat, "Which lot is held?")
    row = env["rows"][0]
    assert row["paid_on"] == "2026-01-04"
    assert str(row["contact_email"]).startswith("DMSMASK_")
    assert row["lot_code"] == "HOLD"


def test_transient_source_disconnect_retries_once(
    mill: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor.inplace_query import InplaceQueryError
    from dms_executor.playbook_agent import _run_rows

    calls = {"n": 0}

    def flaky(sql: str, catalog: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise InplaceQueryError("source_connection_lost", "mill")
        return type("R", (), {"rows": [{"n": 4}], "columns": ["n"]})()

    monkeypatch.setattr("dms_executor.inplace_query.execute_space_sql", flaky)
    rows, problem, cols = _run_rows(
        "SELECT COUNT(*) AS n FROM lots",
        warehouse=mill,
        dialect="sqlite",
        mapped={"catalog": {"tables": {}}},
    )
    assert problem is None
    assert rows == [{"n": 4}]
    assert cols == ["n"]
    assert calls["n"] == 2


def test_exhausted_turns_are_not_provider_failed(mill: Path) -> None:
    from dms_executor.playbook_agent import MAX_TURNS

    chat = Script([_call("list_tables", {}) for _ in range(MAX_TURNS)])
    env = _ask(mill, chat, "How many lots are there?")
    assert env["status"] == "turns_exhausted"
    assert "does not answer this question" not in env["text"]


def test_plain_text_with_an_unbacked_figure_is_not_served(mill: Path) -> None:
    chat = Script(
        [
            _call("run_sql", {"sql": "SELECT COUNT(*) AS n FROM lots"}),
            {"choices": [{"message": {"content": "There are 99 lots."}}]},
            _call("return_answer", {"text": "4"}),
        ]
    )
    env = _ask(mill, chat, "How many lots are there?")
    assert env["abstained"] is False
    assert "99" not in env["text"]
    assert env["text"] == "4"


def test_harness_crash_is_not_a_missing_data_abstain(
    mill: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> str:
        raise RuntimeError("envelope bug")

    monkeypatch.setattr("dms_executor.playbook_agent._schema_from_map", boom)
    chat = Script([_call("list_tables", {})])
    env = _ask(mill, chat, "How many lots are there?")
    assert env.get("reason_code") != "model_cannot"
    assert env.get("reason") != "model_cannot"
    assert "does not answer this question" not in env["text"]
    assert "did not return a result" in env["text"]
    assert env["abstained"] is True


def test_type_error_does_not_retry_without_tools(mill: Path) -> None:
    seen: list[Any] = []

    def chat(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        seen.append(tools)
        raise TypeError("caller bug")

    env = _ask(mill, chat, "How many lots are there?")  # type: ignore[arg-type]
    assert seen
    assert all(item is not None for item in seen)
    assert "does not answer this question" not in env["text"]


def test_served_model_stays_with_its_own_request(mill: Path) -> None:
    import threading

    results: dict[str, str] = {}

    def run(name: str) -> None:
        def chat(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
            blob = json.dumps(messages)
            if "return_answer" not in blob and "COUNT" not in blob:
                reply = _call("run_sql", {"sql": "SELECT COUNT(*) AS n FROM lots"})
            else:
                reply = _call("return_answer", {"text": "4"})
            reply["served_model"] = name
            return reply

        env = _ask(mill, chat, "How many lots are there?")  # type: ignore[arg-type]
        results[name] = str(env.get("served_model") or "")

    threads = [threading.Thread(target=run, args=(name,)) for name in ("model-a", "model-b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == {"model-a": "model-a", "model-b": "model-b"}


def test_catalog_failure_is_visible(mill: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(**_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("catalog down")

    monkeypatch.setattr("dms_executor.inplace_query.build_space_catalog", boom)
    chat = Script([_call("list_tables", {})])
    env = _ask(mill, chat, "How many lots are there?")
    assert env["abstained"] is True
    assert "does not answer this question" not in env["text"]
    assert env["rows"] == []


def test_figure_check_uses_unmasked_rows(mill: Path) -> None:
    import sqlite3

    con = sqlite3.connect(mill)
    con.execute("ALTER TABLE lots ADD COLUMN contact_email TEXT")
    con.execute("UPDATE lots SET contact_email = 'hold@example.com'")
    con.commit()
    con.close()
    chat = Script(
        [
            _call(
                "run_sql",
                {"sql": "SELECT lot_code, contact_email FROM lots WHERE lot_code = 'HOLD'"},
            ),
            _call("return_answer", {"text": "HOLD"}),
        ]
    )
    env = _ask(mill, chat, "Which lot is held?")
    assert env["abstained"] is False
    assert str(env["rows"][0]["contact_email"]).startswith("DMSMASK_")
