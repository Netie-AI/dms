"""A DB-API double that answers like a MySQL server, for DMS_MYSQL_DIALECT tests.

Each statement is read as MySQL (sqlglot), translated to DuckDB, and run on an
in-memory DuckDB that holds the fixture tables in a schema named after the
MySQL database. So MySQL semantics hold where the tests need them: a
double-quoted token is a text value, and ``DATE_FORMAT`` and backticks work.

Forms that a real MySQL server refuses (``::``, ``ILIKE``, ``QUALIFY``,
``strftime``, ``date_trunc``, ``FILTER (WHERE``) raise error 1064 here too.

The session read-only switch is modelled: ``SET SESSION TRANSACTION READ ONLY``
sets it, ``@@SESSION.transaction_read_only`` reports it, and a write while it is
set raises error 1792. ``ignore_read_only`` models a proxy that accepts the SET
and drops it; ``refuse_read_only`` models one that errors on it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import duckdb
import sqlglot
from sqlglot import exp


class FakeMySQLError(Exception):
    """Shaped like pymysql's errors: ``args[0]`` is the MySQL errno."""


_NOT_MYSQL = re.compile(
    r"::|\bILIKE\b|\bQUALIFY\b|\bSTRFTIME\s*\(|\bDATE_TRUNC\s*\(|\bFILTER\s*\(\s*WHERE\b",
    re.IGNORECASE,
)
_WRITE = re.compile(r"^\s*(INSERT|UPDATE|DELETE|REPLACE|CREATE|DROP|ALTER|TRUNCATE)\b", re.I)


def _as_duckdb(text: str) -> str:
    """DuckDB compares text by its bytes already, so a binary collation is dropped."""
    def plain(node: exp.Expression) -> exp.Expression:
        while isinstance(node, exp.Collate) or (
            isinstance(node, exp.Cast) and isinstance(node.args["to"], exp.CharacterSet)
        ):
            node = node.this
        return node

    tree = sqlglot.parse_one(text, read="mysql").transform(plain)
    return tree.sql(dialect="duckdb")


@dataclass
class FakeMySQLServer:
    """One MySQL database (``database``) with fixture tables ``{name: (ddl_columns, rows)}``."""

    database: str
    tables: dict[str, tuple[str, list[tuple[Any, ...]]]]
    ignore_read_only: bool = False
    refuse_read_only: bool = False
    statements: list[str] = field(default_factory=list)
    sessions: list[_Conn] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._duck = duckdb.connect(":memory:")
        self._duck.execute(f'CREATE SCHEMA "{self.database}"')
        for name, (ddl, rows) in self.tables.items():
            self._duck.execute(f'CREATE TABLE "{self.database}"."{name}" ({ddl})')
            if rows:
                marks = ", ".join("?" for _ in rows[0])
                self._duck.executemany(
                    f'INSERT INTO "{self.database}"."{name}" VALUES ({marks})', rows
                )

    def open_connection(self) -> _Conn:
        con = _Conn(self)
        self.sessions.append(con)
        return con

    def data_statements(self) -> list[str]:
        """Statements that read fixture rows (not the session or catalog ones)."""
        return [
            s
            for s in self.statements
            if "INFORMATION_SCHEMA" not in s.upper()
            and "@@" not in s
            and not s.upper().startswith(("SET ", "START ", "SELECT VERSION()"))
            and not s.upper().endswith(" LIMIT 200")  # the sample read (SAMPLE_ROWS)
        ]

    def duck(self, sql: str) -> list[tuple[Any, ...]]:
        """Ground truth: run DuckDB SQL on the same rows, outside the double."""
        return [tuple(r) for r in self._duck.execute(sql).fetchall()]


class _Cursor:
    def __init__(self, con: _Conn) -> None:
        self._con = con
        self._rows: list[tuple[Any, ...]] = []
        self.description: list[tuple[Any, ...]] | None = None

    def execute(self, sql: str, params: Any = None) -> int:
        server = self._con.server
        text = str(sql)
        server.statements.append(text)
        up = " ".join(text.upper().split())
        self._rows, self.description = [], None
        if up == "SET SESSION TRANSACTION READ ONLY":
            if server.refuse_read_only:
                raise FakeMySQLError(1227, "Access denied; you need the SUPER privilege")
            if not server.ignore_read_only:
                self._con.read_only = True
            return 0
        if up.startswith("START TRANSACTION") or up.startswith("SET SESSION SQL_MODE"):
            return 0
        if up == "SELECT VERSION()":
            self._rows, self.description = [("8.0.36",)], [("VERSION()",)]
            return 1
        if up.startswith("SELECT @@SESSION.TRANSACTION_READ_ONLY") or up.startswith(
            "SELECT @@SESSION.TX_READ_ONLY"
        ):
            self._rows = [(1 if self._con.read_only else 0,)]
            self.description = [("@@SESSION.transaction_read_only",)]
            return 1
        if _WRITE.match(text):
            if self._con.read_only:
                raise FakeMySQLError(1792, "Cannot execute statement in a READ ONLY transaction.")
            raise FakeMySQLError(1142, "write refused by the test double")
        if "INFORMATION_SCHEMA" in up:
            duck_sql = text.replace("%s", "?")
            if "KEY_COLUMN_USAGE" in up or "TABLE_CONSTRAINTS" in up:
                raise FakeMySQLError(1146, "no key catalog in the test double")
            cur = server._duck.execute(duck_sql, list(params or []))
        else:
            if _NOT_MYSQL.search(text):
                raise FakeMySQLError(1064, "You have an error in your SQL syntax")
            duck_sql = _as_duckdb(text)
            cur = server._duck.execute(duck_sql)
        self._rows = [tuple(r) for r in cur.fetchall()]
        self.description = [(d[0],) for d in (cur.description or [])]
        return len(self._rows)

    def fetchall(self) -> list[tuple[Any, ...]]:
        rows, self._rows = self._rows, []
        return rows

    def fetchmany(self, size: int = 200) -> list[tuple[Any, ...]]:
        rows, self._rows = self._rows[:size], self._rows[size:]
        return rows

    def fetchone(self) -> tuple[Any, ...] | None:
        if not self._rows:
            return None
        return self._rows.pop(0)

    def close(self) -> None:
        return None


class _Conn:
    def __init__(self, server: FakeMySQLServer) -> None:
        self.server = server
        self.read_only = False
        self.closed = False

    def cursor(self) -> _Cursor:
        return _Cursor(self)

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


#: A small generic shop, enough for dates, text, money, and grouping.
SHOP_DB = "shop"
SHOP_TABLES: dict[str, tuple[str, list[tuple[Any, ...]]]] = {
    "orders": (
        "order_id INTEGER PRIMARY KEY, region_code VARCHAR, region VARCHAR, "
        "status VARCHAR, order_date DATE, amount DECIMAL(12,2)",
        [
            (1, "N", "North", "Shipped", "2024-01-05", 120.50),
            (2, "N", "North", "Pending", "2024-01-20", 80.00),
            (3, "S", "South", "Shipped", "2024-02-02", 200.00),
            (4, "S", "south", "shipped", "2024-02-14", 50.25),
            (5, "E", "East", "Cancelled", "2024-03-01", 300.00),
            (6, "N", "North", "Shipped", "2024-03-09", 99.75),
        ],
    ),
}


def shop_server(**kwargs: Any) -> FakeMySQLServer:
    return FakeMySQLServer(database=SHOP_DB, tables=dict(SHOP_TABLES), **kwargs)


def big_server(rows: int) -> FakeMySQLServer:
    """One table with ``rows`` rows, for whole-result checks."""
    data = [(i, f"k{i % 7}", float(i)) for i in range(1, rows + 1)]
    return FakeMySQLServer(
        database=SHOP_DB,
        tables={"events": ("event_id INTEGER PRIMARY KEY, bucket VARCHAR, val DOUBLE", data)},
    )
