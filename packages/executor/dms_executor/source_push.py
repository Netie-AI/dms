"""What a connected MySQL, MariaDB, PostgreSQL or SQL Server is asked to run.

``same_meaning`` decides whether a statement can be written for the server with the
meaning DuckDB gives it. This module does the parts around that decision:

* ``dry_run`` binds the statement in an empty DuckDB with the catalog's types, so what
  DuckDB would refuse (a column outside GROUP BY, a text added up) is refused before the
  server, which may take it and answer something, is asked.
* ``settle`` puts the session into the state the translation was measured in and reads
  which server it is.
* ``pin_clock`` gives ``now()`` one value when parts of a statement run in two places.
* ``refuse_large`` stops a fetch DMS should not hold, and says what to write instead.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Any

import duckdb
from sqlglot import exp

from dms_executor import same_meaning
from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.same_meaning import MYSQL, POSTGRES, TSQL, NotSame, Server, Translated

#: Cells (rows by columns) read into DMS for one table of one statement. Measured on
#: 1,000,000 rows from MariaDB: 125 to 170 bytes a cell at the peak, and 1.5 to 9 seconds
#: a million cells. The limit is therefore about 0.8 GB and up to 45 seconds.
FETCH_CELLS = 5_000_000

_NOW_NAMES = frozenset({"now", "get_current_timestamp", "transaction_timestamp"})
_TSQL_SESSION = (
    *("ANSI_NULLS ON", "ANSI_PADDING ON", "ANSI_WARNINGS ON", "ARITHABORT ON"),
    *("CONCAT_NULL_YIELDS_NULL ON", "QUOTED_IDENTIFIER ON", "NUMERIC_ROUNDABORT OFF"),
)


def covers(dialect: str) -> bool:
    return dialect in same_meaning.DIALECTS


def _refused(code: str, detail: str) -> Exception:
    from dms_executor.inplace_query import InplaceQueryError

    return InplaceQueryError(code, detail)


def _raw(guard: Any) -> Any:
    while hasattr(guard, "_inner"):
        guard = guard._inner
    return guard


def _one_row(guard: Any, sql: str) -> tuple[Any, ...]:
    cur = guard.cursor()
    try:
        cur.execute(sql)
        row = cur.fetchone()
        return tuple(row) if row is not None else ()
    finally:
        cur.close()


def settle(guard: Any, dialect: str) -> tuple[Server, str]:
    """The server, and the session's time zone where it has one (PostgreSQL)."""
    cur = _raw(guard).cursor()
    try:
        if dialect == MYSQL:
            # The mode decides what a backslash and a double quote mean, and whether
            # 1 - 2 over unsigned columns is an error. DuckDB has checked GROUP BY.
            cur.execute("SET SESSION sql_mode = 'NO_UNSIGNED_SUBTRACTION'")
        elif dialect == POSTGRES:
            cur.execute("SET standard_conforming_strings = on")
        else:
            for setting in _TSQL_SESSION:
                cur.execute(f"SET {setting}")
    finally:
        cur.close()
    if dialect == MYSQL:
        return same_meaning.mysql_server(str((*_one_row(guard, "SELECT VERSION()"), "")[0])), ""
    if dialect == POSTGRES:
        folds, encoding, zone = _one_row(
            guard,
            "SELECT lower('ÀŽΩЖ') = 'àžωж', current_setting('server_encoding'), "
            "current_setting('TimeZone')",
        )
        server = Server(POSTGRES, folds_case=bool(folds), utf8=str(encoding).upper() == "UTF8")
        return server, str(zone)
    major, edition = _one_row(
        guard,
        "SELECT CAST(SERVERPROPERTY('ProductMajorVersion') AS int), "
        "CAST(SERVERPROPERTY('EngineEdition') AS int)",
    )
    return same_meaning.sqlserver_server(major, edition), ""


def place(info: Mapping[str, Any], dialect: str) -> str:
    from dms_executor.inplace_query import _remote_table_sql

    return _remote_table_sql(dialect, str(info["remote_schema"]), str(info["remote_table"]))


def translate(
    tree: exp.Expression, tables: Mapping[str, Mapping[str, Any]], server: Server
) -> Translated:
    """``tree`` over the catalog entries of one source. ``NotSame`` when it cannot be."""

    def lookup(node: exp.Table) -> tuple[str, Sequence[Mapping[str, Any]]] | None:
        full = f"{node.db}.{node.name}".strip(".").casefold()
        info = tables.get(full)
        if info is None and not node.db:
            named = [t for t in tables.values() if str(t["bare_name"]).casefold() == full]
            info = named[0] if len(named) == 1 else None
        return None if info is None else (place(info, server.dialect), info.get("columns", []))

    return same_meaning.translate(tree, lookup, server)


def translate_flat(tree: exp.Expression, info: Mapping[str, Any], server: Server) -> Translated:
    """A statement DMS made over one table, whatever that table is called in it."""
    return same_meaning.translate(
        tree, lambda _node: (place(info, server.dialect), info.get("columns", [])), server
    )


def values(rows: Iterable[Sequence[Any]], made: Translated) -> list[tuple[Any, ...]]:
    """Rows as DuckDB would hand them over."""
    kinds = [c.kind for c in made.columns]
    if not {same_meaning.BOOL, same_meaning.INT, same_meaning.DATE, same_meaning.TS} & set(kinds):
        return [tuple(r) for r in rows]
    turn = same_meaning.python_value
    return [tuple(turn(v, k) for v, k in zip(r, kinds, strict=True)) for r in rows]


def duck_type(info: Mapping[str, Any], column: Mapping[str, Any]) -> str:
    kind = same_meaning.kind_of(str(info.get("dialect") or ""), str(column.get("type") or ""))
    if kind == same_meaning.DEC:
        scale = column.get("scale")
        return f"DECIMAL(38,{scale if isinstance(scale, int) and 0 <= scale <= 18 else 2})"
    return same_meaning.DUCK_TYPES.get(kind, "VARCHAR")


def dry_run(sql: str, entries: Iterable[Mapping[str, Any]]) -> list[str]:
    """The output names of ``sql``, or a refusal in DuckDB's words. No row is read."""

    def quoted(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    con = duckdb.connect(":memory:")
    try:
        for info in entries:
            home, _, table = str(info["name"]).partition(".")
            if not table:
                home, table = "main", home
            con.execute(f"CREATE SCHEMA IF NOT EXISTS {quoted(home)}")
            columns = ", ".join(
                f"{quoted(str(c['name']))} {duck_type(info, c)}" for c in info.get("columns", [])
            )
            con.execute(f"CREATE TABLE {quoted(home)}.{quoted(table)} ({columns})")
        return [str(row[0]) for row in con.execute(f"DESCRIBE {sql}").fetchall()]
    except duckdb.Error as exc:
        said = " ".join(str(exc).split("LINE 1:")[0].split())[:400]
        hint = "Write DuckDB SQL. DMS writes it for the connected database."
        raise _refused("sql_error", f"{said} {hint}") from None
    finally:
        con.close()


def _is_clock(node: exp.Expression) -> str:
    if isinstance(node, exp.CurrentDate):
        return "DATE"
    if isinstance(node, exp.CurrentTimestamp):
        return "TIMESTAMP"
    if isinstance(node, exp.Anonymous) and not node.expressions:
        name = str(node.name).lower()
        return "TIMESTAMP" if name in _NOW_NAMES else "DATE" if name == "today" else ""
    return ""


def read_clock(tree: exp.Expression, guard: Any, dialect: str) -> datetime | None:
    """The source's time, when the statement asks for the time. Its rows carry that clock."""
    if not any(_is_clock(n) for n in tree.walk()):
        return None
    ask = {MYSQL: "CURRENT_TIMESTAMP(6)", TSQL: "SYSDATETIME()"}.get(
        dialect, "CAST(CURRENT_TIMESTAMP AS timestamp)"
    )
    found = _one_row(guard, f"SELECT {ask}")[0]
    return found if isinstance(found, datetime) else None


def pin_clock(tree: exp.Expression, at: datetime | None) -> exp.Expression:
    """One time for the whole statement: the source's, or DMS's own over several sources."""
    now = at or datetime.now()

    def fixed(node: exp.Expression) -> exp.Expression:
        kind = _is_clock(node)
        if not kind:
            return node
        value: date | datetime = now.date() if kind == "DATE" else now
        text = value.isoformat() if kind == "DATE" else str(value)
        return exp.cast(exp.Literal.string(text), kind, dialect=SERVING_DIALECT)

    return tree.transform(fixed)


def refuse_large(
    count: Any, sql: str, width: int, *, dialect: str, source: str, what: str, why: str
) -> None:
    """Count what a fetch would bring, and refuse one DMS should not hold."""
    if dialect == TSQL:
        text = f"SELECT COUNT_BIG(*) AS n FROM ({sql}) AS q"
    else:
        text = f"SELECT COUNT(*) AS n FROM ({sql}) AS q"
    _cols, rows = count(text)
    n = int(rows[0][0])
    if n * max(width, 1) <= FETCH_CELLS:
        return
    form = f"The database cannot work out {why} the way DMS does, so" if why else "So"
    raise _refused(
        "too_many_rows",
        f"{form} DMS would have to read {n:,} rows of {what} from {source}. That is more than it "
        f"reads for one question ({FETCH_CELLS // max(width, 1):,} rows at this width). Write it "
        "with fewer rows: a date range or another filter in WHERE, or COUNT, SUM, AVG, MIN, MAX "
        "with GROUP BY in a subquery, and this step over that result.",
    )


def plain_error(exc: BaseException) -> Exception | None:
    """A division by zero, said the same way for every server. None for anything else."""
    code = exc.args[0] if exc.args else None
    state = str(getattr(exc, "sqlstate", "") or "")
    zero = (
        state == "22012"
        or (code == 1690 and "exp(" in str(exc).lower())
        or (code == "22012" or "(8134)" in str(exc))
    )
    return _refused("divides_by_zero", same_meaning.DIVIDES_BY_ZERO) if zero else None


__all__ = [
    "FETCH_CELLS",
    "NotSame",
    "Translated",
    "covers",
    "dry_run",
    "duck_type",
    "pin_clock",
    "plain_error",
    "read_clock",
    "refuse_large",
    "settle",
    "translate",
    "translate_flat",
    "values",
]
