"""A PII draft names the customer's columns, never the ones DMS adds to each row.

``_src`` and ``_ingest_id`` hold random ids. About 3 in 100 read as a phone or an
account number, so a steward was sometimes asked to approve DMS's own id column.
"""

from __future__ import annotations

import duckdb
from dms_core.pii import classify_column
from dms_executor.onto_propose import _pii_items

LOOKS_LIKE_A_PHONE = "60123456789"


def test_the_columns_dms_adds_are_not_drafted_as_personal() -> None:
    assert classify_column("_ingest_id", [LOOKS_LIKE_A_PHONE], table="customers")
    con = duckdb.connect()
    con.execute(
        "create table customers as select 'a@b.com' as email, 5 as qty, "
        f"'{LOOKS_LIKE_A_PHONE}' as _ingest_id, 'x_{LOOKS_LIKE_A_PHONE}.csv' as _src"
    )
    columns = {"email": "VARCHAR", "qty": "INTEGER", "_ingest_id": "VARCHAR", "_src": "VARCHAR"}

    items = _pii_items(con, {"main.customers": columns})

    assert [i["payload"]["column"] for i in items] == ["email"]
