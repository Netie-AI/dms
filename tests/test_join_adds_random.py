"""REPEAT-TOTAL-01: no example, only a rule. Random small tables, random joins, fixed seed.

Row ``i`` of a table holds the amount ``1024 ** i``. So the sum of a result column, read as
digits to the base 1024, says how often each source row was added: the sum over the source
without the join has no digit above 1. A column that DMS would add up although one row counts
twice fails the test, whatever the shape of the query is.
"""

from __future__ import annotations

import random
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
from dms_executor.join_adds import proof
from dms_executor.plain_figures import _amount_columns

SEED, DATABASES, QUERIES = 1227, 25, 20
BASE = 1024
#: "1" and "01" are two texts and one number, 08:00 and 17:00 two times and one day.
TEXTS = ["1", "01", "2", "02", "3", "03"]
TIMES = [f"2026-07-0{d} {h}:00:00" for d in (1, 2, 3) for h in ("08", "17")]
COLUMNS = {"k": "VARCHAR", "n": "INTEGER", "seen": "TIMESTAMP", "day": "DATE", "g": "VARCHAR"}
#: Expressions of one kind can be compared with each other.
KINDS = {
    "text": ["{t}.k"],
    "whole": ["{t}.n", "{t}.n", "CAST({t}.k AS INTEGER)"],
    "mixed": ["{t}.n", "{t}.k"],
    "time": ["{t}.seen"],
    "day": ["{t}.day", "{t}.day", "CAST({t}.seen AS DATE)"],
    "cut": ["{t}.day", "date_trunc('day', {t}.seen)"],
}


def _tables(rnd: random.Random, con: Any) -> dict[str, Any]:
    known = {}
    con.execute("CREATE SCHEMA bronze")
    for t in range(4):
        rows = rnd.randint(2, 5)

        def pick(pool: list[Any], rows: int = rows) -> list[Any]:
            if len(pool) >= rows and rnd.random() < 0.6:
                return rnd.sample(pool, rows)
            return rnd.choices([*pool, None], k=rows)

        held = zip(
            pick(TEXTS),
            pick([1, 2, 3, 4, 5]),
            pick(TIMES),
            pick([f"2026-07-0{d}" for d in range(1, 6)]),
            pick(["x", "y", "z", "u", "w"]),
            strict=True,
        )
        columns = {**COLUMNS, f"v{t}": "BIGINT"}
        shape = ", ".join(f"{c} {k}" for c, k in columns.items())
        con.execute(f"CREATE TABLE bronze.t{t} ({shape})")
        con.executemany(
            f"INSERT INTO bronze.t{t} VALUES (?, ?, ?, ?, ?, ?)",
            [(*row, BASE**i) for i, row in enumerate(held)],
        )
        known[f"bronze.t{t}"] = {
            "name": f"bronze.t{t}",
            "columns": [{"name": c, "type": k} for c, k in columns.items()],
        }
    return known


class _Query:
    """One statement: up to three joins over tables, sub-queries and steps."""

    def __init__(self, rnd: random.Random) -> None:
        self.rnd = rnd
        self.steps: list[str] = []
        self.kind = rnd.choice(list(KINDS))

    def key(self, alias: str, *, last: bool = False) -> str:
        """``last``: the converted form, where the kind has one."""
        forms = KINDS[self.kind]
        return (forms[-1] if last else self.rnd.choice(forms)).format(t=alias)

    def source(self, t: int) -> tuple[str, str]:
        """The FROM item called ``s<t>`` and how to write its key."""
        shape = self.rnd.choice(
            ["table", "table", "table", "plain", "grouped", "two_keys", "two_keys", "distinct",
             "joined", "company"]
        )
        if shape == "table":
            return f"bronze.t{t} s{t}", self.key(f"s{t}")
        read, names = f"bronze.t{t} b", ["j", "g", f"v{t}"]
        key = self.key("b", last=shape == "two_keys")
        inner = {
            "plain": f"SELECT {key} AS j, b.g AS g, b.v{t} AS v{t} FROM {read}",
            "distinct": f"SELECT DISTINCT {key} AS j, b.g AS g, b.v{t} AS v{t} FROM {read}",
            "grouped": f"SELECT {key} AS j, SUM(b.v{t}) AS v{t} FROM {read} GROUP BY 1",
            "two_keys": f"SELECT {key} AS j, b.g AS g, SUM(b.v{t}) AS v{t} FROM {read} "
            f"GROUP BY {key}, b.g",
            "joined": f"SELECT {key} AS j, b.g AS g, b.v{t} AS v{t} FROM {read} "
            f"JOIN bronze.t{(t + 1) % 4} o ON {self.key('o')} = {self.key('b')}",
            "company": f"SELECT {key} AS j, b.g AS g, "
            f"b.v{t} + (SELECT SUM(v{t}) FROM bronze.t{t}) AS v{t} FROM {read}",
        }[shape]
        if shape == "grouped":
            names.remove("g")
        if self.rnd.random() < 0.3:  # names given outside: WITH s(j, v) AS (SELECT a, b ...)
            for name in names:
                inner = inner.replace(f" AS {name}", "", 1)
            outside = f"({', '.join(names)})"
        else:
            outside = ""
        if self.rnd.random() < 0.6:
            self.steps.append(f"w{t}{outside} AS ({inner})")
            return f"w{t} s{t}", f"s{t}.j"
        return f"({inner}) s{t}{outside}", f"s{t}.j"

    def text(self) -> str:
        used = self.rnd.sample(range(4), self.rnd.choice([2, 2, 3, 4]))
        items = [self.source(t) for t in used]
        body, where, late = items[0][0], [], []
        for n in range(1, len(items)):
            item, key = items[n]
            pair = f"{items[self.rnd.randrange(n)][1]} = {key}"
            how = self.rnd.choice(["JOIN", "JOIN", "LEFT JOIN", "RIGHT JOIN", "FULL JOIN", ",",
                                   "later"])
            if how == ",":
                body, where = f"{body} CROSS JOIN {item}", [*where, pair]
            elif how == "later" and n < len(items) - 1:
                body, late = f"{body} CROSS JOIN {item}", [*late, pair]
            else:
                on = " AND ".join([pair, *late])
                body, late = f"{body} {'JOIN' if how == 'later' else how} {item} ON {on}", []
        with_ = f"WITH {', '.join(self.steps)} " if self.steps else ""
        shown = ", ".join(f"s{t}.v{t}" for t in used)
        cond = f" WHERE {' AND '.join([*where, *late])}" if where or late else ""
        return f"{with_}SELECT {shown} FROM {body}{cond}"


def _repeats(cells: list[Any]) -> bool:
    total = sum(int(c) for c in cells if c is not None)
    while total:
        total, times = divmod(total, BASE)
        if times > 1:
            return True
    return False


def test_no_column_is_added_up_when_the_join_repeats_a_row(tmp_path: Path) -> None:
    rnd = random.Random(SEED)
    wrong: list[str] = []
    seen = {"right": 0, "right_refused": 0, "repeated": 0}
    for n in range(DATABASES):
        path = tmp_path / f"{n}.duckdb"
        con = duckdb.connect(str(path))
        known = _tables(rnd, con)
        served = []
        for _ in range(QUERIES):
            got = con.execute(sql := _Query(rnd).text())
            served.append((sql, [d[0] for d in got.description or []], got.fetchall()))
        con.close()
        may = proof(SimpleNamespace(mapped={"path": path, "dialect": "duckdb", "tables": known}))
        for sql, names, rows in served:
            added = _amount_columns(sql, names, may)
            for at, name in enumerate(names):
                if _repeats([row[at] for row in rows]):
                    seen["repeated"] += 1
                    if name in added:
                        wrong.append(f"{name}: {sql}")
                elif rows:
                    seen["right"] += 1
                    seen["right_refused"] += name not in added
    print(seen, "wrong", len(wrong))
    assert not wrong, f"{len(wrong)} of {seen}:\n" + "\n".join(wrong[:12])
    # The rule must bite on both sides, or the test says nothing.
    assert seen["repeated"] > 200, seen
    # 168 of 674 right ones are said today. Fewer is a loss that no wrong total would show.
    assert seen["right"] - seen["right_refused"] >= 168, seen
