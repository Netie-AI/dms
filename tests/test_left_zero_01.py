"""LEFT-ZERO-01: a filter after a LEFT JOIN keeps its meaning, unless zeros were asked for."""

from __future__ import annotations

import duckdb
import pytest
from dms_executor.plain_path import _normalize_left_join_sql

TABLES = {
    "orders": {"name": "orders", "columns": [{"name": "no"}, {"name": "cust"}]},
    "customers": {"name": "customers", "columns": [{"name": "id"}, {"name": "region"}]},
    "sales": {"name": "sales", "columns": [{"name": "cust"}, {"name": "qty"}]},
}
DDL = """
create table orders as select * from (values (1,'a'),(2,'b'),(3,'c')) t(no, cust);
create table customers as select * from (values ('a','North'),('b','South')) t(id, region);
create table sales as select * from (values ('a',5),('a',7),('b',1)) t(cust, qty);
"""


def _run(sql: str) -> list[tuple[object, ...]]:
    sent, _basis = _normalize_left_join_sql(sql, {"dialect": "duckdb", "tables": TABLES})
    con = duckdb.connect()
    con.execute(DDL)
    return con.execute(sent).fetchall()


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (
            "SELECT o.no, c.region FROM orders o LEFT JOIN customers c ON o.cust = c.id "
            "WHERE c.region = 'North' ORDER BY o.no",
            [(1, "North")],
        ),
        (
            "SELECT c.id, SUM(s.qty) AS q FROM customers c LEFT JOIN sales s ON s.cust = c.id "
            "WHERE s.qty > 4 GROUP BY c.id ORDER BY c.id",
            [("a", 12)],
        ),
    ],
)
def test_the_statement_means_what_it_says(sql: str, rows: list[tuple[object, ...]]) -> None:
    assert _run(sql) == rows


def test_a_statement_that_writes_zero_for_no_match_keeps_those_rows() -> None:
    sql = (
        "SELECT c.id, COALESCE(SUM(s.qty), 0) AS q FROM customers c LEFT JOIN sales s "
        "ON s.cust = c.id WHERE s.qty > 4 GROUP BY c.id ORDER BY c.id"
    )
    assert _run(sql) == [("a", 12), ("b", 0)]
