"""SILENT-CAPS-01 (dms#762, F-TBD-128 provisional), Space-schema slice.

``generative_ask._space_schema`` builds the column lists of a Space's Insights
body on the default Space ask path. Columns past ``SPACE_MAX_COLUMNS`` and
columns whose names are not plain identifiers are left out, and once the
lists pass ``SPACE_COLUMNS_BYTES`` every later table is sent bare (no column
list, so the model guesses names). Nothing said so. Now the
``POST /v1/chat/ask`` envelope carries ``space_schema_cut``: the bare tables
(count, reasons, first names) and, per table sent with columns, the columns
left out. What Cortex is sent is unchanged. No cap value changes.
"""

from __future__ import annotations

import json
from pathlib import Path

import dms_executor.generative_ask as ga
import duckdb
import pytest
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor.manifest import ManifestMinter
from test_onto_derive_01 import (
    VERIFIED_Q,
    VERIFIED_SQL,
    _multiset,
    _oracle,
    _space,
    minter,  # noqa: F401 - fixture
    store,  # noqa: F401 - fixture
)

PAYLOAD = {"query_sql": VERIFIED_SQL, "plan_source": "ontology_plan"}


def _wide_lake(path: Path) -> list[str]:
    con = duckdb.connect(str(path))
    try:
        con.execute("CREATE SCHEMA bronze")
        wide = ", ".join(f"c{i:03d} INTEGER" for i in range(300))
        con.execute(f"CREATE TABLE bronze.wide ({wide})")
        con.execute('CREATE TABLE bronze.odd (id INTEGER, "Order Date" DATE, _src VARCHAR)')
        con.execute('CREATE TABLE bronze.spaced ("Order Date" DATE)')
        long = ", ".join(f"a_rather_long_column_name_{i:03d} INTEGER" for i in range(250))
        for n in range(12):
            con.execute(f"CREATE TABLE bronze.t{n:02d} ({long})")
    finally:
        con.close()
    return sorted(
        ["bronze.wide", "bronze.odd", "bronze.spaced", *(f"bronze.t{n:02d}" for n in range(12))]
    )


def test_every_cut_of_the_space_schema_is_named(tmp_path: Path) -> None:
    lake = tmp_path / "wide.duckdb"
    tables = _wide_lake(lake)
    schema, cut = ga._space_schema_cut(tables, lake)
    assert schema == ga._space_schema(tables, lake)  # same body as before
    by = {row["table"]: row.get("columns") for row in schema}

    bare_sent = sorted(t for t in tables if by[t] is None)
    assert bare_sent, "the budget never cut a table"
    assert cut["bare"]["count"] == len(bare_sent)
    assert sum(cut["bare"]["reasons"].values()) == len(bare_sent)
    assert cut["bare"]["reasons"]["no_sendable_column"] == 1  # bronze.spaced
    assert cut["bare"]["reasons"]["byte_budget"] >= 1
    assert set(cut["bare"]["first"]) <= set(bare_sent)
    assert len(cut["bare"]["first"]) == min(len(bare_sent), ga.SPACE_SCHEMA_CUT_SHOWN)

    left = {entry["table"]: entry for entry in cut["columns"]["by_table"]}
    assert left["bronze.odd"] == {"table": "bronze.odd", "count": 1, "first": ["Order Date"]}
    if by["bronze.wide"] is not None:
        assert left["bronze.wide"]["count"] == 300 - ga.SPACE_MAX_COLUMNS
        assert left["bronze.wide"]["first"][0] == f"c{ga.SPACE_MAX_COLUMNS:03d}"
    for name, entry in left.items():
        assert by[name] is not None
        assert not set(entry["first"]) & set(by[name])

    body = ga._space_insights_body(set(tables), {}, warehouse=lake)
    assert "space_schema_cut" not in json.dumps(body)  # Cortex is not told names


def test_no_lake_and_no_cut_name_nothing(tmp_path: Path) -> None:
    assert ga._space_schema_cut(["bronze.x"], None) == ([{"table": "bronze.x"}], {})
    lake = tmp_path / "small.duckdb"
    con = duckdb.connect(str(lake))
    try:
        con.execute("CREATE SCHEMA bronze")
        con.execute("CREATE TABLE bronze.a (id INTEGER, amount INTEGER)")
    finally:
        con.close()
    schema, cut = ga._space_schema_cut(["bronze.a"], lake)
    assert schema == [{"table": "bronze.a", "columns": ["id", "amount"]}]
    assert cut == {}


def test_served_answer_names_the_tables_sent_bare(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,  # noqa: F811
    store: OntologyStore,  # noqa: F811
) -> None:
    rig = _space(tmp_path, monkeypatch, minter)
    whole = rig.ask(VERIFIED_Q, PAYLOAD)
    assert whole["badge"] == "L2_VALIDATED", whole.get("text")
    assert "space_schema_cut" not in whole

    monkeypatch.setattr(ga, "SPACE_COLUMNS_BYTES", 1)
    env = rig.ask(VERIFIED_Q, PAYLOAD)
    sent = rig.cortex.insights[-1]["ontology"]
    assert sent["source"] == "space"
    assert all("columns" not in row for row in sent["schema"])
    assert "space_schema_cut" not in json.dumps(rig.cortex.insights[-1])

    oracle = _oracle(rig.lake, VERIFIED_SQL)
    assert env["badge"] == whole["badge"]
    assert env["abstained"] is False
    assert _multiset(env["rows"]) == _multiset(oracle)
    assert env.get("text") == whole.get("text")

    cut = env["space_schema_cut"]
    tables = sorted(row["table"] for row in sent["schema"])
    assert cut["bare"]["count"] == len(tables)
    assert cut["bare"]["reasons"] == {"byte_budget": len(tables)}
    assert cut["bare"]["first"] == tables[: ga.SPACE_SCHEMA_CUT_SHOWN]
