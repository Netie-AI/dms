"""One question, asked in DuckDB and through DMS at a real server, over the same rows.

``IDIOMS`` is what a model writes: DuckDB SQL. ``compare`` runs each one through
``execute_space_sql`` against a live server and in a DuckDB that holds the same rows, and
says whether the two agree. DuckDB's answer is the right one by definition.

Run against a server it also prints the counts (``--report``: never fails)::

    DMS_TEST_SOURCES_MY='{"host": ..., "port": ..., "user": ..., "password": ...}' \\
    python tests/fixtures/same_meaning_corpus.py mysql

The rows are made up. They hold what a translation gets wrong: NULLs, gaps that run
backwards, month ends, a leap day, midnight, parts of a second, times before 1970, text
that differs by case, accent or a trailing blank, and amounts that end in half a cent.
"""

from __future__ import annotations

import json
import os
import random
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import duckdb

ENV = {
    "postgresql": "DMS_TEST_SOURCES_PG",
    "mysql": "DMS_TEST_SOURCES_MY",
    "sqlserver": "DMS_TEST_SOURCES_MS",
}
PERSON = "lead_same"
PUSH, HERE, STOP = "push", "here", "stop"
#: A median or a continuous percentile. PostgreSQL has the aggregate, the others do not.
MIDDLE = {"postgresql": PUSH, "*": HERE}


@dataclass(frozen=True)
class Idiom:
    name: str
    sql: str
    #: ``push``: the server runs it whole. ``here``: DMS reads columns and computes.
    #: ``stop``: refused with a reason. A dict says it per engine, ``*`` for the rest.
    where: str | dict[str, str] = PUSH

    def expected(self, kind: str) -> str:
        if isinstance(self.where, str):
            return self.where
        return self.where.get(kind, self.where["*"])


T = "erp.tickets"
_ISO = re.compile(r"\d{4}-\d\d-\d\d(T[\d:.]+([+-][\d:]+)?)?")


def _i(name: str, what: str, where: str | dict[str, str] = PUSH) -> Idiom:
    """A value for each ticket."""
    return Idiom(name, f"SELECT id, {what} AS v FROM {T} ORDER BY id", where)


def _a(name: str, what: str, where: str | dict[str, str] = PUSH, tail: str = "") -> Idiom:
    """One figure over the tickets."""
    return Idiom(name, f"SELECT {what} AS v FROM {T}{tail}", where)


IDIOMS: list[Idiom] = [
    # -- date_diff counts the starts of a unit that lie between
    *(
        _i(f"date_diff {u}", f"date_diff('{u}', opened, closed)")
        for u in ("year", "quarter", "month", "week", "day", "hour", "minute", "second")
    ),
    *(
        _i(f"date_diff {u}", f"date_diff('{u}', opened, closed)")
        for u in ("millisecond", "microsecond", "decade", "century", "isoyear")
    ),
    _i("date_diff day of dates", "date_diff('day', due, paid)"),
    _i("date_diff week of dates", "date_diff('week', due, paid)"),
    _i("date_diff hour of dates", "date_diff('hour', due, paid)"),
    _i("date_diff date to time", "date_diff('hour', due, closed)"),
    _i("date_diff to a literal", "date_diff('day', due, DATE '2024-03-01')"),
    _i("date_diff to a text", "date_diff('day', due, '2024-03-01')"),
    _i("datediff plural unit", "datediff('hours', opened, closed)"),
    _i("date_sub hour", "date_sub('hour', opened, closed)"),
    _i("date_sub month", "date_sub('month', opened, closed)", HERE),
    _a("average hours to close", "AVG(date_diff('hour', opened, closed))"),
    _a("average minutes to close", "ROUND(AVG(date_diff('minute', opened, closed)), 1)"),
    Idiom(
        "average hours by status",
        f"SELECT status, AVG(date_diff('hour', opened, closed)) AS h, COUNT(*) AS n FROM {T} "
        "WHERE closed IS NOT NULL GROUP BY status ORDER BY status",
    ),
    # -- a date less a date, a time less a time
    _i("date minus date", "paid - due"),
    _a("average of date minus date", "AVG(paid - due)"),
    _a("late rows by date minus date", "COUNT(*)", tail=" WHERE paid - due > 30"),
    _i("epoch of a gap", "epoch(closed - opened)"),
    _i("extract epoch of a gap", "EXTRACT(EPOCH FROM (closed - opened))"),
    _i("extract day of a gap", "EXTRACT(DAY FROM (closed - opened))"),
    _i("extract hour of a gap", "EXTRACT(HOUR FROM (closed - opened))"),
    _a("average hours by epoch", "AVG(epoch(closed - opened)) / 3600"),
    _a("average hours by extract", "AVG(EXTRACT(EPOCH FROM (closed - opened)) / 3600.0)"),
    _a("gap over two days", "COUNT(*)", tail=" WHERE closed - opened > INTERVAL 2 DAY"),
    _i("epoch of a time", "epoch(opened)"),
    _a("average of a gap", "epoch(AVG(closed - opened))", HERE),
    # -- adding to a date
    _i("date plus days", "due + 30"),
    _i("date minus days", "due - 30"),
    _i("date plus interval", "due + INTERVAL 1 MONTH"),
    _i("time minus months", "opened - INTERVAL '3 months'"),
    _i("time plus hours", "opened + INTERVAL 36 HOUR"),
    _i("date plus a column of days", "due + INTERVAL (qty) DAY"),
    _i("date plus to_days", "due + to_days(7)"),
    _i("time plus weeks", "opened + INTERVAL 2 WEEK"),
    # -- cutting a date
    *(
        _i(f"date_trunc {u}", f"date_trunc('{u}', opened)")
        for u in ("year", "quarter", "month", "week", "day", "hour", "minute")
    ),
    _i("date_trunc month of a date", "date_trunc('month', due)"),
    Idiom(
        "group by date_trunc month",
        f"SELECT date_trunc('month', opened) AS m, SUM(amount) AS s FROM {T} GROUP BY 1 ORDER BY 1",
    ),
    Idiom(
        "date_trunc equals a date",
        f"SELECT COUNT(*) AS n FROM {T} WHERE date_trunc('month', opened) = DATE '2024-02-01'",
    ),
    _i("last_day", "last_day(due)"),
    *(
        _i(f"part {p}", p)
        for p in (
            *("year(opened)", "month(opened)", "quarter(due)", "day(due)", "hour(opened)"),
            *("minute(opened)", "second(opened)", "dayofweek(due)", "isodow(due)", "week(due)"),
            *("weekofyear(due)", "dayofyear(due)", "isoyear(due)", "yearweek(due)"),
            *("EXTRACT(year FROM due)", "EXTRACT(dow FROM opened)", "date_part('month', due)"),
        )
    ),
    _i("strftime month", "strftime(opened, '%Y-%m')"),
    _i("strftime all", "strftime(opened, '%d/%m/%y %H:%M:%S %j %I %p')"),
    _i("strftime names", "strftime(due, '%a %A %b %B %-d')"),
    _i("strftime iso week", "strftime(due, '%G-W%V')"),
    _i("strftime format first", "strftime('%Y', due)"),
    _i("strftime a code with no equal", "strftime(due, '%U')", HERE),
    _i("dayname", "dayname(due)"),
    _i("monthname", "monthname(due)"),
    _i("cast time to date", "CAST(opened AS DATE)"),
    _i("cast date to text", "CAST(due AS VARCHAR)"),
    Idiom(
        "group by strftime",
        f"SELECT strftime(opened, '%Y-%m') AS m, COUNT(*) AS n FROM {T} GROUP BY m ORDER BY m",
    ),
    # -- date ranges
    _a("date range", "COUNT(*)", tail=" WHERE opened >= '2024-01-01' AND opened < '2024-03-01'"),
    _a("date between", "COUNT(*)", tail=" WHERE due BETWEEN '2024-01-31' AND '2024-02-29'"),
    _a("time between", "COUNT(*)", tail=" WHERE opened BETWEEN '2024-01-31' AND '2024-02-29'"),
    _a("date against time", "COUNT(*)", tail=" WHERE due < closed"),
    _a("date in a list", "COUNT(*)", tail=" WHERE due IN ('2024-02-29', DATE '2024-01-31')"),
    # -- whole numbers and division
    _i("integer division", "qty // 7"),
    _i("integer division below zero", "(qty - 20) // 7"),
    _i("integer division by zero", "qty // (qty - qty)"),
    _i("remainder", "(qty - 20) % 7"),
    _i("division of whole numbers", "qty / 7"),
    _i("division then times 100", "ROUND(qty / 7 * 100, 2)"),
    _a("ratio of sums", "SUM(amount) / SUM(qty)"),
    _a("sum over count", "SUM(amount) / COUNT(*)"),
    _a("percent of rows", "100.0 * SUM(CASE WHEN status = 'Paid' THEN 1 ELSE 0 END) / COUNT(*)"),
    _i("division by nullif", "amount / NULLIF(zero, 0)"),
    _i("division by zero", "amount / zero", STOP),
    _a("average of whole numbers", "AVG(qty)"),
    _a("average of amounts", "ROUND(AVG(amount), 2)"),
    Idiom(
        "rounded averages by group",
        f"SELECT qty % 5 AS g, ROUND(AVG(amount), 2) AS a, ROUND(AVG(qty)) AS q, "
        f"ROUND(AVG(half), 1) AS h FROM {T} GROUP BY 1 ORDER BY 1",
    ),
    _i("round a double", "ROUND(score, 1)"),
    _i("round a double tie", "ROUND(half)"),
    _i("round an amount", "ROUND(amount, 1)"),
    _i("round to hundreds", "ROUND(amount, -2)"),
    _i("round an expression", "ROUND(amount * 1.0825, 2)"),
    _i("floor ceil abs", "FLOOR(amount) + CEIL(amount) + ABS(amount - 100)"),
    _i("cast an amount to integer", "CAST(amount AS INTEGER)"),
    _i("cast a double to integer", "CAST(half AS BIGINT)"),
    _i("cast to decimal", "CAST(amount AS DECIMAL(18,1))"),
    _i("cast a double to decimal", "CAST(score AS DECIMAL(18,2))"),
    _i("cast a number to text", "CAST(qty AS VARCHAR)"),
    _i("product of decimals", "amount * price"),
    _a("sum of products", "SUM(qty * price)"),
    _i("power", "POWER(qty, 2)"),
    _i("greatest leaves NULL out", "GREATEST(qty, zero, 10)"),
    _i("least of dates", "LEAST(due, paid)"),
    # -- aggregates
    Idiom(
        "plain aggregates",
        f"SELECT COUNT(*) AS n, COUNT(closed) AS c, SUM(amount) AS s, AVG(score) AS a, "
        f"MIN(due) AS lo, MAX(opened) AS hi, SUM(qty) AS q FROM {T}",
    ),
    _a("count distinct", "COUNT(DISTINCT customer_id)"),
    _a("count distinct text", "COUNT(DISTINCT status)"),
    _a("sum distinct", "SUM(DISTINCT qty)"),
    _a("filter on a sum", "SUM(amount) FILTER (WHERE status = 'Paid')"),
    _a("filter on a count", "COUNT(*) FILTER (WHERE closed IS NULL)"),
    _a("filter on an average", "AVG(qty) FILTER (WHERE qty > 10)"),
    _a("count_if", "COUNT_IF(amount > 100)"),
    _a("standard deviation", "ROUND(STDDEV(amount), 4)"),
    _a("variance of one row", "VARIANCE(amount)", tail=" WHERE id = 1"),
    _a("sum of nothing", "SUM(amount)", tail=" WHERE id < 0"),
    _a("median", "MEDIAN(qty)", MIDDLE),
    _a("median with a filter", "MEDIAN(score)", MIDDLE, tail=" WHERE opened >= '2024-01-01'"),
    _a("quantile_cont", "quantile_cont(score, 0.9)", MIDDLE),
    _a("arg_max", "arg_max(id, amount * 1000 + id)", HERE),
    Idiom(
        "median by group",
        f"SELECT customer_id, MEDIAN(date_diff('hour', opened, closed)) AS m FROM {T} "
        "GROUP BY customer_id ORDER BY customer_id",
        MIDDLE,
    ),
    _a("bool_and", "bool_and(amount > -5)", HERE),
    # -- text
    _a("text equals", "COUNT(*)", tail=" WHERE status = 'Paid'"),
    _a("text differs", "COUNT(*)", tail=" WHERE status <> 'Paid'"),
    _a("text in", "COUNT(*)", tail=" WHERE status IN ('Paid', 'open')"),
    _a("text not in", "COUNT(*)", tail=" WHERE status NOT IN ('Paid', 'open')"),
    _a("text like", "COUNT(*)", tail=" WHERE city LIKE 'Joh%'"),
    _a("text like whole", "COUNT(*)", tail=" WHERE status LIKE 'Paid'"),
    _a("text like brackets", "COUNT(*)", tail=" WHERE city LIKE '%[KL]%'"),
    _a("text ilike", "COUNT(*)", tail=" WHERE city ILIKE '%johor%'"),
    _a("text not like", "COUNT(*)", tail=" WHERE city NOT LIKE '%a%'"),
    _a("lower equals", "COUNT(*)", tail=" WHERE LOWER(status) = 'paid'"),
    _a("lower trim equals", "COUNT(*)", tail=" WHERE LOWER(TRIM(status)) = 'paid'"),
    _a("upper in", "COUNT(*)", tail=" WHERE UPPER(status) IN ('PAID', 'OPEN')"),
    _a("lower accents", "COUNT(*)", tail=" WHERE LOWER(city) = 'são paulo'"),
    _a("text order", "COUNT(*)", tail=" WHERE status > 'Paid'"),
    _a("char column equals", "COUNT(*)", tail=" WHERE code = 'AB'"),
    Idiom("text groups", f"SELECT status, COUNT(*) AS n FROM {T} GROUP BY status ORDER BY status"),
    Idiom("text groups by all", f"SELECT city, SUM(qty) AS n FROM {T} GROUP BY ALL ORDER BY city"),
    Idiom("text distinct", f"SELECT DISTINCT status FROM {T} ORDER BY status"),
    Idiom("text least and most", f"SELECT MIN(city) AS a, MAX(city) AS b FROM {T}"),
    Idiom("text sorted", f"SELECT id, city FROM {T} ORDER BY city DESC, id"),
    Idiom(
        "text lower groups",
        f"SELECT LOWER(TRIM(status)) AS s, COUNT(*) AS n FROM {T} GROUP BY 1 ORDER BY 1",
        HERE,
    ),
    _i("text length", "LENGTH(city)"),
    _i("text parts", "LEFT(city, 3) || '-' || SUBSTR(city, 2, 4) || RIGHT(city, 2)"),
    _i("text trim", "TRIM(status)", {"*": PUSH}),
    _i("text replace", "REPLACE(city, 'a', 'x')"),
    _i("text concat skips NULL", "CONCAT(status, '/', city)"),
    _i("text joined is NULL", "status || '/' || city"),
    _i("text number joined", "'T' || qty"),
    _i("text starts with", "starts_with(city, 'Joh')"),
    _i("text contains", "contains(city, 'aul')"),
    _i("text coalesce", "COALESCE(status, 'none')"),
    _i("text nullif", "NULLIF(status, 'Paid')"),
    _i("text case", "CASE status WHEN 'Paid' THEN 'done' WHEN 'paid' THEN 'low' ELSE city END"),
    _i("text quote and backslash", "REPLACE(city, 'Joh', 'O''Neil\\x')"),
    _i("text split", "split_part(city, ' ', 1)", HERE),
    _a("text regular expression", "COUNT(*)", HERE, tail=" WHERE regexp_matches(city, '^J')"),
    _i("text to a number", "TRY_CAST(code AS INTEGER)", HERE),
    # -- NULLs, true and false
    _i("is null", "closed IS NULL"),
    _i("comparison as a value", "amount > 100"),
    _i("is distinct from", "due IS DISTINCT FROM paid"),
    _i("coalesce of numbers", "COALESCE(zero, qty, 0)"),
    _i("coalesce of dates", "COALESCE(paid, due)"),
    _a("a flag as a condition", "COUNT(*)", tail=" WHERE flag"),
    _a("not a flag", "COUNT(*)", tail=" WHERE NOT flag"),
    _a("a flag is true", "COUNT(*)", tail=" WHERE flag = true"),
    _a("sum of a condition", "SUM(CASE WHEN flag THEN 1 ELSE 0 END)"),
    Idiom("nulls last", f"SELECT id, paid FROM {T} ORDER BY paid, id"),
    Idiom("nulls last going down", f"SELECT id, paid FROM {T} ORDER BY paid DESC, id LIMIT 60"),
    Idiom("nulls first", f"SELECT id, paid FROM {T} ORDER BY paid NULLS FIRST, id LIMIT 9"),
    # -- shapes
    Idiom("limit and offset", f"SELECT id FROM {T} ORDER BY id LIMIT 5 OFFSET 7"),
    Idiom("limit ties by name", f"SELECT id, amount FROM {T} ORDER BY amount DESC, id LIMIT 5"),
    Idiom(
        "having",
        f"SELECT customer_id, SUM(amount) AS s FROM {T} GROUP BY customer_id "
        "HAVING SUM(amount) > 500 ORDER BY s DESC, customer_id",
    ),
    Idiom(
        "alias hides a column",
        f"SELECT customer_id, SUM(amount) AS amount FROM {T} GROUP BY customer_id "
        "ORDER BY amount DESC, customer_id",
    ),
    Idiom(
        "join",
        f"SELECT c.region, SUM(t.amount) AS s FROM {T} t JOIN erp.customers c "
        "ON t.customer_id = c.id GROUP BY c.region ORDER BY c.region",
    ),
    Idiom(
        "left join, no match",
        f"SELECT COUNT(*) AS n FROM {T} t LEFT JOIN erp.customers c ON t.customer_id = c.id "
        "WHERE c.id IS NULL",
    ),
    Idiom(
        "left join, no match, median",
        f"SELECT MEDIAN(t.qty) AS n FROM {T} t LEFT JOIN erp.customers c "
        "ON t.customer_id = c.id WHERE c.id IS NULL",
        MIDDLE,
    ),
    Idiom(
        "common table expression",
        f"WITH d AS (SELECT status, date_diff('day', opened, closed) AS days FROM {T}) "
        "SELECT status, MAX(days) AS m, AVG(days) AS a FROM d GROUP BY status ORDER BY status",
    ),
    Idiom(
        "median over a subquery",
        f"SELECT MEDIAN(h) AS v FROM (SELECT date_diff('hour', opened, closed) AS h FROM {T}) q",
        MIDDLE,
    ),
    Idiom(
        "row_number",
        "SELECT id, rn FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY customer_id "
        f"ORDER BY paid DESC, id) AS rn FROM {T}) q WHERE rn <= 2 ORDER BY id",
    ),
    Idiom(
        "qualify",
        f"SELECT id, customer_id, amount FROM {T} QUALIFY ROW_NUMBER() OVER "
        "(PARTITION BY customer_id ORDER BY amount DESC, id) = 1 ORDER BY id",
    ),
    Idiom(
        "running total",
        f"SELECT id, SUM(amount) OVER (ORDER BY id) AS s, LAG(qty) OVER (ORDER BY id) AS p "
        f"FROM {T} ORDER BY id",
    ),
    Idiom(
        "share of the total",
        f"SELECT customer_id, SUM(amount) / SUM(SUM(amount)) OVER () AS s FROM {T} "
        "GROUP BY customer_id ORDER BY customer_id",
    ),
    Idiom(
        "in a subquery",
        f"SELECT COUNT(*) AS n FROM {T} WHERE status IN (SELECT status FROM {T} WHERE id < 4)",
    ),
    Idiom(
        "above the average",
        f"SELECT COUNT(*) AS n FROM {T} WHERE amount > (SELECT AVG(amount) FROM {T})",
    ),
    Idiom(
        "union",
        f"SELECT status AS s FROM {T} UNION SELECT city FROM {T} ORDER BY s",
    ),
    Idiom(
        "union all",
        f"SELECT id AS k, status AS s FROM {T} WHERE id < 5 "
        f"UNION ALL SELECT id, city FROM {T} WHERE id < 5 ORDER BY k, s",
    ),
    Idiom("star", f"SELECT * FROM {T} WHERE id <= 3 ORDER BY id"),
]


# ---------------------------------------------------------------- types of one server
def _e(name: str, what: str, where: str = PUSH) -> Idiom:
    return Idiom(name, f"SELECT id, {what} AS v FROM erp.extras ORDER BY id", where)


#: Per server: the columns of ``extras`` (name, server type, DuckDB type), its rows as the
#: server takes them, the DuckDB rows, and the idioms over them.
EXTRAS: dict[str, tuple[list[tuple[str, str, str]], list[tuple[Any, ...]], list[Idiom]]] = {
    "postgresql": (
        [
            ("id", "integer PRIMARY KEY", "BIGINT"),
            ("began", "timestamptz", "TIMESTAMPTZ"),
            ("ended", "timestamptz", "TIMESTAMPTZ"),
            ("mood", "mood", "VARCHAR"),
            ("ref", "uuid", "VARCHAR"),
            ("small", "smallint", "BIGINT"),
        ],
        [
            (1, "2024-01-31 16:30:00+00", "2024-02-01 02:10:00+00", "Good", str(UUID(int=7)), 9),
            (2, "2024-02-29 15:59:59.5+00", "2024-02-29 16:00:00+00", "bad", str(UUID(int=8)), -9),
            (3, "2024-03-01 00:00:00+08", None, None, None, None),
            (4, "2023-12-31 23:59:59+08", "2023-12-01 00:00:00+08", "Good", str(UUID(int=7)), 5),
        ],
        [
            _e("zoned date_trunc day", "date_trunc('day', began)"),
            _e("zoned month", "month(began)"),
            _e("zoned strftime", "strftime(began, '%Y-%m-%d %H')"),
            _e("zoned cast to date", "CAST(began AS DATE)"),
            _e("zoned date_diff hour", "date_diff('hour', began, ended)"),
            _e("zoned date_diff day", "date_diff('day', began, ended)"),
            _e("zoned gap", "epoch(ended - began)"),
            _e("zoned epoch", "epoch(began)"),
            Idiom(
                "zoned range",
                "SELECT COUNT(*) AS n FROM erp.extras "
                "WHERE began >= '2024-02-01' AND began < TIMESTAMPTZ '2024-03-01'",
                HERE,
            ),
            Idiom(
                "zoned text range",
                "SELECT COUNT(*) AS n FROM erp.extras WHERE began >= '2024-02-01'",
            ),
            Idiom(
                "zoned median",
                "SELECT date_trunc('month', began) AS m, "
                "MEDIAN(date_diff('minute', began, ended)) AS v "
                "FROM erp.extras GROUP BY 1 ORDER BY 1",
                MIDDLE,
            ),
            Idiom(
                "enum label",
                "SELECT mood, COUNT(*) AS n FROM erp.extras WHERE mood <> 'good' "
                "GROUP BY mood ORDER BY mood",
            ),
            Idiom(
                "uuid equals a text",
                f"SELECT COUNT(*) AS n FROM erp.extras WHERE ref = '{UUID(int=7)}'",
            ),
            _e("smallint product", "small * 30000"),
        ],
    ),
    "mysql": (
        [
            ("id", "INT PRIMARY KEY", "BIGINT"),
            ("y", "YEAR", "BIGINT"),
            ("a", "INT UNSIGNED", "BIGINT"),
            ("b", "INT UNSIGNED", "BIGINT"),
            ("mood", "ENUM('Good','bad')", "VARCHAR"),
            ("latin", "VARCHAR(20) CHARACTER SET latin1 COLLATE latin1_swedish_ci", "VARCHAR"),
            ("other", "VARCHAR(20) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci", "VARCHAR"),
            ("began", "TIMESTAMP NULL", "TIMESTAMP"),
        ],
        [
            (1, 2026, 1, 2, "Good", "Süd", "süd", "2024-02-29 23:59:59"),
            (2, 1999, 9, 2, "bad", "Nord", "Nord", "2024-03-01 00:00:00"),
            (3, None, None, 5, None, None, "x", None),
            (4, 2000, 0, 4000000000, "Good", "sud", "SÜD", "2023-01-01 05:00:00"),
        ],
        [
            _e("unsigned minus", "a - b"),
            Idiom("year equals", "SELECT COUNT(*) AS n FROM erp.extras WHERE y = 26"),
            _e("year minus", "2026 - y"),
            Idiom(
                "enum label",
                "SELECT mood, COUNT(*) AS n FROM erp.extras GROUP BY mood ORDER BY mood",
            ),
            _e("two collations", "latin = other"),
            _e("two collations joined", "latin || other"),
            _e("timestamp hour", "hour(began)"),
            _e("timestamp gap", "date_diff('day', began, TIMESTAMP '2024-03-02 00:00:00')"),
            Idiom(
                "join across collations",
                "SELECT COUNT(*) AS n FROM erp.extras p WHERE EXISTS "
                "(SELECT 1 FROM erp.extras q WHERE q.latin = p.other)",
            ),
        ],
    ),
    "sqlserver": (
        [
            ("id", "int NOT NULL PRIMARY KEY", "BIGINT"),
            ("began", "datetime", "TIMESTAMP"),
            ("ended", "datetime", "TIMESTAMP"),
            ("cost", "money", "DECIMAL(19,4)"),
            ("wide", "nchar(8)", "VARCHAR"),
            ("plain", "varchar(20)", "VARCHAR"),
            ("tiny", "tinyint", "BIGINT"),
        ],
        [
            (1, "2024-02-29T23:59:59.997", "2024-03-01T00:00:00", "10.0001", "ab", "Süd", 200),
            (2, "2024-01-01T00:00:00.003", "2024-01-01T00:00:00.010", "3.3333", "AB", "süd ", 100),
            (3, None, "2024-01-01T00:00:00", None, None, None, None),
            (4, "2023-12-31T12:00:00", "2023-12-01T11:59:59", "-0.0050", "槟城", "Nord", 7),
        ],
        [
            _e("datetime gap", "epoch(ended - began)"),
            _e("datetime hours", "date_diff('hour', began, ended)"),
            _e("datetime milliseconds", "date_diff('millisecond', began, ended)"),
            _e("money product", "cost * 1.5"),
            _e("money ratio", "cost / 3"),
            _e("tinyint product", "tiny * tiny"),
            _e("tinyint average", "tiny / 7"),
            Idiom("padded equals", "SELECT COUNT(*) AS n FROM erp.extras WHERE wide = 'ab'"),
            Idiom("varchar equals", "SELECT COUNT(*) AS n FROM erp.extras WHERE plain = 'süd '"),
            _e("average of a small number", "CAST(cost AS DECIMAL(18,2))"),
        ],
    ),
}


# ---------------------------------------------------------------- the rows
COLUMNS: list[tuple[str, str, str, str, str]] = [
    # name, DuckDB, PostgreSQL, MySQL, SQL Server
    ("id", "BIGINT", "integer", "INT", "int"),
    ("customer_id", "BIGINT", "integer", "INT", "int"),
    ("opened", "TIMESTAMP", "timestamp", "DATETIME(6)", "datetime2(6)"),
    ("closed", "TIMESTAMP", "timestamp", "DATETIME(6)", "datetime2(6)"),
    ("due", "DATE", "date", "DATE", "date"),
    ("paid", "DATE", "date", "DATE", "date"),
    ("amount", "DECIMAL(12,2)", "numeric(12,2)", "DECIMAL(12,2)", "decimal(12,2)"),
    ("price", "DECIMAL(10,4)", "numeric(10,4)", "DECIMAL(10,4)", "decimal(10,4)"),
    ("qty", "BIGINT", "integer", "INT", "int"),
    ("zero", "BIGINT", "integer", "INT", "int"),
    ("score", "DOUBLE", "double precision", "DOUBLE", "float"),
    ("half", "DOUBLE", "double precision", "DOUBLE", "float"),
    ("status", "VARCHAR", "text", "VARCHAR(40)", "nvarchar(40)"),
    ("city", "VARCHAR", "text", "VARCHAR(60)", "nvarchar(60)"),
    ("code", "VARCHAR", "char(4)", "CHAR(4)", "char(4)"),
    ("flag", "BOOLEAN", "boolean", "TINYINT(1)", "bit"),
]
CUSTOMERS = [(1, "North"), (2, "north"), (3, "Süd"), (4, None), (5, "Süd ")]
_AT = {"duckdb": 1, "postgresql": 2, "mysql": 3, "sqlserver": 4}


def rows() -> list[tuple[Any, ...]]:
    pick = random.Random(20261225)
    spans = [
        ("2024-01-31 23:59:59.999999", "2024-02-01 00:00:00"),
        ("2024-02-29 00:00:00", "2024-02-29 00:59:59.5"),
        ("2024-02-28 23:30:00", "2024-03-01 00:15:00"),
        ("2024-03-31 10:00:00.250", "2024-02-29 09:59:59.750"),
        ("2023-12-31 22:10:00", "2024-01-01 01:05:00"),
        ("2024-12-29 12:00:00", "2024-12-30 12:00:00"),
        ("2020-02-29 08:00:00", "2021-02-28 08:00:00"),
        ("2024-01-07 23:00:00", "2024-01-08 01:00:00"),
        ("1969-12-31 22:30:00", "1970-01-01 01:30:00"),
        ("1960-05-05 05:05:05.5", "1960-05-04 23:59:59"),
        ("1999-12-31 23:59:59", "2001-01-01 00:00:01"),
        ("2024-02-10 00:00:00", "2024-02-12 00:00:00.000001"),
        ("2024-02-10 00:00:00", None),
        (None, "2024-02-10 00:00:00"),
        (None, None),
    ]
    status = ["Paid", "paid", "PAID ", "open", "Open", "Paid", None, "", "Pàid", " Paid", "Ｐaid"]
    city = [
        *("Johor Bahru", "JOHOR", "johor", "São Paulo", "Sao Paulo", "Köln", "KOLN", None),
        *("Kuala Lumpur [KL]", "槟城", "", "a", "a ", "A", "Zug", "O'Neil\\Town", "SÃO PAULO"),
    ]
    amounts = [Decimal(x) for x in ("0.01", "0.02", "10.05", "99.99", "100.00", "2.67", "-3.35")]
    out: list[tuple[Any, ...]] = []
    for n in range(1, 91):
        if n <= len(spans):
            a, b = (datetime.fromisoformat(t) if t else None for t in spans[n - 1])
        else:
            a = datetime(2023, 11, 1) + timedelta(seconds=pick.randrange(0, 20_000_000))
            b = a + timedelta(microseconds=pick.randrange(-(10**11), 4 * 10**12))
            if n % 9 == 0:
                b = None
        due = date(2024, 1, 31) + timedelta(days=pick.randrange(-60, 90))
        if n in {2, 9}:
            due = date(2024, 2, 29)
        paid = due + timedelta(days=pick.randrange(-40, 80)) if n % 4 else None
        amount = pick.choice(amounts) if n % 3 else Decimal(pick.randrange(-500, 90_000)) / 100
        out.append(
            (
                n,
                pick.randrange(1, 8),
                a,
                b,
                None if n == 17 else due,
                paid,
                None if n == 23 else amount,
                Decimal(pick.randrange(1, 90_000)) / 10_000,
                None if n == 31 else pick.randrange(0, 60),
                pick.choice([0, 0, 3, None]) if n > 1 else 0,
                None if n == 5 else round(pick.uniform(-50, 500), 3),
                pick.randrange(-9, 9) + 0.5,
                status[n % len(status)],
                city[n % len(city)],
                pick.choice(["AB", "ABCD", "ab", "12", None, "7"]),
                pick.choice([True, False, None]),
            )
        )
    return out


# ---------------------------------------------------------------- the two sides
@dataclass
class Bench:
    kind: str
    admin: dict[str, Any]
    database: str
    duck: Any
    catalog: dict[str, Any]


def connect(kind: str, admin: dict[str, Any], database: str) -> Any:
    if kind == "mysql":
        import pymysql

        return pymysql.connect(**{**admin, "database": database}, autocommit=True)
    if kind == "postgresql":
        import psycopg

        return psycopg.connect(**admin, dbname=database, autocommit=True)
    import pyodbc

    return pyodbc.connect(
        "DRIVER={ODBC Driver 18 for SQL Server};"
        f"SERVER={admin['host']},{admin['port']};DATABASE={database};UID={admin['user']};"
        f"PWD={{{admin['password']}}};Encrypt=yes;TrustServerCertificate=yes;",
        autocommit=True,
    )


def load(cur: Any, kind: str) -> None:
    at = _AT[kind]
    mark = "?" if kind in {"duckdb", "sqlserver"} else "%s"
    columns = ", ".join(f"{c[0]} {c[at]}{' PRIMARY KEY' if c[0] == 'id' else ''}" for c in COLUMNS)
    cur.execute(f"CREATE TABLE tickets ({columns.replace('INT PRIMARY', 'INT NOT NULL PRIMARY')})")
    text = {"mysql": "VARCHAR(40)", "sqlserver": "nvarchar(40)"}.get(kind, "text")
    cur.execute(f"CREATE TABLE customers (id INT NOT NULL PRIMARY KEY, region {text})")
    cur.executemany(f"INSERT INTO tickets VALUES ({', '.join([mark] * len(COLUMNS))})", rows())
    cur.executemany(f"INSERT INTO customers VALUES ({mark}, {mark})", CUSTOMERS)


def load_extras(cur: Any, kind: str, side: str) -> None:
    columns, made, _idioms = EXTRAS[kind]
    if side == "postgresql":
        cur.execute("CREATE TYPE mood AS ENUM ('Good', 'bad')")
    at = 2 if side == "duckdb" else 1
    cur.execute(f"CREATE TABLE extras ({', '.join(f'{c[0]} {c[at]}' for c in columns)})")
    mark = "?" if side in {"duckdb", "sqlserver"} else "%s"
    cur.executemany(f"INSERT INTO extras VALUES ({', '.join([mark] * len(columns))})", made)


def admin_of(kind: str) -> dict[str, Any] | None:
    raw = os.environ.get(ENV[kind], "").strip()
    return dict(json.loads(raw)) if raw else None


@contextmanager
def bench(kind: str, admin: dict[str, Any]) -> Iterator[Bench]:
    from dms_core.people_map import InplaceSourceConfig, space_map_store
    from dms_executor.inplace_query import build_space_catalog, reset_inplace_cache

    database = f"dms_same_{uuid4().hex[:8]}"
    home = {"mysql": "mysql", "postgresql": "postgres", "sqlserver": "master"}[kind]
    root = connect(kind, admin, home)
    # The servers' own default collations: MySQL and SQL Server fold case, as customers have.
    root.cursor().execute(
        f"CREATE DATABASE {database}" + (" CHARACTER SET utf8mb4" if kind == "mysql" else "")
    )
    try:
        con = connect(kind, admin, database)
        load(con.cursor(), kind)
        load_extras(con.cursor(), kind, kind)
        if kind == "postgresql":  # as a company there would have set it
            con.execute(f"ALTER DATABASE {database} SET TimeZone = 'Asia/Kuala_Lumpur'")
        con.close()
        duck = duckdb.connect(":memory:")
        duck.execute("CREATE SCHEMA erp")
        duck.execute("USE erp")
        # The meaning, without the optimizer: DuckDB 1.5.6 makes date_trunc('quarter', x) <> d
        # true where x is NULL, by rewriting it.
        duck.execute("PRAGMA disable_optimizer")
        duck.execute("SET TimeZone = 'Asia/Kuala_Lumpur'")
        load(duck, "duckdb")
        if kind == "mysql":  # no true and false there: a flag is 0 or 1
            duck.execute("ALTER TABLE tickets ALTER flag TYPE BIGINT")
        load_extras(duck, kind, "duckdb")
        space = f"sp_same_{kind}_{uuid4().hex[:6]}"
        store = space_map_store()
        store.upsert_person(
            space_id=space, person_id=PERSON, name="Lead", job_role="Lead", team="QA", location="HQ"
        )
        store.register_inplace_source(
            InplaceSourceConfig(
                source_id=f"src_{space}",
                space_id=space,
                alias="erp",
                name="Company books",
                kind=kind,
                host=str(admin["host"]),
                port=int(admin["port"]),
                database=database,
                user=str(admin["user"]),
                password=str(admin["password"]),
            ),
            owner_person_id=PERSON,
            query_person_ids=[PERSON],
            location="HQ",
        )
        reset_inplace_cache()
        catalog = build_space_catalog(
            space_id=space, warehouse=None, lake_grantable=set(), caller_person_id=PERSON
        )
        assert catalog["tables"], catalog["offline"]
        yield Bench(kind, admin, database, duck, catalog)
        duck.close()
    finally:
        cur = root.cursor()
        if kind == "sqlserver":
            cur.execute(f"ALTER DATABASE {database} SET SINGLE_USER WITH ROLLBACK IMMEDIATE")
        cur.execute(f"DROP DATABASE {database}" + (" WITH (FORCE)" if kind == "postgresql" else ""))
        root.close()


@dataclass(frozen=True)
class Verdict:
    idiom: Idiom
    #: ``right``, ``close``, ``wrong`` or ``error``.
    status: str
    #: ``push``, ``here`` or ``stop``: what DMS did.
    did: str
    detail: str = ""


def _same(got: Any, want: Any) -> str:
    """``right``, ``close`` (the same value in another form or with fewer digits), ``wrong``."""
    if got is None or want is None:
        return "right" if got is want else "wrong"
    if isinstance(want, bool) or isinstance(got, bool):
        return "right" if got is want else "close" if got == want else "wrong"
    if isinstance(want, (int, float)):
        form = "right"
        if isinstance(got, str):
            form = "close"
        try:
            near = float(got)
        except ValueError:
            return "wrong"
        if abs(near - float(want)) <= 1e-9 * max(1.0, abs(float(want))):
            return form
        places = max(0, -int(Decimal(str(got)).as_tuple().exponent))
        return "close" if places >= 3 and round(float(want), places) == near else "wrong"
    if got == want:
        return "right"
    if isinstance(got, str) and isinstance(want, str) and _ISO.fullmatch(want):
        plain = [re.sub(r"T00:00:00$", "", t.replace(" ", "T")[:19]) for t in (got, want)]
        return "close" if plain[0] == plain[1] else "wrong"
    return "wrong"


def compare(at: Bench, idiom: Idiom) -> Verdict:
    from dms_executor.inplace_query import InplaceQueryError, execute_space_sql
    from dms_executor.source_land import json_cell

    want = [tuple(json_cell(v) for v in r) for r in at.duck.execute(idiom.sql).fetchall()]
    try:
        res = execute_space_sql(idiom.sql, at.catalog)
    except InplaceQueryError as exc:
        stopped = exc.code == "divides_by_zero"
        expected = idiom.expected(at.kind) == STOP
        return Verdict(idiom, "right" if stopped and expected else "error", STOP, str(exc)[:300])
    except Exception as exc:  # noqa: BLE001 - whatever the server says is the finding
        return Verdict(idiom, "error", PUSH, f"{type(exc).__name__}: {str(exc)[:300]}")
    first = res.pushed_queries[0].pushed_sql
    whole = len(res.pushed_queries) == 1 and res.pushed_queries[0].row_count == len(res.rows)
    did = PUSH if whole and not _computed_here(res) else HERE
    got = [tuple(r.values()) for r in res.rows]
    pairs = zip(got, want, strict=False)
    if idiom.expected(at.kind) == STOP:
        return Verdict(idiom, "wrong", did, f"answered {got[:2]} | {first}")
    if "ORDER BY" not in idiom.sql:
        pairs = zip(sorted(got, key=repr), sorted(want, key=repr), strict=False)
    if len(got) != len(want):
        return Verdict(idiom, "wrong", did, f"{len(got)} rows, not {len(want)} | {first}")
    close = ""
    for g, w in pairs:
        found = {_same(a, b) for a, b in zip(g, w, strict=True)}
        if "wrong" in found:
            return Verdict(idiom, "wrong", did, f"got {g}, DuckDB {w} | {first}")
        if "close" in found and not close:
            close = f"got {g}, DuckDB {w} | {first}"
    return Verdict(idiom, "close" if close else "right", did, close or first)


def _computed_here(res: Any) -> bool:
    """DMS read plain columns and worked the rest out itself."""
    return bool(getattr(res, "computed_here", ""))


def main(argv: list[str]) -> int:
    kind = argv[0]
    admin = admin_of(kind)
    if admin is None:
        print(f"{ENV[kind]} is not set")
        return 2
    with bench(kind, admin) as at:
        found = [compare(at, i) for i in [*IDIOMS, *EXTRAS[kind][2]]]
    states = ("right", "close", "wrong", "error")
    count = {s: sum(v.status == s for v in found) for s in states}
    moved = [v for v in found if v.status == "right" and v.did != v.idiom.expected(kind)]
    for v in found:
        if v.status != "right" or v in moved or "-v" in argv:
            print(f"{v.status:5} {v.did:4} {v.idiom.name}: {v.detail[:420]}")
    print(f"same meaning on {kind}: {len(found)} idioms, " + json.dumps(count))
    if moved and "--report" not in argv:
        print(f"{len(moved)} right, but not where the corpus says they run")
    failed = count["right"] != len(found) or bool(moved)
    return 1 if failed and "--report" not in argv else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
