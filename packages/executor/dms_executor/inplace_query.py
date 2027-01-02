"""Query-in-place pushdown engine for Space-connected databases and distributed sources.

Executes read-only SQL directly against connected databases (PostgreSQL, MySQL,
MariaDB, SQL Server, SQLite, DuckDB) via their native drivers or read-only DuckDB
attach, without copying or ingesting tables into bronze.

Properties enforced:
1. Read-only AST check (single SELECT/WITH/UNION; no DDL, DML, locks, or external
   file functions) AND session-level read-only driver lock.
2. People-aware source query permissions checked before any catalog or row access.
3. Aggregations and filters pushed down to remote engines:
   - Single-source queries execute 100% inside the remote database engine, when the
     statement can be written for it with the meaning DuckDB gives it (``same_meaning``).
     Otherwise its columns are read and DuckDB computes.
   - Cross-source CTEs and derived subqueries referencing one remote source execute
     inside that remote engine (including SUM/COUNT/AVG/MIN/MAX/GROUP BY/WHERE/JOIN),
     transferring only the compact aggregated rows.
   - Flat cross-source joins push distributive pre-aggregations or column projections,
     table-local WHERE filters, and semi-join key sets down to the remote engine,
     never issuing ``SELECT *`` over a remote table.
4. Full results returned with no 200-row cut-off (``truncated=False``).
5. Full source and query lineage recorded per source and per returned figure, plus
   drillthrough token registration for ``POST /v1/chat/drillthrough``.
"""

from __future__ import annotations

import contextvars
import logging
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote

import duckdb
import sqlglot
from dms_core.ids import mint_id
from dms_core.people_map import (
    VIRTUAL_MAP_TABLES,
    InplaceSourceConfig,
    space_map_store,
)
from dms_core.pii import Masker
from sqlglot import exp
from sqlglot.errors import ErrorLevel, UnsupportedError

from dms_executor import join_measured, mysql_dialect, source_push
from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.lake_registry import connect_readonly_file, open_lake
from dms_executor.ontology import LinkType, Ontology, Violation
from dms_executor.source_land import distinct_names, json_cell, source_text
from dms_executor.space_ontology import load_space_ontology, unverified_join_reason
from dms_executor.total_guard import repeated_input_reason

#: Set only while the plain-first path runs a statement the database can execute.
_plain_first_execute: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "plain_first_execute", default=False
)
#: Unverified-join reason seen while plain-first ran a statement. The check still runs.
_plain_first_join: contextvars.ContextVar[str] = contextvars.ContextVar(
    "plain_first_join", default=""
)
#: Repeated-input reason seen while plain-first ran a statement. The check still runs.
_plain_first_repeat: contextvars.ContextVar[str] = contextvars.ContextVar(
    "plain_first_repeat", default=""
)

SAMPLE_VALUES = 3
#: Rows looked at for those samples. One small read per table: a DISTINCT over a whole
#: column made connecting to a large database read every column of every table.
SAMPLE_ROWS = 200
CONNECT_TIMEOUT_S = 10
#: One statement on a connected database. Unpaid balances over 2.3 million invoices took a
#: busy server 47 seconds, and the 30 second limit of the connectors stopped it every time.
STATEMENT_TIMEOUT_S = 60
#: How long a source's table list is trusted before it is read again, so a column
#: added at the source appears without a restart.
SCHEMA_TTL_S = 600.0
_SEMIJOIN_KEY_LIMIT = 5_000
#: SQL Server runs out of room for a plan at lists the others take.
_SEMIJOIN_KEY_LIMIT_TSQL = 1_000
#: Engines where a declared primary key cannot hold a repeat or a NULL.
_ENFORCED_KEY_KINDS = frozenset({"postgresql", "mysql", "mariadb", "sqlserver"})
_DRILL_RING_CAP = 256

_READONLY_FIRST_TOKEN = re.compile(
    r"^\s*(?:--|/\*.*?\*/\s*)*(?:SELECT|WITH|EXPLAIN|SHOW|PRAGMA\s+(?:table_info|foreign_key_list|index_list|index_info|query_only))\b",
    re.IGNORECASE | re.DOTALL,
)
_BLOCKED_TABLE_FUNCS = frozenset(
    {
        "read_csv",
        "read_csv_auto",
        "read_parquet",
        "read_json",
        "read_json_auto",
        "read_xlsx",
        "read_blob",
        "read_text",
        "parquet_scan",
        "csv_scan",
        "sqlite_scan",
        "postgres_scan",
        "mysql_scan",
        "iceberg_scan",
        "delta_scan",
        "glob",
        "query",
    }
)
_SYSTEM_SCHEMAS: dict[str, set[str]] = {
    "postgresql": {"pg_catalog", "information_schema", "pg_toast"},
    "mysql": {"mysql", "information_schema", "performance_schema", "sys"},
    "mariadb": {"mysql", "information_schema", "performance_schema", "sys"},
    "sqlserver": {"sys", "information_schema", "guest", "db_owner", "db_accessadmin"},
    "sqlite": {"temp"},
    SERVING_DIALECT: {"information_schema", "pg_catalog", "temp"},
}
_DIALECT_MAP: dict[str, str] = {
    "postgresql": "postgres",
    "postgres": "postgres",
    "mysql": "mysql",
    "mariadb": "mysql",
    "sqlserver": "tsql",
    "sqlite": "sqlite",
    SERVING_DIALECT: SERVING_DIALECT,
    "gauss": "postgres",
    "oracle": "oracle",
}

_CACHE_LOCK = threading.Lock()
_SCHEMA_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
#: A source that refused or did not answer is left alone for this long. One question
#: asks for the table list twice, and a wrong password tried on every question locks a
#: customer's account.
DOWN_FOR_S = 30.0
_SOURCE_DOWN: dict[tuple[str, str], tuple[float, str, InplaceSourceConfig]] = {}
_DRILL_LOCK = threading.Lock()
_DRILL_STORE: OrderedDict[str, dict[str, Any]] = OrderedDict()


class InplaceQueryError(RuntimeError):
    """Typed error raised when an in-place query is refused or fails."""

    def __init__(
        self, code: str, detail: str = "", *, denied_source: dict[str, Any] | None = None
    ) -> None:
        self.code = code
        self.detail = detail or code
        self.denied_source = denied_source
        super().__init__(f"{code}: {self.detail}" if detail else code)


@dataclass(frozen=True)
class PushedQueryRecord:
    source_id: str
    source_name: str
    alias: str
    kind: str
    origin_uri: str
    tables: tuple[str, ...]
    pushed_sql: str
    row_count: int
    in_place: bool = True
    owner_person_id: str = ""
    owner_name: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "source_name": self.source_name,
            "alias": self.alias,
            "kind": self.kind,
            "origin_uri": self.origin_uri,
            "tables": list(self.tables),
            "pushed_sql": self.pushed_sql,
            "row_count": self.row_count,
            "in_place": self.in_place,
            "owner_person_id": self.owner_person_id,
            "owner_name": self.owner_name,
        }


@dataclass
class InplaceExecutionResult:
    columns: list[str]
    rows: list[dict[str, Any]]
    truncated: bool
    sql_used: str
    pushed_queries: list[PushedQueryRecord] = field(default_factory=list)
    sources_touched: list[dict[str, Any]] = field(default_factory=list)
    contributing_sources: list[dict[str, Any]] = field(default_factory=list)
    drillthrough_token: str | None = None
    #: DMS_MYSQL_DIALECT only: target, the dialect the SQL was written in, repairs.
    dialect: dict[str, Any] | None = None
    #: The form that kept a one-source statement from running whole at its source, else "".
    computed_here: str = ""


def reset_inplace_cache() -> None:
    with _CACHE_LOCK:
        _SCHEMA_CACHE.clear()
        _SOURCE_DOWN.clear()
    with _DRILL_LOCK:
        _DRILL_STORE.clear()


def record_inplace_drillthrough(
    *,
    sql_used: str,
    rows: list[dict[str, Any]],
    pushed_queries: list[dict[str, Any]],
    sources_touched: list[dict[str, Any]],
    space_id: str | None,
) -> str:
    token = mint_id("dtinplace")
    with _DRILL_LOCK:
        _DRILL_STORE[token] = {
            "token": token,
            "space_id": space_id,
            "sql_used": sql_used,
            "row_count": len(rows),
            "rows": [dict(r) for r in rows],
            "pushed_queries": list(pushed_queries),
            "sources": list(sources_touched),
        }
        while len(_DRILL_STORE) > _DRILL_RING_CAP:
            _DRILL_STORE.popitem(last=False)
    return token


def replace_drillthrough_rows(token: str | None, rows: list[dict[str, Any]]) -> None:
    """Keep the served rows, not the read ones, behind a token already minted."""
    with _DRILL_LOCK:
        entry = _DRILL_STORE.get(str(token))
        if entry is not None:
            entry["rows"] = [dict(r) for r in rows]


def resolve_inplace_drillthrough(token: str) -> dict[str, Any] | None:
    with _DRILL_LOCK:
        entry = _DRILL_STORE.get(token)
        return dict(entry) if entry is not None else None


# ------------------------------------------------------------------ read-only connection
class _ReadOnlyCursorGuard:
    """Defense-in-depth wrapper refusing non-SELECT statements at cursor execution."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
        if not _READONLY_FIRST_TOKEN.match(str(sql or "")):
            raise InplaceQueryError("statement_not_allowed", "read-only connection refused write")
        return self._inner.execute(sql, *args, **kwargs)

    def fetchall(self) -> list[Any]:
        return list(self._inner.fetchall())

    def fetchmany(self, size: int = 200) -> list[Any]:
        return list(self._inner.fetchmany(size))

    def fetchone(self) -> Any:
        return self._inner.fetchone()

    @property
    def description(self) -> Any:
        return self._inner.description

    def close(self) -> None:
        close_fn = getattr(self._inner, "close", None)
        if callable(close_fn):
            close_fn()


class _ReadOnlyConnectionGuard:
    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def cursor(self) -> _ReadOnlyCursorGuard:
        cur_fn = getattr(self._inner, "cursor", None)
        if callable(cur_fn):
            return _ReadOnlyCursorGuard(cur_fn())
        return _ReadOnlyCursorGuard(self._inner)

    def execute(self, sql: str, *args: Any, **kwargs: Any) -> _ReadOnlyCursorGuard:
        if not _READONLY_FIRST_TOKEN.match(str(sql or "")):
            raise InplaceQueryError("statement_not_allowed", "read-only connection refused write")
        res = self._inner.execute(sql, *args, **kwargs)
        return _ReadOnlyCursorGuard(res)

    def rollback(self) -> None:
        rb = getattr(self._inner, "rollback", None)
        if callable(rb):
            rb()

    def close(self) -> None:
        cl = getattr(self._inner, "close", None)
        if callable(cl):
            cl()


def _stand_in_read_only(con: Any) -> None:
    """The server refused the read-only setting.

    A file database standing in for a server (tests, ``opener``) has its own switch.
    A real server that will not go read-only is refused: this used to carry on.
    """
    if isinstance(con, sqlite3.Connection):
        con.execute("PRAGMA query_only = ON")
    elif not isinstance(con, duckdb.DuckDBPyConnection):
        raise InplaceQueryError(
            "readonly_unverified", "the source session could not be made read-only"
        )


def _lock_driver_readonly(con: Any, kind: str) -> None:
    key = kind.lower()
    if key in {"postgresql", "postgres", "gauss"}:
        try:
            con.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
            commit = getattr(con, "commit", None)
            if callable(commit):
                commit()
            con.execute("SET TRANSACTION READ ONLY")
        except Exception:
            _stand_in_read_only(con)
    elif key in {"mysql", "mariadb"}:
        if mysql_dialect.enabled() and not isinstance(con, sqlite3.Connection):
            try:
                mysql_dialect.lock_session_read_only(con)
            except mysql_dialect.MysqlDialectError as exc:
                raise InplaceQueryError(exc.code, exc.detail) from None
            return
        cur = con.cursor()
        try:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            commit = getattr(con, "commit", None)
            if callable(commit):
                commit()
            cur.execute("START TRANSACTION READ ONLY")
        except Exception:
            _stand_in_read_only(con)
        finally:
            cur.close()
    elif key == "sqlite":
        con.execute("PRAGMA query_only = ON")


def _resolve_sqlite_file(database: str) -> Path:
    import os

    from dms_executor.db_connector import SQLITE_ROOT_ENV, sqlite_source_path

    if os.environ.get(SQLITE_ROOT_ENV, "").strip():
        return sqlite_source_path(database)
    candidate = Path(database).resolve()
    if not candidate.is_file():
        raise InplaceQueryError("source_not_found", f"SQLite file not found: {candidate.name}")
    return candidate


def _line_config(cfg: InplaceSourceConfig) -> Any | None:
    """The TLS choice made on the connect page, or None for a source from before it."""
    chosen = cfg.settings.get("tls")
    if chosen not in {"verified", "encrypted", "off"}:
        return None
    from dms_executor.db_connector import SourceConfig

    kind = cfg.kind
    if kind == "mariadb":
        kind = "mysql"
    if kind not in {"postgresql", "mysql", "sqlserver"}:
        return None
    return SourceConfig(
        kind=kind,  # type: ignore[arg-type]
        host=cfg.host,
        database=cfg.database,
        user="",
        encrypt=chosen != "off",
        trust_server_certificate=chosen == "encrypted",
    )


def _sqlserver_tls(cfg: InplaceSourceConfig) -> tuple[bool, bool]:
    """Encrypt and TrustServerCertificate for a live SQL Server source.

    Connect-page ``settings.tls`` wins when set. Older bool ``cfg.tls`` means
    verified TLS; off means encrypt with an unchecked certificate (dev boxes).
    """
    chosen = _line_config(cfg)
    if chosen is not None:
        return chosen.encrypt, chosen.trust_server_certificate
    return True, not cfg.tls


def _pg_line(cfg: InplaceSourceConfig) -> dict[str, Any]:
    from dms_executor.db_connector import _pg_tls_kwargs

    chosen = _line_config(cfg)
    if chosen is not None:
        return _pg_tls_kwargs(chosen)
    return {"sslmode": "require" if cfg.tls else "prefer"}


def _mysql_line(cfg: InplaceSourceConfig) -> dict[str, Any]:
    from dms_executor.db_connector import _mysql_tls_kwargs

    chosen = _line_config(cfg)
    if chosen is not None:
        return _mysql_tls_kwargs(chosen)
    if not cfg.tls:
        return {}
    import ssl

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return {"ssl": ctx}


def _noted(cfg: InplaceSourceConfig, code: str | None) -> None:
    """Tell the connect page. A source that was not connected there has no settings."""
    if cfg.settings:
        from dms_executor.source_book import note_live_read

        note_live_read(cfg, code)


@contextmanager
def open_readonly_source(
    cfg: InplaceSourceConfig,
    *,
    secret_resolver: Callable[[str], tuple[str, str]] | None = None,
    tables: Collection[str] | None = None,
) -> Any:
    """Open a strictly read-only connection to ``cfg`` and close on exit.

    ``tables`` matters to files in a bucket only: those are the ones brought to local
    disk before the query runs. A database ignores it.
    """
    from dms_executor.db_connector import PG_KEEPALIVE, keep_unreadable_dates, mysql_keepalive

    user, password = _login_of(cfg, secret_resolver)
    if cfg.kind in OBJECT_KINDS and cfg.opener is None:
        with _open_bucket(cfg, user, password, tables or ()) as con:
            yield _ReadOnlyConnectionGuard(con)
        return
    raw_con: Any = None
    opened = False
    try:
        if cfg.opener is not None:
            raw_con = cfg.opener()
            _lock_driver_readonly(raw_con, cfg.kind)
        elif cfg.kind in {"postgresql", "postgres"}:
            import psycopg

            raw_con = psycopg.connect(
                host=cfg.host,
                port=cfg.resolved_port,
                user=user,
                password=password,
                dbname=cfg.database,
                connect_timeout=CONNECT_TIMEOUT_S,
                **_pg_line(cfg),
                **PG_KEEPALIVE,
            )
            keep_unreadable_dates(raw_con)
            _lock_driver_readonly(raw_con, "postgresql")
        elif cfg.kind in {"mysql", "mariadb"}:
            import pymysql

            kwargs: dict[str, Any] = {
                "host": cfg.host,
                "port": cfg.resolved_port,
                "user": user,
                "password": password,
                "database": cfg.database,
                "connect_timeout": CONNECT_TIMEOUT_S,
            }
            kwargs.update(_mysql_line(cfg))
            # A server that stops answering is given up on a little after its own limit.
            kwargs["read_timeout"] = STATEMENT_TIMEOUT_S + CONNECT_TIMEOUT_S
            raw_con = pymysql.connect(**kwargs)
            mysql_keepalive(raw_con)
            _limit_mysql_statements(raw_con)
            _lock_driver_readonly(raw_con, "mysql")
        elif cfg.kind == "sqlserver":
            try:
                import pyodbc

                from dms_executor.db_connector import SourceConfig, _sqlserver_connection_string

                encrypt, trust = _sqlserver_tls(cfg)
                scfg = SourceConfig(
                    kind="sqlserver",
                    host=cfg.host,
                    database=cfg.database,
                    user=user,
                    password=password,
                    port=cfg.resolved_port,
                    encrypt=encrypt,
                    trust_server_certificate=trust,
                )
                raw_con = pyodbc.connect(
                    _sqlserver_connection_string(scfg),
                    readonly=True,
                    timeout=CONNECT_TIMEOUT_S,
                )
                raw_con.timeout = STATEMENT_TIMEOUT_S
            except ImportError as exc:
                try:
                    import pymssql  # type: ignore[import-not-found]
                except ImportError:
                    raise InplaceQueryError(
                        "driver_missing", "pyodbc/pymssql not installed"
                    ) from exc
                raw_con = pymssql.connect(
                    server=cfg.host,
                    port=cfg.resolved_port,
                    user=user,
                    password=password,
                    database=cfg.database,
                    login_timeout=CONNECT_TIMEOUT_S,
                    timeout=STATEMENT_TIMEOUT_S,
                )
        elif cfg.kind == "sqlite":
            path = _resolve_sqlite_file(cfg.database)
            raw_con = sqlite3.connect(
                f"file:{quote(str(path))}?mode=ro",
                uri=True,
                timeout=CONNECT_TIMEOUT_S,
                check_same_thread=False,
            )
            _lock_driver_readonly(raw_con, "sqlite")
        elif cfg.kind == SERVING_DIALECT:
            path = Path(cfg.database).resolve()
            if not path.is_file():
                raise InplaceQueryError("source_not_found", f"DuckDB file not found: {path.name}")
            raw_con = connect_readonly_file(path)
        else:
            raise InplaceQueryError("unsupported_kind", cfg.kind)
        opened = True
        yield _ReadOnlyConnectionGuard(raw_con)
        _noted(cfg, None)
    except InplaceQueryError:
        raise
    except ImportError:
        raise
    except Exception as exc:
        # The driver's text names hosts and logins, so only a code goes on. An SQL
        # error is passed through: the model reads it and repairs its statement.
        from dms_executor.connectors import classify_driver_error, classify_read_error

        if not opened:
            code = classify_driver_error(exc)
            _noted(cfg, code)
            raise InplaceQueryError("source_unreachable", code) from None
        if classify_read_error(exc) == "network":
            _noted(cfg, "network")
            raise InplaceQueryError("source_connection_lost", cfg.name) from None
        raise
    finally:
        user = ""
        password = ""
        if raw_con is not None:
            try:
                rb = getattr(raw_con, "rollback", None)
                if callable(rb):
                    rb()
            except Exception:
                pass
            try:
                raw_con.close()
            except Exception:
                pass


def _login_of(
    cfg: InplaceSourceConfig, secret_resolver: Callable[[str], tuple[str, str]] | None
) -> tuple[str, str]:
    if not cfg.cred_ref or cfg.password or secret_resolver is None:
        return cfg.user, cfg.password
    try:
        return secret_resolver(cfg.cred_ref)
    except Exception:
        # Not tried without a password: the server would count that as a wrong one.
        _noted(cfg, "vault")
        raise InplaceQueryError("source_unreachable", "vault") from None


#: Files in a bucket. Fetched to local disk, then read by a DuckDB that sees only them.
OBJECT_KINDS = frozenset({"s3", "azure_blob"})


def _bucket(cfg: InplaceSourceConfig, user: str, password: str) -> tuple[Any, str]:
    from dms_executor.connectors import CONNECT_HANDSHAKE_S, _driver

    driver = _driver(cfg.kind)
    if driver is None or not driver.enabled():
        raise InplaceQueryError("unsupported_kind", cfg.kind)
    store, prefix = driver.open_store(
        host=cfg.host,
        port=cfg.resolved_port,
        database=cfg.database,
        user=user,
        password=password,
        tls=cfg.tls,
        timeout=CONNECT_HANDSHAKE_S,
    )
    return store, str(prefix)


@contextmanager
def _open_bucket(
    cfg: InplaceSourceConfig, user: str, password: str, tables: Collection[str]
) -> Any:
    from dms_executor.drivers import DriverError, object_store

    store, prefix = _bucket(cfg, user, password)
    try:
        found = object_store.listing(store, prefix=prefix)
        local = object_store.fetch_named(store, found, tables)
    except DriverError as exc:
        # Which file, and why it cannot answer. Never a figure over part of one.
        _noted(cfg, exc.code)
        raise InplaceQueryError("source_unreachable", exc.code) from None
    with object_store.opened(local) as con:
        yield con
    _noted(cfg, None)


def _introspect_bucket(
    cfg: InplaceSourceConfig, secret_resolver: Callable[[str], tuple[str, str]] | None
) -> dict[str, Any]:
    """Tables and columns from the listing and the start of a file. Nothing is fetched whole."""
    from dms_executor.drivers import DriverError, object_store

    user, password = _login_of(cfg, secret_resolver)
    store, prefix = _bucket(cfg, user, password)
    wanted = {t.casefold().rsplit(".", 1)[-1] for t in cfg.tables}
    exposed: dict[str, dict[str, Any]] = {}
    try:
        found = object_store.listing(store, prefix=prefix)
        for table in found.tables:
            if wanted and table.name.casefold() not in wanted:
                continue
            if table.problem:
                continue  # too large, or its listing was cut: the page says so
            full = f"{cfg.alias}.{table.name}"
            exposed[full.casefold()] = {
                "name": full,
                "bare_name": table.name,
                "remote_schema": "main",
                "remote_table": table.name,
                "source_id": cfg.source_id,
                "source_name": cfg.name,
                "alias": cfg.alias,
                "kind": cfg.kind,
                "dialect": SERVING_DIALECT,
                "origin_uri": f"{cfg.origin_uri}#{table.name}",
                "columns": [{**c, "pk": False} for c in object_store.describe(store, table)],
                "fks": [],
                "samples": {},
                "in_place": True,
            }
    except DriverError as exc:
        raise InplaceQueryError("source_unreachable", exc.code) from None
    return {"dialect": SERVING_DIALECT, "tables": exposed}


def _target_dialect(cfg: InplaceSourceConfig, raw_con: Any = None) -> str:
    inner = raw_con
    while hasattr(inner, "_inner"):
        inner = inner._inner
    if isinstance(inner, sqlite3.Connection):
        return "sqlite"
    if isinstance(inner, duckdb.DuckDBPyConnection):
        return SERVING_DIALECT
    return _DIALECT_MAP.get(cfg.kind.lower(), "postgres")


def _cell(value: Any) -> Any:
    return json_cell(value)


#: MariaDB, MySQL, and the ODBC state of a SQL Server query that ran out of time.
_STOPPED_BY_SERVER = frozenset({1969, 3024, "HYT00", "HYT01"})


def _limit_mysql_statements(con: Any) -> None:
    """MariaDB counts seconds, MySQL milliseconds. Each refuses the other's setting."""
    for setting in (
        f"max_statement_time = {STATEMENT_TIMEOUT_S}",
        f"max_execution_time = {STATEMENT_TIMEOUT_S * 1000}",
    ):
        try:
            with con.cursor() as cur:
                cur.execute(f"SET SESSION {setting}")
            return
        except Exception:  # noqa: BLE001 - the other server, or one too old for either
            continue
    logging.getLogger(__name__).warning("inplace source has no statement time limit")


@contextmanager
def _statement_limit(con: Any) -> Any:
    """Stop one statement on a connected database after STATEMENT_TIMEOUT_S.

    sqlite and DuckDB offer ``interrupt``, psycopg offers ``cancel``. MySQL, MariaDB and
    SQL Server stop it themselves (set when the session opens) and answer with a code.
    """
    while hasattr(con, "_inner"):
        con = con._inner
    stop = getattr(con, "interrupt", None) or getattr(con, "cancel", None)
    late = (
        f"the query took longer than the {STATEMENT_TIMEOUT_S:g} seconds allowed. Sending it "
        "again will not help: read less, with the narrowest filter first and one pass over "
        "each large table"
    )
    if not callable(stop):
        try:
            yield
        except Exception as exc:
            if exc.args and exc.args[0] in _STOPPED_BY_SERVER:
                raise InplaceQueryError("statement_timeout", late) from exc
            raise
        return
    fired = threading.Event()

    def arm() -> None:
        fired.set()
        with suppress(Exception):
            stop()

    timer = threading.Timer(STATEMENT_TIMEOUT_S, arm)
    timer.daemon = True
    timer.start()
    try:
        yield
    except Exception as exc:
        if fired.is_set():
            raise InplaceQueryError("statement_timeout", late) from exc
        raise
    finally:
        timer.cancel()
    if fired.is_set():
        raise InplaceQueryError("statement_timeout", late)


#: Rows of one statement held in this process. A join of a 14 million row table with an
#: uploaded file read all of it here and the service was stopped for memory (FETCH-CAP-01).
FETCH_CAP = 500_000


def _too_many(tables: Sequence[str] = (), why: str = "") -> InplaceQueryError:
    if tables and why:
        # One source, and a form it does not run with DuckDB's meaning (``same_meaning``).
        return InplaceQueryError(
            "too_many_rows",
            f"{why} cannot be worked out on this kind of database with the same meaning, so "
            f"more than {FETCH_CAP:,} rows of {', '.join(tables)} would have to be read. Filter "
            "them, a date range for example, or write it with what the database runs itself: "
            "COUNT, SUM, AVG, MIN, MAX, ROW_NUMBER, date_diff",
        )
    if not tables:
        return InplaceQueryError(
            "result_too_large",
            f"the result has more than {FETCH_CAP:,} rows. Add them up, or narrow it",
        )
    return InplaceQueryError(
        "too_many_rows_to_join",
        f"joining here would read more than {FETCH_CAP:,} rows of {', '.join(tables)}. Give "
        "each connected source one CTE that filters, joins and adds up only its own tables, "
        "grouped by the key, then join the CTEs on that key. To read only the rows another source "
        "names, filter with key IN (SELECT key FROM that source)",
    )


def _capped(query: exp.Expression) -> exp.Expression:
    """``query`` asking for one row more than is held, so the source stops there."""
    if isinstance(query, exp.Select) and not query.args.get("limit"):
        return query.limit(FETCH_CAP + 1, copy=False)
    return query


def _held(query: exp.Expression) -> exp.Expression:
    """``_capped`` for a statement that can return more than one row, on a copy."""
    one_row = isinstance(query, exp.Select) and not query.args.get("group")
    if one_row and all(item.find(exp.AggFunc) for item in query.expressions):
        if query.find(exp.Window) is None:
            return query
    return _capped(query.copy())


def _exec_fetch_all(
    guard: _ReadOnlyConnectionGuard, sql: str, params: Sequence[Any] = ()
) -> tuple[list[str], list[tuple[Any, ...]]]:
    cur = guard.cursor()
    try:
        with _statement_limit(guard):
            if params:
                cur.execute(sql, tuple(params))
            else:
                cur.execute(sql)
            # Two columns called ``id`` are two columns. A dict row kept only the last one.
            cols = distinct_names([str(d[0]) for d in (cur.description or [])])
            rows = [tuple(r) for r in cur.fetchmany(FETCH_CAP + 1)]
        return cols, rows
    finally:
        cur.close()


def _quote_ident(dialect: str, ident: str) -> str:
    if dialect == "mysql":
        return "`" + ident.replace("`", "``") + "`"
    if dialect == "tsql":
        return "[" + ident.replace("]", "]]") + "]"
    return '"' + ident.replace('"', '""') + '"'


def _remote_table_sql(dialect: str, remote_schema: str, table_name: str) -> str:
    if not remote_schema or remote_schema.lower() == "main":
        return _quote_ident(dialect, table_name)
    return f"{_quote_ident(dialect, remote_schema)}.{_quote_ident(dialect, table_name)}"


#: The schema whose tables keep their plain name when another schema has the same one.
_HOME_SCHEMAS = {"postgres": "public", "tsql": "dbo", SERVING_DIALECT: "main", "sqlite": "main"}


def _exposed_names(
    cfg: InplaceSourceConfig, dialect: str, tables: Sequence[tuple[str, str]]
) -> dict[tuple[str, str], str]:
    """The name each table is asked for by, one name per table.

    ``public.orders`` and ``gudang.orders`` were both ``erp.orders``, and the one
    listed last silently answered for the other. The home schema keeps ``orders``;
    the other is ``gudang_orders``.
    """
    home = _HOME_SCHEMAS.get(dialect, "").casefold()
    by_bare: dict[str, list[tuple[str, str]]] = {}
    for sch, name in tables:
        by_bare.setdefault(name.casefold(), []).append((sch, name))
    out: dict[tuple[str, str], str] = {}
    taken: set[str] = {bare for bare, group in by_bare.items()}
    for group in by_bare.values():
        keeper = next((t for t in group if t[0].casefold() == home), None)
        if len(group) == 1:
            keeper = group[0]
        for sch, name in group:
            if (sch, name) == keeper:
                out[(sch, name)] = name
                continue
            shown, n = f"{sch}_{name}", 2
            while shown.casefold() in taken:
                shown, n = f"{sch}_{name}_{n}", n + 1
            taken.add(shown.casefold())
            out[(sch, name)] = shown
    return out


def _exposed_ref(
    cfg: InplaceSourceConfig, names: Mapping[tuple[str, str], str], ref: str
) -> str:
    """``schema.table`` of a foreign key's parent, as the name it is exposed by."""
    for (sch, name), shown in names.items():
        if ref == f"{sch}.{name}":
            return f"{cfg.alias}.{shown}"
    return ref


_NO_SAMPLE_TYPES = ("blob", "bytea", "binary", "image", "geometry", "xml")


def _samples(
    guard: _ReadOnlyConnectionGuard,
    dialect: str,
    remote_tbl: str,
    columns: Sequence[Mapping[str, Any]],
) -> dict[str, list[Any]]:
    """Up to three different values per column, from one read of a few rows."""
    out: dict[str, list[Any]] = {str(c["name"]): [] for c in columns}
    names = [
        str(c["name"])
        for c in columns
        if not any(t in str(c.get("type") or "").lower() for t in _NO_SAMPLE_TYPES)
    ]

    def _read(wanted: Sequence[str]) -> None:
        cols = ", ".join(_quote_ident(dialect, n) for n in wanted)
        if dialect == "tsql":
            sql = f"SELECT TOP {SAMPLE_ROWS} {cols} FROM {remote_tbl}"
        else:
            sql = f"SELECT {cols} FROM {remote_tbl} LIMIT {SAMPLE_ROWS}"
        _, rows = _exec_fetch_all(guard, sql)
        for i, name in enumerate(wanted):
            for row in rows:
                value = None if row[i] is None else _cell(row[i])
                if value is not None and value not in out[name]:
                    out[name].append(value)
                    if len(out[name]) >= SAMPLE_VALUES:
                        break

    if not names:
        return out
    try:
        _read(names)
    except Exception:
        # One column this login may not read must not hide the samples of the rest.
        guard.rollback()
        for name in names:
            try:
                _read([name])
            except Exception:
                guard.rollback()
    return out


def _column_detail(
    guard: _ReadOnlyConnectionGuard, cfg: InplaceSourceConfig, dialect: str
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Digits of a decimal and collation of a text, for ``same_meaning``. Optional."""
    sql = (
        "SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, NUMERIC_PRECISION, NUMERIC_SCALE, "
        "COLLATION_NAME FROM INFORMATION_SCHEMA.COLUMNS"
    )
    try:
        if dialect == "mysql":
            _, rows = _exec_fetch_all(guard, f"{sql} WHERE TABLE_SCHEMA = %s", [cfg.database])
        else:
            _, rows = _exec_fetch_all(guard, sql)
        out: dict[tuple[str, str, str], dict[str, Any]] = {}
        for sch, table, column, digits, scale, collation in rows:
            found: dict[str, Any] = {}
            if digits is not None and scale is not None:
                found = {"precision": int(digits), "scale": int(scale)}
            if collation:
                found["collation"] = str(collation)
            out[(str(sch), str(table), str(column))] = found
        return out
    except Exception:
        guard.rollback()
        return {}


# ------------------------------------------------------------------ catalog introspection
def _introspect_open(cfg: InplaceSourceConfig, guard: _ReadOnlyConnectionGuard) -> dict[str, Any]:
    from dms_executor.db_connector import PG_MATVIEW_COLUMNS, PG_MATVIEWS, PG_READABLE

    dialect = _target_dialect(cfg, guard)
    skip = _SYSTEM_SCHEMAS.get(cfg.kind.lower(), set()) | _SYSTEM_SCHEMAS.get(dialect, set())
    tables_meta: list[tuple[str, str]] = []
    cols_by_table: dict[str, list[dict[str, Any]]] = {}
    fks_by_table: dict[str, list[dict[str, str]]] = {}

    if dialect == "sqlite":
        _, raw_tables = _exec_fetch_all(
            guard,
            "SELECT 'main', name FROM sqlite_master "
            "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY name",
        )
        tables_meta = [(str(s), str(n)) for s, n in raw_tables]
        for sch, tname in tables_meta:
            key = f"{sch}.{tname}"
            _, info_rows = _exec_fetch_all(
                guard, f"PRAGMA table_info({_quote_ident('sqlite', tname)})"
            )
            cols_by_table[key] = [
                {"name": str(r[1]), "type": str(r[2] or "TEXT"), "pk": bool(r[5])}
                for r in info_rows
            ]
            try:
                _, fk_rows = _exec_fetch_all(
                    guard, f"PRAGMA foreign_key_list({_quote_ident('sqlite', tname)})"
                )
            except Exception:
                fk_rows = []
            fks_by_table[key] = [
                {
                    "column": str(r[3]),
                    "ref": f"{sch}.{r[2]}",
                    "ref_column": str(r[4] or ""),
                }
                for r in fk_rows
                if r[3] and r[2]
            ]
    elif dialect == SERVING_DIALECT:
        _, raw_tables = _exec_fetch_all(
            guard,
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_schema NOT IN ('information_schema', 'pg_catalog') ORDER BY 1, 2",
        )
        tables_meta = [(str(s), str(n)) for s, n in raw_tables if str(s).lower() not in skip]
        for sch, tname in tables_meta:
            key = f"{sch}.{tname}"
            _, col_rows = _exec_fetch_all(
                guard,
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = ? AND table_name = ? ORDER BY ordinal_position",
                [sch, tname],
            )
            pks: set[str] = set()
            fks_list: list[dict[str, str]] = []
            try:
                _, pk_rows = _exec_fetch_all(
                    guard,
                    "SELECT constraint_column_names FROM duckdb_constraints() "
                    "WHERE constraint_type = 'PRIMARY KEY' AND schema_name = ? AND table_name = ?",
                    [sch, tname],
                )
                for (raw_pk,) in pk_rows:
                    if isinstance(raw_pk, (list, tuple)):
                        pks.update(str(x).lower() for x in raw_pk)
                _, fk_rows = _exec_fetch_all(
                    guard,
                    "SELECT constraint_column_names, referenced_table, referenced_column_names "
                    "FROM duckdb_constraints() "
                    "WHERE constraint_type = 'FOREIGN KEY' AND schema_name = ? AND table_name = ?",
                    [sch, tname],
                )
                for ccols, ref_tbl, rcols in fk_rows:
                    c_list = list(ccols) if isinstance(ccols, (list, tuple)) else []
                    r_list = list(rcols) if isinstance(rcols, (list, tuple)) else []
                    for ccol, rcol in zip(c_list, r_list, strict=False):
                        fks_list.append(
                            {
                                "column": str(ccol),
                                "ref": f"{sch}.{ref_tbl}",
                                "ref_column": str(rcol),
                            }
                        )
            except Exception:
                pass
            cols_by_table[key] = [
                {"name": str(cname), "type": str(ctype), "pk": str(cname).lower() in pks}
                for cname, ctype in col_rows
            ]
            fks_by_table[key] = fks_list
    else:
        # PostgreSQL, MySQL/MariaDB, SQL Server
        if dialect == "mysql":
            _, raw_tables = _exec_fetch_all(
                guard,
                "SELECT TABLE_SCHEMA, TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_TYPE IN ('BASE TABLE', 'VIEW') AND TABLE_SCHEMA = %s "
                "ORDER BY TABLE_SCHEMA, TABLE_NAME",
                [cfg.database],
            )
        else:
            _, raw_tables = _exec_fetch_all(
                guard,
                "SELECT TABLE_SCHEMA, TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_TYPE IN ('BASE TABLE', 'VIEW')"
                + (f"{PG_READABLE} UNION ALL {PG_MATVIEWS}" if dialect == "postgres" else "")
                + " ORDER BY TABLE_SCHEMA, TABLE_NAME",
            )
        tables_meta = [(str(s), str(n)) for s, n in raw_tables if str(s).lower() not in skip]
        ph = "?" if dialect == "tsql" else "%s"
        pk_map: dict[str, set[str]] = {}
        fk_map: dict[str, list[dict[str, str]]] = {}
        try:
            if dialect == "postgres":
                from dms_executor.db_connector import _FK_POSTGRES, _PK_POSTGRES

                _, pk_rows = _exec_fetch_all(guard, _PK_POSTGRES)
                for sch, tbl, col, _ord in pk_rows:
                    pk_map.setdefault(f"{sch}.{tbl}", set()).add(str(col).lower())
                _, fk_rows = _exec_fetch_all(guard, _FK_POSTGRES)
                for _n, cs, ct, cc, ps, pt, pc, _ord in fk_rows:
                    fk_map.setdefault(f"{cs}.{ct}", []).append(
                        {"column": str(cc), "ref": f"{ps}.{pt}", "ref_column": str(pc)}
                    )
            elif dialect == "mysql":
                from dms_executor.db_connector import _FK_MYSQL, _PK_MYSQL

                _, pk_rows = _exec_fetch_all(guard, _PK_MYSQL, [cfg.database])
                for sch, tbl, col, _ord in pk_rows:
                    pk_map.setdefault(f"{sch}.{tbl}", set()).add(str(col).lower())
                _, fk_rows = _exec_fetch_all(guard, _FK_MYSQL, [cfg.database])
                for _n, cs, ct, cc, ps, pt, pc, _ord in fk_rows:
                    fk_map.setdefault(f"{cs}.{ct}", []).append(
                        {"column": str(cc), "ref": f"{ps}.{pt}", "ref_column": str(pc)}
                    )
            elif dialect == "tsql":
                from dms_executor.db_connector import _FK_SQLSERVER, _PK_SQLSERVER

                _, pk_rows = _exec_fetch_all(guard, _PK_SQLSERVER)
                for sch, tbl, col, _ord in pk_rows:
                    pk_map.setdefault(f"{sch}.{tbl}", set()).add(str(col).lower())
                _, fk_rows = _exec_fetch_all(guard, _FK_SQLSERVER)
                for _n, cs, ct, cc, ps, pt, pc, _ord in fk_rows:
                    fk_map.setdefault(f"{cs}.{ct}", []).append(
                        {"column": str(cc), "ref": f"{ps}.{pt}", "ref_column": str(pc)}
                    )
        except Exception:
            guard.rollback()  # PostgreSQL refuses every later statement until this
        detail = _column_detail(guard, cfg, dialect)
        for sch, tname in tables_meta:
            key = f"{sch}.{tname}"
            _, col_rows = _exec_fetch_all(
                guard,
                f"SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
                f"WHERE TABLE_SCHEMA = {ph} AND TABLE_NAME = {ph} ORDER BY ORDINAL_POSITION",
                [sch, tname],
            )
            if not col_rows and dialect == "postgres":
                _, col_rows = _exec_fetch_all(guard, PG_MATVIEW_COLUMNS, [sch, tname])
            pks = pk_map.get(key, set())
            cols_by_table[key] = [
                {
                    "name": str(cname),
                    "type": str(ctype),
                    "pk": str(cname).lower() in pks,
                    **detail.get((sch, tname, str(cname)), {}),
                }
                for cname, ctype in col_rows
            ]
            fks_by_table[key] = fk_map.get(key, [])

    names = _exposed_names(cfg, dialect, tables_meta)
    wanted_filter = {t.casefold() for t in cfg.tables}
    exposed: dict[str, dict[str, Any]] = {}
    for sch, tname in tables_meta:
        shown = names[(sch, tname)]
        if wanted_filter and not wanted_filter & {
            shown.casefold(),
            f"{sch}.{tname}".casefold(),
            f"{cfg.alias}.{shown}".casefold(),
        }:
            continue
        raw_key = f"{sch}.{tname}"
        full_name = f"{cfg.alias}.{shown}"
        columns = cols_by_table.get(raw_key, [])
        samples_by_col = _samples(guard, dialect, _remote_table_sql(dialect, sch, tname), columns)
        for fk in fks_by_table.get(raw_key, []):
            if not fk.get("ref_column"):
                ref_bare = str(fk.get("ref") or "").split(".")[-1].casefold()
                for osch, oname in tables_meta:
                    if oname.casefold() == ref_bare:
                        opks = [
                            c["name"]
                            for c in cols_by_table.get(f"{osch}.{oname}", [])
                            if c.get("pk")
                        ]
                        if opks:
                            fk["ref_column"] = str(opks[0])
                        break
        exposed[full_name.casefold()] = {
            "name": full_name,
            "bare_name": shown,
            "remote_schema": sch,
            "remote_table": tname,
            "source_id": cfg.source_id,
            "source_name": cfg.name,
            "alias": cfg.alias,
            "kind": cfg.kind,
            "dialect": dialect,
            "origin_uri": f"{cfg.origin_uri}#{sch}.{tname}",
            "columns": columns,
            "fks": [
                {**fk, "ref": _exposed_ref(cfg, names, str(fk["ref"]))}
                for fk in fks_by_table.get(raw_key, [])
                if fk.get("ref_column")
            ],
            "samples": samples_by_col,
            "in_place": True,
        }
    return {"dialect": dialect, "tables": exposed}


def introspect_inplace_source(
    cfg: InplaceSourceConfig,
    *,
    secret_resolver: Callable[[str], tuple[str, str]] | None = None,
) -> dict[str, Any]:
    key = (cfg.space_id, cfg.source_id)
    with _CACHE_LOCK:
        cached = _SCHEMA_CACHE.get(key)
        if cached is not None and time.monotonic() - cached[0] < SCHEMA_TTL_S:
            return cached[1]
        down = _SOURCE_DOWN.get(key)
        # Another login or address for the same source is a new try, at once.
        if down is not None and down[2] == cfg and time.monotonic() - down[0] < DOWN_FOR_S:
            raise InplaceQueryError("source_unreachable", down[1])
    try:
        return _introspect_now(cfg, key, secret_resolver)
    except InplaceQueryError as exc:
        if exc.code == "source_unreachable":
            with _CACHE_LOCK:
                _SOURCE_DOWN[key] = (time.monotonic(), exc.detail, cfg)
        raise


def _introspect_now(
    cfg: InplaceSourceConfig,
    key: tuple[str, str],
    secret_resolver: Callable[[str], tuple[str, str]] | None,
) -> dict[str, Any]:
    if cfg.kind in OBJECT_KINDS and cfg.opener is None:
        info = _introspect_bucket(cfg, secret_resolver)
    else:
        with open_readonly_source(cfg, secret_resolver=secret_resolver) as guard:
            info = _introspect_open(cfg, guard)
    space_map_store().update_source_tables(
        cfg.space_id,
        cfg.source_id,
        [item["name"] for item in info["tables"].values()],
    )
    with _CACHE_LOCK:
        _SCHEMA_CACHE[key] = (time.monotonic(), info)
    return info


# -------------------------------------------------------- combined Space schema & validation
def build_space_catalog(
    *,
    space_id: str,
    warehouse: Path | None,
    lake_grantable: set[str],
    caller_person_id: str | None,
    secret_resolver: Callable[[str], tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Build unified schema catalog across in-place DBs, local lake, and people map."""
    store = space_map_store()
    snapshot = store.space_people_map_snapshot(space_id, caller_person_id=caller_person_id)
    _, denied_tables = store.allowed_and_denied_tables(space_id, caller_person_id)

    masker = Masker()
    token_columns: dict[str, set[str]] = {}
    masker.token_columns = token_columns  # type: ignore[attr-defined]

    tables: dict[str, dict[str, Any]] = {}
    configs_by_id: dict[str, InplaceSourceConfig] = {}
    offline: list[dict[str, str]] = []

    # 1. Connected in-place databases (an offline source does not block healthy sources)
    for cfg in store.list_inplace_sources(space_id):
        if cfg.mode == "daily":
            continue  # its copy is in the lake below, and that is what answers
        configs_by_id[cfg.source_id] = cfg
        if not store.can_person_query_source(space_id, cfg.source_id, caller_person_id):
            continue
        try:
            info = introspect_inplace_source(cfg, secret_resolver=secret_resolver)
        except Exception as exc:
            # The healthy sources still answer, and the one that did not is named.
            why = exc.detail if isinstance(exc, InplaceQueryError) else "error"
            offline.append({"source_id": cfg.source_id, "name": cfg.name, "reason": why})
            continue
        for key, tbl in info["tables"].items():
            if key in denied_tables or tbl["bare_name"].casefold() in denied_tables:
                continue
            tables[key] = dict(tbl)

    # 2. Local Space lake (bronze Excel/CSV uploads & warehouse tables)
    if warehouse is not None and Path(warehouse).is_file():
        from dms_executor.ai_floor_direct import Db

        with Db(Path(warehouse), SERVING_DIALECT) as db:
            for tname in db.tables():
                low = tname.casefold()
                bare = low.split(".")[-1]
                if (
                    low not in lake_grantable
                    and bare not in lake_grantable
                    and f"main.{bare}" not in lake_grantable
                ):
                    continue
                if low in denied_tables or bare in denied_tables:
                    continue
                cols = db.columns(tname)
                fks = db.foreign_keys(tname)
                samples_map: dict[str, list[Any]] = {}
                for cname, _ctype, _pk in cols:
                    samples_map[cname] = db.samples(tname, cname)
                owner_info = store.source_owner_for_table(space_id, tname) or {}
                origin_uri = str(owner_info.get("origin_uri") or "")
                if not origin_uri:
                    origin_uri = _lookup_bronze_origin(Path(warehouse), tname)
                tables[low] = {
                    "name": tname,
                    "bare_name": tname.split(".")[-1],
                    "remote_schema": tname.split(".", 1)[0] if "." in tname else "main",
                    "remote_table": tname.split(".")[-1],
                    "source_id": str(owner_info.get("source_id") or f"lake:{tname}"),
                    "source_name": str(owner_info.get("source_name") or origin_uri or tname),
                    "alias": tname.split(".", 1)[0] if "." in tname else "main",
                    "kind": str(
                        owner_info.get("kind")
                        or ("xlsx" if ".xls" in origin_uri.lower() else "lake")
                    ),
                    "dialect": SERVING_DIALECT,
                    "origin_uri": origin_uri or tname,
                    "columns": [{"name": n, "type": typ, "pk": pk} for n, typ, pk in cols],
                    "fks": [{"column": c, "ref": r, "ref_column": rc} for c, r, rc in fks],
                    "samples": samples_map,
                    "in_place": False,
                }

    # 3. People-aware data map virtual tables (always queryable in Space)
    if snapshot["people"] or snapshot["sources"] or snapshot["data_requests"]:
        for vname, vcols in _virtual_table_schemas().items():
            vrows = snapshot["virtual_tables"].get(vname, [])
            vsamples: dict[str, list[Any]] = {}
            for col in vcols:
                cname = col["name"]
                seen: list[Any] = []
                for r in vrows:
                    val = r.get(cname)
                    if val is not None and val != "" and val not in seen:
                        seen.append(val)
                    if len(seen) >= SAMPLE_VALUES:
                        break
                vsamples[cname] = seen
            tables[vname] = {
                "name": vname,
                "bare_name": vname,
                "remote_schema": "main",
                "remote_table": vname,
                "source_id": "space_people_map",
                "source_name": "Space People & Data Map",
                "alias": "main",
                "kind": "people_map",
                "dialect": SERVING_DIALECT,
                "origin_uri": f"dms://spaces/{space_id}/people-map#{vname}",
                "columns": vcols,
                "fks": [],
                "samples": vsamples,
                "in_place": True,
            }

    _attach_inferred_fks(tables)
    _attach_shared_key_fks(tables)

    plausible_links: list[dict[str, Any]] = []
    seen_plausible: set[tuple[str, str, str, str]] = set()
    for info in tables.values():
        if info.get("kind") == "people_map":
            continue
        child_name = str(info["name"])
        for fk in info.get("fks", []):
            child_col = str(fk.get("column") or "").strip()
            parent_rel = str(fk.get("ref") or "").strip()
            parent_col = str(fk.get("ref_column") or "").strip()
            if not child_col or not parent_rel or not parent_col:
                continue
            pkey = (
                child_name.casefold(),
                child_col.casefold(),
                parent_rel.casefold(),
                parent_col.casefold(),
            )
            if pkey in seen_plausible:
                continue
            seen_plausible.add(pkey)
            plausible_links.append(
                {
                    "child": child_name,
                    "column": child_col,
                    "parent": parent_rel,
                    "ref_column": parent_col,
                    "basis": (
                        f"catalog_fk: {child_name}.{child_col} -> "
                        f"{parent_rel}.{parent_col}"
                    ),
                }
            )

    catalog: dict[str, Any] = {
        "space_id": space_id,
        "warehouse": Path(warehouse) if warehouse is not None else None,
        "caller_person_id": caller_person_id,
        "snapshot": snapshot,
        "tables": tables,
        "plausible_links": plausible_links,
        "denied_tables": denied_tables,
        "configs_by_id": configs_by_id,
        "offline": offline,
        "masker": masker,
        "token_columns": token_columns,
        "secret_resolver": secret_resolver,
        "key_unique": {},
    }
    if mysql_dialect.enabled():
        read = mysql_dialect.space_read_dialect(
            [str(t.get("kind") or "") for t in tables.values() if t.get("kind") != "people_map"]
        )
        if read is not None:
            catalog["mysql_dialect"] = {"read": read}
    return catalog


def _virtual_table_schemas() -> dict[str, list[dict[str, Any]]]:
    return {
        "space_people": [
            {"name": "person_id", "type": "VARCHAR", "pk": True},
            {"name": "person_name", "type": "VARCHAR", "pk": False},
            {"name": "job_role", "type": "VARCHAR", "pk": False},
            {"name": "team", "type": "VARCHAR", "pk": False},
            {"name": "location", "type": "VARCHAR", "pk": False},
            {"name": "chat_channel", "type": "VARCHAR", "pk": False},
            {"name": "can_gather", "type": "BOOLEAN", "pk": False},
            {"name": "gather_scope", "type": "VARCHAR", "pk": False},
            {"name": "owned_sources_count", "type": "BIGINT", "pk": False},
            {"name": "owned_sources_csv", "type": "VARCHAR", "pk": False},
            {"name": "pending_requests_count", "type": "BIGINT", "pk": False},
        ],
        "space_data_sources": [
            {"name": "source_id", "type": "VARCHAR", "pk": True},
            {"name": "source_name", "type": "VARCHAR", "pk": False},
            {"name": "kind", "type": "VARCHAR", "pk": False},
            {"name": "location", "type": "VARCHAR", "pk": False},
            {"name": "in_place", "type": "BOOLEAN", "pk": False},
            {"name": "owner_person_id", "type": "VARCHAR", "pk": False},
            {"name": "owner_name", "type": "VARCHAR", "pk": False},
            {"name": "owner_role", "type": "VARCHAR", "pk": False},
            {"name": "owner_team", "type": "VARCHAR", "pk": False},
            {"name": "owner_chat_channel", "type": "VARCHAR", "pk": False},
            {"name": "tables_csv", "type": "VARCHAR", "pk": False},
            {"name": "origin_uri", "type": "VARCHAR", "pk": False},
            {"name": "can_caller_query", "type": "BOOLEAN", "pk": False},
            {"name": "allowed_query_people", "type": "VARCHAR", "pk": False},
            {"name": "description", "type": "VARCHAR", "pk": False},
        ],
        "space_data_requests": [
            {"name": "request_id", "type": "VARCHAR", "pk": True},
            {"name": "request_label", "type": "VARCHAR", "pk": False},
            {"name": "request_detail", "type": "VARCHAR", "pk": False},
            {"name": "status", "type": "VARCHAR", "pk": False},
            {"name": "is_pending", "type": "BOOLEAN", "pk": False},
            {"name": "due_date", "type": "VARCHAR", "pk": False},
            {"name": "days_overdue", "type": "BIGINT", "pk": False},
            {"name": "responsible_person_id", "type": "VARCHAR", "pk": False},
            {"name": "responsible_name", "type": "VARCHAR", "pk": False},
            {"name": "responsible_role", "type": "VARCHAR", "pk": False},
            {"name": "responsible_team", "type": "VARCHAR", "pk": False},
            {"name": "responsible_location", "type": "VARCHAR", "pk": False},
            {"name": "responsible_chat_channel", "type": "VARCHAR", "pk": False},
            {"name": "requested_by_person_id", "type": "VARCHAR", "pk": False},
            {"name": "requested_by_name", "type": "VARCHAR", "pk": False},
            {"name": "source_id", "type": "VARCHAR", "pk": False},
            {"name": "requested_at", "type": "VARCHAR", "pk": False},
            {"name": "received_at", "type": "VARCHAR", "pk": False},
        ],
    }


_GENERIC_KEY_NAMES = frozenset({"id", "pk", "rowid", "key"})
_IRREGULAR_NOUNS = {"people": "person", "children": "child"}


def _bare_rel(name: str) -> str:
    return name.split(".")[-1]


def _alnum_ident(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _singular_stem(bare: str) -> str:
    norm = _alnum_ident(bare)
    if norm in _IRREGULAR_NOUNS:
        return _IRREGULAR_NOUNS[norm]
    if len(norm) > 3 and norm.endswith("ies"):
        return norm[:-3] + "y"
    if len(norm) > 1 and norm.endswith("s") and not norm.endswith("ss"):
        return norm[:-1]
    return norm


def _table_stems(name: str) -> set[str]:
    bare = _bare_rel(name)
    norm = _alnum_ident(bare)
    out = {norm, _singular_stem(bare)}
    if norm in _IRREGULAR_NOUNS:
        out.add(_IRREGULAR_NOUNS[norm])
    return {stem for stem in out if stem}


def _col_key_stem(col: str) -> str | None:
    norm = _alnum_ident(col)
    if norm in _GENERIC_KEY_NAMES:
        return None
    for suf in ("ids", "id", "keys", "key", "code", "num", "nbr", "no"):
        if norm.endswith(suf) and len(norm) > len(suf):
            return norm[: -len(suf)]
    return None


def _type_family(typ: str) -> str:
    low = (typ or "").lower()
    if not low:
        return ""
    if any(w in low for w in ("int", "dec", "num", "float", "double", "real", "serial")):
        return "num"
    if any(w in low for w in ("char", "text", "clob", "uuid", "string")):
        return "str"
    if any(w in low for w in ("date", "time")):
        return "time"
    return low


def _types_compatible(left: str, right: str) -> bool:
    a, b = _type_family(left), _type_family(right)
    return not a or not b or a == b


def _col_by_name(info: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for col in info.get("columns") or []:
        if isinstance(col, Mapping) and str(col.get("name") or "").strip():
            out[str(col["name"])] = col
    return out


def _object_key(info: Mapping[str, Any]) -> list[str]:
    cols = [
        col
        for col in (info.get("columns") or [])
        if isinstance(col, Mapping) and str(col.get("name") or "").strip()
    ]
    pks = [str(col["name"]) for col in cols if col.get("pk")]
    if pks:
        return pks
    stem = _singular_stem(_bare_rel(str(info.get("name") or "")))
    hits = [str(col["name"]) for col in cols if _col_key_stem(str(col["name"])) == stem]
    if len(hits) == 1:
        return hits
    ids = [str(col["name"]) for col in cols if _alnum_ident(str(col["name"])) == "id"]
    return ids if len(ids) == 1 else []


def _parent_column(parent: Mapping[str, Any], child_col: str) -> str | None:
    cols = _col_by_name(parent)
    lower = {name.lower(): name for name in cols}
    if child_col.lower() in lower:
        return lower[child_col.lower()]
    pks = [str(col["name"]) for col in cols.values() if col.get("pk")]
    if len(pks) == 1:
        return pks[0]
    if "id" in lower:
        return lower["id"]
    stem = _singular_stem(_bare_rel(str(parent.get("name") or "")))
    hits = [name for name in cols if _col_key_stem(name) == stem]
    return hits[0] if len(hits) == 1 else None


def _name_match_fks(tables: Mapping[str, Any]) -> list[tuple[str, str, str, str]]:
    items = [
        info
        for info in tables.values()
        if isinstance(info, Mapping) and str(info.get("name") or "").strip()
    ]
    stem_to: dict[str, list[str]] = {}
    for info in items:
        name = str(info["name"])
        for stem in _table_stems(name):
            stem_to.setdefault(stem, []).append(name)
    unique = {stem: names[0] for stem, names in stem_to.items() if len(set(names)) == 1}
    by_name = {str(info["name"]).lower(): info for info in items}
    out: list[tuple[str, str, str, str]] = []
    for info in items:
        child = str(info["name"])
        for col in info.get("columns") or []:
            if not isinstance(col, Mapping):
                continue
            cname = str(col.get("name") or "").strip()
            key_stem = _col_key_stem(cname)
            if not key_stem:
                continue
            parent = unique.get(key_stem)
            if not parent or parent.lower() == child.lower():
                continue
            parent_info = by_name.get(parent.lower())
            if parent_info is None:
                continue
            ref = _parent_column(parent_info, cname)
            if not ref:
                continue
            pcol = _col_by_name(parent_info).get(ref) or {}
            if not _types_compatible(str(col.get("type") or ""), str(pcol.get("type") or "")):
                continue
            out.append((child, cname, parent, ref))
    return out


def _attach_inferred_fks(tables: dict[str, dict[str, Any]]) -> None:
    for child, col, parent, ref_col in _name_match_fks(tables):
        info = tables.get(child.lower())
        if info is None:
            continue
        fks = info.setdefault("fks", [])
        if any(
            isinstance(item, Mapping)
            and str(item.get("column") or "") == col
            and str(item.get("ref") or "").lower().split(".")[-1] == parent.lower().split(".")[-1]
            for item in fks
        ):
            continue
        fks.append({"column": col, "ref": parent, "ref_column": ref_col})


def _resolve_object(onto: Any, name: str) -> str | None:
    if name in onto.objects:
        return name
    low = name.lower()
    if low in onto.objects:
        return low
    bare = _bare_rel(low)
    for obj_name in onto.objects:
        if obj_name.lower() == low or _bare_rel(obj_name).lower() == bare:
            return obj_name
    return None


def _absorb_stored(catalog: Any, stored: Any) -> Any:
    for name, obj in stored.objects.items():
        if _resolve_object(catalog, name) is not None:
            continue
        try:
            catalog.add_object(name, obj.relation, obj.key)
        except (KeyError, ValueError, TypeError):
            continue
    count = len(catalog.links)
    for link in stored.links.values():
        child = _resolve_object(catalog, link.from_object)
        parent = _resolve_object(catalog, link.to_object)
        if not child or not parent:
            continue
        count += 1
        try:
            catalog.add_link(
                f"stored_{count}",
                child,
                list(link.from_columns),
                parent,
                list(link.to_columns),
            )
        except (KeyError, ValueError):
            continue
    return catalog


def _attach_shared_key_fks(tables: dict[str, dict[str, Any]]) -> None:
    """Link child tables to PK-bearing parent tables sharing a key column (e.g. sku_code)."""
    pk_parents: dict[str, list[str]] = {}
    for key, info in tables.items():
        if info.get("kind") == "people_map":
            continue
        pks = [str(c["name"]) for c in info.get("columns", []) if c.get("pk")]
        if len(pks) == 1:
            pk_col = pks[0].casefold()
            if pk_col not in {"id", "pk", "rowid", "key"} and (
                pk_col.endswith(("_id", "_code", "_no", "_key", "sku")) or pk_col == "sku"
            ):
                pk_parents.setdefault(pk_col, []).append(key)
    for key, info in tables.items():
        if info.get("kind") == "people_map":
            continue
        existing = {
            (str(fk.get("column") or "").casefold(), str(fk.get("ref") or "").casefold())
            for fk in info.get("fks", [])
        }
        for col in info.get("columns", []):
            cname = str(col.get("name") or "")
            clow = cname.casefold()
            if col.get("pk"):
                continue
            for parent_key in pk_parents.get(clow, []):
                if parent_key == key:
                    continue
                parent_info = tables[parent_key]
                parent_name = str(parent_info["name"])
                if (clow, parent_name.casefold()) not in existing:
                    info.setdefault("fks", []).append(
                        {"column": cname, "ref": parent_name, "ref_column": cname}
                    )
                    existing.add((clow, parent_name.casefold()))


def _lookup_bronze_origin(warehouse: Path, table_name: str) -> str:
    bare = table_name.split(".")[-1]
    con = open_lake(warehouse)
    try:
        rows = con.execute(
            "SELECT source FROM bronze._ingest_registry WHERE lower(table_name) = lower(?) LIMIT 1",
            [bare],
        ).fetchall()
        if rows and rows[0][0]:
            return str(rows[0][0])
    except Exception:
        pass
    finally:
        con.close()
    return table_name


def _resolve_table_entry(
    catalog: Mapping[str, Any], table_node: exp.Table
) -> tuple[str, dict[str, Any] | None]:
    tables: Mapping[str, dict[str, Any]] = catalog["tables"]
    qual = f"{table_node.db}.{table_node.name}".strip(".") if table_node.db else table_node.name
    low = qual.casefold()
    if low in tables:
        return low, tables[low]
    if not table_node.db:
        bare = table_node.name.casefold()
        matches = [info for k, info in tables.items() if info["bare_name"].casefold() == bare]
        if len(matches) == 1:
            found = matches[0]
            return str(found["name"]).casefold(), found
    return low, None


def _inline_nonrecursive_ctes(tree: exp.Expression) -> exp.Expression:
    """Inline non-recursive CTEs into derived subqueries so join safety can inspect them."""
    with_clause = tree.args.get("with") or tree.args.get("with_")
    if not isinstance(with_clause, exp.With) or with_clause.args.get("recursive"):
        return tree
    copied = tree.copy()
    w = copied.args.get("with") or copied.args.get("with_")
    if not isinstance(w, exp.With):
        return copied
    cte_defs: dict[str, exp.Expression] = {}
    for cte in w.expressions:
        if isinstance(cte, exp.CTE) and cte.alias_or_name:
            body = cte.this.copy()
            # Substitute earlier CTEs referenced inside this CTE
            for prev_name, prev_body in cte_defs.items():
                body = _replace_cte_table(body, prev_name, prev_body)
            cte_defs[cte.alias_or_name.casefold()] = body
    if copied.args.get("with") is not None:
        copied.set("with", None)
    if copied.args.get("with_") is not None:
        copied.set("with_", None)
    for cname, cbody in cte_defs.items():
        copied = _replace_cte_table(copied, cname, cbody)
    return copied


def _replace_cte_table(
    node: exp.Expression, cte_name: str, cte_body: exp.Expression
) -> exp.Expression:
    def _transform(item: exp.Expression) -> exp.Expression:
        if isinstance(item, exp.Table) and not item.db and item.name.casefold() == cte_name:
            alias = item.alias or item.name
            return exp.Subquery(
                this=cte_body.copy(), alias=exp.TableAlias(this=exp.to_identifier(alias))
            )
        return item

    return node.transform(_transform)


def _verify_parent_key_unique(
    catalog: Mapping[str, Any],
    info: Mapping[str, Any],
    key_cols: Sequence[str],
) -> bool:
    """``_measure_key_unique``, once per key for the ask this catalog was built for."""
    seen = catalog.get("key_unique")
    at = (str(info.get("name")), tuple(key_cols))
    if not isinstance(seen, dict):
        return _measure_key_unique(catalog, info, key_cols)
    if at not in seen:
        seen[at] = _measure_key_unique(catalog, info, key_cols)
    return bool(seen[at])


def _measure_key_unique(
    catalog: Mapping[str, Any],
    info: Mapping[str, Any],
    key_cols: Sequence[str],
) -> bool:
    """Verify parent key uniqueness & non-nullness via a pushed-down 1-row scalar query."""
    if not key_cols:
        return False
    if info.get("kind") == "people_map":
        return True
    # The server enforces a declared primary key. Counting it again read every row of the
    # table on each ask: 5 to 25 seconds a key on two million invoices.
    declared = {str(c["name"]).casefold() for c in info.get("columns", []) if c.get("pk")}
    enforced = str(info.get("kind")).lower() in _ENFORCED_KEY_KINDS
    if info.get("in_place") and enforced and declared == {c.casefold() for c in key_cols}:
        return True
    dialect = str(info.get("dialect") or SERVING_DIALECT)
    qcols = [_quote_ident(dialect, c) for c in key_cols]
    not_null = " AND ".join(f"{qc} IS NOT NULL" for qc in qcols)
    if len(qcols) == 1:
        dist_expr = f"COUNT(DISTINCT {qcols[0]})"
    else:
        concat_expr = " || '|' || ".join(f"CAST({qc} AS VARCHAR)" for qc in qcols)
        dist_expr = f"COUNT(DISTINCT ({concat_expr}))"
    if info.get("in_place"):
        cfg = catalog["configs_by_id"].get(info["source_id"])
        if cfg is None:
            return False
        tbl = _remote_table_sql(dialect, str(info["remote_schema"]), str(info["remote_table"]))
        probe_sql = (
            f"SELECT COUNT(*) AS n_all, SUM(CASE WHEN {not_null} THEN 1 ELSE 0 END) AS n_nn, "
            f"{dist_expr} AS n_dist FROM {tbl}"
        )
        try:
            with open_readonly_source(cfg, secret_resolver=catalog.get("secret_resolver")) as guard:
                _, rows = _exec_fetch_all(guard, probe_sql)
        except Exception:
            return False
    else:
        wh = catalog.get("warehouse")
        if wh is None or not Path(wh).is_file():
            return False
        con = open_lake(Path(wh))
        try:
            sch, tbl_name = str(info["remote_schema"]), str(info["remote_table"])
            ref = f'"{sch}"."{tbl_name}"' if sch and sch != "main" else f'"{tbl_name}"'
            probe_sql = (
                f"SELECT COUNT(*), SUM(CASE WHEN {not_null} THEN 1 ELSE 0 END), "
                f"{dist_expr} FROM {ref}"
            )
            rows = con.execute(probe_sql).fetchall()
        except Exception:
            return False
        finally:
            con.close()
    if not rows:
        return False
    n_all = int(rows[0][0] or 0)
    n_nn = int(rows[0][1] or 0) if n_all > 0 else 0
    n_dist = int(rows[0][2] or 0)
    return n_all == n_nn and n_all == n_dist


def validate_space_sql(sql: str, catalog: Mapping[str, Any]) -> exp.Expression:
    """Validate read-only SELECT, caller source permissions, grants, and join safety.

    Returns the normalized AST (with bare unambiguous table names qualified to their
    catalog names). Raises ``InplaceQueryError`` on any violation.
    """
    text = (sql or "").strip()
    if not text:
        raise InplaceQueryError("empty_sql", "SQL statement is empty")
    read = _read_dialect(catalog)
    seen: mysql_dialect.Scan | None = None
    trees: list[exp.Expression] = []
    if read == mysql_dialect.MYSQL:
        try:
            seen = mysql_dialect.precheck(text)
        except mysql_dialect.MysqlDialectError as exc:
            raise InplaceQueryError(exc.code, exc.detail) from None
    try:
        trees = [t for t in sqlglot.parse(text, read=read) if t is not None]
    except Exception as exc:
        raise InplaceQueryError("sql_not_analyzable", str(exc)[:200]) from exc
    if len(trees) != 1:
        raise InplaceQueryError("multi_statement", "only one read-only SELECT is allowed")
    tree = trees[0]
    if not isinstance(tree, exp.Query):
        raise InplaceQueryError("statement_not_allowed", "only SELECT queries are allowed")

    bad_types = tuple(
        cls
        for name in (
            "Insert",
            "Update",
            "Delete",
            "Drop",
            "Create",
            "Alter",
            "Command",
            "Merge",
            "Copy",
            "Grant",
            "Transaction",
        )
        if isinstance(cls := getattr(exp, name, None), type)
    )
    for node in tree.walk():
        if isinstance(node, bad_types):
            raise InplaceQueryError("statement_not_allowed", "write or DDL statement refused")
        if isinstance(node, exp.Select) and node.args.get("into") is not None:
            raise InplaceQueryError("statement_not_allowed", "SELECT INTO is refused")
        if isinstance(node, exp.Lock):
            raise InplaceQueryError("statement_not_allowed", "row lock is refused")
        if isinstance(node, exp.Anonymous) and node.name.casefold() in _BLOCKED_TABLE_FUNCS:
            raise InplaceQueryError(
                "statement_not_allowed", f"external function {node.name} refused"
            )

    repairs: list[str] = []
    if seen is not None:
        try:
            names = _catalog_identifiers(catalog)
            checked = mysql_dialect.check_tree(tree, seen, identifiers=names)
        except mysql_dialect.MysqlDialectError as exc:
            raise InplaceQueryError(exc.code, exc.detail) from None
        tree = checked.tree
        repairs = checked.repairs

    cte_names = {c.alias_or_name.casefold() for c in tree.find_all(exp.CTE) if c.alias_or_name}
    denied_tables: Mapping[str, dict[str, Any]] = catalog["denied_tables"]
    referenced_entries: dict[str, dict[str, Any]] = {}

    def _qualify(node: exp.Expression) -> exp.Expression:
        if not isinstance(node, exp.Table):
            return node
        if not isinstance(node.this, exp.Identifier):
            raise InplaceQueryError("statement_not_allowed", "table function refused")
        if not node.db and node.name.casefold() in cte_names:
            return node
        raw_qual = (
            f"{node.db}.{node.name}".strip(".").casefold() if node.db else node.name.casefold()
        )
        bare = node.name.casefold()
        if raw_qual in denied_tables:
            info = denied_tables[raw_qual]
            raise InplaceQueryError(
                "source_permission_denied",
                f"Caller lacks query permission for {info['source_name']} ({raw_qual})",
                denied_source=info,
            )
        if not node.db and bare in denied_tables and raw_qual not in catalog["tables"]:
            info = denied_tables[bare]
            raise InplaceQueryError(
                "source_permission_denied",
                f"Caller lacks query permission for {info['source_name']} ({bare})",
                denied_source=info,
            )
        key, entry = _resolve_table_entry(catalog, node)
        if entry is None:
            raise InplaceQueryError("ungranted", f"ungranted: {raw_qual}")
        referenced_entries[key] = entry
        canonical = str(entry["name"])
        alias_name = node.alias or node.name
        if "." in canonical:
            sch, tbl = canonical.split(".", 1)
            return exp.Table(
                this=exp.to_identifier(tbl),
                db=exp.to_identifier(sch),
                alias=exp.TableAlias(this=exp.to_identifier(alias_name)) if alias_name else None,
            )
        return exp.Table(
            this=exp.to_identifier(canonical),
            alias=exp.TableAlias(this=exp.to_identifier(alias_name)) if node.alias else None,
        )

    qualified_tree = tree.transform(_qualify)
    try:
        # A form DuckDB does not have (``to_char`` with a format) is not run without it.
        level = ErrorLevel.RAISE if read == SERVING_DIALECT else ErrorLevel.WARN
        normalized_sql = qualified_tree.sql(dialect=SERVING_DIALECT, unsupported_level=level)
    except UnsupportedError as exc:
        raise InplaceQueryError("sql_not_analyzable", f"{exc}. Write DuckDB SQL.") from None

    rep_why = repeated_input_reason(normalized_sql, SERVING_DIALECT)
    if rep_why and not _plain_first_execute.get():
        raise InplaceQueryError(rep_why, rep_why)
    if rep_why:
        _plain_first_repeat.set(str(rep_why))

    # Rule 16 join verification when 2+ non-people-map data tables are read
    data_entries = {k: v for k, v in referenced_entries.items() if v.get("kind") != "people_map"}
    if len(data_entries) >= 2 and len(referenced_entries) == len(data_entries):
        inlined = _inline_nonrecursive_ctes(qualified_tree)
        join_err = _check_cross_source_joins(
            inlined.sql(dialect=SERVING_DIALECT), catalog, data_entries
        )
        if join_err and not _plain_first_execute.get():
            raise InplaceQueryError(join_err, join_err)
        if join_err:
            _plain_first_join.set(str(join_err))

    if read != SERVING_DIALECT or "mysql_dialect" in catalog:
        qualified_tree.meta["mysql_dialect_repairs"] = list(repairs)
    return qualified_tree


def _read_dialect(catalog: Mapping[str, Any]) -> str:
    """The dialect the SQL was written in. DuckDB unless DMS_MYSQL_DIALECT chose MySQL."""
    plan = catalog.get("mysql_dialect")
    if isinstance(plan, Mapping) and plan.get("read") == mysql_dialect.MYSQL:
        return mysql_dialect.MYSQL
    return SERVING_DIALECT


def _catalog_identifiers(catalog: Mapping[str, Any]) -> set[str]:
    """Granted table and column names, for the MySQL double-quote check."""
    out: set[str] = set()
    for info in catalog["tables"].values():
        out.add(str(info.get("name") or "").casefold())
        out.add(str(info.get("bare_name") or "").casefold())
        for col in info.get("columns", []):
            out.add(str(col.get("name") or "").casefold())
    out.discard("")
    return out


def _dialect_note(
    catalog: Mapping[str, Any],
    tree: exp.Expression,
    entries_used: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any] | None:
    """What the envelope says about MySQL translation. None when the flag is off."""
    if "mysql_dialect" not in catalog:
        return None
    if not any(
        e.get("in_place") and mysql_dialect.is_mysql_kind(str(e.get("kind")))
        for e in entries_used.values()
    ):
        return None
    read = _read_dialect(catalog)
    if read == mysql_dialect.MYSQL:
        repairs = list(tree.meta.get("mysql_dialect_repairs") or [])
    else:
        repairs = mysql_dialect.translation_repairs(tree)
    return {"target": mysql_dialect.MYSQL, "written_as": read, "repairs": repairs}


def _render_for(node: exp.Expression, dialect: str) -> str:
    """SQL text for the source engine. MySQL goes through the dialect check when on."""
    if dialect == mysql_dialect.MYSQL and mysql_dialect.enabled():
        try:
            return mysql_dialect.render(node)
        except mysql_dialect.MysqlDialectError as exc:
            raise InplaceQueryError(exc.code, exc.detail) from None
    return node.sql(dialect=dialect)


def _check_cross_source_joins(
    sql: str,
    catalog: Mapping[str, Any],
    referenced: Mapping[str, dict[str, Any]],
) -> str | None:
    # Only links between tables this statement reads can justify its joins. Measuring
    # the rest cost 39 of 41 seconds on one question over a wide schema.
    read = {str(info["name"]).casefold() for info in referenced.values()}
    onto = Ontology()
    names: dict[str, str] = {}
    key_candidates: dict[str, list[str]] = {}
    for info in catalog["tables"].values():
        if info.get("kind") == "people_map":
            continue
        name = str(info["name"])
        obj_key = _object_key(info)
        if not obj_key and name.casefold() in read:
            # Check single natural key column ending in _code / _id / sku if unique
            for col in info.get("columns", []):
                cname = str(col["name"])
                clow = cname.casefold()
                if clow in {"sku", "sku_code"} or clow.endswith(("_id", "_code", "_key")):
                    if _verify_parent_key_unique(catalog, info, [cname]):
                        obj_key = [cname]
                        break
        onto.add_object(name, name, obj_key)
        key_candidates[name] = obj_key
        names[name.casefold()] = name
        names[name.casefold().split(".")[-1]] = name

    stored = load_space_ontology(str(catalog["space_id"]))
    if stored is not None:
        onto = _absorb_stored(onto, stored)

    link_idx = len(onto.links)
    existing_pairs: set[tuple[str, str, str]] = set()
    for info in catalog["tables"].values():
        if info.get("kind") == "people_map":
            continue
        child = str(info["name"])
        if child not in onto.objects:
            continue
        for fk in info.get("fks", []):
            parent_raw = str(fk.get("ref") or "").strip()
            parent = names.get(parent_raw.casefold()) or names.get(
                parent_raw.casefold().split(".")[-1]
            )
            col = str(fk.get("column") or "").strip()
            ref_col = str(fk.get("ref_column") or "").strip()
            if not parent or parent not in onto.objects or not col or not ref_col:
                continue
            link_idx += 1
            try:
                onto.add_link(f"fk_{link_idx}", child, [col], parent, [ref_col])
                existing_pairs.add((child.casefold(), col.casefold(), parent.casefold()))
            except (KeyError, ValueError):
                continue

    for parent_name, pkeys in key_candidates.items():
        if len(pkeys) != 1 or parent_name not in onto.objects:
            continue
        pk_col = pkeys[0]
        pk_low = pk_col.casefold()
        for info in catalog["tables"].values():
            if info.get("kind") == "people_map":
                continue
            child = str(info["name"])
            if child == parent_name or child not in onto.objects:
                continue
            if key_candidates.get(child) == [pk_col]:
                continue
            for col_meta in info.get("columns", []):
                cname = str(col_meta.get("name") or "")
                if cname.casefold() != pk_low:
                    continue
                if (child.casefold(), pk_low, parent_name.casefold()) in existing_pairs:
                    continue
                link_idx += 1
                try:
                    onto.add_link(f"fk_{link_idx}", child, [cname], parent_name, [pk_col])
                    existing_pairs.add((child.casefold(), pk_low, parent_name.casefold()))
                except (KeyError, ValueError):
                    continue

    if join_measured.enabled():
        shown = {
            str(i["name"]).casefold(): {str(c["name"]).casefold() for c in i.get("columns", [])}
            for i in catalog["tables"].values()
        }
        for found in join_measured.measured_links(
            sql,
            onto,
            catalog,
            columns_of=shown,
            unique=join_measured.source_unique(catalog),
            run=lambda q: [list(dict(r).values()) for r in execute_space_sql(q, catalog).rows],
        ):
            link_idx += 1
            try:
                onto.add_link(
                    f"measured_{link_idx}", found.child, [found.column], found.parent, [found.key]
                )
            except (KeyError, ValueError):
                continue
            catalog.setdefault("measured_links", {})[found.line()] = found  # type: ignore[attr-defined]

    violations: list[Violation] = []
    for lname, link in onto.links.items():
        parent_info = catalog["tables"].get(link.to_object.casefold())
        child_info = catalog["tables"].get(link.from_object.casefold())
        if parent_info is None or child_info is None:
            continue
        if link.to_object.casefold() not in read or link.from_object.casefold() not in read:
            continue
        if _verify_parent_key_unique(catalog, parent_info, link.to_columns):
            is_1to1 = bool(
                link.one_to_one
                or _verify_parent_key_unique(catalog, child_info, link.from_columns)
            )
            onto.links[lname] = LinkType(
                link.name,
                link.from_object,
                link.from_columns,
                link.to_object,
                link.to_columns,
                "many_to_one",
                1,
                is_1to1,
            )
        else:
            onto.links[lname] = LinkType(
                link.name,
                link.from_object,
                link.from_columns,
                link.to_object,
                link.to_columns,
                "many_to_many",
                2,
                link.one_to_one,
            )
            violations.append(
                Violation(
                    check="parent_unique",
                    subject=lname,
                    detail=f"{link.to_object}({', '.join(link.to_columns)}) is not unique",
                )
            )

    columns_of: dict[str, set[str]] = {}
    for info in catalog["tables"].values():
        cols_set = {str(c["name"]).casefold() for c in info.get("columns", [])}
        low_name = str(info["name"]).casefold()
        columns_of[low_name] = cols_set
        columns_of[low_name.split(".")[-1]] = cols_set

    # Unverified inferred links stay an abstain / ask-back. A no-error from
    # _evaluate_join_and_union that came from fewer than two physical tables
    # (or from plausible_links being non-empty) must not green a strict miss.
    why = unverified_join_reason(sql, onto, violations, columns_of=columns_of)
    if why and join_measured.enabled():
        return join_measured.shape_refusal(
            sql,
            why,
            onto,
            catalog,
            unique=join_measured.source_unique(catalog),
            counts=lambda tree: _row_counts(tree, catalog, referenced),
        )
    return why


def _row_counts(
    tree: exp.Expression, catalog: Mapping[str, Any], referenced: Mapping[str, dict[str, Any]]
) -> tuple[int, int] | None:
    """(rows, different rows) of ``tree`` in the one connected source it reads, else None."""
    homes = {str(e["source_id"]) for e in referenced.values()}
    if len(homes) != 1 or not all(e.get("in_place") for e in referenced.values()):
        return None
    src = homes.pop()
    cfg = catalog["configs_by_id"][src]
    own = {k: v for k, v in catalog["tables"].items() if v.get("source_id") == src}
    body = tree.sql(dialect=SERVING_DIALECT)
    out: list[int] = []
    needed = {str(e["remote_table"]) for e in referenced.values()}
    with open_readonly_source(
        cfg, secret_resolver=catalog.get("secret_resolver"), tables=needed
    ) as guard:
        dialect = _target_dialect(cfg, guard)
        exact = _exact(catalog, dialect)
        server = source_push.settle(guard, dialect)[0] if exact else None
        for text in (
            f"SELECT COUNT(*) AS n FROM ({body}) AS q",
            f"SELECT COUNT(*) AS n FROM (SELECT DISTINCT * FROM ({body}) AS q) AS d",
        ):
            probe = sqlglot.parse_one(text, read=SERVING_DIALECT)
            if server is not None:
                try:
                    pushed = source_push.translate(probe, own, server).sql
                except source_push.NotSame:
                    found = _run_validated(probe, catalog).rows
                    out.append(int(next(iter(found[0].values()))))
                    continue
            else:
                pushed, _names = _rewrite_for_single_source(probe, cfg, own, dialect)
            _, rows = _exec_fetch_all(guard, pushed)
            out.append(int(rows[0][0]))
    return out[0], out[1]


# ------------------------------------------------------------------ pushdown execution
def _exact(catalog: Mapping[str, Any], dialect: str) -> bool:
    """Whether DuckDB's meaning is kept by ``same_meaning``. SQL the model wrote as MySQL
    (DMS_MYSQL_DIALECT) already has its server's meaning."""
    return source_push.covers(dialect) and _read_dialect(catalog) != mysql_dialect.MYSQL


@dataclass(frozen=True)
class _Part:
    """A piece of a statement one source has run."""

    sql: str
    tables: tuple[str, ...]
    columns: list[str]
    rows: list[tuple[Any, ...]]


def _push_part(
    node: exp.Expression,
    cfg: InplaceSourceConfig,
    catalog: Mapping[str, Any],
    needed: Collection[str],
) -> _Part | None:
    """Run a CTE or a derived table where its rows are. None: it is computed here instead."""
    own = {k: v for k, v in catalog["tables"].items() if v.get("source_id") == cfg.source_id}
    with open_readonly_source(
        cfg, secret_resolver=catalog.get("secret_resolver"), tables=needed
    ) as guard:
        dialect = _target_dialect(cfg, guard)
        if not _exact(catalog, dialect):
            sql, names = _rewrite_for_single_source(node, cfg, own, dialect)
            cols, rows = _exec_fetch_all(guard, sql)
            if len(rows) > FETCH_CAP:
                raise _too_many(names)
            return _Part(sql, tuple(names), cols, rows)
        server, _zone = source_push.settle(guard, dialect)
        try:
            made = source_push.translate(_held(node), own, server)
        except source_push.NotSame:
            return None
        if any(c.name is None for c in made.columns):
            return None  # the outer query may use the name DuckDB gives it
        try:
            _cols, rows = _exec_fetch_all(guard, made.sql)
        except Exception as exc:
            raise source_push.plain_error(exc) or exc from None
        touched = []
        for table in node.find_all(exp.Table):
            _key, entry = _resolve_table_entry(catalog, table)
            if entry is not None and entry["name"] not in touched:
                touched.append(str(entry["name"]))
        if len(rows) > FETCH_CAP:
            raise _too_many(touched)
        names = [str(c.name) for c in made.columns]
        return _Part(made.sql, tuple(touched), names, source_push.values(rows, made))


def _rewrite_for_single_source(
    sub_tree: exp.Expression,
    cfg: InplaceSourceConfig,
    source_tables: Mapping[str, dict[str, Any]],
    dialect: str,
) -> tuple[str, list[str]]:
    touched: list[str] = []
    aliases_kept: set[str] = set()
    qual_to_shown: dict[str, str] = {}

    def _info_for(node: exp.Table) -> dict[str, Any] | None:
        key = f"{node.db}.{node.name}".strip(".").casefold() if node.db else node.name.casefold()
        info = source_tables.get(key)
        if info is None and not node.db:
            for cand in source_tables.values():
                if cand["bare_name"].casefold() == key:
                    return cand
        return info

    # Table rewrite drops the catalog qualifier. A column written as
    # schema.table.column must follow the name the rewritten table answers to.
    for node in sub_tree.find_all(exp.Table):
        info = _info_for(node)
        if info is None:
            continue
        if node.alias:
            aliases_kept.add(str(node.alias).casefold())
        sch = str(info["remote_schema"])
        tbl = str(info["remote_table"])
        alias = node.alias or node.name
        shown = alias if (sch and sch.lower() != "main") or alias != tbl else tbl
        if node.db:
            qual_to_shown[f"{node.db}.{node.name}".casefold()] = str(shown)
        qual_to_shown[node.name.casefold()] = str(shown)
        bare = str(info.get("bare_name") or "")
        if bare:
            qual_to_shown[bare.casefold()] = str(shown)

    def _swap(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.Column) and node.table:
            table = str(node.table).casefold()
            if table in aliases_kept:
                return node
            key = f"{node.db}.{node.table}".casefold() if node.db else table
            shown = qual_to_shown.get(key)
            if shown is None:
                return node
            rewritten_col = node.copy()
            rewritten_col.set("table", exp.to_identifier(shown))
            rewritten_col.set("db", None)
            rewritten_col.set("catalog", None)
            return rewritten_col
        if not isinstance(node, exp.Table):
            return node
        info = _info_for(node)
        if info is None:
            return node
        if info["name"] not in touched:
            touched.append(str(info["name"]))
        sch = str(info["remote_schema"])
        tbl = str(info["remote_table"])
        alias = node.alias or node.name
        if not sch or sch.lower() == "main":
            return exp.Table(
                this=exp.Identifier(this=tbl, quoted=True),
                alias=exp.TableAlias(this=exp.to_identifier(alias)) if alias != tbl else None,
            )
        return exp.Table(
            this=exp.Identifier(this=tbl, quoted=True),
            db=exp.Identifier(this=sch, quoted=True),
            alias=exp.TableAlias(this=exp.to_identifier(alias)),
        )

    rewritten = _capped(sub_tree.copy().transform(_swap))
    return _render_for(rewritten, dialect), touched


def _infer_duck_type(values: Sequence[Any]) -> str:
    """The narrowest DuckDB type that holds every value without changing one."""
    seen = [v for v in values if v is not None]
    if not seen:
        return "VARCHAR"
    if all(isinstance(v, bool) for v in seen):
        return "BOOLEAN"
    if any(isinstance(v, bool) for v in seen):
        return "VARCHAR"
    if all(isinstance(v, int) for v in seen):
        return "BIGINT" if all(-(2**63) <= v < 2**63 for v in seen) else "DECIMAL(38,0)"
    if all(isinstance(v, (int, Decimal)) for v in seen):
        scale = whole = 0
        for v in seen:
            number = Decimal(v)
            if not number.is_finite():
                return "VARCHAR"
            _sign, digits, exponent = number.as_tuple()
            scale = max(scale, -int(exponent))
            whole = max(whole, len(digits) + int(exponent))
        # Room for the digits a sum over these rows adds.
        if whole + scale > 38:
            raise InplaceQueryError(
                "figure_too_wide", "a figure has more digits than DMS can add up exactly"
            )
        return f"DECIMAL(38,{scale})"
    if all(isinstance(v, (int, float, Decimal)) for v in seen):
        return "DOUBLE"
    if all(type(v) is date for v in seen):
        return "DATE"
    if all(isinstance(v, datetime) and v.tzinfo is None for v in seen):
        return "TIMESTAMP"
    if all(isinstance(v, datetime) and v.tzinfo is not None for v in seen):
        return "TIMESTAMPTZ"
    return "VARCHAR"


def _duck_value(value: Any, dtype: str) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if dtype == "DOUBLE" and isinstance(value, (int, float, Decimal)):
        return float(value)
    if dtype.startswith("DECIMAL") and isinstance(value, (int, Decimal)):
        return format(Decimal(value), "f")  # text casts exactly, whatever the driver binds
    if dtype in {"DATE", "TIMESTAMP", "TIMESTAMPTZ"} and isinstance(value, date):
        return value
    if dtype == "BIGINT" and isinstance(value, int):
        return value
    return source_text(value) if isinstance(value, (dict, list)) else _cell(value)


def _materialize_rows_in_duckdb(
    con: duckdb.DuckDBPyConnection,
    temp_name: str,
    columns: Sequence[str],
    rows: Sequence[tuple[Any, ...] | Mapping[str, Any]],
    col_types: Mapping[str, str] | None = None,
    *,
    zoned: bool = False,
) -> None:
    """Rows from a source, held for a join. Decimals and dates stay what they are:
    every amount used to become a double here, and a total over cents drifted.

    ``zoned``: a zoned time stays one, because all rows are from the one source whose
    time zone this session took. Else it is text.
    """
    if not columns:
        con.execute(f'CREATE TEMP TABLE "{temp_name}" (_empty INTEGER)')
        return
    by_col: list[list[Any]] = []
    for idx, c in enumerate(columns):
        by_col.append(
            [
                r.get(c) if isinstance(r, Mapping) else (r[idx] if idx < len(r) else None)
                for r in rows
            ]
        )
    types: list[str] = []
    for c, values in zip(columns, by_col, strict=True):
        found = _infer_duck_type(values)
        if found == "TIMESTAMPTZ" and not zoned:
            found = "VARCHAR"
        declared = (col_types or {}).get(c, "")
        if found == "VARCHAR" and declared:
            wanted = _duck_type_for(declared)
            if wanted != "VARCHAR" and all(
                v is None or isinstance(v, (int, float, Decimal)) for v in values
            ):
                found = wanted
        types.append(found)
    defs = [
        f'"{c.replace(chr(34), chr(34) * 2)}" {t}' for c, t in zip(columns, types, strict=True)
    ]
    # A column without one value has no type of its own. As VARCHAR it could not be compared
    # with a number, so it is read as a bare NULL, which compares with anything.
    bare = [
        all(v is None for v in values) and not (col_types or {}).get(c)
        for c, values in zip(columns, by_col, strict=True)
    ]
    stored = f"{temp_name}_rows" if any(bare) else temp_name
    con.execute(f'CREATE TEMP TABLE "{stored}" ({", ".join(defs)})')
    if any(bare):
        picks = ", ".join(
            f"NULL AS {_quote_ident(SERVING_DIALECT, c)}"
            if empty
            else _quote_ident(SERVING_DIALECT, c)
            for c, empty in zip(columns, bare, strict=True)
        )
        con.execute(f'CREATE TEMP VIEW "{temp_name}" AS SELECT {picks} FROM "{stored}"')
    if not rows:
        return
    import pyarrow as pa

    arrays = [
        pa.array(
            [
                v if v is None or isinstance(v, (bool, int, float, date)) else str(v)
                for v in (_duck_value(raw, t) for raw in values)
            ]
        )
        for values, t in zip(by_col, types, strict=True)
    ]
    held = pa.table(arrays, names=[f"c{i}" for i in range(len(arrays))])
    con.register("_dms_rows", held)
    try:
        picks = ", ".join(f"CAST(c{i} AS {t})" for i, t in enumerate(types))
        con.execute(f'INSERT INTO "{stored}" SELECT {picks} FROM _dms_rows')
    finally:
        con.unregister("_dms_rows")


def _duck_type_for(raw_type: str) -> str:
    low = (raw_type or "").lower()
    if low == "boolean" or low == "bool":
        return "BOOLEAN"
    if "bigint" in low or low in {"int", "integer", "int4", "int8", "smallint"}:
        return "BIGINT"
    if any(tok in low for tok in ("double", "float", "numeric", "decimal", "real")):
        return "DOUBLE"
    # Reached only for a column with no value: date functions over it still bind.
    if low == "date":
        return "DATE"
    if low.startswith(("datetime", "smalldatetime", "timestamp")):
        return "TIMESTAMP"
    return "VARCHAR"


def _register_virtual_table(
    con: duckdb.DuckDBPyConnection,
    vname: str,
    snapshot: Mapping[str, Any],
) -> None:
    schema_cols = _virtual_table_schemas()[vname]
    col_names = [c["name"] for c in schema_cols]
    col_types = {c["name"]: str(c["type"]) for c in schema_cols}
    vrows = snapshot["virtual_tables"].get(vname, [])
    _materialize_rows_in_duckdb(con, vname, col_names, vrows, col_types)


def _referenced_Base_tables(node: exp.Expression, cte_names: set[str]) -> list[exp.Table]:
    local_ctes = cte_names | {
        c.alias_or_name.casefold() for c in node.find_all(exp.CTE) if c.alias_or_name
    }
    out: list[exp.Table] = []
    for t in node.find_all(exp.Table):
        if not t.db and t.name.casefold() in local_ctes:
            continue
        out.append(t)
    return out


def _conjuncts(expr: exp.Expression | None) -> list[exp.Expression]:
    if expr is None:
        return []
    if isinstance(expr, exp.And):
        return _conjuncts(expr.this) + _conjuncts(expr.expression)
    if isinstance(expr, exp.Paren):
        return _conjuncts(expr.this)
    return [expr]


def _try_build_preagg_plan(
    select_node: exp.Select,
    alias: str,
    col_lookup: Mapping[str, str],
) -> tuple[list[str], list[tuple[str, exp.AggFunc, str]], Callable[[], None]] | None:
    """Detect when a remote table in an INNER JOIN aggregate query can pre-aggregate."""
    if select_node.args.get("distinct") or select_node.find(exp.Window):
        return None
    joins = select_node.args.get("joins") or []
    if not joins:
        return None
    for j in joins:
        if str(j.args.get("side") or "").upper() in {"LEFT", "RIGHT", "FULL"}:
            return None
    if not (select_node.args.get("group") or select_node.find(exp.AggFunc)):
        return None

    group_keys: list[str] = []
    seen_keys: set[str] = set()
    pushed_filters: list[exp.Expression] = []

    def _add_key(cname: str) -> bool:
        real = col_lookup.get(cname.casefold())
        if not real:
            return False
        if real.casefold() not in seen_keys:
            seen_keys.add(real.casefold())
            group_keys.append(real)
        return True

    # Join keys from ON and cross-table WHERE predicates
    for j in joins:
        for conj in _conjuncts(j.args.get("on")):
            cols = list(conj.find_all(exp.Column))
            mine = [c for c in cols if (c.table or "").casefold() == alias]
            others = [c for c in cols if (c.table or "").casefold() != alias]
            if mine and others:
                if not isinstance(conj, exp.EQ):
                    return None
                for mc in mine:
                    if not _add_key(mc.name):
                        return None

    where_node = select_node.args.get("where")
    if isinstance(where_node, exp.Where):
        for conj in _conjuncts(where_node.this):
            cols = list(conj.find_all(exp.Column))
            mine = [c for c in cols if (c.table or "").casefold() == alias]
            others = [c for c in cols if (c.table or "").casefold() != alias]
            if mine and others:
                if not isinstance(conj, exp.EQ):
                    return None
                for mc in mine:
                    if not _add_key(mc.name):
                        return None
            elif mine and conj.find(exp.Query, exp.Table) is None:
                pushed_filters.append(conj)  # the source applies it before it adds up

    grp = select_node.args.get("group")
    if isinstance(grp, exp.Group):
        for gexpr in grp.expressions:
            for c in gexpr.find_all(exp.Column):
                if (c.table or "").casefold() == alias:
                    if not isinstance(gexpr, exp.Column) or not _add_key(c.name):
                        return None

    if not group_keys:
        return None

    agg_specs: list[tuple[str, exp.AggFunc, str]] = []
    replacements: list[tuple[exp.AggFunc, str, str]] = []

    # Check every remaining column reference to `alias` in SELECT / HAVING / ORDER
    clauses: list[exp.Expression] = list(select_node.expressions)
    for cname in ("having", "order"):
        part = select_node.args.get(cname)
        if isinstance(part, exp.Expression):
            clauses.append(part)

    for clause in clauses:
        for c in clause.find_all(exp.Column):
            if (c.table or "").casefold() != alias:
                continue
            real = col_lookup.get(c.name.casefold())
            if not real:
                return None
            parent = c.parent
            if real.casefold() in seen_keys and not isinstance(parent, exp.AggFunc):
                continue
            if not isinstance(parent, (exp.Sum, exp.Count, exp.Min, exp.Max)):
                return None
            if parent.args.get("distinct") or parent.this is not c:
                return None
            agg_col = f"_preagg_{len(agg_specs)}"
            kind = type(parent).__name__.upper()
            agg_specs.append((agg_col, parent, real))
            replacements.append((parent, agg_col, kind))

    if not agg_specs:
        return None
    # Anything else that reads this table needs a column the added up rows no longer have.
    left = {id(c) for f in pushed_filters for c in f.find_all(exp.Column)}
    left |= {id(c) for clause in clauses for c in clause.find_all(exp.Column)}
    for c in select_node.find_all(exp.Column):
        name = c.name.casefold()
        if not c.table and name in col_lookup:
            return None
        if id(c) not in left and c.table.casefold() == alias and name not in seen_keys:
            return None
    # The pushed query returns one row per key, not one row per source row. COUNT(*), and
    # a total over the OTHER table, would then count keys, so they are left to the join.
    pushed = {id(spec[1]) for spec in agg_specs}
    for clause in clauses:
        for agg in clause.find_all(exp.AggFunc):
            if id(agg) not in pushed and not isinstance(agg, (exp.Min, exp.Max)):
                return None

    def _apply_rewrite() -> None:
        if pushed_filters and where_node is not None:
            gone = {id(f) for f in pushed_filters}
            keep = [c for c in _conjuncts(where_node.this) if id(c) not in gone]
            select_node.set("where", exp.Where(this=exp.and_(*keep, copy=False)) if keep else None)
        for orig_agg, agg_col, kind in replacements:
            col_ref = exp.Column(
                this=exp.Identifier(this=agg_col, quoted=True),
                table=exp.to_identifier(alias),
            )
            if kind in {"SUM", "COUNT"}:
                outer: exp.Expression = exp.Sum(this=col_ref)
                if kind == "COUNT":
                    outer = exp.Cast(
                        this=exp.Coalesce(this=outer, expressions=[exp.Literal.number(0)]),
                        to=exp.DataType.build("BIGINT"),
                    )
            elif kind == "MIN":
                outer = exp.Min(this=col_ref)
            else:
                outer = exp.Max(this=col_ref)
            orig_agg.replace(outer)

    return group_keys, agg_specs, _apply_rewrite


def several_sources(sql: str, catalog: Mapping[str, Any]) -> bool:
    """Whether a statement reads tables of more than one source."""
    try:
        tree = sqlglot.parse_one(sql, read=SERVING_DIALECT)
    except Exception:  # noqa: BLE001 - what cannot be read is not known to
        return False
    found = {
        str(ent["source_id"])
        for table in tree.find_all(exp.Table)
        if (ent := _resolve_table_entry(catalog, table)[1]) is not None
    }
    return len(found) > 1


def _reads_outside(
    query: exp.Expression, tables: Sequence[exp.Table], catalog: Mapping[str, Any]
) -> bool:
    """Whether a subquery reads a column of the statement around it, so it cannot run alone."""
    inside = {str(t.alias_or_name).casefold() for t in tables}
    inside |= {str(q.alias_or_name).casefold() for q in query.find_all(exp.Subquery, exp.CTE)}
    known: set[str] = {str(a.alias).casefold() for a in query.find_all(exp.Alias)}
    for table in tables:
        _k, ent = _resolve_table_entry(catalog, table)
        known |= {str(c["name"]).casefold() for c in (ent or {}).get("columns", [])}
    return any(
        c.table.casefold() not in inside if c.table else c.name.casefold() not in known
        for c in query.find_all(exp.Column)
    )


def _may_be_unmatched(select_node: exp.Select, table_node: exp.Table) -> bool:
    """Whether an outer join can put an empty row in place of this table's."""
    found = False
    empty = False
    first = select_node.args.get("from_") or select_node.args.get("from")
    if first is not None and any(t is table_node for t in first.find_all(exp.Table)):
        found = True
    for join in select_node.args.get("joins") or []:
        side = str(join.args.get("side") or "").upper()
        if found and side in {"RIGHT", "FULL"}:
            empty = True
        if any(t is table_node for t in join.this.find_all(exp.Table)):
            found = True
            empty = side in {"LEFT", "FULL"}
    return empty or not found


#: Built only from these, a comparison with an empty cell is never true.
_EMPTY_IS_NOT_TRUE = (
    exp.EQ,
    exp.NEQ,
    exp.GT,
    exp.GTE,
    exp.LT,
    exp.LTE,
    exp.In,
    exp.Between,
    exp.Like,
    exp.Column,
    exp.Identifier,
    exp.Literal,
    exp.Cast,
    exp.DataType,
    exp.Neg,
    exp.Paren,
)


def _drops_empty_rows(conj: exp.Expression) -> bool:
    return isinstance(conj, exp.Predicate) and all(
        isinstance(node, _EMPTY_IS_NOT_TRUE) for node in conj.walk()
    )


def _push_flat_remote_table(
    select_node: exp.Select,
    table_node: exp.Table,
    info: Mapping[str, Any],
    cfg: InplaceSourceConfig,
    mem_con: duckdb.DuckDBPyConnection,
    temp_idx: int,
    catalog: Mapping[str, Any],
    why: str = "",
) -> tuple[str, PushedQueryRecord]:
    """Push distributive pre-aggregation or column/filter/semi-join projection down to ``cfg``."""
    secret_resolver = catalog.get("secret_resolver")
    alias = (table_node.alias or table_node.name).casefold()
    all_cols = [str(c["name"]) for c in info.get("columns", [])]
    col_lookup = {c.casefold(): c for c in all_cols}
    joins = select_node.args.get("joins") or []

    def _mine(c: exp.Column) -> bool:
        if c.name.casefold() not in col_lookup:
            return False
        return (c.table or "").casefold() == alias or (not c.table and not joins)

    # Extract top-level WHERE conjuncts referencing ONLY this alias. A condition in ON
    # cuts the same rows from the table being joined, unless its own rows are kept.
    local_filters: list[exp.Expression] = []
    conditions: list[exp.Expression] = []
    where_node = select_node.args.get("where")
    if isinstance(where_node, exp.Where):
        # OUTER-FILTER-01: "customers with no cases" is a filter on the rows the join left
        # empty. Sent to the source first, it removes the cases and every customer matches.
        may_be_empty = _may_be_unmatched(select_node, table_node)
        conditions += [
            conj
            for conj in _conjuncts(where_node.this)
            if not may_be_empty or _drops_empty_rows(conj)
        ]
    for join in joins:
        side = str(join.args.get("side") or "").upper()
        if join.this is table_node and side in {"", "LEFT"} and not join.args.get("kind"):
            conditions += _conjuncts(join.args.get("on"))
    for conj in conditions:
        cols_in_conj = list(conj.find_all(exp.Column))
        # A subquery reads other tables, which this source may not hold.
        if not cols_in_conj or conj.find(exp.Query, exp.Table, exp.Window, exp.AggFunc):
            continue
        if all(_mine(c) for c in cols_in_conj):
            stripped = conj.copy().transform(
                lambda n: (
                    exp.Column(this=exp.Identifier(this=col_lookup[n.name.casefold()], quoted=True))
                    if isinstance(n, exp.Column)
                    else n
                )
            )
            local_filters.append(stripped)

    # KEYS-FIRST-01: "order_no IN (the 1,436 orders of the uploaded sheet)" is worked out here
    # and sent as a list, so a table of millions is read for those orders alone.
    room = _SEMIJOIN_KEY_LIMIT_TSQL if cfg.kind == "sqlserver" else _SEMIJOIN_KEY_LIMIT
    for conj in conditions:
        if isinstance(conj, exp.In) and conj.args.get("query") is not None:
            col = conj.this
            if isinstance(col, exp.Column) and _mine(col):
                keys = _keys_held_here(conj.args["query"], mem_con, room)
                if keys:
                    held = exp.Identifier(this=col_lookup[col.name.casefold()], quoted=True)
                    local_filters.append(exp.In(this=exp.Column(this=held), expressions=keys))

    # Check if a join equality links this remote table to an already-local DuckDB table. A
    # LEFT JOIN onto it counts: its rows without a match on the other side never appear.
    for join in select_node.args.get("joins") or []:
        side = str(join.args.get("side") or "").upper()
        if side in {"RIGHT", "FULL"} or (side == "LEFT" and join.this is not table_node):
            continue
        for on_conj in _conjuncts(join.args.get("on")):
            if not (
                isinstance(on_conj, exp.EQ)
                and isinstance(on_conj.this, exp.Column)
                and isinstance(on_conj.expression, exp.Column)
            ):
                continue
            left_c, right_c = on_conj.this, on_conj.expression
            rem_c: exp.Column | None = None
            other_c: exp.Column | None = None
            if (left_c.table or "").casefold() == alias:
                rem_c, other_c = left_c, right_c
            elif (right_c.table or "").casefold() == alias:
                rem_c, other_c = right_c, left_c
            if rem_c is None or other_c is None:
                continue
            rem_real = col_lookup.get(rem_c.name.casefold())
            if not rem_real:
                continue
            local_rel = _find_local_duck_relation(select_node, (other_c.table or "").casefold())
            if local_rel:
                try:
                    krows = mem_con.execute(
                        f'SELECT DISTINCT "{other_c.name}" FROM {local_rel} '
                        f'WHERE "{other_c.name}" IS NOT NULL LIMIT {room + 1}'
                    ).fetchall()
                    if 1 <= len(krows) <= room:
                        literals = [exp.convert(_cell(r[0])) for r in krows]
                        local_filters.append(
                            exp.In(
                                this=exp.Column(this=exp.Identifier(this=rem_real, quoted=True)),
                                expressions=literals,
                            )
                        )
                except Exception:
                    pass

    preagg = _try_build_preagg_plan(select_node, alias, col_lookup)
    col_types = {str(c["name"]): str(c["type"]) for c in info.get("columns", [])}

    with open_readonly_source(
        cfg, secret_resolver=secret_resolver, tables=[str(info["remote_table"])]
    ) as guard:
        dialect = _target_dialect(cfg, guard)
        server = source_push.settle(guard, dialect)[0] if _exact(catalog, dialect) else None

        def _made(query: exp.Expression) -> source_push.Translated | None:
            if server is None:
                return None
            try:
                return source_push.translate_flat(query, info, server)
            except source_push.NotSame:
                return None

        if server is not None:
            # DuckDB applies every filter again, so one that cannot be written is left out.
            # Not after adding up: then the source has to apply them all.
            wanted = len(local_filters)
            local_filters = [
                lf
                for lf in local_filters
                if _made(exp.select("1").from_(exp.table_("t")).where(lf.copy()))
            ]
            if len(local_filters) != wanted:
                preagg = None
        sch = str(info["remote_schema"])
        tbl = str(info["remote_table"])
        from_tbl = (
            exp.Table(this=exp.Identifier(this=tbl, quoted=True))
            if not sch or sch.lower() == "main"
            else exp.Table(
                this=exp.Identifier(this=tbl, quoted=True),
                db=exp.Identifier(this=sch, quoted=True),
            )
        )
        made: source_push.Translated | None = None
        if preagg is not None:
            group_keys, agg_specs, apply_rewrite = preagg
            proj_exprs: list[exp.Expression] = [
                exp.Column(this=exp.Identifier(this=gk, quoted=True)) for gk in group_keys
            ]
            for agg_col, orig_agg, real_col in agg_specs:
                rc = exp.Column(this=exp.Identifier(this=real_col, quoted=True))
                if isinstance(orig_agg, exp.Sum):
                    agg_fn: exp.Expression = exp.Sum(this=rc)
                    col_types[agg_col] = "DOUBLE"
                elif isinstance(orig_agg, exp.Count):
                    agg_fn = exp.Count(this=rc)
                    col_types[agg_col] = "BIGINT"
                elif isinstance(orig_agg, exp.Min):
                    agg_fn = exp.Min(this=rc)
                    col_types[agg_col] = col_types.get(real_col, "DOUBLE")
                else:
                    agg_fn = exp.Max(this=rc)
                    col_types[agg_col] = col_types.get(real_col, "DOUBLE")
                proj_exprs.append(exp.alias_(agg_fn, agg_col, quoted=True))
            push_q = exp.select(*proj_exprs).from_(from_tbl)
            for lf in local_filters:
                push_q = push_q.where(lf)
            push_q = push_q.group_by(
                *[exp.Column(this=exp.Identifier(this=gk, quoted=True)) for gk in group_keys]
            )
            made = _made(_capped(push_q))
            if server is not None and made is None:
                preagg = None
            else:
                pushed_sql = made.sql if made else _render_for(_capped(push_q), dialect)
                fetched_cols, fetched_rows = _exec_fetch_all(guard, pushed_sql)
                apply_rewrite()
        if preagg is None:
            needed_cols: list[str] = []
            seen_needed: set[str] = set()
            used = [
                col.name.casefold()
                for col in select_node.find_all(exp.Column)
                if (col.table or "").casefold() in {alias, ""}
            ]
            used += [str(u.name).casefold() for j in joins for u in j.args.get("using") or []]
            for c_name in used:
                real = col_lookup.get(c_name)
                if real and real.casefold() not in seen_needed:
                    seen_needed.add(real.casefold())
                    needed_cols.append(real)
            if _wants_all(select_node, alias):
                needed_cols = list(all_cols)
            elif not needed_cols:  # COUNT(*) needs the rows, not what is in them
                keyed = [str(c["name"]) for c in info.get("columns", []) if c.get("pk")]
                needed_cols = (keyed or all_cols)[:1]
            proj_cols = [exp.Column(this=exp.Identifier(this=c, quoted=True)) for c in needed_cols]
            push_q = exp.select(*proj_cols).from_(from_tbl)
            for lf in local_filters:
                push_q = push_q.where(lf)
            made = _made(_capped(push_q))
            pushed_sql = made.sql if made else _render_for(_capped(push_q), dialect)
            fetched_cols, fetched_rows = _exec_fetch_all(guard, pushed_sql)
        if made is not None:
            fetched_cols = [str(c.name) for c in made.columns]
            fetched_rows = source_push.values(fetched_rows, made)

    if len(fetched_rows) > FETCH_CAP:
        raise _too_many([str(info["name"])], why)
    temp_name = f"_inplace_rel_{temp_idx}"
    _materialize_rows_in_duckdb(
        mem_con, temp_name, fetched_cols, fetched_rows, col_types, zoned=bool(why)
    )

    store = space_map_store()
    owner_meta = store.source_owner_for_table(cfg.space_id, str(info["name"])) or {}
    rec = PushedQueryRecord(
        source_id=cfg.source_id,
        source_name=cfg.name,
        alias=cfg.alias,
        kind=cfg.kind,
        origin_uri=str(info["origin_uri"]),
        tables=(str(info["name"]),),
        pushed_sql=pushed_sql,
        row_count=len(fetched_rows),
        in_place=True,
        owner_person_id=str(owner_meta.get("owner_person_id") or ""),
        owner_name=str(owner_meta.get("owner_name") or ""),
    )
    return temp_name, rec


def _wants_all(select_node: exp.Select, alias: str) -> bool:
    """``*`` or ``t.*`` in this select list. The star of COUNT(*) asks for no column."""
    for item in select_node.expressions:
        if isinstance(item, exp.Star) or (isinstance(item, exp.Columns)):
            return True
        if isinstance(item, exp.Column) and isinstance(item.this, exp.Star):
            if not item.table or item.table.casefold() == alias:
                return True
    return any(j.args.get("method") for j in select_node.args.get("joins") or [])


def _keys_held_here(
    query: exp.Expression, mem: duckdb.DuckDBPyConnection, room: int
) -> list[exp.Expression]:
    """The values a subquery returns, when every table it reads is already held here.

    Empty when it reads a table still in its source, reads the statement around it, or
    returns none or more than ``room``: then nothing is sent and the whole table is read.
    """
    query = query.unnest()
    root = query.root()
    with_ = root.args.get("with_") or root.args.get("with")
    named = {
        str(c.alias_or_name).casefold(): c
        for c in (with_.expressions if isinstance(with_, exp.With) else [])
    }
    wanted: list[exp.Expression] = []
    todo, seen = [query], set()
    while todo:
        for table in todo.pop().find_all(exp.Table):
            name = str(table.name).casefold()
            if table.catalog or name.startswith(("_pushed_", "_inplace_")):
                continue
            if table.db or name not in named:
                return []
            if name not in seen:
                seen.add(name)
                wanted.append(named[name])
                todo.append(named[name].this)
    steps = ", ".join(
        c.sql(dialect=SERVING_DIALECT) for c in named.values() if any(c is w for w in wanted)
    )
    sql = f"SELECT DISTINCT * FROM ({query.sql(dialect=SERVING_DIALECT)}) AS q LIMIT {room + 1}"
    try:
        rows = mem.execute(f"WITH {steps} {sql}" if steps else sql).fetchall()
    except duckdb.Error:
        return []
    if not rows or len(rows) > room or len(rows[0]) != 1:
        return []
    return [exp.convert(_cell(r[0])) for r in rows if r[0] is not None]


def _find_local_duck_relation(select_node: exp.Select, target_alias: str) -> str | None:
    if not target_alias:
        return None
    for t in select_node.find_all(exp.Table):
        t_alias = (t.alias or t.name).casefold()
        if t_alias != target_alias:
            continue
        if t.catalog == "_space_lake":
            return f'"_space_lake"."{t.db}"."{t.name}"'
        if not t.db and t.name.startswith(("_pushed_", "_inplace_", "space_")):
            return f'"{t.name}"'
    return None


#: Statement as the caller wrote it. Plain-first retries it after a rewrite hits
#: a DuckDB internal error.
_plain_first_source_sql: contextvars.ContextVar[str] = contextvars.ContextVar(
    "plain_first_source_sql", default=""
)


def execute_space_sql(
    sql: str,
    catalog: Mapping[str, Any],
) -> InplaceExecutionResult:
    """Validate and execute ``sql`` with full source pushdown, uncapped rows, and lineage."""
    token = _plain_first_source_sql.set(sql or "")
    try:
        return _run_validated(validate_space_sql(sql, catalog), catalog)
    finally:
        _plain_first_source_sql.reset(token)


def execute_served_sql(sql: str, catalog: Mapping[str, Any]) -> InplaceExecutionResult:
    """Run the SQL that an answer showed once more, the way that answer ran.

    ``sql_used`` is always in the serving dialect. In a MySQL Space the model wrote MySQL, so the
    text goes back to MySQL first: read as it is, its "type" would be a text there, and read as
    the serving dialect, a GROUP BY that only MySQL allows is refused.
    """
    if _read_dialect(catalog) != mysql_dialect.MYSQL:
        return execute_space_sql(sql, catalog)
    try:
        back = sqlglot.transpile(sql, read=SERVING_DIALECT, write=mysql_dialect.MYSQL)
        return execute_space_sql("; ".join(back), catalog)
    except (InplaceQueryError, sqlglot.errors.SqlglotError):
        plan = {**catalog["mysql_dialect"], "read": SERVING_DIALECT}
        return execute_space_sql(sql, {**catalog, "mysql_dialect": plan})


def _run_validated(
    qualified_tree: exp.Expression, catalog: Mapping[str, Any]
) -> InplaceExecutionResult:
    normalized_sql = qualified_tree.sql(dialect=SERVING_DIALECT)

    cte_names = {
        c.alias_or_name.casefold() for c in qualified_tree.find_all(exp.CTE) if c.alias_or_name
    }
    base_tables = _referenced_Base_tables(qualified_tree, cte_names)
    entries_used: dict[str, dict[str, Any]] = {}
    for t in base_tables:
        key, entry = _resolve_table_entry(catalog, t)
        if entry is not None:
            entries_used[key] = entry

    inplace_ids = {
        str(e["source_id"])
        for e in entries_used.values()
        if e.get("in_place") and e.get("kind") != "people_map"
    }
    needed: dict[str, set[str]] = {sid: set() for sid in inplace_ids}
    for entry in entries_used.values():
        if str(entry["source_id"]) in needed:
            needed[str(entry["source_id"])].add(str(entry["remote_table"]))
    dialect_note = _dialect_note(catalog, qualified_tree, entries_used)
    uses_lake = any(not e.get("in_place") for e in entries_used.values())
    uses_map = any(e.get("kind") == "people_map" for e in entries_used.values())

    pushed_queries: list[PushedQueryRecord] = []
    secret_resolver = catalog.get("secret_resolver")
    store = space_map_store()
    space_id = str(catalog["space_id"])
    # Why one source's statement is computed here, that source's clock, and its zone.
    why, clock, zone = "", None, ""

    # Fast Path 1: Pure single connected in-place database (100% pushed down to source!)
    if len(inplace_ids) == 1 and not uses_lake and not uses_map:
        src_id = next(iter(inplace_ids))
        cfg: InplaceSourceConfig = catalog["configs_by_id"][src_id]
        src_tables = {k: v for k, v in catalog["tables"].items() if v.get("source_id") == src_id}
        with open_readonly_source(
            cfg, secret_resolver=secret_resolver, tables=needed[src_id]
        ) as guard:
            dialect = _target_dialect(cfg, guard)
            if _exact(catalog, dialect):
                names = source_push.dry_run(normalized_sql, entries_used.values())
                server, zone = source_push.settle(guard, dialect)
                touched_names = [str(e["name"]) for e in entries_used.values()]
                try:
                    made = source_push.translate(_held(qualified_tree), src_tables, server)
                except source_push.NotSame as exc:
                    why = exc.why
                    clock = source_push.read_clock(qualified_tree, guard, dialect)
                else:
                    pushed_sql, cols = made.sql, distinct_names(names)
                    try:
                        _shown, raw_rows = _exec_fetch_all(guard, pushed_sql)
                    except Exception as exc:
                        raise source_push.plain_error(exc) or exc from None
                    raw_rows = source_push.values(raw_rows, made)
            else:
                pushed_sql, touched_names = _rewrite_for_single_source(
                    qualified_tree, cfg, src_tables, dialect
                )
                cols, raw_rows = _exec_fetch_all(guard, pushed_sql)
        if not why:
            if len(raw_rows) > FETCH_CAP:
                raise _too_many()
            rows = [{cols[i]: _cell(r[i]) for i in range(len(cols))} for r in raw_rows]
            owner_meta = (
                store.source_owner_for_table(space_id, touched_names[0]) if touched_names else None
            ) or {}
            pushed_queries.append(
                PushedQueryRecord(
                    source_id=cfg.source_id,
                    source_name=cfg.name,
                    alias=cfg.alias,
                    kind=cfg.kind,
                    origin_uri=cfg.origin_uri,
                    tables=tuple(touched_names),
                    pushed_sql=pushed_sql,
                    row_count=len(rows),
                    in_place=True,
                    owner_person_id=str(owner_meta.get("owner_person_id") or ""),
                    owner_name=str(owner_meta.get("owner_name") or ""),
                )
            )
            return _finalize_result(
                space_id=space_id,
                sql_used=normalized_sql,
                columns=cols,
                rows=rows,
                entries_used=entries_used,
                pushed_queries=pushed_queries,
                dialect=dialect_note,
            )

    # Fast Path 2: Pure local Space lake (no connected DB, no virtual map tables)
    if not inplace_ids and uses_lake and not uses_map:
        wh = catalog.get("warehouse")
        if wh is None or not Path(wh).is_file():
            raise InplaceQueryError("no_database", "Space warehouse file is unavailable")
        con = open_lake(Path(wh))
        try:
            with _statement_limit(con):
                from dms_executor.sql_loop import align_star_union_sql

                executed_sql = align_star_union_sql(normalized_sql)
                try:
                    cur = con.execute(executed_sql)
                except Exception as exc:
                    source_sql = _plain_first_source_sql.get()
                    if (
                        not _plain_first_execute.get()
                        or "INTERNAL" not in str(exc)
                        or not source_sql
                        or source_sql.strip() == executed_sql.strip()
                    ):
                        raise
                    cur = con.execute(source_sql)
                cols = distinct_names([str(d[0]) for d in (cur.description or [])])
                raw_rows = cur.fetchmany(FETCH_CAP + 1)
                if len(raw_rows) > FETCH_CAP:
                    raise _too_many()
        finally:
            con.close()
        rows = [{cols[i]: _cell(r[i]) for i in range(len(cols))} for r in raw_rows]
        return _finalize_result(
            space_id=space_id,
            sql_used=normalized_sql,
            columns=cols,
            rows=rows,
            entries_used=entries_used,
            pushed_queries=[],
            dialect=dialect_note,
        )

    # Path 3: Federated Cross-Source / People-Map Coordinator (:memory: DuckDB)
    mem = duckdb.connect(":memory:")
    try:
        if zone:
            mem.execute("SET TimeZone = '" + zone.replace("'", "''") + "'")
        # 3a. Register virtual people-map tables if referenced
        for vname in VIRTUAL_MAP_TABLES:
            if vname in entries_used:
                _register_virtual_table(mem, vname, catalog["snapshot"])

        # 3b. Attach local Space lake READ_ONLY if referenced
        work_tree = source_push.pin_clock(qualified_tree.copy(), clock)
        if uses_lake:
            wh = catalog.get("warehouse")
            if wh is None or not Path(wh).is_file():
                raise InplaceQueryError("no_database", "Space warehouse file is unavailable")
            escaped_wh = Path(wh).resolve().as_posix().replace("'", "''")
            mem.execute(f"ATTACH '{escaped_wh}' AS _space_lake (READ_ONLY)")

            def _point_lake(node: exp.Expression) -> exp.Expression:
                if not isinstance(node, exp.Table):
                    return node
                key, entry = _resolve_table_entry(catalog, node)
                if entry is not None and not entry.get("in_place"):
                    sch = str(entry["remote_schema"]) or "main"
                    tbl = str(entry["remote_table"])
                    alias = node.alias or node.name
                    return exp.Table(
                        this=exp.Identifier(this=tbl, quoted=True),
                        db=exp.Identifier(this=sch, quoted=True),
                        catalog=exp.Identifier(this="_space_lake", quoted=True),
                        alias=exp.TableAlias(this=exp.to_identifier(alias)),
                    )
                return node

            work_tree = work_tree.transform(_point_lake)

        # 3c. Attach local file-backed DuckDB sources directly READ_ONLY (zero copy!)
        attached_duck_ids: set[str] = set()
        for src_id in sorted(inplace_ids):
            cfg = catalog["configs_by_id"][src_id]
            if cfg.kind == SERVING_DIALECT and cfg.opener is None:
                db_path = Path(cfg.database).resolve().as_posix().replace("'", "''")
                mem.execute(f"ATTACH '{db_path}' AS \"{cfg.alias}\" (READ_ONLY)")
                attached_duck_ids.add(src_id)
                touched = tuple(
                    str(e["name"]) for e in entries_used.values() if e.get("source_id") == src_id
                )
                owner_meta = (
                    store.source_owner_for_table(space_id, touched[0]) if touched else None
                ) or {}

                def _point_duck_catalog(
                    node: exp.Expression,
                    _alias: str = cfg.alias,
                    _sid: str = src_id,
                ) -> exp.Expression:
                    if not isinstance(node, exp.Table):
                        return node
                    _k, entry = _resolve_table_entry(catalog, node)
                    if entry is not None and entry.get("source_id") == _sid:
                        sch = str(entry["remote_schema"]) or "main"
                        tbl = str(entry["remote_table"])
                        t_alias = node.alias or node.name
                        return exp.Table(
                            this=exp.Identifier(this=tbl, quoted=True),
                            db=exp.Identifier(this=sch, quoted=True),
                            catalog=exp.Identifier(this=_alias, quoted=True),
                            alias=exp.TableAlias(this=exp.to_identifier(t_alias)),
                        )
                    return node

                work_tree = work_tree.transform(_point_duck_catalog)
                pushed_queries.append(
                    PushedQueryRecord(
                        source_id=cfg.source_id,
                        source_name=cfg.name,
                        alias=cfg.alias,
                        kind=SERVING_DIALECT,
                        origin_uri=cfg.origin_uri,
                        tables=touched,
                        pushed_sql=f"ATTACH READ_ONLY ({normalized_sql})",
                        row_count=-1,
                        in_place=True,
                        owner_person_id=str(owner_meta.get("owner_person_id") or ""),
                        owner_name=str(owner_meta.get("owner_name") or ""),
                    )
                )

        remote_ids = inplace_ids - attached_duck_ids
        temp_counter = 0

        # 3d. Push single-source CTEs down to their remote database engine
        w_clause = work_tree.args.get("with") or work_tree.args.get("with_")
        if remote_ids and isinstance(w_clause, exp.With):
            pushed_cte_names: set[str] = set()
            for cte in list(w_clause.expressions):
                if not isinstance(cte, exp.CTE) or not cte.alias_or_name:
                    continue
                other_ctes = cte_names - {cte.alias_or_name.casefold()}
                refs = list(cte.this.find_all(exp.Table))
                if any(not r.db and r.name.casefold() in other_ctes for r in refs):
                    continue
                src_set: set[str] = set()
                valid = True
                for r in refs:
                    if r.catalog in {"_space_lake"} or r.catalog:
                        valid = False
                        break
                    _k, ent = _resolve_table_entry(catalog, r)
                    if ent is None or ent.get("source_id") not in remote_ids:
                        valid = False
                        break
                    src_set.add(str(ent["source_id"]))
                if valid and len(src_set) == 1:
                    target_sid = next(iter(src_set))
                    cfg = catalog["configs_by_id"][target_sid]
                    part = _push_part(cte.this, cfg, catalog, needed[target_sid])
                    if part is None:
                        continue
                    temp_counter += 1
                    tname = f"_pushed_cte_{temp_counter}"
                    _materialize_rows_in_duckdb(mem, tname, part.columns, part.rows)
                    cte.set(
                        "this",
                        sqlglot.parse_one(
                            f'SELECT * FROM "{tname}"', read=SERVING_DIALECT
                        ),
                    )
                    pushed_cte_names.add(cte.alias_or_name.casefold())
                    owner_meta = (
                        store.source_owner_for_table(space_id, part.tables[0])
                        if part.tables
                        else None
                    ) or {}
                    pushed_queries.append(
                        PushedQueryRecord(
                            source_id=cfg.source_id,
                            source_name=cfg.name,
                            alias=cfg.alias,
                            kind=cfg.kind,
                            origin_uri=cfg.origin_uri,
                            tables=part.tables,
                            pushed_sql=part.sql,
                            row_count=len(part.rows),
                            in_place=True,
                            owner_person_id=str(owner_meta.get("owner_person_id") or ""),
                            owner_name=str(owner_meta.get("owner_name") or ""),
                        )
                    )

        # 3e. Push single-source derived subqueries `(SELECT ... GROUP BY ...) sub` down
        if remote_ids:
            for sub in list(work_tree.find_all(exp.Subquery)):
                if not isinstance(sub.this, exp.Query) or sub.root() is not work_tree:
                    continue
                refs = [
                    r
                    for r in sub.this.find_all(exp.Table)
                    if r.db or r.name.casefold() not in cte_names
                ]
                if not refs or _reads_outside(sub.this, refs, catalog):
                    continue
                src_set = set()
                valid = True
                for r in refs:
                    if r.catalog:
                        valid = False
                        break
                    _k, ent = _resolve_table_entry(catalog, r)
                    if ent is None or ent.get("source_id") not in remote_ids:
                        valid = False
                        break
                    src_set.add(str(ent["source_id"]))
                if valid and len(src_set) == 1:
                    target_sid = next(iter(src_set))
                    cfg = catalog["configs_by_id"][target_sid]
                    part = _push_part(sub.this, cfg, catalog, needed[target_sid])
                    if part is None:
                        continue
                    temp_counter += 1
                    tname = f"_pushed_sub_{temp_counter}"
                    _materialize_rows_in_duckdb(mem, tname, part.columns, part.rows)
                    held = exp.Table(this=exp.Identifier(this=tname, quoted=True))
                    if isinstance(sub.parent, (exp.From, exp.Join)):
                        sub_alias = sub.alias or tname
                        held.set("alias", exp.TableAlias(this=exp.to_identifier(sub_alias)))
                        sub.replace(held)
                    else:  # IN (...) or a single value: it stays a query
                        sub.set("this", exp.select("*").from_(held))
                    owner_meta = (
                        store.source_owner_for_table(space_id, part.tables[0])
                        if part.tables
                        else None
                    ) or {}
                    pushed_queries.append(
                        PushedQueryRecord(
                            source_id=cfg.source_id,
                            source_name=cfg.name,
                            alias=cfg.alias,
                            kind=cfg.kind,
                            origin_uri=cfg.origin_uri,
                            tables=part.tables,
                            pushed_sql=part.sql,
                            row_count=len(part.rows),
                            in_place=True,
                            owner_person_id=str(owner_meta.get("owner_person_id") or ""),
                            owner_name=str(owner_meta.get("owner_name") or ""),
                        )
                    )

        # 3f. Push column projection + filters + semi-join keys for any remaining remote tables
        if remote_ids:
            for tbl_node in list(work_tree.find_all(exp.Table)):
                if tbl_node.catalog or (not tbl_node.db and tbl_node.name.casefold() in cte_names):
                    continue
                if tbl_node.name.startswith(("_pushed_", "_inplace_")):
                    continue
                _k, ent = _resolve_table_entry(catalog, tbl_node)
                if ent is None or ent.get("source_id") not in remote_ids:
                    continue
                cfg = catalog["configs_by_id"][str(ent["source_id"])]
                enclosing_sel = tbl_node.find_ancestor(exp.Select)
                if not isinstance(enclosing_sel, exp.Select):
                    continue
                temp_counter += 1
                temp_name, rec = _push_flat_remote_table(
                    enclosing_sel,
                    tbl_node,
                    ent,
                    cfg,
                    mem,
                    temp_counter,
                    catalog,
                    why,
                )
                pushed_queries.append(rec)
                t_alias = tbl_node.alias or tbl_node.name
                tbl_node.replace(
                    exp.Table(
                        this=exp.Identifier(this=temp_name, quoted=True),
                        alias=exp.TableAlias(this=exp.to_identifier(t_alias)),
                    )
                )

        mem.execute("SET enable_external_access = false")
        from dms_executor.sql_loop import align_star_union_sql

        final_sql = align_star_union_sql(work_tree.sql(dialect=SERVING_DIALECT))
        with _statement_limit(mem):
            cur = mem.execute(final_sql)
            cols = distinct_names([str(d[0]) for d in (cur.description or [])])
            raw_rows = cur.fetchmany(FETCH_CAP + 1)
    finally:
        mem.close()
    if len(raw_rows) > FETCH_CAP:
        raise _too_many()

    rows = [{cols[i]: _cell(r[i]) for i in range(len(cols))} for r in raw_rows]
    # Update row_count for attached DuckDB queries now that final rows are known
    resolved_pushed = [
        PushedQueryRecord(
            source_id=pq.source_id,
            source_name=pq.source_name,
            alias=pq.alias,
            kind=pq.kind,
            origin_uri=pq.origin_uri,
            tables=pq.tables,
            pushed_sql=pq.pushed_sql,
            row_count=len(rows) if pq.row_count < 0 else pq.row_count,
            in_place=pq.in_place,
            owner_person_id=pq.owner_person_id,
            owner_name=pq.owner_name,
        )
        for pq in pushed_queries
    ]
    return _finalize_result(
        space_id=space_id,
        sql_used=normalized_sql,
        columns=cols,
        rows=rows,
        entries_used=entries_used,
        pushed_queries=resolved_pushed,
        dialect=dialect_note,
        computed_here=why,
    )


def _finalize_result(
    *,
    space_id: str,
    sql_used: str,
    columns: list[str],
    rows: list[dict[str, Any]],
    entries_used: Mapping[str, dict[str, Any]],
    pushed_queries: list[PushedQueryRecord],
    dialect: dict[str, Any] | None = None,
    computed_here: str = "",
) -> InplaceExecutionResult:
    store = space_map_store()
    sources_by_id: dict[str, dict[str, Any]] = {}
    for entry in entries_used.values():
        sid = str(entry["source_id"])
        owner_meta = store.source_owner_for_table(space_id, str(entry["name"])) or {}
        rec = sources_by_id.get(sid)
        if rec is None:
            rec = {
                "source_id": sid,
                "source_name": str(entry["source_name"]),
                "kind": str(entry["kind"]),
                "origin_uri": str(entry["origin_uri"]).split("#", 1)[0]
                if entry.get("in_place")
                else str(entry["origin_uri"]),
                "in_place": bool(entry.get("in_place")),
                "owner_person_id": str(owner_meta.get("owner_person_id") or ""),
                "owner_name": str(owner_meta.get("owner_name") or ""),
                "owner_location": str(owner_meta.get("location") or ""),
                "tables": [],
            }
            sources_by_id[sid] = rec
        tname = str(entry["name"])
        if tname not in rec["tables"]:
            rec["tables"].append(tname)

    sources_touched = list(sources_by_id.values())
    n_sources = max(len(sources_touched), 1)
    contributing: list[dict[str, Any]] = []
    for src in sources_touched:
        kind = (
            "xlsx"
            if src["kind"] in {"xlsx", "xlsm"}
            else ("csv" if src["kind"] == "csv" else "sql")
        )
        contributing.append(
            {
                "ref_id": src["source_id"],
                "container": src["source_name"],
                "kind": kind,
                "row_count": max(len(rows), 1),
                "contribution": round(1.0 / n_sources, 4),
                "origin_uri": src["origin_uri"],
            }
        )

    pushed_dicts = [pq.as_dict() for pq in pushed_queries]
    token = (
        record_inplace_drillthrough(
            sql_used=sql_used,
            rows=rows,
            pushed_queries=pushed_dicts,
            sources_touched=sources_touched,
            space_id=space_id,
        )
        if rows and contributing
        else None
    )
    return InplaceExecutionResult(
        columns=columns,
        rows=rows,
        truncated=False,
        sql_used=sql_used,
        pushed_queries=pushed_queries,
        sources_touched=sources_touched,
        contributing_sources=contributing,
        drillthrough_token=token,
        dialect=dialect,
        computed_here=computed_here,
    )
