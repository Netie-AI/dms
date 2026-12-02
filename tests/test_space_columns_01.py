"""SPACE-COLUMNS-01 (#647 AI-FLOOR-01): a Space's Insights body names its columns.

A2's arm (c) at 328cdfa4 asked 37 FDE questions over fresh HR and retail data.
The model wrote SQL for 31, and every join it wrote named columns the tables do
not have: ``employee_id`` and ``department_name`` where the HR tables have
``emp_id`` and ``dept_name``. The join rule refused all 24 joins, correctly.
The cause: for a Space with its own ontology, the Insights body named the
granted tables and nothing else (``schema: [{"table": t}]``). The column list
went only with ``DMS_SCHEMA_CONTEXT``, which was off.

The body now names each granted table's real columns: names only, no types and
no values, provenance columns left out. A guessed column still refuses.
Envelope tests post ``POST /v1/chat/ask`` (rules 10/10a), on the ONTO-DERIVE-01
rig: a fake Cortex that executes each submit on the lake.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
import test_onto_derive_01 as od
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor import generative_ask as ga
from dms_executor.manifest import ManifestMinter
from dms_executor.space_ontology import PROVENANCE_COLUMNS, WIRE_MAX_BYTES, set_ontology_store

ROOT = Path(__file__).resolve().parents[1]

#: The columns each source table has (``od.TABLE_DATA``), in source order.
SPACE_COLUMNS = {
    od.SCHOOLS: ["school_id", "district_id", "name"],
    od.DISTRICTS: ["district_id", "name"],
    od.ENROLL: ["enrollment_id", "school_id", "students"],
}
#: The verified join with a guessed column, as the arm (c) model wrote them.
GUESSED_SQL = (
    "SELECT COUNT(*) AS school_count FROM bronze.public_schools s "
    "JOIN bronze.public_districts d ON s.district_id = d.district_id "
    "WHERE d.district_name = 'North'"
)


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return od.make_minter(monkeypatch)


@pytest.fixture()
def store() -> Iterator[OntologyStore]:
    fresh = OntologyStore()
    prev = set_ontology_store(fresh)
    try:
        yield fresh
    finally:
        set_ontology_store(prev)


def _sent_schema(rig: Any) -> dict[str, list[str] | None]:
    sent = rig.cortex.insights[-1]["ontology"]
    assert sent["source"] == "space", sent.get("source")
    return {row["table"]: row.get("columns") for row in sent["schema"]}


def test_space_body_names_each_granted_tables_columns_and_serves(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    monkeypatch.delenv("DMS_SCHEMA_CONTEXT", raising=False)
    rig = od._space(tmp_path, monkeypatch, minter)
    env = rig.ask(od.VERIFIED_Q, {"query_sql": od.VERIFIED_SQL, "plan_source": "ontology_plan"})

    # Flag off, and the real columns still went: names only, no provenance.
    assert "schema_context" not in rig.cortex.insights[-1]["ontology"]
    schema = _sent_schema(rig)
    assert schema == SPACE_COLUMNS, schema
    sent_names = {c for cols in schema.values() for c in cols or []}
    assert not sent_names & PROVENANCE_COLUMNS

    # The correct join serves: rows equal the oracle, the figure is in the text.
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    oracle = od._oracle(rig.lake, od.VERIFIED_SQL)
    assert od._multiset(env["rows"]) == od._multiset(oracle)
    assert "school_count=3" in str(env.get("text") or ""), env.get("text")
    assert rig.cortex.executed == [od.VERIFIED_SQL]


def test_a_guessed_column_still_refuses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    """The arm (c) shape: a join over the verified link, one invented column."""
    monkeypatch.delenv("DMS_SCHEMA_CONTEXT", raising=False)
    rig = od._space(tmp_path, monkeypatch, minter)
    env = rig.ask(od.VERIFIED_Q, {"query_sql": GUESSED_SQL, "plan_source": "ontology_plan"})
    # The model was told the real name; it guessed anyway, and nothing ran.
    assert "district_name" not in (_sent_schema(rig)[od.DISTRICTS] or [])
    od._assert_abstain(env, "unverified_join:column_unresolved")
    assert rig.cortex.executed == []


def test_the_fde_hr_body_names_the_columns_the_model_guessed(tmp_path: Path) -> None:
    """The arm (c) data itself: the names the model got wrong are on the wire now."""
    sys.path.insert(0, str(ROOT / "scripts" / "verify"))
    import foreign_armed as fa

    wh, _spaces = fa.land_fde(["hr"], tmp_path)
    con = duckdb.connect(str(wh), read_only=True)
    try:
        tables = sorted(
            f"{s}.{t}"
            for s, t in con.execute(
                "SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE table_name LIKE 'main_%'"
            ).fetchall()
        )
    finally:
        con.close()
    body = ga._space_insights_body(set(tables), {}, warehouse=wh)
    schema = {row["table"]: row.get("columns") for row in body["schema"]}
    assert set(schema) == set(tables)
    assert {"emp_id", "dept_id"} <= set(schema["bronze.main_employees"] or [])
    assert {"dept_id", "dept_name"} <= set(schema["bronze.main_departments"] or [])
    assert {"emp_id", "leave_type", "start_date"} <= set(schema["bronze.main_leave_requests"] or [])
    sent = {c for cols in schema.values() for c in cols or []}
    assert not {"employee_id", "department_id", "department_name"} & sent
    assert not sent & PROVENANCE_COLUMNS


def test_column_lists_stay_inside_the_wire_budget(tmp_path: Path) -> None:
    """Cortex's caps hold: 256 columns a table, half the budget, identifiers only."""
    lake = tmp_path / "wide.duckdb"
    con = duckdb.connect(str(lake))
    try:
        con.execute("CREATE SCHEMA bronze")
        wide = ", ".join(f"c{i:03d} INTEGER" for i in range(300))
        con.execute(f"CREATE TABLE bronze.wide ({wide})")
        con.execute('CREATE TABLE bronze.odd (id INTEGER, "Order Date" DATE, _src VARCHAR)')
        long = ", ".join(f"a_rather_long_column_name_{i:03d} INTEGER" for i in range(250))
        for n in range(12):
            con.execute(f"CREATE TABLE bronze.t{n:02d} ({long})")
    finally:
        con.close()
    tables = sorted(["bronze.wide", "bronze.odd", *(f"bronze.t{n:02d}" for n in range(12))])
    schema = ga._space_schema(tables, lake)
    by = {row["table"]: row.get("columns") for row in schema}
    assert [row["table"] for row in schema] == tables
    assert by["bronze.odd"] == ["id"]
    assert by["bronze.wide"] is None or len(by["bronze.wide"]) == ga.SPACE_MAX_COLUMNS
    assert ga.SPACE_MAX_COLUMNS == 256
    assert any(by[t] is None for t in tables), "the budget never cut a table"
    assert len(str(schema)) < WIRE_MAX_BYTES
    body = ga._space_insights_body(set(tables), {}, warehouse=lake)
    assert len(json.dumps(body)) <= WIRE_MAX_BYTES


def test_no_lake_sends_table_names_as_before(tmp_path: Path) -> None:
    assert ga._space_schema(["bronze.x"], None) == [{"table": "bronze.x"}]
    assert ga._space_schema(["bronze.x"], tmp_path / "missing.duckdb") == [{"table": "bronze.x"}]
