"""Summary tables, refreshed on ingest. Flag ``DMS_QUERY_JOBS``, digit 1 only.

Two things live in schema ``dms_summary`` of the lake:

- ``table_stats``: one row per landed table, the exact ``COUNT(*)`` and
  when it was counted. Every ingest that lands a table refreshes its row.
- Declared rollups. A steward (or an FDE on the steward's word) declares a
  name and one SELECT over lake tables. It is materialized as
  ``dms_summary."<name>"`` at once and again after every ingest that lands
  one of its source tables. ``_defs`` keeps the SQL, the sources, the
  declarer, the last refresh, its exact row count, and its status.

A rollup is context and a faster read, not an answer: it is not granted to
any Space until a steward grants it, and the model still writes the SQL.
Nothing is derived from a question or a dataset here.

A refresh that fails keeps the previous table and marks the rollup
``stale`` with the error class, so a reader can see it is not current. The
rollup is rebuilt beside the old one and swapped in one transaction.

The declared SQL runs on the ingest (read-write) connection, which has
external access on, so it is gated first: one SELECT, then ``serve_gap``
with the rollup's own cited tables as the allow-list. That refuses file
and external readers and anything that is not a query.

Flag off: ``refresh_on_ingest`` returns at once and does not touch the
connection, so ingest is byte-identical. ``declare`` refuses.

ponytail: a rollup refresh runs inside the ingest's write lease, so a large
rollup lengthens that ingest. Upgrade: refresh as a background job after
the ingest commits.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dms_executor.query_jobs import enabled

SCHEMA = "dms_summary"
STATS = f"{SCHEMA}.table_stats"
DEFS = f"{SCHEMA}._defs"
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_RESERVED = frozenset({"table_stats", "_defs"})


class SummaryRefused(ValueError):
    """The declaration did not pass. Nothing was written. ``str`` is the code."""


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _ensure(con: Any) -> None:
    con.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
    con.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {STATS} (
          table_schema VARCHAR,
          table_name VARCHAR,
          row_count BIGINT,
          refreshed_at TIMESTAMP,
          ingest_id VARCHAR
        )
        """
    )
    con.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {DEFS} (
          name VARCHAR PRIMARY KEY,
          sql VARCHAR,
          sources VARCHAR[],
          declared_by VARCHAR,
          declared_at TIMESTAMP,
          refreshed_at TIMESTAMP,
          row_count BIGINT,
          status VARCHAR,
          error VARCHAR,
          ingest_id VARCHAR
        )
        """
    )


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _split(qualified: str) -> tuple[str, str]:
    if "." in qualified:
        schema, name = qualified.split(".", 1)
        return schema, name
    return "main", qualified


def cited_sources(sql: str) -> list[str]:
    """Base tables the SELECT reads, as written (``schema.name`` or ``name``)."""
    import sqlglot
    from sqlglot import exp

    from dms_executor.demo_warehouse import SERVING_DIALECT

    # Summary tables live on the serving lake, so the engine dialect is the
    # serving one. The name, not a literal (test_grant_dialect_caller_01).
    try:
        trees = [t for t in sqlglot.parse(sql, read=SERVING_DIALECT) if t is not None]
    except Exception:  # noqa: BLE001 - an unparsable statement cites nothing
        return []
    if len(trees) != 1:
        return []
    tree = trees[0]
    ctes = {(c.alias_or_name or "").lower() for c in tree.find_all(exp.CTE)}
    found: list[str] = []
    for table in tree.find_all(exp.Table):
        name = (table.name or "").strip()
        if not name or name.lower() in ctes:
            continue
        key = f"{table.db}.{name}" if table.db else name
        if key not in found:
            found.append(key)
    return found


def _vet_sql(con: Any, sql: str) -> list[str]:
    """Sources of a declarable SELECT, or ``SummaryRefused``. Nothing runs."""
    import duckdb

    from dms_executor.demo_warehouse import SERVING_DIALECT
    from dms_executor.grant_struct import serve_gap

    try:
        stmts = con.extract_statements(sql)
    except Exception as exc:  # noqa: BLE001
        raise SummaryRefused(f"explain:{type(exc).__name__}") from None
    if len(stmts) != 1:
        raise SummaryRefused("multi_statement")
    if stmts[0].type != duckdb.StatementType.SELECT:
        raise SummaryRefused("statement_not_allowed")
    sources = cited_sources(sql)
    if not sources:
        raise SummaryRefused("no_source_table")
    if any(_split(s)[0].lower() == SCHEMA for s in sources):
        raise SummaryRefused("summary_reads_summary")
    gap = serve_gap(sql, grantable=set(sources), dialect=SERVING_DIALECT)
    if gap:
        raise SummaryRefused(gap)
    return sources


def _materialize(con: Any, name: str, sql: str) -> int:
    """Build beside the old table, then swap in one transaction. Exact row count."""
    staging = f"_stage_{uuid.uuid4().hex[:12]}"
    con.execute(f"CREATE TABLE {SCHEMA}.{_quote(staging)} AS {sql}")
    try:
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(f"DROP TABLE IF EXISTS {SCHEMA}.{_quote(name)}")
            con.execute(f"ALTER TABLE {SCHEMA}.{_quote(staging)} RENAME TO {_quote(name)}")
        except Exception:
            con.execute("ROLLBACK")
            raise
        con.execute("COMMIT")
    finally:
        con.execute(f"DROP TABLE IF EXISTS {SCHEMA}.{_quote(staging)}")
    row = con.execute(f"SELECT COUNT(*) FROM {SCHEMA}.{_quote(name)}").fetchone()
    return int(row[0]) if row else 0


def declare(
    *,
    name: str,
    sql: str,
    declared_by: str,
    path: Path | None = None,
) -> dict[str, Any]:
    """Declare (or replace) one rollup and build it now. Returns its ``_defs`` row."""
    if not enabled():
        raise PermissionError("flag_off")
    from dms_executor.demo_warehouse import connect_file, warehouse_path

    key = (name or "").strip().lower()
    if not _NAME.match(key) or key in _RESERVED or key.startswith("_stage_"):
        raise SummaryRefused("bad_name")
    who = (declared_by or "").strip()
    if not who:
        raise SummaryRefused("declarer_required")
    statement = (sql or "").strip().rstrip(";").strip()
    db = Path(path) if path is not None else warehouse_path()
    con = connect_file(db, write=True)
    try:
        sources = _vet_sql(con, statement)
        _ensure(con)
        try:
            count = _materialize(con, key, statement)
        except Exception as exc:  # noqa: BLE001 - the engine message may echo values
            raise SummaryRefused(f"build:{type(exc).__name__}") from None
        now = _now()
        con.execute(f"DELETE FROM {DEFS} WHERE name = ?", [key])
        con.execute(
            f"INSERT INTO {DEFS} VALUES (?, ?, ?, ?, ?, ?, ?, 'fresh', NULL, NULL)",
            [key, statement, sources, who, now, now, count],
        )
        return _def_row(con, key)
    finally:
        con.close()


def _def_row(con: Any, name: str) -> dict[str, Any]:
    cur = con.execute(f"SELECT * FROM {DEFS} WHERE name = ?", [name])
    cols = [d[0] for d in cur.description or []]
    row = cur.fetchone()
    return dict(zip(cols, row, strict=True)) if row else {}


def _bare(qualified: str) -> str:
    return _split(qualified)[1].lower()


def refresh_on_ingest(
    con: Any, tables: list[str], *, ingest_id: str | None = None
) -> list[dict[str, Any]]:
    """After an ingest commits: recount ``tables`` and rebuild rollups that read them.

    ``con`` is the ingest's own write connection. Flag off returns ``[]``
    without touching it. Returns one entry per rollup it rebuilt, with its
    status. A failure is recorded on the rollup, never raised into ingest.
    """
    if not enabled() or not tables:
        return []
    _ensure(con)
    now = _now()
    for qualified in tables:
        schema, name = _split(qualified)
        row = con.execute(f"SELECT COUNT(*) FROM {_quote(schema)}.{_quote(name)}").fetchone()
        count = int(row[0]) if row else 0
        con.execute(
            f"DELETE FROM {STATS} WHERE table_schema = ? AND table_name = ?", [schema, name]
        )
        con.execute(
            f"INSERT INTO {STATS} VALUES (?, ?, ?, ?, ?)",
            [schema, name, count, now, ingest_id],
        )
    changed = {_bare(t) for t in tables}
    out: list[dict[str, Any]] = []
    for def_name, sql, sources in con.execute(
        f"SELECT name, sql, sources FROM {DEFS} ORDER BY name"
    ).fetchall():
        if not changed.intersection(_bare(s) for s in (sources or [])):
            continue
        try:
            _vet_sql(con, sql)
            count = _materialize(con, def_name, sql)
        except Exception as exc:  # noqa: BLE001 - the old table stays; marked stale
            code = str(exc) if isinstance(exc, SummaryRefused) else type(exc).__name__
            con.execute(
                f"UPDATE {DEFS} SET status = 'stale', error = ?, ingest_id = ? WHERE name = ?",
                [code, ingest_id, def_name],
            )
            out.append({"name": def_name, "status": "stale", "error": code})
            continue
        con.execute(
            f"UPDATE {DEFS} SET status = 'fresh', error = NULL, refreshed_at = ?, "
            "row_count = ?, ingest_id = ? WHERE name = ?",
            [_now(), count, ingest_id, def_name],
        )
        out.append({"name": def_name, "status": "fresh", "row_count": count})
    return out


def refresh(tables: list[str], *, path: Path | None = None) -> list[dict[str, Any]]:
    """``refresh_on_ingest`` on its own write lease, for a landing path that has none."""
    if not enabled() or not tables:
        return []
    from dms_executor.demo_warehouse import connect_file, warehouse_path

    con = connect_file(Path(path) if path is not None else warehouse_path(), write=True)
    try:
        return refresh_on_ingest(con, tables)
    finally:
        con.close()


def summaries(path: Path | None = None) -> list[dict[str, Any]]:
    """Every declared rollup and its freshness. Empty when none was declared."""
    from dms_executor.demo_warehouse import connect_serving, warehouse_path

    con = connect_serving(Path(path) if path is not None else warehouse_path())
    try:
        found = con.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_schema = ? AND table_name = ?",
            [SCHEMA, "_defs"],
        ).fetchone()
        if not found:
            return []
        cur = con.execute(f"SELECT * FROM {DEFS} ORDER BY name")
        cols = [d[0] for d in cur.description or []]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    finally:
        con.close()


__all__ = [
    "DEFS",
    "SCHEMA",
    "STATS",
    "SummaryRefused",
    "cited_sources",
    "declare",
    "refresh",
    "refresh_on_ingest",
    "summaries",
]
