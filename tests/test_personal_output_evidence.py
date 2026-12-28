"""PII judged by scanned values and sibling evidence, not cardinality or bare headers.

Synthetic values only. No BIRD rows, no dataset names, no gold SQL.
CI collects this path. The same cases live at
packages/executor/tests/test_personal_output_evidence.py.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_core.pii import classify_column
from dms_executor import personal_output

N_HIGH = 6000
N_LATE = 5000
N_PAGE = 600  # one full PAGE plus leftover, so a deadline can fire mid-scan


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _run(con: duckdb.DuckDBPyConnection, clock: _Clock | None = None):
    def run(sql: str) -> list[list[Any]]:
        rows = [list(r) for r in con.execute(sql).fetchall()]
        if clock is not None:
            clock.t += 1.0
        return rows

    return run


def _tables(table: str, *columns: str) -> dict[str, Any]:
    return {table: {"name": table, "columns": [{"name": c} for c in columns]}}


@pytest.fixture
def steward_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(personal_output, "_steward", lambda *_a, **_k: set())
    monkeypatch.setenv(personal_output.FLAG, "1")


def _judge(
    con: duckdb.DuckDBPyConnection,
    tables: dict[str, Any],
    *,
    clock: _Clock | None = None,
    deadline: float | None = None,
) -> personal_output.Judge:
    return personal_output.Judge(
        tables,
        run=_run(con, clock),
        dialect="duckdb",
        space_id=None,
        deadline=deadline,
        clock=(clock or _Clock()),
    )


def test_high_cardinality_non_pii_text_scans_clear(steward_ok: None) -> None:
    con = duckdb.connect(":memory:")
    con.execute("create table parts (title varchar)")
    con.executemany("insert into parts values (?)", [(f"part-{i:05d}",) for i in range(N_HIGH)])
    got = personal_output.scan_column_values(_run(con), "parts", "title", free=True)
    assert got.status == "clear"
    assert got.kind is None


def test_high_cardinality_late_pii_hit_scans_personal(steward_ok: None) -> None:
    con = duckdb.connect(":memory:")
    con.execute("create table notes (body varchar)")
    rows = [(f"part-{i:05d}",) for i in range(N_LATE)] + [("a@example.com",)]
    con.executemany("insert into notes values (?)", rows)
    got = personal_output.scan_column_values(_run(con), "notes", "body", free=True)
    assert got.status == "personal"
    assert got.kind == "email"


def test_unfinished_scan_withholds_only_that_column(steward_ok: None) -> None:
    con = duckdb.connect(":memory:")
    con.execute("create table parts (title varchar, sku varchar)")
    con.executemany(
        "insert into parts values (?, ?)",
        [(f"part-{i:05d}", f"SKU-{i % 10}") for i in range(N_PAGE)],
    )
    clock = _Clock()
    judge = _judge(con, _tables("parts", "title", "sku"), clock=clock, deadline=0.5)
    scan = personal_output.scan_column_values(
        _run(con, clock), "parts", "title", free=True, deadline=0.5, clock=clock
    )
    assert scan.status == "unknown"

    sql = "SELECT title, sku FROM parts"
    verdict = judge.judge(sql)
    assert verdict.refused is None
    assert verdict.withheld == (True, False)

    state = SimpleNamespace(
        mapped={
            "masker": SimpleNamespace(_raw_by_token={}),
            "tables": _tables("parts", "title", "sku"),
            "path": "x",
            "dialect": "duckdb",
        },
        space_id=None,
        base_unmask=set(),
        unmask_columns=set(),
        personal_judge=judge,
    )
    rows = [{"title": "part-00000", "sku": "SKU-0"}]
    out, _masked = personal_output.withhold(
        state,
        sql,
        rows,
        [dict(rows[0])],
        {"title": frozenset({"parts.title"}), "sku": frozenset({"parts.sku"})},
        run=_run(con, clock),
    )
    assert "withheld" in str(out[0]["title"]).casefold()
    assert out[0]["sku"] == "SKU-0"


def test_non_person_name_served_person_name_beside_id_withheld(steward_ok: None) -> None:
    con = duckdb.connect(":memory:")
    con.execute("create table catalog (product_name varchar, team_name varchar, sku varchar)")
    con.executemany(
        "insert into catalog values (?, ?, ?)",
        [("Widget A", "Blue Side", "S1"), ("Gadget B", "Red Side", "S2")],
    )
    con.execute("create table roster (name varchar, email varchar, qty integer)")
    con.execute(
        "insert into roster values ('Ada Lovelace', 'ada@example.com', 3), "
        "('Ravi Kumar', 'ravi@example.com', 4)"
    )
    catalog = _judge(con, _tables("catalog", "product_name", "team_name", "sku"))
    people = _judge(con, _tables("roster", "name", "email", "qty"))

    assert catalog.kind("catalog", "product_name", read=True) is None
    assert catalog.kind("catalog", "team_name", read=True) is None
    served = catalog.judge("SELECT product_name, team_name FROM catalog")
    assert served.refused is None
    # No personal column on the table: withheld is empty, not a False per output.
    assert not served.withheld

    assert people.kind("roster", "name", read=True) == "name"
    held = people.judge("SELECT name, qty FROM roster")
    assert held.refused is None
    assert held.withheld == (True, False)

    con.execute("create table roster_dob (name varchar, dob varchar)")
    con.execute("insert into roster_dob values ('Ada Lovelace', '1990-01-15')")
    beside = _judge(con, _tables("roster_dob", "name", "dob"))
    assert beside.kind("roster_dob", "name", read=True) == "name"


def test_generic_name_header_needs_sibling_or_hard_pii() -> None:
    assert classify_column("product_name", ["Widget A", "Gadget B"]) is None
    assert classify_column("team_name", ["Blue Side"]) is None
    assert classify_column("team_long_name", ["Blue Side"]) is None
    assert classify_column("DisplayName", ["Ada Lovelace"]) is None
    assert classify_column("superhero_name", ["Blue Bolt"]) is None
    assert classify_column("name", ["Ada Lovelace"], siblings=["email"]) == "name"
    assert classify_column("name", ["Ada Lovelace"], siblings=["dob"]) == "name"
    assert classify_column("DisplayName", ["Ada Lovelace"], siblings=["phone"]) == "name"
    assert classify_column("customer_name", ()) == "name"
    assert classify_column("email", ()) == "email"
