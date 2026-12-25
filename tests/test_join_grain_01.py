"""A total is refused when a row it adds up is repeated, however deeply that is nested."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from dms_executor import verified_queries as vq
from dms_executor.plain_path import reset_cache

GRANTS = {"customers", "orders", "items", "notes"}
JOINED = "from orders o join customers c using(customer_id) join items i using(order_id)"
WIDE = f"select o.order_id, o.amount, c.region, i.qty, i.item_id {JOINED}"
KEY = "o.customer_id=c.customer_id"


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "g.duckdb"
    con = duckdb.connect(str(path))
    con.execute("create table customers(customer_id int, region varchar)")
    con.execute("insert into customers values (1,'N'),(2,'S'),(3,'E')")
    con.execute("create table orders(order_id int, customer_id int, amount int)")
    con.execute("insert into orders values (10,1,100),(11,2,200),(12,3,500)")
    con.execute("create table items(item_id int, order_id int, qty int)")
    con.execute("insert into items values (1,10,1),(2,10,2),(3,11,3),(4,12,4)")
    con.execute("create table notes(customer_id int, note varchar)")
    con.execute("insert into notes values (1,'a'),(1,'b'),(2,'c')")
    con.close()
    monkeypatch.setattr(vq, "_grantable", lambda _s, _w: GRANTS)
    reset_cache()
    return path


def _run(path: Path, sql: str) -> list[dict[str, object]]:
    return vq.run_gated_sql(sql=sql, space_id="sp", path=path, dialect="duckdb", model_checks=True)[
        "rows"
    ]


REPEATED = {
    "cte": f"with j as ({WIDE}) select sum(amount) total from j",
    "subquery_by_region": f"select region, sum(amount) total from ({WIDE}) j group by region",
    "two_levels": f"with j as ({WIDE}), k as (select * from j) select sum(amount) total from k",
    "grouped_on_the_many_key": f"with j as (select o.order_id, o.amount, i.item_id {JOINED} "
    "group by 1,2,3) select sum(amount) total from j",
    "count": f"with j as ({WIDE}) select count(order_id) total from j",
    "average": f"with j as ({WIDE}) select avg(amount) total from j",
    "case_on_a_child": "select sum(case when n.note is not null then o.amount else 0 end) total "
    "from orders o left join notes n on n.customer_id=o.customer_id",
    "parent_value": f"select sum(c.customer_id) total from orders o join customers c on {KEY} "
    "join orders p on p.customer_id=c.customer_id",
}


@pytest.mark.parametrize("sql", REPEATED.values(), ids=REPEATED)
def test_a_total_over_repeated_rows_is_refused(lake: Path, sql: str) -> None:
    with pytest.raises(ValueError, match="fanout_refused: .*Total first, then join|repeated_input"):
        _run(lake, sql)


SOUND = {
    "many_side_in_the_same_shape": (f"with j as ({WIDE}) select sum(qty) total from j", 10),
    "child_value_times_parent": (
        "select sum(i.qty*o.amount) total from items i join orders o on o.order_id=i.order_id",
        2900,
    ),
    "case_on_a_parent": (
        "select sum(case when c.region='N' then o.amount else 0 end) total "
        f"from orders o join customers c on {KEY}",
        100,
    ),
    "grouped_by_ordinal": (
        "with t as (select order_id, sum(qty) q from items group by 1) "
        "select sum(o.amount) total from orders o join t on t.order_id=o.order_id",
        800,
    ),
    "semi": (
        "select sum(o.amount) total from orders o semi join notes n on n.customer_id=o.customer_id",
        300,
    ),
    "anti": (
        "select sum(o.amount) total from orders o anti join notes n on n.customer_id=o.customer_id",
        500,
    ),
    "exists": (
        "select sum(o.amount) total from orders o where exists "
        "(select 1 from notes n where n.customer_id=o.customer_id)",
        300,
    ),
    "exists_in_the_join_condition": (
        f"select sum(o.amount) total from orders o join customers c on {KEY} and exists "
        "(select 1 from notes n where n.customer_id=c.customer_id)",
        300,
    ),
    "exclude_keeps_the_key": (
        "select sum(x.amount) total from (select * exclude (order_id) from orders) x "
        "join customers c on x.customer_id=c.customer_id",
        800,
    ),
    "total_first_then_join": (
        "select sum(o.amount) total from orders o join "
        "(select distinct order_id from items) i on i.order_id=o.order_id",
        800,
    ),
}


@pytest.mark.parametrize(("sql", "total"), SOUND.values(), ids=SOUND)
def test_a_sound_total_is_served(lake: Path, sql: str, total: int) -> None:
    assert _run(lake, sql) == [{"total": total}]


def test_a_where_filter_is_not_dropped_from_a_total_one_level_up(lake: Path) -> None:
    sql = (
        "with x as (select o.amount, c.region from orders o left join customers c "
        f"on {KEY} where c.region='N') select sum(amount) total from x"
    )
    assert _run(lake, sql) == [{"total": 100}]


def test_without_a_column_list_keys_are_still_measured(lake: Path) -> None:
    from dms_executor.plain_path import join_fanout_reason

    fine = f"select sum(o.amount) from orders o join customers c on {KEY}"
    assert join_fanout_reason(fine, lake, "duckdb") is None
    assert join_fanout_reason(REPEATED["cte"], lake, "duckdb") is not None


ONE_CHAIN = {
    "count_parent_first": (
        "select count(*) total from customers c join orders o using(customer_id)",
        3,
    ),
    "count_order_first_lines": (
        "select count(*) total from orders o join items i using(order_id)",
        4,
    ),
    "count_three_down": (f"select count(*) total {JOINED}", 4),
    "count_in_a_cte": (f"with j as ({WIDE}) select count(*) total from j", 4),
    "sum_one_over_lines": ("select sum(1) total from orders o join items i using(order_id)", 4),
    "function_over_child_and_parent": (
        "select sum(greatest(i.qty*o.amount - i.qty, 0)) total "
        "from items i join orders o on o.order_id=i.order_id",
        2890,
    ),
}


@pytest.mark.parametrize(("sql", "total"), ONE_CHAIN.values(), ids=ONE_CHAIN)
def test_one_finest_grain_is_counted(lake: Path, sql: str, total: int) -> None:
    assert _run(lake, sql) == [{"total": total}]


def test_count_by_region_from_the_parent_is_served(lake: Path) -> None:
    sql = (
        "select c.region, count(*) n from customers c join orders o using(customer_id) "
        "group by 1 order by 1"
    )
    assert _run(lake, sql) == [{"region": r, "n": 1} for r in "ENS"]


MIXED = {
    "greatest": "sum(greatest(o.amount-coalesce(p.paid,0),0))",
    "subtraction": "sum(o.amount-coalesce(p.paid,0))",
    "coalesce": "sum(coalesce(p.paid, o.amount))",
    "least": "sum(least(o.amount, p.paid))",
    "function": "sum(abs(o.amount - p.paid))",
}


@pytest.mark.parametrize("total", MIXED.values(), ids=MIXED)
def test_a_parent_column_beside_a_child_column_is_refused(lake: Path, total: str) -> None:
    con = duckdb.connect(str(lake))
    con.execute("create table payments(order_id int, paid int)")
    con.execute("insert into payments values (10,30),(10,20),(11,200)")
    con.close()
    reset_cache()
    sql = f"select {total} total from orders o left join payments p on p.order_id=o.order_id"
    from dms_executor.plain_path import join_fanout_reason

    assert str(join_fanout_reason(sql, lake, "duckdb")).startswith("fanout_refused")


def test_two_independent_many_sides_are_not_counted(lake: Path) -> None:
    con = duckdb.connect(str(lake))
    con.execute("insert into orders values (13,1,900)")
    con.close()
    reset_cache()
    sql = (
        "select count(*) total from customers c join orders o using(customer_id) "
        "join notes n using(customer_id)"
    )
    with pytest.raises(ValueError, match="fanout_refused"):
        _run(lake, sql)


def test_a_join_on_exists_says_how_to_fix(lake: Path) -> None:
    sql = (
        "select sum(o.amount) total from orders o join customers c on exists "
        f"(select 1 from notes n where n.customer_id=o.customer_id and {KEY})"
    )
    with pytest.raises(ValueError, match="put the EXISTS in WHERE"):
        _run(lake, sql)
