"""BUSINESS-VIEW-01: a figure says which rows its join dropped, and its currency."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from dms_executor import business_view as bv

S = "bronze.sales"
C = "bronze.customers_c321e68e"
BY = "GROUP BY c.name"
PICK = "SELECT c.name, SUM(s.amount_rm) AS t FROM"


@pytest.fixture
def scope(tmp_path: Path) -> bv._Scope:
    path = tmp_path / "lake.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        "create schema bronze;"
        f"create table {S} (inv varchar, code varchar, amount_rm double);"
        f"insert into {S} values ('1','A',10),('2','B',20),('3',NULL,30),('4','Z',40);"
        f"create table {C} (code varchar, name varchar);"
        f"insert into {C} values ('A','Alpha'),('B','Beta'),('Q','Never bought');"
    )
    con.close()
    return bv._Scope.of("s", path, {S, C}, None)


LOST = ["2 of 4 rows in sales have no match in customers, so this figure leaves them out."]


@pytest.mark.parametrize(
    "sql",
    [
        f"{PICK} {S} s JOIN {C} c ON s.code = c.code {BY}",
        f"{PICK} {C} c INNER JOIN {S} s ON s.code = c.code {BY}",
        f"WITH i AS (SELECT s.amount_rm AS b FROM {S} s JOIN {C} c ON c.code = s.code) "
        "SELECT SUM(b) AS t FROM i",
    ],
)
def test_rows_a_join_drops_are_said(scope: bv._Scope, sql: str) -> None:
    assert bv._left_out(sql, scope) == LOST


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT SUM(amount_rm) AS t FROM {S}",
        f"{PICK} {S} s LEFT JOIN {C} c ON s.code = c.code {BY}",
        "not sql at all (",
    ],
)
def test_nothing_is_said_when_nothing_is_dropped(scope: bv._Scope, sql: str) -> None:
    assert bv._left_out(sql, scope) == []


def test_a_customer_who_never_bought_is_not_a_lost_sale(scope: bv._Scope) -> None:
    con = duckdb.connect(str(scope.warehouse))
    con.execute(f"delete from {S} where code is null or code = 'Z'")
    con.close()
    sql = f"{PICK} {C} c JOIN {S} s ON s.code = c.code {BY}"
    assert bv._left_out(sql, scope) == []


def test_currency_only_when_the_columns_name_one() -> None:
    assert bv._currency("SELECT SUM(amount_rm) FROM t", "duckdb") == "MYR"
    assert bv._currency("SELECT SUM(amount) FROM t", "duckdb") == ""
    assert bv._currency("SELECT SUM(amount_rm), SUM(cost_usd) FROM t", "duckdb") == ""
    assert bv._currency("SELECT SUM(farm), SUM(form) FROM t", "duckdb") == ""
