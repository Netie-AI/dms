"""KEEP-NONE-01 on random small shops: no wrong count gets through.

The truth is the number of sales that was drawn for each shop, not another statement. Many
shops here share a number of sales, so the last place of a rank is often shared, also with a
shop that has none and that ``COUNT(*)`` counts as one.
"""

from __future__ import annotations

import operator
import random
from collections import Counter
from typing import Any

import duckdb
from dms_executor import none_counted

NAMES = ["Ada", "Bo", "Cy", "Di", "Eve", "Flo", "Gus", "Hal", "Ivy"]
IS = {">": operator.gt, "<": operator.lt, "=": operator.eq, ">=": operator.ge, "<=": operator.le}
JOIN = "FROM s LEFT JOIN o ON o.sid = s.id GROUP BY s.id, s.name"
TIES = {"top": "", "top_by_id": ", s.id", "top_settled": ", s.name, s.id", "fewest": ""}


def _ask(draw: random.Random, sold: dict[str, int]) -> tuple[str, str, Any]:
    """A kind, its SQL, and a function that says if rows are right for ``sold``."""
    kind = draw.choice([*TIES, "having", "case"])
    if kind == "having":
        sign, n = draw.choice(sorted(IS)), draw.randint(1, 3)
        names = sorted(shop for shop, count in sold.items() if IS[sign](count, n))
        sql = f"SELECT s.name, SUM(o.amount) {JOIN} HAVING COUNT(*) {sign} {n}"
        return kind, sql, lambda rows: sorted(r[0] for r in rows) == names
    if kind == "case":
        n = draw.randint(0, 2)
        said = {(shop, "busy" if count > n else "quiet") for shop, count in sold.items()}
        sql = f"SELECT s.name, CASE WHEN COUNT(*) > {n} THEN 'busy' ELSE 'quiet' END {JOIN}"
        return kind, sql, lambda rows: set(rows) == said
    size, most = draw.randint(1, len(sold) - 1), kind != "fewest"
    shown = draw.choice(["", ", COUNT(*) AS n"])
    down = " DESC" if most else ""
    sql = f"SELECT s.name{shown} {JOIN} ORDER BY COUNT(*){down}{TIES[kind]} LIMIT {size}"
    places = sorted(sold.values(), reverse=most)[:size]
    return kind, sql, lambda rows: (
        sorted((sold[r[0]] for r in rows), reverse=most) == places
        and all(len(r) < 2 or r[1] == sold[r[0]] for r in rows)
    )


def test_no_wrong_count_gets_through() -> None:
    draw, con, seen = random.Random(1227), duckdb.connect(), Counter()

    def run(sql: str) -> list[tuple[Any, ...]]:
        return con.execute(sql).fetchall()

    while sum(seen.values()) < 300:
        names = draw.sample(NAMES, draw.randint(3, 7))
        sold = {name: draw.choice([0, 0, 1, 1, 2, 3]) for name in names}
        if max(sold.values()) < 2 or min(sold.values()) > 0:
            continue  # nobody without a sale, or known gap: nobody with two
        sales = [(i, draw.choice([5, 7, 9])) for i, n in enumerate(names) for _ in range(sold[n])]
        draw.shuffle(sales)
        con.execute("CREATE OR REPLACE TABLE s (id INTEGER, name VARCHAR)")
        con.execute("CREATE OR REPLACE TABLE o (sid INTEGER, amount INTEGER)")
        con.executemany("INSERT INTO s VALUES (?, ?)", list(enumerate(names)))
        con.executemany("INSERT INTO o VALUES (?, ?)", sales)
        kind, sql, right = _ask(draw, sold)
        rows = run(sql)
        told = none_counted.hint(sql, "duckdb", run)
        assert right(rows) or told, f"{sql} gave {rows}, sold {sold}"
        seen[kind, right(rows), bool(told)] += 1
        mended = sql.replace("COUNT(*)", "COUNT(o.sid)")
        assert right(run(mended)) and not none_counted.hint(mended, "duckdb", run), mended
    con.close()
    wrong = sum(n for (_kind, ok, _told), n in seen.items() if not ok)
    served = sum(n for (_kind, ok, told), n in seen.items() if ok and not told)
    assert wrong > 60 and served > 100, seen  # it met many of both
    # The shop's own id settles every tie, so no right rank of that kind is sent back.
    assert seen["top_by_id", True, False] > 10 and not seen["top_by_id", True, True], seen
