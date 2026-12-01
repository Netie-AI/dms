"""QUALIFIER-AI-RANGE-01: the stored-value check reads equality filters from the SQL.

With ``DMS_QUALIFIER_AI=1`` a filter value the verifier cites had to be a
stored value of its column. A date range has no stored value, so correct
"June 2026" SQL (``ts >= '2026-06-01' AND ts < '2026-07-01'``) was refused
with "a cited filter value is not in the granted column". Now the values are
the ones the SQL compares with ``=`` or ``IN``. A range or function filter is
not looked up. An equality value that is not stored still is not served
(CLAUDE.md rule 12). Asserted on the customer envelope: badge, rows, text.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.generative_ask import _submit_validated
from dms_executor.ontology import NO_SILENT_PAD, Coverage
from dms_executor.qualifier_ai import bind_qualifier_transport, reset_qualifier_transport

ASKED = "What was the total quantity shipped from KL in June 2026?"
ASKED_SITE = "What was the total quantity shipped from KL?"
ROWS = [{"total": 4321}]


def _lake(path: Path) -> Path:
    db = path / "ship.duckdb"
    con = duckdb.connect(str(db))
    try:
        con.execute("CREATE TABLE shipments (ts TIMESTAMP, site VARCHAR, qty INTEGER)")
        con.execute(
            "INSERT INTO shipments VALUES "
            "('2026-06-03 10:00:00', 'KL', 4000), ('2026-06-20 09:00:00', 'KL', 321), "
            "('2026-07-02 08:00:00', 'PG', 50)"
        )
    finally:
        con.close()
    return db


def _verdict(column: str, literal: str, fragment: str) -> dict[str, Any]:
    return {
        "requirements": [
            {
                "requirement": "the filter in the question",
                "verdict": "honored",
                "sql_fragment": fragment,
                "column": column,
                "literal": literal,
            }
        ],
        "suggested_question": None,
    }


def _ask(
    db: Path,
    sql: str,
    verdict: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    question: str = ASKED,
) -> tuple[dict[str, Any], list[str]]:
    for name in ("OPENVAULT_API_KEY", "CORTEX_API_KEY", "OPENVAULT_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DMS_QUALIFIER_AI", "1")
    submitted: list[str] = []

    def submit(statement: str) -> Any:
        submitted.append(statement)
        return SimpleNamespace(
            ok=True, status="ok", run_id="run_rng", output={"rows": ROWS, "sql": statement}
        )

    token = bind_qualifier_transport(lambda _body: verdict)
    try:
        env = _submit_validated(
            sql,
            question=question,
            space_id="spc_rng",
            session_id="ses_rng",
            submit=submit,
            ledger_append=lambda _p: SimpleNamespace(entry_id="ent_rng", hash="hash_rng"),
            notes=(),
            plan_source="ontology_plan",
            coverage=Coverage(include=("total",), exclude=(NO_SILENT_PAD,), unsure=("none",)),
            warehouse=db,
            grantable={"shipments"},
            served_route="model",
        )
    finally:
        reset_qualifier_transport(token)
    assert_envelope_valid(env)
    return env, submitted


def _served(env: dict[str, Any], submitted: list[str], sql: str) -> None:
    assert env["abstained"] is False, (env.get("assumptions"), env.get("text"))
    assert env["rows"] == ROWS
    assert "4321" in str(env.get("text") or "") or "4,321" in str(env.get("text") or "")
    assert submitted == [sql]


@pytest.mark.parametrize(
    ("sql", "literal", "fragment"),
    [
        (
            "SELECT SUM(qty) AS total FROM shipments WHERE site = 'KL' "
            "AND ts >= '2026-06-01' AND ts < '2026-07-01'",
            "2026-06-01 to 2026-07-01",
            "ts >= '2026-06-01' AND ts < '2026-07-01'",
        ),
        (
            "SELECT SUM(qty) AS total FROM shipments WHERE site = 'KL' "
            "AND EXTRACT(YEAR FROM ts) = 2026 AND EXTRACT(MONTH FROM ts) = 6",
            "2026-06",
            "EXTRACT(MONTH FROM ts) = 6",
        ),
    ],
)
def test_a_time_range_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str, literal: str, fragment: str
) -> None:
    env, submitted = _ask(
        _lake(tmp_path), sql, _verdict("shipments.ts", literal, fragment), monkeypatch
    )
    _served(env, submitted, sql)


def test_a_stored_equality_value_is_served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sql = "SELECT SUM(qty) AS total FROM shipments WHERE site = 'KL'"
    env, submitted = _ask(
        _lake(tmp_path),
        sql,
        _verdict("shipments.site", "KL", "site = 'KL'"),
        monkeypatch,
        ASKED_SITE,
    )
    _served(env, submitted, sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(qty) AS total FROM shipments WHERE site = 'Kuala Lumpur'",
        "SELECT SUM(qty) AS total FROM shipments WHERE site IN ('KL', 'Kuala Lumpur')",
    ],
)
def test_an_unstored_equality_value_is_not_served_even_if_the_verifier_cites_a_stored_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    env, submitted = _ask(
        _lake(tmp_path),
        sql,
        _verdict("shipments.site", "KL", "site = 'KL'"),
        monkeypatch,
        ASKED_SITE,
    )
    assert env["abstained"] is True
    assert env["rows"] == []
    assert env["values"] == []
    assert "4321" not in str(env.get("text") or "")
    assert "a filter value is not stored in shipments.site" in str(env.get("text") or "")
    assert submitted == []
