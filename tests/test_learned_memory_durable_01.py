"""DMS-MEM-01: learned SQL is durable on ``_verified_queries``.

A Yes survives a process restart and is served by re-running saved SQL on
live data. An eval-pack question is not stored or served. A second asker
with different grants gets no reuse. Numbers are never stored.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.envelope import assert_envelope_valid
from dms_executor.learned_memory import (
    MemoryRefused,
    confirm,
    exact_action,
    examples_context,
    intent_for,
    note_served,
    saved_sql,
)
from dms_executor.learned_memory import (
    reset as reset_memory,
)
from dms_executor.skills_quarantine import WRITE_BLOCKED, item_content_hash
from dms_executor.sql_loop import run_readonly
from dms_executor.verified_queries import (
    PROVENANCE_LEARNED,
    list_verified_queries,
    lookup_verified_query,
    retrieve_verified_examples,
)

ASKER = "ada"
OTHER = "bob"
SPACE = "spc_mem_01"
QUESTION = "How many SKUs do we have in inventory?"
SQL = "SELECT COUNT(*) AS n FROM inventory"
ROOT = Path(__file__).resolve().parents[1]


class _Rows:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.ok = True
        self.run_id = "run_mem"
        self.output = {"rows": rows}


class _Ledger:
    entry_id = "led_mem"
    hash = "hash_mem_not_the_entry"


def _lake(tmp_path: Path) -> Path:
    path = tmp_path / "mem.duckdb"
    con = duckdb.connect(str(path))
    try:
        con.execute("CREATE TABLE inventory (sku VARCHAR)")
        con.execute("INSERT INTO inventory VALUES ('a'), ('b')")
        con.execute("CREATE TABLE suppliers (id INTEGER)")
        con.execute("INSERT INTO suppliers VALUES (1)")
    finally:
        con.close()
    return path


def _bind(
    path: Path, *, asker: str = ASKER, sql: str = SQL, answer_id: str = "ans_mem"
) -> dict[str, Any]:
    env: dict[str, Any] = {"answer_id": answer_id, "audit_id": answer_id}
    note_served(
        env,
        question=QUESTION,
        sql=sql,
        asker=asker,
        space_id=SPACE,
        dialect="duckdb",
        warehouse=path,
    )
    return env["learned_memory"]


def _yes(path: Path, block: dict[str, Any], *, asker: str = ASKER) -> dict[str, Any]:
    return confirm(
        answer_id=block["answer_id"],
        question=QUESTION,
        intent=block["intent"],
        confirmer=asker,
        warehouse=path,
    )


@pytest.fixture(autouse=True)
def _memory_on(monkeypatch: pytest.MonkeyPatch) -> None:
    reset_memory()
    monkeypatch.setenv("DMS_LEARNED_MEMORY", "1")
    for name in (
        "DMS_SCORED_PACK_HASHES",
        "DMS_SCORED_ITEM_HASHES",
        "DMS_SCORED_ITEM_HASHES_FILE",
        "DMS_SCORED_RESULT_HASHES",
        "DMS_VQ_RAG",
    ):
        monkeypatch.delenv(name, raising=False)


def test_yes_survives_restart_and_reruns_live_sql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _lake(tmp_path)
    block = _bind(path)
    saved = _yes(path, block)
    assert saved["sql"] == SQL
    assert "n" not in saved or saved.get("rows") is None

    reset_memory()
    action, remembered = exact_action(
        QUESTION,
        space_id=SPACE,
        asker=ASKER,
        warehouse=path,
        grantable={"inventory"},
        dialect="duckdb",
    )
    assert action == "run"
    assert remembered == SQL

    con = duckdb.connect(str(path))
    try:
        con.execute("INSERT INTO inventory VALUES ('c')")
    finally:
        con.close()
    rows, err = run_readonly(remembered, path)
    assert err is None
    assert rows == [{"n": 3}]

    from dms_executor.ai_floor import run_floor

    live: list[str] = []

    def submit(sql: str) -> _Rows:
        live.append(sql)
        got, failed = run_readonly(sql, path)
        assert failed is None
        return _Rows(list(got or []))

    env = run_floor(
        QUESTION,
        compute=lambda _c: pytest.fail("model must not run; saved SQL is live"),
        submit=submit,
        ledger_append=lambda _payload: _Ledger(),
        warehouse=path,
        grantable={"inventory"},
        dialect=SERVING_DIALECT,
        space_id=SPACE,
        session_id="ses_mem",
        asker=ASKER,
    )
    assert_envelope_valid(env)
    assert env["learned_memory_rerun"] is True
    assert env["sql_used"] == SQL
    assert env["rows"] == [{"n": 3}]
    assert live == [SQL]
    listed = list_verified_queries(space_id=SPACE, path=path)
    assert listed == []
    assert lookup_verified_query(QUESTION, space_id=SPACE, warehouse=path) is None


def test_eval_pack_question_is_not_stored_or_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _lake(tmp_path)
    monkeypatch.setenv("DMS_SCORED_ITEM_HASHES", item_content_hash(SQL))
    block = _bind(path)
    with pytest.raises(MemoryRefused, match=WRITE_BLOCKED):
        _yes(path, block)
    assert saved_sql(QUESTION, space_id=SPACE, asker=ASKER, warehouse=path) == []
    action, remembered = exact_action(
        QUESTION, space_id=SPACE, asker=ASKER, warehouse=path, grantable={"inventory"}
    )
    assert action == "miss"
    assert remembered == ""
    assert examples_context(QUESTION, space_id=SPACE, asker=ASKER, warehouse=path) == ""


def test_second_asker_with_different_grants_gets_no_reuse(tmp_path: Path) -> None:
    path = _lake(tmp_path)
    block = _bind(path)
    _yes(path, block)
    assert exact_action(
        QUESTION,
        space_id=SPACE,
        asker=OTHER,
        warehouse=path,
        grantable={"suppliers"},
        dialect="duckdb",
    ) == ("miss", "")
    assert (
        examples_context(
            QUESTION,
            space_id=SPACE,
            asker=OTHER,
            warehouse=path,
            grantable={"suppliers"},
            dialect="duckdb",
        )
        == ""
    )
    assert exact_action(
        QUESTION,
        space_id=SPACE,
        asker=ASKER,
        warehouse=path,
        grantable={"suppliers"},
        dialect="duckdb",
    ) == ("miss", "")
    assert exact_action(
        QUESTION,
        space_id=SPACE,
        asker=ASKER,
        warehouse=path,
        grantable={"inventory"},
        dialect="duckdb",
    ) == ("run", SQL)


def test_learned_row_is_not_a_space_example_or_l0(tmp_path: Path) -> None:
    path = _lake(tmp_path)
    _yes(path, _bind(path))
    found = retrieve_verified_examples(
        QUESTION,
        space_id=SPACE,
        warehouse=path,
        grantable={"inventory"},
        dialect="duckdb",
        force=True,
    )
    assert found == []
    assert lookup_verified_query(
        QUESTION, space_id=SPACE, warehouse=path, grantable={"inventory"}
    ) is None
    from dms_executor.verified_queries import list_learned_sql

    rows = list_learned_sql(space_id=SPACE, actor=ASKER, warehouse=path)
    assert len(rows) == 1
    assert rows[0]["provenance"] == PROVENANCE_LEARNED
    assert rows[0]["sql"] == SQL
    assert "result" not in rows[0]
    assert intent_for(SQL, "duckdb") == rows[0]["intent"]


def test_studio_start_scripts_default_memory_flags_on() -> None:
    dms = (ROOT / "deploy/systemd/bin/start-dms.sh").read_text(encoding="utf-8")
    stack = (ROOT / "scripts/windows/Start-DMSStack.ps1").read_text(encoding="utf-8")
    cortex = (ROOT / "deploy/systemd/bin/start-cortex.sh").read_text(encoding="utf-8")
    assert "DMS_LEARNED_MEMORY:=1" in dms
    assert "DMS_VQ_RAG:=1" in dms
    assert 'DMS_LEARNED_MEMORY = "1"' in stack
    assert 'DMS_VQ_RAG = "1"' in stack
    assert "CORTEX_VERIFIED_QUERY_PATH" in cortex
    assert "CORTEX_VERIFIED_QUERY_PATH" in stack
