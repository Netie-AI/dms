"""A join key is a bare column equal to a bare column, or a cast proven one-to-one."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from dms_executor import verified_queries as vq
from dms_executor.plain_path import reset_cache

GRANTS = {"customers", "orders", "codes", "bad_codes"}
TOTAL = "select sum(o.amount) total from orders o "
ON = TOTAL + "join customers c on "
KEY = "o.customer_id=c.customer_id"


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "w.duckdb"
    con = duckdb.connect(str(path))
    con.execute("create table customers(customer_id int, region varchar)")
    con.execute("insert into customers values (1,'N'),(2,'S'),(3,'E')")
    con.execute("create table orders(order_id int, customer_id int, amount int)")
    con.execute("insert into orders values (10,1,100),(11,2,200),(12,3,300),(13,NULL,1000)")
    con.execute("create table codes(customer_id varchar, tag varchar)")
    con.execute("insert into codes values ('1','a'),('2','b'),('3','c')")
    con.execute("create table bad_codes(customer_id varchar, tag varchar)")
    con.execute("insert into bad_codes values ('1','a'),('01','b'),('2','c')")
    con.close()
    monkeypatch.setattr(vq, "_grantable", lambda _s, _w: GRANTS)
    return path


def _run(path: Path, sql: str) -> list[dict[str, object]]:
    return vq.run_gated_sql(sql=sql, space_id="sp", path=path, dialect="duckdb", model_checks=True)[
        "rows"
    ]


ADVERSARY = {
    "cast_bool": ON + "cast(o.customer_id as boolean)=cast(c.customer_id as boolean)",
    "cast_double": ON + "cast(o.customer_id as double)=c.customer_id",
    "try_cast_bool": ON + "try_cast(o.customer_id as boolean)=try_cast(c.customer_id as boolean)",
    "round": ON + "round(o.customer_id,-1)=round(c.customer_id,-1)",
    "lower": ON + "lower(cast(o.customer_id as varchar))=lower(cast(c.customer_id as varchar))",
    "substr": ON
    + "substr(cast(o.customer_id as varchar),2)=substr(cast(c.customer_id as varchar),2)",
    "coalesce_literal": ON + "coalesce(o.customer_id,1)=c.customer_id where c.region='N'",
    "coalesce_parent": ON + "coalesce(o.customer_id,c.customer_id)=c.customer_id",
    "case": ON + "case when o.customer_id is null then 1 else o.customer_id end=c.customer_id",
    "modulo": ON + "o.customer_id%1=c.customer_id%1",
    "arithmetic": ON + "o.customer_id*0=c.customer_id*0",
    "or": ON + KEY + " or 1=1",
    "not": ON + "not (o.customer_id<>c.customer_id)",
    "comma_where_cast": "select sum(o.amount) total from orders o, customers c "
    "where cast(o.customer_id as boolean)=cast(c.customer_id as boolean)",
    "using_computed": "select sum(x.amount) total from (select amount, "
    "coalesce(customer_id,1) as customer_id from orders) x join customers c using (customer_id)",
    "subquery_key": "select sum(x.amount) total from (select amount, "
    "coalesce(customer_id,1) as k from orders) x join customers c on x.k=c.customer_id",
    "cte_rename_computed": "with x as (select amount, coalesce(customer_id,1) as customer_id "
    "from orders) select sum(x.amount) total from x join customers c "
    "on x.customer_id=c.customer_id",
    "cte_column_list": "with x(customer_id, amount) as (select order_id%3+1, amount from orders) "
    "select sum(x.amount) total from x join customers c on x.customer_id=c.customer_id",
    "table_column_list": "select sum(o.amount) total from orders as o(customer_id, x, amount) "
    "join customers c on o.customer_id=c.customer_id",
    "star_replace": "select sum(x.amount) total from (select * replace "
    "(coalesce(customer_id,1) as customer_id) from orders) x "
    "join customers c on x.customer_id=c.customer_id",
    "union_one_arm_computed": "with x as (select amount, customer_id from orders union all "
    "select amount, coalesce(customer_id,1) from orders) select sum(x.amount) total from x "
    "join customers c on x.customer_id=c.customer_id",
    "in_cast": TOTAL + "where cast(o.customer_id as boolean) in "
    "(select cast(customer_id as boolean) from customers)",
    "in_coalesce": TOTAL + "where coalesce(o.customer_id,1) in "
    "(select customer_id from customers where region='N')",
    "in_computed_sub": TOTAL + "where o.customer_id in "
    "(select coalesce(customer_id,1) from customers)",
    "any_cast": TOTAL + "where cast(o.customer_id as boolean) = any "
    "(select cast(customer_id as boolean) from customers)",
    "exists_cast": TOTAL + "where exists (select 1 from customers c where "
    "cast(c.customer_id as boolean)=cast(o.customer_id as boolean))",
    "exists_coalesce": TOTAL + "where exists (select 1 from customers c where "
    "c.customer_id=coalesce(o.customer_id,1) and c.region='N')",
    "star_exclude": "select sum(o.amount) total from (select * exclude(customer_id), "
    "coalesce(customer_id,1) as customer_id from orders) o join customers c using(customer_id)",
    "star_rename": "select sum(o.amount) total from (select * rename (customer_id as was), "
    "coalesce(customer_id,1) as customer_id from orders) o join customers c using(customer_id)",
    "duplicate_output_name": "select sum(x.amount) total from (select coalesce(customer_id,1) "
    "as customer_id, customer_id, amount from orders) x join customers c using(customer_id)",
    "outer_on_between_two_earlier": "select sum(o.amount) total from orders o join customers c "
    "on true left join codes n on cast(n.customer_id as int)=c.customer_id "
    "and o.customer_id=c.customer_id",
    "outer_on_attaches_one_side_only": "select sum(o.amount) total from orders o "
    "cross join customers c left join orders n on n.customer_id=o.customer_id "
    "and n.customer_id=c.customer_id",
    "shadowing_with_name": "with customers as (select 1 as customer_id from orders) "
    "select sum(o.amount) total from orders o join customers c on o.customer_id=c.customer_id",
    "fanout_through_a_subquery": "select sum(o.amount) total from orders o join "
    "(select * from orders) d on d.customer_id=o.customer_id or d.order_id=o.order_id",
    "fanout_key_in_where": "select sum(c.customer_id) total from customers c join orders o "
    "on true where o.customer_id=c.customer_id and o.amount>0 and c.region is not null "
    "and exists (select 1 from orders z where cast(z.amount as boolean)=c.customer_id)",
}

ALLOWED = {
    "bare": (ON + KEY, 600),
    "bare_and_filter": (ON + KEY + " and c.region='N'", 100),
    "using": ("select sum(o.amount) total from orders o join customers c using (customer_id)", 600),
    "cte_bare_rename": (
        "with x as (select amount, customer_id as k from orders) select sum(x.amount) total "
        "from x join customers c on x.k=c.customer_id",
        600,
    ),
    "in_bare": (TOTAL + "where o.customer_id in (select customer_id from customers)", 600),
    "exists_bare": (
        TOTAL + "where exists (select 1 from customers c where c.customer_id=o.customer_id)",
        600,
    ),
    "same_table_scalar": (
        TOTAL + "where o.amount < (select avg(amount) from orders)",
        600,
    ),
}


@pytest.mark.parametrize("sql", ADVERSARY.values(), ids=ADVERSARY)
def test_a_changed_key_is_not_a_key(lake: Path, sql: str) -> None:
    with pytest.raises(ValueError, match="unverified_join|repeated_input|ungranted|fanout"):
        _run(lake, sql)


@pytest.mark.parametrize(("sql", "total"), ALLOWED.values(), ids=ALLOWED)
def test_a_real_key_still_answers(lake: Path, sql: str, total: int) -> None:
    assert _run(lake, sql) == [{"total": total}]


def test_the_refusal_says_how_to_fix(lake: Path) -> None:
    with pytest.raises(ValueError, match="key_not_bare: join them as bare column"):
        _run(lake, ADVERSARY["cast_bool"])


@pytest.mark.parametrize("name", ["cast_bool", "coalesce_literal"])
def test_the_customer_envelope_never_carries_the_false_total(
    lake: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    from dms_executor.plain_path import run_plain
    from test_plain_path_01 import Script, _answer, _quantities, _use

    wrong = 1800 if name == "cast_bool" else 1100
    sql = ADVERSARY[name]

    def step(_messages: object) -> dict[str, object]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([wrong])
        if "return_answer" in tools:
            return _answer(f"Total is {wrong}", (wrong,))
        return _use("run_sql", {"sql": sql}, "1")

    script = Script([step] * 8)
    result = run_plain(
        "What is the total order amount for customers on file?",
        warehouse=lake,
        grantable={"orders", "customers"},
        dialect="duckdb",
        space_id="s",
        chat=script,
    )
    assert result["abstained"] is True
    assert not result.get("rows")
    assert str(wrong) not in result["text"]


# A number id against a text id has a link only when one is declared.
INT_TEXT = {
    "int_to_text": ("cast(o.customer_id as varchar)=k.customer_id", "codes"),
    "text_to_int": ("o.customer_id=cast(k.customer_id as integer)", "codes"),
    "implicit": ("o.customer_id=k.customer_id", "codes"),
}


def _declare(monkeypatch: pytest.MonkeyPatch, table: str, child: str = "orders") -> None:
    from dms_executor import plain_path

    real = plain_path.schema_map

    def linked(*a: object, **k: object) -> dict[str, object]:
        mapped = dict(real(*a, **k))
        mapped["plausible_links"] = [
            *mapped["plausible_links"],
            {
                "child": "orders",
                "column": "customer_id",
                "parent": table,
                "ref_column": "customer_id",
                "basis": "declared",
            },
        ]
        return mapped

    monkeypatch.setattr(plain_path, "schema_map", linked)


@pytest.mark.parametrize(("on", "table"), INT_TEXT.values(), ids=INT_TEXT)
def test_a_declared_number_to_text_key_that_loses_nothing_answers(
    lake: Path, monkeypatch: pytest.MonkeyPatch, on: str, table: str
) -> None:
    _declare(monkeypatch, table)
    assert _run(lake, TOTAL + f"join {table} k on {on}") == [{"total": 600}]


@pytest.mark.parametrize(("on", "_table"), INT_TEXT.values(), ids=INT_TEXT)
def test_the_same_key_with_two_spellings_of_one_number_is_refused(
    lake: Path, monkeypatch: pytest.MonkeyPatch, on: str, _table: str
) -> None:
    _declare(monkeypatch, "bad_codes")
    with pytest.raises(ValueError, match="key_not_bare"):
        _run(lake, TOTAL + f"join bad_codes k on {on}")


def test_a_bare_total_keeps_an_inner_join_as_written(
    lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An inner join chained off a LEFT JOIN is a filter when nothing of it is shown."""
    con = duckdb.connect(str(lake))
    con.execute("create table notes(customer_id int, note varchar)")
    con.execute("insert into notes values (3,'x')")
    con.execute("insert into customers values (null,'N')")
    con.close()
    reset_cache()
    monkeypatch.setattr(vq, "_grantable", lambda _s, _w: GRANTS | {"notes"})
    _declare(monkeypatch, "customers", child="notes")
    sql = (
        "select sum(o.amount) total from orders o left join notes n "
        "on n.customer_id=o.customer_id join customers c on c.customer_id=n.customer_id"
    )
    assert _run(lake, sql) == [{"total": 300}]
