"""TARGETS-01: targets in an uploaded sheet against sales in a live system.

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
from dms_executor import join_measured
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
        lake_grantable={"bronze.targets"},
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
