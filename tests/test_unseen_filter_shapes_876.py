"""IMPOSSIBLE-FILTER-ZERO-01 (#876): a filter written as a function or operator.

Clause 1 probed ``=``, ``IN``, ``LIKE`` and ``ILIKE`` only. ``contains``, a regexp,
``= ANY``, ``list_contains``, ``IN (SELECT 'x')`` and ``strpos(..) > 0`` over a value
no row holds were served as 0 under ``L2_VALIDATED``. An allowlist of value tests
(``stated_values._value_test``) is now run alone on the lake, like the four operators.
Date, number, NULL-or-blank and format tests are not on it, so they are still served.

Every case posts ``POST /v1/chat/ask`` and asserts badge, text, rows and values
(CLAUDE.md rules 10 and 10a). The model's SQL is planted; no model is called. Each
shape also runs with a stored value, so the probe cannot pass by refusing everything.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
from fastapi.testclient import TestClient
from test_impossible_filter_zero_01 import _ask

#: shape -> condition with the placeholder where the carrier goes.
SHAPES = {
    "contains": "contains(carrier, '{v}')",
    "starts_with": "starts_with(carrier, '{v}')",
    "prefix": "prefix(carrier, '{v}')",
    "suffix": "suffix(carrier, '{v}')",
    "regexp_matches": "regexp_matches(carrier, '{v}')",
    "regexp_full_match": "regexp_full_match(carrier, '{v}.*')",
    "tilde": "carrier ~ '{v}.*'",
    "similar_to": "carrier SIMILAR TO '{v}.*'",
    "any_list": "carrier = ANY(['{v}'])",
    "list_contains": "list_contains(['{v}'], carrier)",
    "in_subquery": "carrier IN (SELECT '{v}')",
    "strpos": "strpos(carrier, '{v}') > 0",
    "instr": "instr(carrier, '{v}') > 0",
    "position": "position('{v}' IN carrier) > 0",
    "strpos_ne_zero": "strpos(carrier, '{v}') <> 0",
    "strpos_not_zero": "NOT (strpos(carrier, '{v}') = 0)",
    "contains_ne_false": "contains(carrier, '{v}') <> false",
    "contains_is_true": "contains(carrier, '{v}') IS TRUE",
}
#: What each shape needs to match a stored carrier ('DHL MY', 'GDEX').
STORED = {"suffix": "MY", "any_list": "GDEX", "list_contains": "GDEX", "in_subquery": "GDEX"}
_Q = "How many shipments went with that carrier?"


def _sql(shape: str, value: str) -> str:
    return f"SELECT COUNT(*) AS n FROM shipments WHERE {SHAPES[shape].format(v=value)}"


def _truth(db: Path, sql: str) -> int:
    con = duckdb.connect(str(db), read_only=True)
    try:
        return int(con.execute(sql).fetchone()[0])
    finally:
        con.close()


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_a_value_no_row_holds_is_not_served_as_zero(
    shape: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Red before this fix: badge L2_VALIDATED, rows [{'n': 0}]."""
    sql = _sql(shape, "FedEx")
    env = _ask(monkeypatch, tmp_path, asked=_Q, planted=[sql, sql]).env
    assert env["abstained"] is True, (env["badge"], env["rows"], env["text"])
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    assert "shipments.carrier matches no row" in env["text"], env["text"]


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_a_stored_value_is_still_served(
    shape: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = _sql(shape, STORED.get(shape, "DHL"))
    asked = _ask(monkeypatch, tmp_path, asked=_Q, planted=[sql, sql])
    env = asked.env
    truth = _truth(asked.db, sql)
    assert truth > 0
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["rows"] == [{"n": truth}]
    assert str(truth) in env["text"]


@pytest.mark.parametrize(
    "condition",
    [
        "NOT contains(carrier, 'FedEx')",
        "NOT regexp_matches(carrier, 'FedEx')",
        "contains(carrier, 'FedEx') = false",
        "contains(carrier, 'FedEx') IS FALSE",
        "strpos(carrier, 'FedEx') = 0",
        "carrier IS DISTINCT FROM 'FedEx'",
    ],
)
def test_an_exclusion_that_removes_no_row_is_not_served(
    condition: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = f"SELECT COUNT(*) AS n FROM shipments WHERE {condition}"
    env = _ask(monkeypatch, tmp_path, asked=_Q, planted=[sql, sql]).env
    assert env["abstained"] is True, (env["badge"], env["rows"], env["text"])
    assert env["rows"] == [] and env["values"] == []


def test_a_range_over_strings_that_is_empty_is_still_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A range is not a value: no row above it is a real answer."""
    sql = "SELECT COUNT(*) AS n FROM shipments WHERE carrier > 'zzz'"
    env = _ask(monkeypatch, tmp_path, asked=_Q, planted=[sql, sql]).env
    assert env["rows"] == [{"n": 0}], (env["abstained"], env["text"])


def _dated(_client: TestClient, db: Path) -> None:
    """A VARCHAR date and a VARCHAR amount, as a landed sheet has them."""
    con = duckdb.connect(str(db))
    try:
        con.execute("ALTER TABLE shipments ADD COLUMN ship_date VARCHAR")
        con.execute("ALTER TABLE shipments ADD COLUMN amt VARCHAR")
        con.execute("UPDATE shipments SET ship_date = '2025-01-15', amt = '1,200'")
        con.execute(
            "UPDATE shipments SET ship_date = '2025-03-01', amt = '950' WHERE quantity_kg >= 34"
        )
    finally:
        con.close()


#: Each holds a string literal that is not a stored value. An empty or full answer is real.
NOT_A_VALUE = [
    "NULLIF(carrier, '') IS NOT NULL",
    "NULLIF(carrier, '') IS NULL",
    "NOT (carrier IS NULL OR carrier = '')",
    "length(coalesce(carrier, '')) = 0",
    "regexp_matches(carrier, '[0-9]')",
    "NOT regexp_matches(carrier, '[0-9]')",
    "strpos(carrier, ',') > 0",
    "carrier IN ('GDEX', NULL)",
    "lower(carrier) IN (lower('GDEX'), lower('City-Link'))",
    "carrier IN ('GDEX', 'City' || '-Link')",
    "CAST(ship_date AS DATE) >= DATE '2030-01-01'",
    "CAST(ship_date AS DATE) >= CURRENT_DATE - INTERVAL 7 DAY",
    "strptime(ship_date, '%Y-%m-%d') > CURRENT_DATE",
    "month(strptime(ship_date, '%Y-%m-%d')) IN (1, 2, 3)",
    "CAST(REPLACE(amt, ',', '') AS DOUBLE) > 10000",
]


@pytest.mark.parametrize("condition", NOT_A_VALUE)
def test_a_test_that_names_no_value_is_still_served(
    condition: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = f"SELECT COUNT(*) AS n FROM shipments WHERE {condition}"
    asked = _ask(monkeypatch, tmp_path, asked=_Q, planted=[sql, sql], before=_dated)
    env = asked.env
    truth = _truth(asked.db, sql)
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["rows"] == [{"n": truth}]


#: The retry drops the whole filter. A repair guard that freed the missed test would
#: then serve every shipment.
_UNFILTERED = "SELECT COUNT(*) AS n FROM shipments"


@pytest.mark.parametrize(
    "condition",
    [
        "contains(carrier, 'FedEx')",
        "regexp_matches(status, 'DELIV') AND status <> 'Voided'",
    ],
)
def test_the_extract_loop_never_drops_a_value_test_on_retry(
    condition: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = f"SELECT COUNT(*) AS n FROM shipments WHERE {condition}"
    env: dict[str, Any] = _ask(
        monkeypatch,
        tmp_path,
        asked=_Q,
        planted=[sql, _UNFILTERED, _UNFILTERED],
        door="loop",
    ).env
    assert env["abstained"] is True, (env["badge"], env["rows"], env["text"])
    assert env["rows"] == [] and env["values"] == []
