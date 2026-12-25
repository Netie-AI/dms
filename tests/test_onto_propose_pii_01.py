"""ONTO-BUILD: the propose route drafts PII items from the column classifier."""

from __future__ import annotations

from pathlib import Path

import duckdb
from dms_executor.onto_propose import _pii_items


def test_personal_and_pay_columns_are_drafted_and_figures_are_not(tmp_path: Path) -> None:
    con = duckdb.connect(str(tmp_path / "p.duckdb"))
    con.execute(
        "CREATE TABLE staff (staff_id INTEGER, full_name VARCHAR, email VARCHAR,"
        " basic_salary DECIMAL(10,2), orders INTEGER)"
    )
    con.execute("INSERT INTO staff VALUES (1, 'Aina Rahman', 'aina@example.test', 4200, 7)")
    schema = {"staff": dict.fromkeys(
        ["staff_id", "full_name", "email", "basic_salary", "orders"], "VARCHAR"
    )}
    items = _pii_items(con, schema)
    con.close()
    got = {i["payload"]["column"]: i["payload"]["pii_kind"] for i in items}
    assert got == {"full_name": "name", "email": "email", "basic_salary": "pay"}
    assert all(i["kind"] == "pii" and i["payload"]["table"] == "staff" for i in items)
