"""JOIN-CHECK-SERVING-01. The join check reads the lake on a serving cursor.

check_sql_against_space used connect_file, which takes the ingest write lock.
While any serving cursor on the same lake is open (a concurrent ask, Cortex
serving) that lock waits DMS_LAKE_INGEST_WAIT_S and then raises
IngestWaitTimeout, which the check turned into
``unverified_join:check_unavailable``. Every plain-path join then abstained.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from dms_executor.demo_warehouse import connect_serving
from dms_executor.ontology import Ontology
from dms_executor.space_ontology import check_sql_against_space

SQL = "SELECT c.name FROM bronze.customers c JOIN bronze.orders o ON o.customer_id = c.id"


def _lake(path: Path) -> Ontology:
    con = duckdb.connect(str(path))
    con.execute("CREATE SCHEMA bronze")
    con.execute("CREATE TABLE bronze.customers (id INTEGER PRIMARY KEY, name VARCHAR)")
    con.execute("CREATE TABLE bronze.orders (id INTEGER PRIMARY KEY, customer_id INTEGER)")
    con.execute("INSERT INTO bronze.customers VALUES (1, 'a'), (2, 'b')")
    con.execute("INSERT INTO bronze.orders VALUES (10, 1), (11, 2)")
    con.close()
    onto = Ontology()
    onto.add_object("bronze.customers", "bronze.customers", ["id"])
    onto.add_object("bronze.orders", "bronze.orders", ["id"])
    onto.add_link("orders_customer", "bronze.orders", ["customer_id"], "bronze.customers", ["id"])
    return onto


def test_join_check_runs_while_a_serving_cursor_is_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_LAKE_INGEST_WAIT_S", "1")
    path = tmp_path / "lake.duckdb"
    onto = _lake(path)
    idle = check_sql_against_space(SQL, onto, path)
    assert idle != "unverified_join:check_unavailable"
    held = connect_serving(path)
    try:
        busy = check_sql_against_space(SQL, onto, path)
    finally:
        held.close()
    assert busy != "unverified_join:check_unavailable"
    assert busy == idle
