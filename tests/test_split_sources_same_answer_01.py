"""SPLIT-SOURCES-01: a question over scattered databases gives what one database would give.

The same rows are held twice: split over two databases and an uploaded file, and together in
one DuckDB. Generated statements run on both. A refusal is allowed, another result is not.
``DMS_SPLIT_N`` and ``DMS_SPLIT_SEED`` make a longer run.
"""

from __future__ import annotations

import os
import random
import sqlite3
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import inplace_query
from dms_executor.inplace_query import (
    InplaceQueryError,
    build_space_catalog,
    execute_space_sql,
    reset_inplace_cache,
)
from fixtures.trading_company import build_trading_company_space
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

COLUMNS = {
    "erp.buyers": {"code": "text", "region": "text", "seats": "integer", "score": "integer"},
    "erp.bills": {"bill_no": "integer", "code": "text", "amount": "integer", "state": "text"},
    "crm.cases": {"case_no": "integer", "ref": "text", "hours": "integer", "kind": "text"},
    "crm.notes": {"note_no": "integer", "case_no": "integer", "words": "integer"},
    "goals": {"code": "text", "goal": "integer", "team": "text"},
}


def _rows() -> dict[str, list[tuple[Any, ...]]]:
    rnd = random.Random(3)
    some = lambda *v: rnd.choice(v)  # noqa: E731
    return {
        "erp.buyers": [
            (f"C{i:03d}", some("North", "South", "East", None), some(1, 5, 9, None), i % 7)
            for i in range(30)
        ],
        "erp.bills": [
            (i, f"C{rnd.randrange(25):03d}" if i % 9 else None, some(0, 3, 3, 8, None),
             some("paid", "open", None))
            for i in range(70)
        ],
        "crm.cases": [
            (i, f"C{rnd.randrange(5, 35):03d}" if i % 8 else None, some(0, 2, 2, 6, None),
             some("bug", "ask", None))
            for i in range(60)
        ],
        "goals": [
            (f"C{i:03d}" if i % 5 else None, some(0, 4, 7, None), some("red", "blue", None))
            for i in range(10, 40)
        ],
        "crm.notes": [
            (i, rnd.randrange(70) if i % 6 else None, some(0, 4, 4, None)) for i in range(50)
        ],
    }  # fmt: skip


@pytest.fixture
def both(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    rows = _rows()
    whole = duckdb.connect()
    with duckdb.connect(str(rig.lake)) as lake:
        for con_ in (lake, whole):
            con_.execute("create table goals (code text, goal integer, team text)")
            con_.executemany("insert into goals values (?,?,?)", rows["goals"])
    rig.as_person("mei_sg")
    for name in ("erp", "crm"):
        whole.execute(f"create schema {name}")
        con = sqlite3.connect(root / f"{name}.sqlite")
        for table, columns in COLUMNS.items():
            if not table.startswith(name):
                continue
            ddl = ", ".join(f"{c} {t}" for c, t in columns.items())
            marks = ",".join("?" * len(columns))
            con.execute(f"create table {table.split('.')[1]} ({ddl})")
            con.executemany(f"insert into {table.split('.')[1]} values ({marks})", rows[table])
            whole.execute(f"create table {table} ({ddl})")
            whole.executemany(f"insert into {table} values ({marks})", rows[table])
        con.commit()
        con.close()
        reg = rig.client.post(
            f"/v1/spaces/{fx.space_id}/inplace-sources",
            json={
                "source_id": f"src_{name}",
                "alias": name,
                "name": name,
                "kind": "sqlite",
                "database": f"{name}.sqlite",
                "owner_person_id": "mei_sg",
                "query_person_ids": ["mei_sg"],
                "location": "Singapore",
            },
        )
        assert reg.status_code == 201, reg.text
    reset_inplace_cache()
    # The join rule refuses most of these on purpose. Here only the running is tested.
    monkeypatch.setattr(inplace_query, "_check_cross_source_joins", lambda *_a, **_k: None)
    catalog = build_space_catalog(
        space_id=fx.space_id,
        warehouse=rig.lake,
        lake_grantable={"goals"},
        caller_person_id="mei_sg",
    )
    yield catalog, whole
    whole.close()


LINKS = [
    ("erp.buyers", "code", "crm.cases", "ref"),
    ("crm.cases", "ref", "erp.buyers", "code"),
    ("erp.bills", "code", "crm.cases", "ref"),
    ("crm.cases", "ref", "erp.bills", "code"),
    ("erp.buyers", "code", "erp.bills", "code"),
    ("crm.cases", "case_no", "crm.notes", "case_no"),
    ("goals", "code", "erp.bills", "code"),
    ("erp.buyers", "code", "goals", "code"),
    ("crm.cases", "ref", "goals", "code"),
]


class Writer:
    def __init__(self, seed: int) -> None:
        self.r = random.Random(seed)

    def pick(self, items: Any) -> Any:
        return self.r.choice(list(items))

    def number(self, table: str, alias: str) -> str:
        return f"{alias}.{self.pick(c for c, t in COLUMNS[table].items() if t == 'integer')}"

    def word(self, table: str, alias: str) -> str:
        return f"{alias}.{self.pick(c for c, t in COLUMNS[table].items() if t == 'text')}"

    def test(self, names: list[tuple[str, str]], deep: int = 0) -> str:
        table, alias = self.pick(names)
        num = self.number(table, alias)
        has_word = any(t == "text" for t in COLUMNS[table].values())
        word = self.word(table, alias) if has_word else num
        say = "('North', 'paid', 'bug', 'C007', 'C012')" if has_word else "(0, 4)"
        other_table, other_alias = self.pick(names)
        forms = [
            f"{num} > {self.r.randrange(9)}",
            f"{num} <> 3",
            f"{word} IS NULL",
            f"{num} IS NULL",
            f"{word} IS NOT NULL",
            f"COALESCE({num}, 0) = 0",
            f"NOT ({num} > 2)",
            f"{word} IN {say}",
            f"{word} NOT IN {say}",
            f"{num} BETWEEN 1 AND 6",
            f"{num} IS DISTINCT FROM 3",
            f"CASE WHEN {num} > 2 THEN 0 ELSE 1 END = 1",
            f"{num} > {self.number(other_table, other_alias)}",
        ]
        if deep < 2:
            inner = [(table, alias)]
            forms.append(f"({self.test(inner, deep + 1)} OR {self.test(names, deep + 1)})")
            forms.append(self.member(names))
        return self.pick(forms)

    def member(self, names: list[tuple[str, str]]) -> str:
        """IN, NOT IN, EXISTS and a single value, over another table."""
        table, alias = self.pick(names)
        ways = [(a, b, c, d) for a, b, c, d in LINKS if a == table]
        if not ways:
            return f"{self.number(table, alias)} >= 0"
        _t, mine, other, theirs = self.pick(ways)
        where = self.test([(other, "z")], 2)
        return self.pick(
            [
                f"{alias}.{mine} IN (SELECT z.{theirs} FROM {other} z WHERE {where})",
                f"{alias}.{mine} NOT IN (SELECT z.{theirs} FROM {other} z WHERE {where} "
                f"AND z.{theirs} IS NOT NULL)",
                f"EXISTS (SELECT 1 FROM {other} z WHERE z.{theirs} = {alias}.{mine} AND {where})",
                f"NOT EXISTS (SELECT 1 FROM {other} z WHERE z.{theirs} = {alias}.{mine})",
                f"(SELECT COUNT(*) FROM {other} z WHERE z.{theirs} = {alias}.{mine}) > 1",
                f"{self.number(table, alias)} > (SELECT AVG({self.number(other, 'z')}) "
                f"FROM {other} z WHERE {where})",
            ]
        )

    def statement(self) -> str:
        left, a_col, right, b_col = self.pick(LINKS)
        names = [(left, "a"), (right, "b")]
        side = self.pick(["JOIN", "JOIN", "LEFT JOIN", "LEFT JOIN", "RIGHT JOIN", "FULL JOIN"])
        on = f"a.{a_col} = b.{b_col}"
        if self.r.random() < 0.25:
            on += f" AND {self.test([self.pick(names)], 2)}"
        source = f"{left} a {side} {right} b ON {on}"
        if self.r.random() < 0.25:
            more = [(x, y, z, w) for x, y, z, w in LINKS if x == right and z != left]
            if more:
                _x, y, z, w = self.pick(more)
                source += f" {self.pick(['JOIN', 'LEFT JOIN'])} {z} c ON b.{y} = c.{w}"
                names.append((z, "c"))
        if self.r.random() < 0.15:
            source, names = f"{left} a", [(left, "a")]
        where = [self.test(names) for _ in range(self.r.randrange(3))]
        if len(names) == 1:
            where.append(self.member(names))
        tail = f" WHERE {' AND '.join(where)}" if where else ""
        n1, n2 = (self.number(*self.pick(names)) for _ in range(2))
        agg = self.pick(
            [
                "COUNT(*)",
                f"COUNT({n1})",
                f"COUNT(DISTINCT {n1})",
                f"SUM({n1})",
                f"AVG({n1})",
                f"MIN({n1})",
                f"MAX({n1})",
                f"SUM({n1} * {n2})",
                f"SUM({n1} + 1)",
                f"SUM(COALESCE({n1}, 1))",
                f"SUM(CASE WHEN {self.test(names, 2)} THEN {n1} ELSE 0 END)",
                f"COUNT(*) FILTER (WHERE {self.test(names, 2)})",
                f"SUM({n1}) / COUNT(*)",
            ]
        )
        agg2 = self.pick(["COUNT(*)", f"SUM({n2})", f"MAX({n2})", f"AVG({n2})"])
        with_words = [n for n in names if any(t == "text" for t in COLUMNS[n[0]].values())]
        by = self.word(*self.pick(with_words)) if with_words else n2
        having = f" HAVING {self.pick(['COUNT(*)', agg])} > 1" if self.r.random() < 0.2 else ""
        shape = self.r.randrange(6)
        if shape == 0:
            return f"SELECT {agg} AS x FROM {source}{tail}"
        if shape == 1:
            return f"SELECT {agg} AS x, {agg2} AS y FROM {source}{tail}"
        if shape == 2:
            head = f"SELECT {by} AS g, {agg} AS x, {agg2} AS y"
            return f"{head} FROM {source}{tail} GROUP BY 1{having}"
        if shape == 3:
            return f"SELECT DISTINCT {by} AS g, {n1} AS v FROM {source}{tail}"
        if shape == 4:
            return (
                f"WITH s AS (SELECT {by} AS g, {agg} AS x FROM {source}{tail} GROUP BY 1) "
                f"SELECT COUNT(*) AS n, SUM(s.x) AS t FROM s WHERE s.g IS NOT NULL"
            )
        return f"SELECT {n1} AS v, {by} AS g FROM {source}{tail}"


def _plain(value: Any) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float, Decimal)):
        return round(float(value), 6)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


def _bag(rows: Any) -> Counter[tuple[Any, ...]]:
    return Counter(tuple(_plain(v) for v in r) for r in rows)


def test_scattered_databases_give_the_same_answer_as_one(both: Any) -> None:
    catalog, whole = both
    write = Writer(int(os.environ.get("DMS_SPLIT_SEED", "11")))
    ran, refused, broke, wrong, ways = 0, Counter(), [], [], Counter()
    for _ in range(int(os.environ.get("DMS_SPLIT_N", "250"))):
        sql = write.statement()
        want = _bag(whole.execute(sql).fetchall())
        try:
            result = execute_space_sql(sql, catalog)
            got = _bag(r.values() for r in result.rows)
        except InplaceQueryError as exc:
            refused[str(exc)[:60]] += 1
            continue
        except Exception as exc:  # noqa: BLE001 - a crash is a failure of its own
            broke.append((sql, f"{type(exc).__name__}: {exc}"))
            continue
        ran += 1
        sent = " ".join(q.pushed_sql for q in result.pushed_queries)
        ways["added up at the source"] += "_preagg_" in sent
        ways["several sources"] += len(result.sources_touched) > 1
        if got != want:
            wrong.append((sql, list(want.items())[:3], list(got.items())[:3]))
    print(
        f"ran {ran}, refused {dict(refused)}, wrong {len(wrong)}, broke {len(broke)}, {dict(ways)}"
    )
    for item in [*wrong[:12], *broke[:12]]:
        print("\n".join(str(i) for i in item), "\n")
    assert not wrong, f"{len(wrong)} of {ran} differ, first: {wrong[0]}"
    assert not broke, f"{len(broke)} could not run, first: {broke[0]}"
    assert min(ways["added up at the source"], ways["several sources"] / 20) > 2, ways
    assert ran > sum(refused.values()) * 4, refused
