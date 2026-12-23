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


#: The column a many-side table adds beside its key.
EXTRA = {"orders": "order_id", "customers": "region", "notes": "kind"}


def _sound_wrap(table: str, rng: random.Random) -> str:
    """A derived table that keeps the key. None of these changes a correct total."""
    col = EXTRA[table]
    choices = [f"(select * from {table})", f"(select customer_id, {col} from {table})"]
    if table != "orders":
        choices += [
            f"(select * exclude ({col}) from {table})",
            f"(select customer_id, count(*) as k from {table} group by 1)",
            f"(select customer_id, count(*) as k from {table} group by customer_id)",
            f"(select distinct customer_id from {table})",
        ]
    return rng.choice(choices)


def _case(rng: random.Random) -> tuple[str, str, bool]:
    """(SQL under test, reference SQL, whether any key was broken)."""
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
    broken = False
    if rng.random() < 0.4:
        changes = 0
        for table in rng.sample(tables, rng.randint(1, len(tables))):
            if rng.random() < 0.5:
                sources[table] = _sound_wrap(table, rng)
    for i in rng.sample(range(len(keys)), changes):
        broken = True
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
            broken = True
        if rng.random() < 0.3:
            inner = _break_side(inner, "1", rng)
            broken = True
        if rng.random() < 0.5:
            extra = f"{probe} in (select {inner} from {table} s)"
        else:
            extra = f"exists (select 1 from {table} s where {inner}={probe})"
        ref_where.append(f"exists (select 1 from {table} s where s.customer_id=o.customer_id)")
        where.append(extra)
    body_sql = _sql(sources, kinds, ons, where)
    # A semi or anti join filters and adds no rows. It goes before any WHERE.
    if rng.random() < 0.15:
        kind, table = rng.choice(["semi", "anti"]), rng.choice(["customers", "notes"])
        head, sep, tail = body_sql.partition(" where ")
        body_sql = f"{head} {kind} join {table} s on s.customer_id=o.customer_id{sep}{tail}"
        test = "exists" if kind == "semi" else "not exists"
        ref_where.append(f"{test} (select 1 from {table} s where s.customer_id=o.customer_id)")
    present = [t for t in tables if t != "orders" and f" {ALIAS[t]} " in body_sql + " "]
    extra_col = None
    if present:
        other = rng.choice(present)
        extra_col = f"{ALIAS[other]}.{EXTRA[other]}"
        if "count(*)" in sources[other] or "distinct customer_id" in sources[other]:
            extra_col = f"{ALIAS[other]}.customer_id"
        elif f"exclude ({EXTRA[other]})" in sources[other]:
            extra_col = f"{ALIAS[other]}.customer_id"
    measure = "o.amount"
    if extra_col and rng.random() < 0.2:
        measure = f"case when {extra_col} is not null then o.amount else o.amount end"
    shape = rng.choice(["flat"] * 4 + ["cte", "sub", "grouped"] if extra_col else ["flat"])
    inner = f"select {measure} as amount, {extra_col or '1'} as extra {body_sql}"
    if shape == "cte":
        sql = f"with x as ({inner}) select sum(amount) as total from x"
    elif shape == "sub":
        sql = f"select sum(amount) as total from ({inner}) as x"
    elif shape == "grouped":
        sql = (
            "select sum(part) as total from (select extra, sum(amount) as part "
            f"from ({inner}) as x group by 1) as y"
        )
    else:
        sql = f"select sum({measure}) as total {body_sql}"
    body = _sql({t: t for t in tables}, ref_kinds, keys, ref_where)
    ref = (
        "select sum(amount) as total from (select distinct o.order_id, o.amount "
        f"{body}) as once where order_id is not null"
    )
    return sql, ref, broken


def test_no_served_total_differs_from_the_base_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vq, "_grantable", lambda _s, _w: GRANTS)
    wrong: list[str] = []
    served = sound = refused = 0
    for seed in range((CASES + PER_DATASET - 1) // PER_DATASET):
        rng = random.Random(seed)
        path = tmp_path / f"w{seed}.duckdb"
        _data(path, rng)
        reset_cache()
        for _ in range(PER_DATASET):
            sql, ref, broken = _case(rng)
            con = duckdb.connect(str(path), read_only=True)
            truth = con.execute(ref).fetchone()[0]
            try:
                as_written = con.execute(sql).fetchone()[0]
            except duckdb.Error:
                as_written = object()
            con.close()
            # Sound: no key was touched and the statement itself gives the right total.
            sound += int(not broken and (as_written or 0) == (truth or 0))
            try:
                got = vq.run_gated_sql(
                    sql=sql, space_id="sp", path=path, dialect="duckdb", model_checks=True
                )["rows"][0]["total"]
            except ValueError:
                refused += int(not broken and (as_written or 0) == (truth or 0))
                continue
            served += 1
            if (got or 0) != (truth or 0):
                wrong.append(f"seed {seed}: served {got}, truth {truth}: {sql}")
    reset_cache()
    report = os.environ.get("DMS_JOIN_PROPERTY_REPORT")
    if report:
        Path(report).write_text(
            f"cases={CASES} served={served} wrong={len(wrong)} sound={sound} "
            f"sound_refused={refused}\n" + "\n".join(wrong[:40])
        )
    assert not wrong, f"{len(wrong)} of {served} served totals wrong:\n" + "\n".join(wrong[:15])
    # Not vacuous: the gate has to let real joins through.
    assert served > CASES // 20


#: (select item, the tables it reads, those of them that must appear once per row)
TOTALS = [
    ("count(*)", "", ""),
    ("sum(1)", "", ""),
    ("sum(o.amount)", "o", "o"),
    ("sum(i.qty)", "i", "i"),
    ("sum(p.paid)", "p", "p"),
    ("sum(c.credit)", "c", "c"),
    ("sum(i.qty * o.amount)", "io", "i"),
    ("sum(greatest(o.amount - coalesce(p.paid, 0), 0))", "op", "op"),
    ("sum(o.amount - coalesce(c.credit, 0))", "oc", "oc"),
    ("sum(coalesce(p.paid, o.amount))", "op", "op"),
    ("sum(least(i.qty, o.amount))", "io", "io"),
    ("sum(case when p.paid is null then o.amount else o.amount - p.paid end)", "op", "op"),
    ("sum(greatest(i.qty * o.amount - i.qty, 0))", "io", "i"),
]
CHAIN = {
    "c": ("customers", "c.customer_id=o.customer_id"),
    "i": ("items", "i.order_id=o.order_id"),
    "p": ("payments", "p.order_id=o.order_id"),
}


def _chain_data(path: Path, rng: random.Random) -> None:
    def key(top: int) -> int | None:
        return rng.choice([*range(1, top + 1), None])

    customers = [(i, 10 * i) for i in range(1, rng.randint(3, 5))]
    if rng.random() < 0.15:
        customers.append((1, 7))
    orders = [(k, key(3), 100 * 2**k) for k in range(1, rng.randint(3, 6))]
    lines = rng.sample(range(1, 7), rng.randint(2, 5))
    items = [(key(4) if rng.random() < 0.7 else 1, q) for q in lines]
    payments = [(k, 3 * k) for k in rng.sample(range(1, 6), rng.randint(2, 4))]
    if rng.random() < 0.5:
        payments.append((payments[0][0], 5))
    con = duckdb.connect(str(path))
    con.execute("create table customers(customer_id int, credit int)")
    con.execute("create table orders(order_id int, customer_id int, amount int)")
    con.execute("create table items(order_id int, qty int)")
    con.execute("create table payments(order_id int, paid int)")
    for name, rows in (
        ("customers", customers),
        ("orders", orders),
        ("items", items),
        ("payments", payments),
    ):
        marks = ",".join("?" * len(rows[0]))
        con.executemany(f"insert into {name} values ({marks})", rows)
    con.close()


def test_no_served_count_or_mixed_total_reads_a_repeated_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        vq, "_grantable", lambda _s, _w: {"customers", "orders", "items", "payments"}
    )
    wrong: list[str] = []
    served = 0
    for seed in range((CASES + PER_DATASET - 1) // PER_DATASET):
        rng = random.Random(10_000 + seed)
        path = tmp_path / f"c{seed}.duckdb"
        _chain_data(path, rng)
        reset_cache()
        for _ in range(PER_DATASET):
            picked = rng.sample(list(CHAIN), rng.randint(1, 3))
            body = "from orders o"
            for alias in picked:
                table, on = CHAIN[alias]
                kind = rng.choice(["join", "join", "left join", "right join", "full join"])
                body += f" {kind} {table} {alias} on {on}"
            aliases = ["o", *picked]
            total, reads, once = rng.choice([t for t in TOTALS if set(t[1]) <= set(aliases)])
            sql = f"select {total} as total {body}"
            if rng.random() < 0.2 and not reads:
                sql = f"with x as (select 1 as one {body}) select {total} as total from x"
            try:
                got = vq.run_gated_sql(
                    sql=sql, space_id="sp", path=path, dialect="duckdb", model_checks=True
                )["rows"][0]["total"]
            except ValueError:
                continue
            served += 1
            con = duckdb.connect(str(path), read_only=True)
            rows = con.execute(f"select {', '.join(a + '.rowid' for a in aliases)} {body}")
            columns = list(zip(*rows.fetchall(), strict=True)) or [()] * len(aliases)
            as_written = con.execute(sql).fetchone()[0]
            con.close()
            unique = {
                alias: len(ids) == len(set(ids))
                for alias, col in zip(aliases, columns, strict=True)
                for ids in [[v for v in col if v is not None]]
            }
            # A row count needs one table the joined rows are rows of.
            held = all(unique[a] for a in once) if once else any(unique.values())
            if not held or got != as_written:
                wrong.append(f"seed {seed}: served {got}: {sql}")
    reset_cache()
    assert not wrong, f"{len(wrong)} of {served} served totals wrong:\n" + "\n".join(wrong[:15])
    assert served > CASES // 20
