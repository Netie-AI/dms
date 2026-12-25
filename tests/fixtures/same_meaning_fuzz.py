"""Random DuckDB statements over the corpus tables, asked at a live server and in DuckDB.

The corpus holds the forms somebody thought of. This finds the pairs nobody did: MySQL cuts
an average of a FLOOR to four digits, and no list had that in it. A seed makes a run
repeatable::

    python tests/fixtures/same_meaning_fuzz.py mysql 400 7     # 400 statements, seed 7
"""

from __future__ import annotations

import random
import sys
from collections import Counter
from collections.abc import Callable
from typing import Any

from same_meaning_corpus import ENV, HERE, PUSH, STOP, Idiom, T, admin_of, bench, compare


class Writer:
    """Typed expressions, so that most of what it writes is a statement DuckDB runs."""

    def __init__(self, seed: int) -> None:
        self.r = random.Random(seed)

    def one(self, *made: Callable[[], str]) -> str:
        return self.r.choice(made)()

    def pick(self, *words: Any) -> Any:
        return self.r.choice(words)

    def number(self, d: int) -> str:
        n, i = self.number, self.whole
        if d <= 0:
            return str(
                self.pick(
                    *("qty", "zero", "amount", "price", "score", "half", "id", "customer_id"),
                    *("3", "2.5", "0", "-7", "1e2"),
                )
            )
        d -= 1
        return self.one(
            lambda: f"({n(d)} {self.pick('+', '-')} {n(d)})",
            lambda: f"({n(d)} * {n(d - 1)})",
            lambda: f"({n(d)} / NULLIF({n(d)}, 0))",
            lambda: f"({i(d)} {self.pick('//', '%')} {i(d)})",
            lambda: f"ROUND({n(d)}, {self.pick(0, 1, 2, -1)})",
            lambda: f"{self.pick('ABS', 'FLOOR', 'CEIL', 'SIGN')}({n(d)})",
            lambda: f"{self.pick('COALESCE', 'GREATEST', 'LEAST', 'NULLIF')}({n(d)}, {n(d)})",
            lambda: f"CASE WHEN {self.test(d)} THEN {n(d)} ELSE {n(d)} END",
            lambda: f"CAST({n(d)} AS {self.pick('DECIMAL(18,2)', 'DOUBLE', 'BIGINT')})",
            lambda: f"epoch({self.time(d)} - {self.time(d)})",
            lambda: f"POWER({n(d)}, 2)",
            lambda: i(d + 1),
        )

    def whole(self, d: int) -> str:
        if d <= 0:
            return str(self.pick("qty", "zero", "id", "customer_id", "5", "-3"))
        d -= 1
        units = ("year", "quarter", "month", "week", "day", "hour", "minute", "second", "isoyear")
        parts = ("year", "month", "day", "quarter", "week", "dayofweek", "isodow", "hour", "second")
        return self.one(
            lambda: f"date_diff('{self.pick(*units)}', {self.when(d)}, {self.when(d)})",
            lambda: f"({self.day(d)} - {self.day(d)})",
            lambda: f"{self.pick(*parts)}({self.when(d)})",
            lambda: f"LENGTH({self.text(d)})",
            lambda: f"({self.whole(d)} {self.pick('+', '-')} {self.whole(d)})",
            lambda: f"CAST({self.number(d)} AS INTEGER)",
            lambda: (
                f"EXTRACT({self.pick('day', 'hour', 'minute')} FROM "
                f"({self.time(d)} - {self.time(d)}))"
            ),
        )

    def day(self, d: int) -> str:
        if d <= 0:
            return str(self.pick("due", "paid", "DATE '2024-02-29'", "DATE '2023-12-31'"))
        d -= 1
        return self.one(
            lambda: f"({self.day(d)} {self.pick('+', '-')} {self.pick('qty', 30, 1)})",
            lambda: f"CAST({self.time(d)} AS DATE)",
            lambda: f"last_day({self.when(d)})",
            lambda: f"{self.pick('COALESCE', 'LEAST')}({self.day(d)}, {self.day(d)})",
        )

    def time(self, d: int) -> str:
        if d <= 0:
            return str(self.pick("opened", "closed", "TIMESTAMP '2024-02-29 23:59:59.5'"))
        d -= 1
        cuts = ("year", "quarter", "month", "week", "day", "hour", "minute", "second")
        steps = ("MONTH", "DAY", "HOUR", "YEAR", "WEEK", "MINUTE", "SECOND", "QUARTER")
        return self.one(
            lambda: f"date_trunc('{self.pick(*cuts)}', {self.time(d)})",
            lambda: (
                f"({self.when(d)} {self.pick('+', '-')} INTERVAL "
                f"{self.r.randrange(40)} {self.pick(*steps)})"
            ),
            lambda: f"({self.time(d)} + INTERVAL (qty) {self.pick('DAY', 'HOUR', 'MONTH')})",
            lambda: f"COALESCE({self.time(d)}, {self.time(d)})",
            lambda: f"CAST({self.day(d)} AS TIMESTAMP)",
            lambda: f"CASE WHEN {self.test(d)} THEN {self.time(d)} ELSE {self.day(d)} END",
        )

    def when(self, d: int) -> str:
        return self.one(lambda: self.day(d), lambda: self.time(d))

    def text(self, d: int) -> str:
        t = self.text
        if d <= 0:
            return str(self.pick("status", "city", "code", "'Paid'", "'a '"))
        d -= 1
        formats = (
            *("%Y-%m", "%d/%m/%Y", "%H:%M", "%b %Y", "%G-%V", "%-d %B", "%A", "%y%j", "%I%p"),
            *("%Y-%m-%d %H:%M:%S", "%-H:%M", "%u", "%w"),
        )
        return self.one(
            lambda: f"({t(d)} || {t(d)})",
            lambda: f"{self.pick('CONCAT', 'COALESCE', 'NULLIF')}({t(d)}, {t(d)})",
            lambda: f"TRIM({t(d)})",
            lambda: f"{self.pick('LEFT', 'RIGHT')}({t(d)}, {self.r.randrange(5)})",
            lambda: f"SUBSTR({t(d)}, {self.r.randrange(1, 4)}, {self.r.randrange(1, 4)})",
            lambda: f"strftime({self.when(d)}, '{self.pick(*formats)}')",
            lambda: f"CASE WHEN {self.test(d)} THEN {t(d)} ELSE {t(d)} END",
            lambda: f"CAST({self.pick('qty', 'due', 'amount')} AS VARCHAR)",
            lambda: f"REPLACE({t(d)}, '{self.pick('a', 'Paid', 'o')}', '{self.pick('', 'x')}')",
        )

    def test(self, d: int) -> str:
        if d <= 0:
            return str(self.pick("id > 40", "status = 'Paid'", "closed IS NULL", "due > paid"))
        d -= 1
        op = self.pick("=", "<>", "<", "<=", ">", ">=")
        likes = ("%a%", "P%", "_a%", "Paid", "%]", "J%r")
        return self.one(
            lambda: f"{self.number(d)} {op} {self.number(d)}",
            lambda: f"{self.text(d)} {op} {self.text(d)}",
            lambda: f"{self.when(d)} {op} {self.when(d)}",
            lambda: f"{self.when(d)} {op} '2024-0{self.r.randrange(1, 5)}-01'",
            lambda: f"{self.text(d)} {self.pick('LIKE', 'ILIKE')} '{self.pick(*likes)}'",
            lambda: f"LOWER({self.text(d)}) = '{self.pick('paid', 'johor')}'",
            lambda: f"{self.text(d)} IN ('Paid', 'a', 'johor')",
            lambda: f"{self.number(d)} IN (1, 2.5, 3)",
            lambda: f"{self.when(d)} IS NULL",
            lambda: f"({self.test(d)} {self.pick('AND', 'OR')} {self.test(d)})",
            lambda: f"NOT ({self.test(d)})",
            lambda: f"{self.number(d)} IS DISTINCT FROM {self.number(d)}",
            lambda: f"{self.time(d)} - {self.time(d)} > INTERVAL {self.r.randrange(1, 50)} HOUR",
            lambda: f"{self.when(d)} BETWEEN '2024-01-31' AND '2024-03-01'",
        )

    def total(self, d: int) -> str:
        n = self.number
        return self.one(
            lambda: f"{self.pick('SUM', 'AVG', 'MIN', 'MAX', 'COUNT')}({n(d)})",
            lambda: f"{self.pick('MIN', 'MAX', 'COUNT')}({self.text(d)})",
            lambda: f"{self.pick('MIN', 'MAX')}({self.when(d)})",
            lambda: f"COUNT(DISTINCT {self.one(lambda: n(d), lambda: self.text(d))})",
            lambda: f"ROUND(AVG({n(d)}), 2)",
            lambda: f"SUM({n(d)}) FILTER (WHERE {self.test(d)})",
            lambda: f"COUNT(*) FILTER (WHERE {self.test(d)})",
            lambda: f"STDDEV({n(d)})",
            lambda: f"SUM({n(d)}) / NULLIF(COUNT({n(d)}), 0)",
        )

    def any(self, d: int) -> str:
        return str(self.pick(self.number, self.text, self.when, self.whole)(d))

    def statement(self) -> str:
        d = self.r.randrange(1, 4)
        group = self.one(lambda: self.text(d - 1), lambda: self.whole(d - 1))
        ranks = ("ROW_NUMBER()", "RANK()", f"SUM({self.number(1)})", f"LAG({self.number(1)})")
        return self.one(
            lambda: f"SELECT id, {self.any(d)} AS v, {self.test(d - 1)} AS w FROM {T} ORDER BY id",
            lambda: f"SELECT id FROM {T} WHERE {self.test(d)} ORDER BY id",
            lambda: f"SELECT {self.total(d - 1)} AS a, {self.total(d - 1)} AS b FROM {T}",
            lambda: (
                f"SELECT {group} AS g, {self.total(d - 1)} AS a, COUNT(*) AS n FROM {T} "
                f"GROUP BY {group} ORDER BY g"
            ),
            lambda: f"SELECT DISTINCT {group} AS v FROM {T} ORDER BY v {self.pick('', 'DESC')}",
            lambda: (
                f"SELECT id, {self.any(d - 1)} AS v FROM {T} "
                f"ORDER BY v {self.pick('', 'DESC', 'NULLS FIRST')}, id {self.pick('', 'LIMIT 11')}"
            ),
            lambda: (
                f"SELECT id, {self.pick(*ranks)} OVER (PARTITION BY {group} "
                f"ORDER BY {self.any(d - 1)}, id) AS v FROM {T} ORDER BY id"
            ),
        )


def run(at: Any, count: int, seed: int) -> tuple[Counter[str], list[str]]:
    """What became of ``count`` statements, and those with a wrong value."""
    writer, seen, wrong = Writer(seed), Counter[str](), []
    while sum(seen.values()) < count:
        sql = writer.statement()
        try:
            at.duck.execute(sql).fetchall()
        except Exception:  # noqa: BLE001 - DuckDB has no answer, so there is none to compare
            continue
        found = compare(at, Idiom("fuzz", sql))
        if found.did == STOP or found.status == "error":
            seen["refused or an error"] += 1
            if "-v" in sys.argv:
                print("error", sql, "\n   ", found.detail)
            continue
        seen[{PUSH: "right at the source", HERE: "right in DMS"}[found.did]] += (
            found.status == "right"
        )
        if found.status != "right":
            seen["wrong"] += 1
            wrong.append(f"{sql}\n    {found.detail}")
    return seen, wrong


def main(argv: list[str]) -> int:
    kind, count, seed = argv[0], int(argv[1]), int(argv[2])
    admin = admin_of(kind)
    if admin is None:
        print(f"{ENV[kind]} is not set")
        return 2
    with bench(kind, admin) as at:
        seen, wrong = run(at, count, seed)
    for line in wrong:
        print("wrong", line[:1500])
    print(f"fuzz on {kind}, seed {seed}: {dict(seen)}")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
