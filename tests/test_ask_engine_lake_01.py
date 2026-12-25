"""ASK-ENGINE-LAKE-01: the generative ask checks model SQL on the lake Cortex runs it on.

Off (default), with no lake passed in, the check reads ``DMS_WAREHOUSE_DB``,
the DMS fixture, as before. On (``DMS_ASK_ENGINE_LAKE=1``), an operator-set
``CORTEX_WAREHOUSE_DB`` wins, so model SQL written for the engine's tables is
not refused by a fixture it never runs on. Asserted on the customer envelope:
badge, rows and rendered text.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
from cortex_client.models import LedgerAppendResponse
from cortex_contract.execution import QueryResult
from dms_executor.envelope import assert_envelope_valid
from dms_executor.generative_ask import ask_lake_default, maybe_generative_ask

QUESTION = "How much have we shipped out, and since when?"
#: ``timestamp`` exists on the engine lake only; the fixture names it ``ts``.
ENGINE_SQL = (
    'SELECT SUM(quantity_kg) AS outbound_kg, MIN("timestamp") AS first_outbound_at '
    "FROM transactions WHERE txn_type = 'outbound'"
)
ROWS = [{"outbound_kg": 4321.5, "first_outbound_at": "2026-05-27 00:12:26"}]


@pytest.fixture()
def lakes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """The DMS fixture (``ts``) and an engine lake whose column is ``timestamp``."""
    from dms_executor.demo_warehouse import ensure_demo_warehouse

    fixture = tmp_path / "fixture.duckdb"
    ensure_demo_warehouse(fixture)
    engine = tmp_path / "engine.duckdb"
    engine.write_bytes(fixture.read_bytes())
    con = duckdb.connect(str(engine))
    try:
        con.execute('ALTER TABLE transactions RENAME COLUMN ts TO "timestamp"')
    finally:
        con.close()
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(fixture))
    monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(engine))
    return fixture, engine


def _ask(submitted: list[str]) -> dict[str, Any] | None:
    def submit(sql: str) -> QueryResult:
        submitted.append(sql)
        return QueryResult(ok=True, status="ok", run_id="run_lake", output={"rows": ROWS})

    def ledger(_: dict[str, Any]) -> LedgerAppendResponse:
        return LedgerAppendResponse(entry_id="led_lake", hash="hash_lake_not_entry")

    return maybe_generative_ask(
        QUESTION,
        grantable={"transactions"},
        compute=lambda _catalog: {"query_sql": ENGINE_SQL},
        submit=submit,
        ledger_append=ledger,
        dialect="duckdb",
    )


def test_flag_off_checks_the_fixture_and_refuses_engine_sql(
    lakes: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, _engine = lakes
    monkeypatch.delenv("DMS_ASK_ENGINE_LAKE", raising=False)
    assert ask_lake_default() == fixture
    submitted: list[str] = []
    env = _ask(submitted)
    assert env is not None
    assert_envelope_valid(env)
    assert env["abstained"] is True
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == []
    assert "4321.5" not in str(env.get("text") or "")
    assert submitted == []


def test_flag_on_checks_the_engine_lake_and_serves_its_rows(
    lakes: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _fixture, engine = lakes
    monkeypatch.setenv("DMS_ASK_ENGINE_LAKE", "1")
    assert ask_lake_default() == engine
    submitted: list[str] = []
    env = _ask(submitted)
    assert env is not None
    assert_envelope_valid(env)
    assert env["abstained"] is False, (env.get("assumptions"), env.get("text"))
    assert env["badge"] == "L2_VALIDATED"
    assert env["rows"] == ROWS
    assert "4321.5" in str(env.get("text") or "")
    assert submitted and '"timestamp"' in submitted[-1]


def test_only_the_digit_1_turns_it_on(
    lakes: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, engine = lakes
    for raw in ("", "0", "true", "yes", " 2 "):
        monkeypatch.setenv("DMS_ASK_ENGINE_LAKE", raw)
        assert ask_lake_default() == fixture
    monkeypatch.setenv("DMS_ASK_ENGINE_LAKE", "1")
    assert ask_lake_default() == engine


def test_flag_on_without_an_engine_file_keeps_the_fixture(
    lakes: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fixture, _engine = lakes
    monkeypatch.setenv("DMS_ASK_ENGINE_LAKE", "1")
    monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(tmp_path / "missing.duckdb"))
    assert ask_lake_default() == fixture
    monkeypatch.delenv("CORTEX_WAREHOUSE_DB")
    assert ask_lake_default() == fixture
