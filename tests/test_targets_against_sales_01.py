"""TARGETS-01 and KEYS-FIRST-01: targets in an uploaded sheet against sales in a live system.

Each side is added up on its own and the two are joined on the branch name, which no key
declares. The sales side reaches the branch through three joins. Worked by hand: Penang sold
35 against 1,090, Ipoh 90 against 50, Kuching 7 against 5 (its big order was cancelled).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import inplace_query, join_measured
from dms_executor.inplace_query import (
    InplaceQueryError,
    build_space_catalog,
    execute_space_sql,
    reset_inplace_cache,
)
from fixtures.trading_company import build_trading_company_space
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

ERP = """
create table branches(branch_code text primary key, branch_name text);
create table salespeople(sp_code text primary key, branch_code text);
create table orders(order_no integer primary key, sp_code text, status text);
create table order_lines(order_no integer, line_no integer, qty integer, unit_price integer,
                         primary key(order_no, line_no));
insert into branches values ('PEN','Penang'),('IPH','Ipoh'),('KCH','Kuching');
insert into salespeople values ('S1','PEN'),('S2','IPH'),('S3','KCH'),('S4','PEN');
insert into orders values (1,'S1','open'),(2,'S2','open'),(3,'S3','cancelled'),(4,'S4','open'),
                          (5,'S3','open');
insert into order_lines values (1,1,2,10),(1,2,1,5),(2,1,9,10),(3,1,50,100),(4,1,1,10),(5,1,1,7);
"""
SHEET = """
create schema if not exists bronze;
create table bronze.targets as select * from (values ('Penang','Jan-26','RM 1,000'),
  ('Penang','Feb-26','RM 90'),('Ipoh','Jan-26','RM 50'),('Kuching','Jan-26','RM 5'))
  t(branch, month, target_rm);
create table bronze.returns as select * from (values (1, 'Late'), (4, 'Late'), (5, 'Damaged'))
  t(order_no, reason);
"""
AMOUNT = "CAST(REPLACE(REPLACE(target_rm, 'RM', ''), ',', '') AS DECIMAL(18,2))"
SOLD = (
    "actual AS (SELECT b.branch_name AS branch, SUM(l.qty * l.unit_price) AS sold "
    "FROM erp.orders o JOIN erp.order_lines l ON l.order_no = o.order_no "
    "JOIN erp.salespeople s ON s.sp_code = o.sp_code "
    "JOIN erp.branches b ON b.branch_code = s.branch_code "
    "WHERE o.status <> 'cancelled' GROUP BY b.branch_name)"
)
GOAL = f"target AS (SELECT branch, SUM({AMOUNT}) AS goal FROM bronze.targets GROUP BY branch)"


@pytest.fixture
def catalog(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "erp.sqlite")
    con.executescript(ERP)
    con.close()
    with duckdb.connect(str(rig.lake)) as lake:
        lake.execute(SHEET)
    rig.as_person("mei_sg")
    reg = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-sources",
        json={
            "source_id": "src_erp",
            "alias": "erp",
            "name": "erp",
            "kind": "sqlite",
            "database": "erp.sqlite",
            "owner_person_id": "mei_sg",
            "query_person_ids": ["mei_sg"],
            "location": "Singapore",
        },
    )
    assert reg.status_code == 201, reg.text
    reset_inplace_cache()
    monkeypatch.setenv(join_measured.FLAG, "1")
    return build_space_catalog(
        space_id=fx.space_id,
        warehouse=rig.lake,
        lake_grantable={"bronze.targets", "bronze.returns"},
        caller_person_id="mei_sg",
    )


def _run(catalog: Any, sql: str) -> list[tuple[Any, ...]]:
    return [tuple(r.values()) for r in execute_space_sql(sql, catalog).rows]


@pytest.mark.parametrize(
    "tail",
    [
        "SELECT t.branch FROM target t LEFT JOIN actual a ON a.branch = t.branch "
        "WHERE COALESCE(a.sold, 0) < t.goal ORDER BY 1",
        "SELECT a.branch FROM actual a JOIN target t ON a.branch = t.branch "
        "WHERE a.sold < t.goal ORDER BY 1",
    ],
)
def test_which_branches_are_behind(catalog: Any, tail: str) -> None:
    assert _run(catalog, f"WITH {SOLD}, {GOAL} {tail}") == [("Penang",)]


def test_both_figures_side_by_side(catalog: Any) -> None:
    tail = (
        "SELECT t.branch, a.sold, t.goal FROM target t JOIN actual a ON a.branch = t.branch "
        "ORDER BY 1"
    )
    assert _run(catalog, f"WITH {SOLD}, {GOAL} {tail}") == [
        ("Ipoh", 90, 50),
        ("Kuching", 7, 5),
        ("Penang", 35, 1090),
    ]


def test_sales_repeated_per_month_of_target_are_not_added_up(catalog: Any) -> None:
    """Penang has two target rows, so its 35 would be counted twice."""
    sql = (
        f"WITH {SOLD} SELECT SUM(a.sold) AS s FROM bronze.targets t "
        "JOIN actual a ON a.branch = t.branch"
    )
    with pytest.raises(InplaceQueryError):
        _run(catalog, sql)


ORDER_BRANCH = (
    "FROM erp.orders o JOIN erp.salespeople s ON s.sp_code = o.sp_code "
    "JOIN erp.branches b ON b.branch_code = s.branch_code"
)
ONLY_RETURNED = "WHERE o.order_no IN (SELECT order_no FROM bronze.returns)"
RETURNS = {
    "one_row_per_order_and_branch": (
        f"WITH o AS (SELECT o.order_no, b.branch_name {ORDER_BRANCH} {ONLY_RETURNED} "
        "GROUP BY o.order_no, b.branch_name), "
        "r AS (SELECT order_no, COUNT(*) AS n FROM bronze.returns GROUP BY order_no) "
        "SELECT o.branch_name, SUM(r.n) AS returns FROM r JOIN o ON o.order_no = r.order_no "
        "GROUP BY o.branch_name ORDER BY 1"
    ),
    "keys_from_a_named_step": (
        "WITH r AS (SELECT order_no, COUNT(*) AS n FROM bronze.returns GROUP BY order_no), "
        f"o AS (SELECT o.order_no, MIN(b.branch_name) AS branch_name {ORDER_BRANCH} "
        "WHERE o.order_no IN (SELECT order_no FROM r) GROUP BY o.order_no) "
        "SELECT o.branch_name, SUM(r.n) AS returns FROM r JOIN o ON o.order_no = r.order_no "
        "GROUP BY o.branch_name ORDER BY 1"
    ),
    "plain_joins": (
        "SELECT b.branch_name, COUNT(*) AS returns FROM bronze.returns r "
        "JOIN erp.orders o ON o.order_no = r.order_no "
        "JOIN erp.salespeople s ON s.sp_code = o.sp_code "
        "JOIN erp.branches b ON b.branch_code = s.branch_code GROUP BY b.branch_name ORDER BY 1"
    ),
    "left_joins": (
        "SELECT b.branch_name, COUNT(*) AS returns FROM bronze.returns r "
        "LEFT JOIN erp.orders o ON o.order_no = r.order_no "
        "LEFT JOIN erp.salespeople s ON s.sp_code = o.sp_code "
        "LEFT JOIN erp.branches b ON b.branch_code = s.branch_code "
        "GROUP BY b.branch_name ORDER BY 1"
    ),
}


@pytest.mark.parametrize("name", sorted(RETURNS))
def test_a_small_sheet_reads_only_its_own_orders(
    catalog: Any, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three returned orders of five: the big table is read for those three."""
    monkeypatch.setattr(inplace_query, "FETCH_CAP", 4)
    result = execute_space_sql(RETURNS[name], catalog)
    assert [tuple(r.values()) for r in result.rows] == [("Kuching", 1), ("Penang", 2)]
    sent = [q.pushed_sql for q in result.pushed_queries if "orders" in q.pushed_sql]
    assert sent and all(" IN (" in sql for sql in sent), sent


def test_a_list_too_long_to_send_reads_the_table_or_refuses(
    catalog: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inplace_query, "_SEMIJOIN_KEY_LIMIT", 2)
    sql = RETURNS["keys_from_a_named_step"]
    assert _run(catalog, sql) == [("Kuching", 1), ("Penang", 2)]
    monkeypatch.setattr(inplace_query, "FETCH_CAP", 4)
    with pytest.raises(InplaceQueryError) as stopped:
        _run(catalog, sql)
    assert stopped.value.code == "too_many_rows_to_join"
    assert "key IN (SELECT key" in stopped.value.detail


def test_a_group_that_repeats_the_key_is_still_refused(catalog: Any) -> None:
    """One row for each branch and order: the branch's target would be added per order."""
    sql = (
        f"WITH g AS (SELECT b.branch_name, o.order_no {ORDER_BRANCH} "
        f"GROUP BY b.branch_name, o.order_no), {GOAL} "
        "SELECT SUM(t.goal) AS s FROM target t JOIN g ON g.branch_name = t.branch"
    )
    with pytest.raises(InplaceQueryError):
        _run(catalog, sql)
