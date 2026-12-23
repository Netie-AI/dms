"""Property: a total the join gate serves equals the total worked out on base tables.

Random small data (NULL and repeated keys) and random join shapes, some with a broken
key. The reference keeps the same join kinds, joins on the bare key only, and counts
each order once. Refusing is always allowed; serving a different number never is.

``DMS_JOIN_PROPERTY_CASES`` widens the run (default is a small seed set).
"""

from __future__ import annotations

import os
import random
from pathlib import Path

import duckdb
import pytest
from dms_executor import verified_queries as vq
from dms_executor.plain_path import reset_cache

GRANTS = {"customers", "orders", "notes"}
CASES = int(os.environ.get("DMS_JOIN_PROPERTY_CASES", "240"))
PER_DATASET = 40
ALIAS = {"orders": "o", "customers": "c", "notes": "n"}


def _data(path: Path, rng: random.Random) -> None:
    ids = [1, 2, 3, 4]
    customers = [(i, rng.choice("NS")) for i in ids[: rng.randint(2, 4)]]
    if rng.random() < 0.25:
        customers.append((rng.choice(ids[:2]), "N"))
    if rng.random() < 0.2:
        customers.append((None, "N"))
    orders = [(10 + k, rng.choice([*ids, None]), 100 * 2**k) for k in range(rng.randint(3, 6))]
    notes = [(rng.choice([*ids, None]), rng.choice("xy")) for _ in range(rng.randint(1, 5))]
    con = duckdb.connect(str(path))
    con.execute("create table customers(customer_id int, region varchar)")
    con.execute("create table orders(order_id int, customer_id int, amount int)")
    con.execute("create table notes(customer_id int, kind varchar)")
    for name, rows in (("customers", customers), ("orders", orders), ("notes", notes)):
        marks = ",".join("?" * len(rows[0]))
        con.executemany(f"insert into {name} values ({marks})", rows)
    con.close()


def _break_side(col: str, other: str, rng: random.Random) -> str:
    return rng.choice(
        [
            f"cast({col} as boolean)",
            f"cast({col} as double)",
            f"coalesce({col},1)",
            f"coalesce({col},{other})",
            f"({col}%2)",
            f"({col}*0)",
            f"round({col},-1)",
            f"case when {col} is null then 1 else {col} end",
            f"substr(cast({col} as varchar),2)",
            f"lower(cast({col} as varchar))",
        ]
    )


def _wrapped(table: str, rng: random.Random) -> str:
    """A derived table standing where ``table`` stood. Most of these change the key."""
    other = {"orders": "order_id, amount", "customers": "region", "notes": "kind"}[table]
    key = "coalesce(customer_id,1)"
    return rng.choice(
        [
            f"(select * from {table})",
            f"(select customer_id, {other} from {table})",
            f"(select * exclude(customer_id), {key} as customer_id from {table})",
            f"(select * replace ({key} as customer_id) from {table})",
            f"(select * rename (customer_id as was), {key} as customer_id from {table})",
            f"(select {key} as customer_id, * exclude(customer_id) from {table})",
            f"(select {key} as customer_id, {other} from {table})",
            f"(select customer_id, {other} from {table} union all "
            f"select {key}, {other} from {table} where false)",
            f"(select *, {key} as k2 from {table})",
        ]
    )


def _case(rng: random.Random) -> tuple[str, str]:
    """(SQL under test, reference SQL)."""
    tables = ["orders", rng.choice(["customers", "notes"])]
    if rng.random() < 0.5:
        tables.append(({"customers", "notes"} - {tables[1]}).pop())
    if rng.random() < 0.3:
        rng.shuffle(tables)
    kinds, partners = [], []
    for i in range(1, len(tables)):
        kinds.append(rng.choice(["join", "join", "left join", "right join", "full join"]))
        earlier = tables[:i]
        partners.append(
            "orders" if "orders" in earlier and rng.random() < 0.7 else rng.choice(earlier)
        )
    keys = [
        f"{ALIAS[t]}.customer_id={ALIAS[p]}.customer_id"
        for t, p in zip(tables[1:], partners, strict=True)
    ]
    ons = list(keys)
    where: list[str] = []
    if "customers" in tables and rng.random() < 0.25:
        where.append("c.region='N'")
    ref_where = list(where)
    sources = {t: t for t in tables}
    using: set[int] = set()
    # One change per key: two on the same key would leave the first as a mere filter.
    changes = min(rng.choice([0, 1, 1, 1, 2]), len(keys))
    for i in rng.sample(range(len(keys)), changes):
        left, right = keys[i].split("=")
        how = rng.choice(["side", "or", "not", "drop", "move", "where", "also", "wrap", "using"])
        if how == "side":
            ons[i] = f"{_break_side(left, right, rng)}={_break_side(right, left, rng)}"
            if rng.random() < 0.5:
                ons[i] = f"{_break_side(left, right, rng)}={right}"
        elif how == "or":
            ons[i] = f"({keys[i]} or {rng.choice(['1=1', left + ' is null'])})"
        elif how == "not":
            ons[i] = f"not ({left}<>{right})"
        elif how == "drop":
            ons[i] = "true"
        elif (
            how == "move"
            and i + 1 < len(keys)
            and (set(kinds) == {"join"} or kinds[i + 1] != "join")
        ):
            ons[i] = "true"
            ons[i + 1] = f"{ons[i + 1]} and {keys[i]}"
        elif how == "where" and set(kinds) == {"join"}:
            # Only between inner joins is a key in WHERE the same question.
            ons[i] = "true"
            where.append(keys[i])
        elif how == "also" and i + 1 < len(keys) and set(kinds) == {"join"}:
            ons[i + 1] = f"{ons[i + 1]} and {keys[i]}"
        elif how == "wrap":
            table = rng.choice(tables)
            sources[table] = _wrapped(table, rng)
        elif how == "using":
            using.add(i)
    ref_kinds = list(kinds)

    def _sql(src: dict[str, str], kind: list[str], on: list[str], cond: list[str]) -> str:
        out = f"from {src[tables[0]]} {ALIAS[tables[0]]}"
        for i, table in enumerate(tables[1:]):
            tail = "using (customer_id)" if i in using and on is not keys else f"on {on[i]}"
            out += f" {kind[i]} {src[table]} {ALIAS[table]} {tail}"
        return out + (" where " + " and ".join(cond) if cond else "")

    # A semi join on top of the joins, its key sometimes broken.
    extra = ""
    if rng.random() < 0.2:
        table = rng.choice(["customers", "notes"])
        probe, inner = "o.customer_id", "s.customer_id"
        if rng.random() < 0.5:
            probe = _break_side(probe, "1", rng)
        if rng.random() < 0.3:
            inner = _break_side(inner, "1", rng)
        if rng.random() < 0.5:
            extra = f"{probe} in (select {inner} from {table} s)"
        else:
            extra = f"exists (select 1 from {table} s where {inner}={probe})"
        ref_where.append(f"exists (select 1 from {table} s where s.customer_id=o.customer_id)")
        where.append(extra)
    sql = "select sum(o.amount) as total " + _sql(sources, kinds, ons, where)
    if rng.random() < 0.15:
        # The same join with the total taken one level up.
        sql = (
            "with x as (select o.amount "
            + _sql(sources, kinds, ons, where)
            + ") select sum(amount) as total from x"
        )
    body = _sql({t: t for t in tables}, ref_kinds, keys, ref_where)
    ref = (
        "select sum(amount) as total from (select distinct o.order_id, o.amount "
        f"{body}) as once where order_id is not null"
    )
    return sql, ref


def test_no_served_total_differs_from_the_base_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vq, "_grantable", lambda _s, _w: GRANTS)
    wrong: list[str] = []
    served = 0
    for seed in range((CASES + PER_DATASET - 1) // PER_DATASET):
        rng = random.Random(seed)
        path = tmp_path / f"w{seed}.duckdb"
        _data(path, rng)
        reset_cache()
        for _ in range(PER_DATASET):
            sql, ref = _case(rng)
            try:
                got = vq.run_gated_sql(
                    sql=sql, space_id="sp", path=path, dialect="duckdb", model_checks=True
                )["rows"][0]["total"]
            except ValueError:
                continue
            served += 1
            con = duckdb.connect(str(path), read_only=True)
            truth = con.execute(ref).fetchone()[0]
            con.close()
            if (got or 0) != (truth or 0):
                wrong.append(f"seed {seed}: served {got}, truth {truth}: {sql}")
    reset_cache()
    assert not wrong, f"{len(wrong)} of {served} served totals wrong:\n" + "\n".join(wrong[:15])
    # Not vacuous: the gate has to let real joins through.
    assert served > CASES // 20
