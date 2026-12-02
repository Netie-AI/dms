"""A verified query is certified against the data it was certified on.

Hard rule 10/10a: the ask-path cases assert the rendered answer text and the
returned rows, and one goes through ``POST /v1/chat/ask``. Before the pin,
``maybe_verified_ask`` re-ran the steward's SQL on whatever the lake held and
stamped ``L0_CERTIFIED`` (hard rule 12 adjacency: a recoded filter value is a
plausible number under a green badge).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.verified_queries import (
    data_pin,
    list_verified_queries,
    maybe_verified_ask,
    pin_drift,
    register_verified_query,
)

FINANCE = "cccccccc-cccc-cccc-cccc-cccccccccccc"
QUESTION = "pin: capacity of warehouse A?"
SQL = "SELECT name, capacity_kg FROM locations WHERE location_id = 'WH-A'"


@pytest.fixture()
def warehouse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from dms_api.settings import get_settings
    from dms_executor import demo_warehouse as dw
    from dms_executor.demo_warehouse import ensure_demo_warehouse

    path = tmp_path / "pin.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(path))
    dw._SEEDED.clear()
    ensure_demo_warehouse(path)
    get_settings.cache_clear()
    return path


class _Engine:
    """Stands in for Cortex submit + ledger; records whether the SQL was sent."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.submitted: list[str] = []

    def submit(self, sql: str) -> Any:
        self.submitted.append(sql)
        return SimpleNamespace(ok=True, run_id="run_pin", output={"rows": self.rows})

    def ledger(self, _entry: dict[str, Any]) -> Any:
        return SimpleNamespace(entry_id="led_pin", hash="hash_pin_not_entry")


def _ask(warehouse: Path, engine: _Engine) -> dict[str, Any] | None:
    return maybe_verified_ask(
        QUESTION,
        space_id=FINANCE,
        warehouse=warehouse,
        submit=engine.submit,
        ledger_append=engine.ledger,
    )


def _mutate(warehouse: Path, *statements: str) -> None:
    con = duckdb.connect(str(warehouse))
    try:
        for stmt in statements:
            con.execute(stmt)
    finally:
        con.close()


def _register(warehouse: Path) -> None:
    register_verified_query(space_id=FINANCE, question=QUESTION, sql=SQL, path=warehouse)


def _status(warehouse: Path) -> dict[str, Any]:
    (row,) = list_verified_queries(space_id=FINANCE, path=warehouse)
    return row


def test_unchanged_data_is_served_l0_and_listed_current(warehouse: Path) -> None:
    _register(warehouse)
    engine = _Engine([{"name": "Warehouse A", "capacity_kg": 100000.0}])
    env = _ask(warehouse, engine)
    assert env is not None
    assert_envelope_valid(env)
    assert env["badge"] == "L0_CERTIFIED"
    assert env["rows"][0]["name"] == "Warehouse A"
    assert "Warehouse A" in env["text"]
    assert engine.submitted == [SQL]
    row = _status(warehouse)
    assert row["pin_status"] == "current"
    assert row["stale_reasons"] == []


def test_recoded_value_is_not_served_as_certified(warehouse: Path) -> None:
    _register(warehouse)
    _mutate(warehouse, "UPDATE locations SET name = 'WH Alpha' WHERE location_id = 'WH-A'")
    engine = _Engine([{"name": "WH Alpha", "capacity_kg": 100000.0}])
    assert _ask(warehouse, engine) is None
    assert engine.submitted == [], "a stale asset must not be sent to the engine"
    row = _status(warehouse)
    assert row["pin_status"] == "stale"
    assert any("main.locations: content changed" in why for why in row["stale_reasons"])


def test_renamed_column_is_not_served_as_certified(warehouse: Path) -> None:
    _register(warehouse)
    _mutate(warehouse, "ALTER TABLE locations RENAME COLUMN capacity_kg TO cap_kg")
    engine = _Engine([])
    assert _ask(warehouse, engine) is None
    assert engine.submitted == []
    assert "main.locations: columns changed" in _status(warehouse)["stale_reasons"]


def test_added_row_is_not_served_as_certified(warehouse: Path) -> None:
    _register(warehouse)
    _mutate(
        warehouse,
        "INSERT INTO locations BY NAME SELECT 'WH-Z' AS location_id, * EXCLUDE (location_id) "
        "FROM locations WHERE location_id = 'WH-A'",
    )
    engine = _Engine([])
    assert _ask(warehouse, engine) is None
    assert _status(warehouse)["pin_status"] == "stale"


def test_dropped_table_is_stale_not_an_error(warehouse: Path) -> None:
    _register(warehouse)
    _mutate(warehouse, "ALTER TABLE locations RENAME TO locations_old")
    engine = _Engine([])
    assert _ask(warehouse, engine) is None
    assert "main.locations: table is gone" in _status(warehouse)["stale_reasons"]


def test_asset_registered_before_the_pin_still_serves_and_says_unpinned(warehouse: Path) -> None:
    _register(warehouse)
    _mutate(warehouse, "UPDATE main._verified_queries SET deps_json = NULL")
    engine = _Engine([{"name": "Warehouse A", "capacity_kg": 100000.0}])
    env = _ask(warehouse, engine)
    assert env is not None and env["badge"] == "L0_CERTIFIED"
    assert _status(warehouse)["pin_status"] == "unpinned"


def test_reregistering_after_a_change_certifies_the_new_data(warehouse: Path) -> None:
    _register(warehouse)
    _mutate(warehouse, "UPDATE locations SET name = 'WH Alpha' WHERE location_id = 'WH-A'")
    assert _ask(warehouse, _Engine([])) is None
    _register(warehouse)  # the steward re-verifies
    engine = _Engine([{"name": "WH Alpha", "capacity_kg": 100000.0}])
    env = _ask(warehouse, engine)
    assert env is not None
    assert env["rows"][0]["name"] == "WH Alpha"
    assert "WH Alpha" in env["text"]
    assert _status(warehouse)["pin_status"] == "current"


def test_lineage_columns_do_not_count_as_drift(tmp_path: Path) -> None:
    """Re-uploading an identical file mints a new ``_ingest_id``; that is not drift."""
    con = duckdb.connect(str(tmp_path / "lineage.duckdb"))
    try:
        con.execute("CREATE SCHEMA bronze")

        def land(ingest_id: str) -> None:
            con.execute("DROP TABLE IF EXISTS bronze.sales")
            con.execute(
                f"""
                CREATE TABLE bronze.sales AS
                SELECT * FROM (VALUES ('KL', 10.0), ('PG', 5.0)) v(city, amt),
                  (SELECT '{ingest_id}' AS _ingest_id)
                """
            )

        land("ing-1")
        was = data_pin(con, "SELECT city, SUM(amt) FROM sales GROUP BY city")
        land("ing-2")
        now = data_pin(con, "SELECT city, SUM(amt) FROM sales GROUP BY city")
        assert list(was) == ["bronze.sales"]
        assert pin_drift(was, now) == []
        con.execute("UPDATE bronze.sales SET city = 'Kuala Lumpur' WHERE city = 'KL'")
        changed = data_pin(con, "SELECT city, SUM(amt) FROM sales GROUP BY city")
        assert pin_drift(was, changed) == ["bronze.sales: content changed"]
    finally:
        con.close()


def test_row_order_is_not_drift(tmp_path: Path) -> None:
    con = duckdb.connect(str(tmp_path / "order.duckdb"))
    try:
        con.execute("CREATE TABLE t AS SELECT * FROM (VALUES (1, 'a'), (2, 'b')) v(k, v)")
        was = data_pin(con, "SELECT * FROM t")
        con.execute("CREATE TABLE t2 AS SELECT * FROM t ORDER BY k DESC")
        con.execute("DROP TABLE t")
        con.execute("ALTER TABLE t2 RENAME TO t")
        assert pin_drift(was, data_pin(con, "SELECT * FROM t")) == []
    finally:
        con.close()


def test_digest_is_skipped_above_the_row_limit_but_shape_and_count_still_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import verified_queries as vq

    monkeypatch.setattr(vq, "_DIGEST_ROW_LIMIT", 2)
    con = duckdb.connect(str(tmp_path / "big.duckdb"))
    try:
        con.execute("CREATE TABLE t AS SELECT range AS k FROM range(5)")
        pin = data_pin(con, "SELECT k FROM t")
        assert pin["main.t"]["digest"] is None
        assert pin["main.t"]["rows"] == 5
        con.execute("DELETE FROM t WHERE k = 4")
        assert pin_drift(pin, data_pin(con, "SELECT k FROM t")) == [
            "main.t: row count 5 -> 4"
        ]
    finally:
        con.close()
