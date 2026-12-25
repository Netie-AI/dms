"""Connector schema listings and the live read-only path (R2-CONNECT-CORE-01).

A harness with no database registers a callable here. Connect reads that
listing. The request body does not get to name tables the connector did not
expose.

Live reads use the source driver. They do not attach another engine. The
handshake has a connect timeout. The query does not: there is no statement
timeout and no row cap. A page is a transport window. Export streams until
the driver is done. Cancel is visible. A high or unknown plan cost warns
and does not run until the caller confirms. Nothing here is truncated in
silence.

The OpenVault secret for a network login is a JSON object with ``user`` and
``password``. It is an argument for the call and is not stored.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from dms_core.control_plane.connect_grants import clean_tables

_lock = threading.Lock()
# The callable receives the resolved credential and must not keep it.
_registry: dict[str, Callable[[str], list[str]]] = {}
_probe_override: Callable[..., dict[str, Any]] | None = None
_onto_hook: Callable[[str, tuple[str, ...]], None] | None = None
_cancel_lock = threading.Lock()
_cancels: dict[str, threading.Event] = {}

# Handshake only. The query itself has no timeout.
CONNECT_HANDSHAKE_S = 5
# Plan cost at or above this warns and waits. Not a row cap.
RUNAWAY_COST = 100_000.0
_PAGE_MAX = 5_000
_FETCH = 200

#: libpq gives a refused connection no SQLSTATE, only its text.
_NO_DATABASE = re.compile(r'database "[^"]*" does not exist')
_AUTH_SQLSTATE = frozenset({"28P01", "28000"})
_PERM_SQLSTATE = frozenset({"42501"})
_NET_SQLSTATE = frozenset({"08001", "08003", "08004", "08006", "57P01", "53300"})
_AUTH_ERRNO = frozenset({1045})
_PERM_ERRNO = frozenset({1044, 1142, 1227})
_NET_ERRNO = frozenset({2002, 2003, 2005, 2006, 2013})
_TLS_ERRNO = frozenset({2026, 3159})

_SYSTEM = {
    "postgresql": {"pg_catalog", "information_schema", "pg_toast"},
    "mysql": {"mysql", "information_schema", "performance_schema", "sys"},
    "mariadb": {"mysql", "information_schema", "performance_schema", "sys"},
    "sqlite": {"temp"},
}


_PROBE_CODES = frozenset(
    {
        "auth",
        "network",
        "permission",
        "tls",
        "auth_method_unsupported",
        "compat_mode_unsupported",
        "compat_mode_unknown",
        "product_not_gauss",
        "product_not_oracle",
        "thick_mode_refused",
        # The login works and may read nothing. An empty list looked like an empty database.
        "no_tables",
        "bad_database",
        "bucket_not_found",
        "wrong_region",
        "bad_parquet",
    }
)


class ConnectProbeError(Exception):
    """Typed probe failure. The message is the code only.

    ``doc`` is set only for auth_method_unsupported, and only to the public
    openGauss driver page. Any other string is dropped.
    """

    def __init__(self, code: str, *, doc: str = "") -> None:
        if code not in _PROBE_CODES:
            code = "network"
            doc = ""
        if code == "auth_method_unsupported":
            from dms_executor.drivers.gauss import AUTH_DOC

            doc = doc if doc == AUTH_DOC else ""
        else:
            doc = ""
        super().__init__(code)
        self.code = code
        self.doc = doc


class ConnectQueryError(Exception):
    """A query the guard or the driver refused. The message is the code only."""

    def __init__(self, code: str) -> None:
        safe = code if code and len(code) <= 80 else "bad_request"
        super().__init__(safe)
        self.code = safe


def register_connector(connector_id: str, list_tables: Callable[[str], list[str]]) -> None:
    if not connector_id or not connector_id.strip():
        raise ValueError("connector_id_required")
    _registry_set(connector_id.strip(), list_tables)


def _registry_set(connector_id: str, list_tables: Callable[[str], list[str]]) -> None:
    with _lock:
        _registry[connector_id] = list_tables


def connector_tables(connector_id: str, credential: str) -> list[str]:
    """Names the connector exposes for this in-memory credential. No row samples.

    ``credential`` is not stored and is not part of any error message.
    """
    with _lock:
        listing = _registry.get(connector_id)
    if listing is None:
        raise KeyError("connector")
    try:
        names = listing(credential)
    except Exception:
        raise ValueError("connector_failed") from None
    return list(clean_tables(names))


def set_probe_override(fn: Callable[..., dict[str, Any]] | None) -> None:
    """Test seam. Production leaves this unset."""
    global _probe_override
    _probe_override = fn


def set_auto_onto_hook(fn: Callable[[str, tuple[str, ...]], None] | None) -> None:
    """R2-AUTO-ONTO-01 registers here. The durable trigger is the job row."""
    global _onto_hook
    _onto_hook = fn


def fire_auto_onto(source_id: str, tables: tuple[str, ...]) -> None:
    hook = _onto_hook
    if hook is not None:
        hook(source_id, tables)
    try:
        from dms_executor.semantic_draft import after_connect

        after_connect(source_id, tables)
    except Exception:
        return


def open_cancel() -> tuple[str, threading.Event]:
    query_id = uuid4().hex
    event = threading.Event()
    with _cancel_lock:
        _cancels[query_id] = event
    return query_id, event


def cancel_live(query_id: str) -> bool:
    with _cancel_lock:
        event = _cancels.get(query_id)
    if event is None:
        return False
    event.set()
    return True


def close_cancel(query_id: str) -> None:
    with _cancel_lock:
        _cancels.pop(query_id, None)


def clear_connectors() -> None:
    global _probe_override, _onto_hook
    with _lock:
        _registry.clear()
    _probe_override = None
    _onto_hook = None
    with _cancel_lock:
        _cancels.clear()


def classify_driver_error(exc: BaseException) -> str:
    """Map a driver failure to auth, network, permission, or tls.

    The driver text is not returned. A probe that does not match a known
    code is ``network`` so the caller still gets a typed failure.
    """
    errno = exc.args[0] if exc.args and isinstance(exc.args[0], int) else None
    sqlstate = getattr(exc, "sqlstate", None)
    if not isinstance(sqlstate, str):
        sqlstate = None
    name = type(exc).__name__.lower()
    if "ssl" in name or "tls" in name or errno in _TLS_ERRNO:
        return "tls"
    if sqlstate in _AUTH_SQLSTATE or errno in _AUTH_ERRNO:
        return "auth"
    if sqlstate in _PERM_SQLSTATE or errno in _PERM_ERRNO:
        return "permission"
    if sqlstate == "3D000" or errno == 1049 or _NO_DATABASE.search(str(exc)):
        return "bad_database"
    if isinstance(exc, (TimeoutError, ConnectionError)) or errno in _NET_ERRNO:
        return "network"
    if sqlstate in _NET_SQLSTATE:
        return "network"
    if sqlstate is not None and sqlstate.startswith("28"):
        return "auth"
    if sqlstate is not None and sqlstate.startswith("08"):
        return "network"
    text = str(exc).lower()
    if "ssl" in text or "tls" in text or "certificate" in text:
        return "tls"
    if "permission" in text or "not authorized" in text:
        return "permission"
    if "password" in text or "authentication" in text or "access denied" in text:
        return "auth"
    return "network"


def classify_query_error(exc: BaseException) -> str:
    """A query failure as a code. Syntax is ``bad_request``. Text is dropped."""
    sqlstate = getattr(exc, "sqlstate", None)
    if sqlstate == "42601":
        return "bad_request"
    if sqlstate in _PERM_SQLSTATE:
        return "permission"
    errno = exc.args[0] if exc.args and isinstance(exc.args[0], int) else None
    if errno in _PERM_ERRNO:
        return "permission"
    return "network" if classify_read_error(exc) == "network" else "bad_request"


def classify_read_error(exc: BaseException) -> str:
    """What stopped a read that had already begun: permission, network, or other.

    A server that goes away in the middle answers with a driver text and no
    SQLSTATE, which ``classify_query_error`` called a bad request: the person was
    told their question was wrong when the line had dropped.
    """
    errno = exc.args[0] if exc.args and isinstance(exc.args[0], int) else None
    sqlstate = getattr(exc, "sqlstate", None)
    if sqlstate in _PERM_SQLSTATE or errno in _PERM_ERRNO | {1143}:
        return "permission"
    if errno in _NET_ERRNO | {0, 1053, 1927} or sqlstate in _NET_SQLSTATE | {"57P02", "57P03"}:
        return "network"
    if isinstance(exc, (TimeoutError, ConnectionError, BrokenPipeError)):
        return "network"
    if type(exc).__name__ in {"OperationalError", "InterfaceError"} and sqlstate is None:
        # psycopg and pymysql raise these without a SQLSTATE only when the line itself broke.
        return "network" if errno is None else "other"
    return "other"


def parse_login(secret: str) -> tuple[str, str]:
    """``{"user", "password"}`` from the OpenVault value. Failure is ``auth``."""
    fields = secret_fields(secret)
    return fields["user"], fields["password"]


def secret_fields(secret: str) -> dict[str, str]:
    """OpenVault JSON. Optional Salesforce fields stay out of errors and logs.

    ``user`` and ``password`` are required. ``token``, ``client_id``, and
    ``client_secret`` are copied only when they are non-empty strings, and
    are otherwise ignored.
    """
    try:
        body = json.loads(secret)
    except (TypeError, ValueError):
        raise ConnectProbeError("auth") from None
    if not isinstance(body, dict):
        raise ConnectProbeError("auth")
    user = body.get("user")
    password = body.get("password")
    if not isinstance(user, str) or not isinstance(password, str) or user == "":
        raise ConnectProbeError("auth")
    out = {"user": user, "password": password}
    for key in ("token", "client_id", "client_secret"):
        value = body.get(key)
        # An empty or non-string optional field is ignored, as before the
        # Salesforce kind existed. Only that driver reads these fields.
        if isinstance(value, str) and value != "":
            out[key] = value
    return out


def _extra(kind: str) -> Any | None:
    """The driver for ``kind`` when its flag is on. Otherwise None."""
    key = (kind or "").strip().lower()
    module = _driver(key)
    if module is None or not module.enabled():
        return None
    return module


def _driver(key: str) -> Any | None:
    if key == "gauss":
        from dms_executor.drivers import gauss

        return gauss
    if key == "oracle":
        from dms_executor.drivers import oracle

        return oracle
    if key == "s3":
        from dms_executor.drivers import s3

        return s3
    if key == "azure_sql":
        from dms_executor.drivers import azure_sql

        return azure_sql
    if key == "azure_blob":
        from dms_executor.drivers import azure_blob

        return azure_blob
    if key == "salesforce":
        from dms_executor.drivers import salesforce

        return salesforce
    return None


def http_governed(kind: str) -> bool:
    """Kinds whose query route is the capped ask, not the uncapped page."""
    key = (kind or "").strip().lower()
    return key in {"s3", "azure_sql", "azure_blob", "salesforce"} and _extra(key) is not None


def _dialect(kind: str) -> str:
    key = (kind or "").strip().lower()
    extra = _extra(key)
    if extra is not None:
        return str(extra.DIALECT)
    if key in {"postgresql", "postgres"}:
        return "postgres"
    if key in {"mysql", "mariadb"}:
        return "mysql"
    if key in {"sqlserver", "tsql"}:
        return "tsql"
    if key == "sqlite":
        return "sqlite"
    raise ConnectQueryError("sql_dialect_unknown")


def guarded_reason(sql: str, *, grantable: set[str], kind: str) -> str | None:
    """None when ``sql`` is one granted read. Otherwise a refusal code.

    Writes, a second statement, ``SELECT INTO``, and row locks are refused
    here. Relations go through the existing structural allow-list.
    """
    import sqlglot
    from sqlglot import exp

    from dms_executor.grant_struct import serve_gap

    dialect = _dialect(kind)
    text = (sql or "").strip()
    if not text:
        return "ungranted:unparsed"
    try:
        trees = [tree for tree in sqlglot.parse(text, read=dialect) if tree is not None]
    except Exception:
        return "ungranted:unparsed"
    if len(trees) != 1:
        return "multi_statement"
    tree = trees[0]
    if not isinstance(tree, exp.Query):
        return "statement_not_allowed"
    names = (
        "Insert",
        "Update",
        "Delete",
        "Drop",
        "Alter",
        "Create",
        "Command",
        "Merge",
        "Copy",
        "Grant",
    )
    write_types = tuple(
        node
        for name in names
        if isinstance(node := getattr(exp, name, None), type)
    )
    for node in tree.walk():
        if isinstance(node, write_types):
            return "statement_not_allowed"
        if isinstance(node, exp.Select) and node.args.get("into") is not None:
            return "statement_not_allowed"
        if isinstance(node, exp.Lock):
            return "statement_not_allowed"
    if dialect == "mysql":
        from dms_executor import mysql_dialect

        if mysql_dialect.enabled():
            why = mysql_dialect.lint_native(text)
            if why:
                return why
    return serve_gap(
        text, grantable=set(grantable), dialect=dialect, warehouse=None, cite_missing=False
    )


def _one_statement(sql: str) -> str:
    text = sql.strip()
    if text.endswith(";"):
        text = text[:-1].rstrip()
    return text


def plan_cost(con: Any, kind: str, statement: str) -> float | None:
    """Total plan cost, or None when the driver has no number. None warns."""
    key = kind.lower()
    if key == "gauss" and _extra(key) is not None:
        key = "postgresql"
    cur = con.cursor()
    try:
        if key in {"postgresql", "postgres"}:
            cur.execute("EXPLAIN (FORMAT JSON) " + statement)
        elif key in {"mysql", "mariadb"}:
            cur.execute("EXPLAIN FORMAT=JSON " + statement)
        else:
            return None
        row = cur.fetchone()
    except Exception:
        # A failed EXPLAIN aborts the transaction. Roll it back so the read
        # still runs and the missing cost stays a warning.
        rollback = getattr(con, "rollback", None)
        if callable(rollback):
            try:
                rollback()
            except Exception:
                return None
        return None
    finally:
        cur.close()
    if not row:
        return None
    payload: Any = row[0]
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", "replace")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return None
    return _find_cost(payload)


def _find_cost(node: Any) -> float | None:
    if isinstance(node, dict):
        for key in ("Total Cost", "query_cost", "cost", "read_cost"):
            found = _as_float(node.get(key))
            if found is not None:
                return found
        for value in node.values():
            found = _find_cost(value)
            if found is not None:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_cost(item)
            if found is not None:
                return found
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _blocked(estimate: float | None, confirm: bool) -> bool:
    if confirm:
        return False
    if estimate is None:
        return True
    return estimate >= RUNAWAY_COST


def probe_source(
    *,
    kind: str,
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    tls: bool = False,
    client_id: str = "",
    client_secret: str = "",
    token: str = "",
) -> dict[str, Any]:
    """Connect, read the server version, and count visible base tables.

    ``tables`` is for the save path. The HTTP test response drops it.
    """
    if _probe_override is not None:
        try:
            return _probe_override(
                kind=kind,
                host=host,
                port=port,
                database=database,
                user=user,
                password=password,
                tls=tls,
                client_id=client_id,
                client_secret=client_secret,
                token=token,
            )
        except ConnectProbeError:
            raise
        except Exception as exc:
            raise ConnectProbeError(classify_driver_error(exc)) from None
    started = time.perf_counter()
    try:
        with _session(
            kind=kind,
            host=host,
            port=port,
            database=database,
            user=user,
            password=password,
            tls=tls,
            client_id=client_id,
            client_secret=client_secret,
            token=token,
        ) as con:
            version = _version(con, kind)
            tables, left_out = _listing(con, kind, database)
            if not tables and not left_out:
                raise ConnectProbeError("no_tables")
            extra = _extra(kind)
            extra_fields: dict[str, Any] = {}
            if extra is not None:
                mapped = None
                mapper = getattr(extra, "schema_map", None)
                if mapper is not None:
                    mapped = mapper(con)
                extra_fields = {
                    "dialect": extra.DIALECT,
                    "keys": extra.keys_payload(con),
                    "prompt": _prompt(extra, tables, mapped),
                }
                if mapped is not None:
                    extra_fields["schema_map"] = mapped
    except ConnectProbeError:
        raise
    except Exception as exc:
        raise ConnectProbeError(classify_driver_error(exc)) from None
    return {
        "ok": True,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "server_version": version[:200],
        "tables_visible": len(tables),
        "tables": tables,
        "tables_left_out": left_out,
        **extra_fields,
    }


def _prompt(extra: Any, tables: list[str], schema: dict[str, Any] | None) -> str:
    if schema is None:
        return str(extra.prompt(tables))
    try:
        return str(extra.prompt(tables, schema))
    except TypeError:
        return str(extra.prompt(tables))


@contextmanager
def _session(
    *,
    kind: str,
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    tls: bool,
    client_id: str = "",
    client_secret: str = "",
    token: str = "",
) -> Iterator[Any]:
    con = _open(
        kind=kind,
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
        tls=tls,
        client_id=client_id,
        client_secret=client_secret,
        token=token,
    )
    try:
        _lock_read_only(con, kind)
        extra = _extra(kind)
        if extra is not None:
            from dms_executor.drivers import DriverError

            try:
                extra.inspect(con)
            except DriverError as exc:
                raise ConnectProbeError(exc.code, doc=exc.doc) from None
        yield con
    finally:
        try:
            con.rollback()
        except Exception:
            pass
        try:
            con.close()
        except Exception:
            pass


def _login_kwargs(
    extra: Any,
    *,
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    tls: bool,
    client_id: str,
    client_secret: str,
    token: str,
) -> dict[str, Any]:
    import inspect

    params = inspect.signature(extra.connect_login).parameters
    kwargs: dict[str, Any] = {
        "host": host,
        "port": int(port),
        "database": database,
        "user": user,
        "password": password,
        "timeout": CONNECT_HANDSHAKE_S,
    }
    if "tls" in params:
        kwargs["tls"] = tls
    if "client_id" in params:
        kwargs["client_id"] = client_id
        kwargs["client_secret"] = client_secret
        kwargs["token"] = token
    return kwargs


def _open(
    *,
    kind: str,
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    tls: bool,
    client_id: str = "",
    client_secret: str = "",
    token: str = "",
) -> Any:
    key = kind.lower()
    try:
        extra = _extra(key)
        if extra is not None:
            from dms_executor.drivers import DriverError

            try:
                return extra.connect_login(
                    **_login_kwargs(
                        extra,
                        host=host,
                        port=port,
                        database=database,
                        user=user,
                        password=password,
                        tls=tls,
                        client_id=client_id,
                        client_secret=client_secret,
                        token=token,
                    )
                )
            except DriverError as exc:
                raise ConnectProbeError(exc.code, doc=exc.doc) from None
        if key in {"postgresql", "postgres"}:
            import psycopg

            from dms_executor.db_connector import PG_KEEPALIVE, keep_unreadable_dates

            pg = psycopg.connect(
                host=host,
                port=int(port),
                user=user,
                password=password,
                dbname=database,
                connect_timeout=CONNECT_HANDSHAKE_S,
                sslmode="require" if tls else "prefer",
                **PG_KEEPALIVE,
            )
            keep_unreadable_dates(pg)
            return pg
        if key in {"mysql", "mariadb"}:
            import pymysql

            kwargs: dict[str, Any] = {
                "host": host,
                "port": int(port),
                "user": user,
                "password": password,
                "database": database,
                "connect_timeout": CONNECT_HANDSHAKE_S,
            }
            if tls:
                import ssl

                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                kwargs["ssl"] = ctx
            from dms_executor.db_connector import mysql_keepalive

            my = pymysql.connect(**kwargs)
            mysql_keepalive(my)
            return my
        if key == "sqlite":
            from dms_executor.db_connector import sqlite_source_path

            path = sqlite_source_path(database)
            con = sqlite3.connect(
                f"file:{quote(str(path))}?mode=ro",
                uri=True,
                timeout=CONNECT_HANDSHAKE_S,
            )
            return con
        if key == "sqlserver":
            import pyodbc

            from dms_executor.db_connector import SourceConfig, _sqlserver_connection_string

            cfg = SourceConfig(
                kind="sqlserver",
                host=host,
                database=database,
                user=user,
                password=password,
                port=port,
                encrypt=True,
                trust_server_certificate=not tls,
            )
            return pyodbc.connect(
                _sqlserver_connection_string(cfg),
                readonly=True,
                timeout=CONNECT_HANDSHAKE_S,
            )
    except ConnectProbeError:
        raise
    except Exception as exc:
        raise ConnectProbeError(classify_driver_error(exc)) from None
    raise ConnectProbeError("network")


def _lock_read_only(con: Any, kind: str) -> None:
    key = kind.lower()
    extra = _extra(key)
    if extra is not None and key == "oracle":
        try:
            extra.lock_read_only(con)
        except Exception:
            raise ConnectProbeError("permission") from None
        return
    if extra is not None and key == "gauss":
        key = "postgresql"
    try:
        if key in {"postgresql", "postgres"}:
            con.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
            con.commit()
            con.execute("SET TRANSACTION READ ONLY")
            return
        if key in {"mysql", "mariadb"}:
            from dms_executor import mysql_dialect

            if mysql_dialect.enabled():
                # Read the setting back; a proxy that drops the SET is refused.
                mysql_dialect.lock_session_read_only(con)
                return
            cur = con.cursor()
            try:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
                con.commit()
                cur.execute("START TRANSACTION READ ONLY")
            finally:
                cur.close()
            return
        if key == "sqlite":
            con.execute("PRAGMA query_only = ON")
    except ConnectProbeError:
        raise
    except Exception:
        raise ConnectProbeError("permission") from None


def _version(con: Any, kind: str) -> str:
    key = kind.lower()
    extra = _extra(key)
    if extra is not None:
        return str(extra.server_version(con))
    if key in {"postgresql", "postgres"}:
        sql = "SELECT current_setting('server_version')"
    elif key in {"mysql", "mariadb"}:
        sql = "SELECT VERSION()"
    elif key == "sqlite":
        sql = "SELECT sqlite_version()"
    else:
        return ""
    cur = con.cursor()
    try:
        cur.execute(sql)
        row = cur.fetchone()
    finally:
        cur.close()
    if not row or row[0] is None:
        return ""
    return str(row[0])


def _tables(con: Any, kind: str, database: str) -> list[str]:
    return _listing(con, kind, database)[0]


def _listing(con: Any, kind: str, database: str) -> tuple[list[str], list[str]]:
    """Tables this path can grant, and the ones it cannot name (a space, Chinese).

    The second list used to be dropped, so ``Purchase Orders`` was missing and
    nothing said so. A Space source queried in place takes any name.
    """
    from dms_executor.db_connector import PG_READABLE

    key = kind.lower()
    extra = _extra(key)
    if extra is not None:
        mapper = getattr(extra, "schema_map", None)
        rest = (mapper(con) or {}).get("left_out") if mapper is not None else None
        return list(extra.visible_tables(con, database)), sorted(rest or {})
    if key in {"mysql", "mariadb"}:
        sql = (
            "SELECT TABLE_SCHEMA, TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_TYPE = 'BASE TABLE' AND TABLE_SCHEMA = %s "
            "ORDER BY TABLE_SCHEMA, TABLE_NAME"
        )
        params: tuple[Any, ...] = (database,)
    elif key == "sqlite":
        sql = (
            "SELECT 'main', name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' "
            "ORDER BY name"
        )
        params = ()
    elif key in {"postgresql", "postgres", "sqlserver"}:
        sql = (
            "SELECT TABLE_SCHEMA, TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_TYPE = 'BASE TABLE'"
            + ("" if key == "sqlserver" else PG_READABLE)
            + " ORDER BY TABLE_SCHEMA, TABLE_NAME"
        )
        params = ()
    else:
        return [], []
    skip = _SYSTEM.get(key, set())
    cur = con.cursor()
    try:
        cur.execute(sql, params) if params else cur.execute(sql)
        rows = cur.fetchall()
    finally:
        cur.close()
    out: list[str] = []
    left_out: list[str] = []
    for schema, name in rows:
        if str(schema).lower() in skip:
            continue
        try:
            qualified = clean_tables([f"{schema}.{name}"])
        except ValueError:
            # ponytail: identifiers outside the grant grammar cannot be granted here.
            # Upgrade path is quoted identifiers once the grant checker accepts them.
            left_out.append(f"{schema}.{name}")
            continue
        out.extend(qualified)
    return out, left_out


def _cell(value: Any) -> Any:
    from decimal import Decimal

    from dms_executor.source_land import json_cell

    if isinstance(value, Decimal):
        return format(value, "f") if value.is_finite() else str(value)
    if value is None or isinstance(value, (str, int, float, bool, dict, list)):
        return json_cell(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "[binary]"
    iso = getattr(value, "isoformat", None)
    if callable(iso):
        try:
            return iso()
        except Exception:
            return "[unreadable]"
    return str(value)


def _columns(description: Any) -> list[str]:
    if not description:
        return []
    from dms_executor.source_land import distinct_names

    return distinct_names([str(item[0]) for item in description])


def _row_dict(columns: list[str], values: tuple[Any, ...]) -> dict[str, Any]:
    return {columns[i]: _cell(values[i]) for i in range(min(len(columns), len(values)))}


def _warning(estimate: float | None) -> dict[str, Any]:
    return {
        "ok": False,
        "error": "runaway",
        "warning": "runaway",
        "estimate": estimate,
        "rows": [],
        "columns": [],
        "complete": False,
        "next_offset": None,
        "cancelled": False,
        "truncated": False,
        "bounded": False,
    }


def _live_cursor(con: Any, kind: str) -> Any:
    """A cursor that leaves the rows on the server until they are asked for.

    The plain psycopg and pymysql cursors hold the whole result in memory, so an
    export of a large table was not a stream at all.
    """
    module = type(con).__module__
    if kind.lower() in {"postgresql", "postgres"} and module.startswith("psycopg"):
        return con.cursor(name=f"dms_{uuid4().hex[:12]}")
    if kind.lower() in {"mysql", "mariadb"} and module.startswith("pymysql"):
        from pymysql.cursors import SSCursor

        return con.cursor(SSCursor)
    return con.cursor()


def _drop(con: Any, cur: Any, kind: str, *, finished: bool) -> None:
    """Close ``cur``. pymysql reads an unfinished result to its end on close, so a
    cancelled export would still pull every row: the line is cut instead."""
    try:
        if not finished and kind.lower() in {"mysql", "mariadb"}:
            force = getattr(con, "_force_close", None)
            if callable(force):
                force()
                # Its destructor would read the rest from a line that is gone.
                if getattr(cur, "_result", None) is not None:
                    cur._result.unbuffered_active = False
                cur._result = cur.connection = None
                return
        cur.close()
    except Exception:  # noqa: BLE001 - close must not mask the real error
        pass


def _paged(con: Any, kind: str, statement: str, page_size: int, offset: int) -> str:
    """The statement cut to one page, in an order that is the same on every page.

    Wrapping it as ``SELECT * FROM (...) LIMIT n`` lost the caller's ORDER BY on
    MariaDB, which drops it inside a derived table: page one of a ranking was not
    the top. And rows that tie, or a statement with no order, may come back in
    another order next time, so a row could be on two pages and another on none.
    Every column is added as a tie-break, after the caller's own order.
    """
    import sqlglot
    from sqlglot import exp

    from dms_executor.demo_warehouse import SERVING_DIALECT

    tail = f"\nLIMIT {int(page_size) + 1} OFFSET {int(offset)}"
    wrapped = f"SELECT * FROM (\n{statement}\n) AS _dms_page{tail}"
    if kind.lower() not in {"postgresql", "postgres", "mysql", "mariadb", SERVING_DIALECT}:
        return wrapped
    try:
        tree = sqlglot.parse_one(
            statement,
            read=SERVING_DIALECT if kind.lower() == SERVING_DIALECT else _dialect(kind),
        )
    except Exception:  # noqa: BLE001 - the guard already parsed it; keep the old shape
        return wrapped
    if any(tree.args.get(part) is not None for part in ("limit", "offset", "fetch")):
        return wrapped
    cur = con.cursor()
    try:
        cur.execute(f"SELECT * FROM (\n{statement}\n) AS _dms_shape LIMIT 0")
        # json (114), xml (142) and point (600) have no order in PostgreSQL.
        ties = [
            str(i)
            for i, col in enumerate(cur.description or [], start=1)
            if not (kind.lower().startswith("postgres") and col[1] in {114, 142, 600})
        ]
    except Exception:  # noqa: BLE001 - two columns with one name cannot be a derived table
        rollback = getattr(con, "rollback", None)
        if callable(rollback):
            rollback()
        ties = [str(i) for i in range(1, len(getattr(tree, "selects", []) or []) + 1)]
        if any(isinstance(node, exp.Star) for node in getattr(tree, "selects", []) or []):
            ties = []
    finally:
        cur.close()
    if not ties:
        return statement + tail
    joiner = ", " if tree.args.get("order") is not None else "\nORDER BY "
    return f"{statement}\n{joiner}{', '.join(ties)}{tail}"


def _ready(
    con: Any,
    *,
    kind: str,
    sql: str,
    grantable: set[str],
    confirm_runaway: bool,
) -> tuple[str, float | None] | dict[str, Any]:
    reason = guarded_reason(sql, grantable=grantable, kind=kind)
    if reason:
        raise ConnectQueryError(reason)
    statement = _one_statement(sql)
    estimate = plan_cost(con, kind, statement)
    if _blocked(estimate, confirm_runaway):
        return _warning(estimate)
    return statement, estimate


def governed_ask(
    *,
    kind: str,
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    sql: str,
    grantable: set[str],
    tls: bool = False,
    client_id: str = "",
    client_secret: str = "",
    token: str = "",
    offset: int = 0,
    page_size: int | None = None,
) -> dict[str, Any]:
    """Schema map plus one capped read. The map has no cell values.

    ``offset`` and ``page_size`` reach the drivers that page (S3, Azure Blob).
    """
    extra = _extra(kind)
    if extra is None or not hasattr(extra, "governed_ask"):
        raise ConnectQueryError("sql_dialect_unknown")
    from dms_executor.drivers import DriverError

    paging: dict[str, Any] = {}
    if hasattr(extra, "governed_export"):
        paging["offset"] = offset
        if page_size is not None:
            paging["page_size"] = page_size
    elif offset:
        # This driver has no second page. Page one again would look like more rows.
        raise ConnectQueryError("paging_unsupported")
    try:
        return extra.governed_ask(
            **paging,
            host=host,
            port=port,
            database=database,
            user=user,
            password=password,
            sql=sql,
            grantable=set(grantable),
            tls=tls,
            client_id=client_id,
            client_secret=client_secret,
            token=token,
        )
    except DriverError as exc:
        raise ConnectQueryError(exc.code) from None
    except ConnectQueryError:
        raise
    except Exception:
        raise ConnectQueryError("bad_request") from None


def iter_governed_export(**kwargs: Any) -> Iterator[dict[str, Any]]:
    """Every row for files in a bucket. One capped page for the other HTTP kinds."""
    extra = _extra(str(kwargs.get("kind") or ""))
    if extra is not None and hasattr(extra, "governed_export"):
        yield from _object_export(extra, kwargs)
        return
    kwargs.pop("cancel", None)
    try:
        body = governed_ask(**kwargs)
    except ConnectQueryError as exc:
        yield {
            "event": "error",
            "error": exc.code,
            "truncated": False,
            "bounded": True,
        }
        return
    yield {
        "event": "header",
        "ok": body.get("ok") is True,
        "estimate": body.get("estimate"),
        "truncated": body.get("truncated") is True,
        "bounded": body.get("bounded") is True,
    }
    if body.get("ok") is not True:
        yield {
            "event": "error",
            "error": str(body.get("error") or "bad_request"),
            "truncated": False,
            "bounded": True,
        }
        return
    for row in body.get("rows") or []:
        yield {"event": "row", "row": row}
    yield {
        "event": "end",
        "complete": body.get("complete") is True,
        "cancelled": False,
        "truncated": body.get("truncated") is True,
        "bounded": body.get("bounded") is True,
    }


def _object_export(extra: Any, kwargs: dict[str, Any]) -> Iterator[dict[str, Any]]:
    from dms_executor.drivers import DriverError

    cancel = kwargs.pop("cancel", None)
    kwargs.pop("kind", None)
    end: dict[str, Any] = {"event": "end", "complete": True, "cancelled": False}
    try:
        rows = extra.governed_export(**kwargs)
        first = next(rows, None)
        yield {"event": "header", "ok": True, "estimate": None, "truncated": False,
               "bounded": False}
        if first is not None:
            yield {"event": "row", "row": first}
            for row in rows:
                if cancel is not None and cancel.is_set():
                    end = {"event": "end", "complete": False, "cancelled": True}
                    break
                yield {"event": "row", "row": row}
    except (DriverError, ConnectQueryError) as exc:
        yield {"event": "error", "error": exc.code, "truncated": False, "bounded": False}
        return
    except Exception:
        yield {"event": "error", "error": "bad_request", "truncated": False, "bounded": False}
        return
    yield {**end, "truncated": False, "bounded": False}


def run_live_select(
    *,
    kind: str,
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    sql: str,
    grantable: set[str],
    tls: bool = False,
    offset: int = 0,
    page_size: int = 500,
    confirm_runaway: bool = False,
    cancel: threading.Event | None = None,
) -> dict[str, Any]:
    """One page of a guarded read. ``complete`` is false when another page exists.

    The LIMIT here is the page, not a cap on the result. The next offset is
    returned. ``truncated`` and ``bounded`` stay false.
    """
    if isinstance(page_size, bool) or not isinstance(page_size, int):
        raise ConnectQueryError("bad_request")
    if page_size < 1 or page_size > _PAGE_MAX or offset < 0:
        raise ConnectQueryError("bad_request")
    if cancel is not None and cancel.is_set():
        return {
            "ok": False,
            "error": "cancelled",
            "warning": None,
            "estimate": None,
            "rows": [],
            "columns": [],
            "complete": False,
            "next_offset": None,
            "cancelled": True,
            "truncated": False,
            "bounded": False,
        }
    try:
        with _session(
            kind=kind,
            host=host,
            port=port,
            database=database,
            user=user,
            password=password,
            tls=tls,
        ) as con:
            ready = _ready(
                con,
                kind=kind,
                sql=sql,
                grantable=grantable,
                confirm_runaway=confirm_runaway,
            )
            if isinstance(ready, dict):
                return ready
            statement, estimate = ready
            extra = _extra(kind)
            if extra is not None:
                wrapped = extra.page_sql(statement, page_size, offset)
            else:
                wrapped = _paged(con, kind, statement, page_size, offset)
            cur = con.cursor()
            try:
                cur.execute(wrapped)
                fetched = cur.fetchall()
                columns = _columns(cur.description)
            finally:
                cur.close()
    except (ConnectProbeError, ConnectQueryError):
        raise
    except Exception as exc:
        raise ConnectQueryError(classify_query_error(exc)) from None
    more = len(fetched) > page_size
    page = fetched[:page_size]
    return {
        "ok": True,
        "error": None,
        "warning": None,
        "estimate": estimate,
        "columns": columns,
        "rows": [_row_dict(columns, tuple(item)) for item in page],
        "complete": not more,
        "next_offset": None if not more else offset + page_size,
        "cancelled": False,
        "truncated": False,
        "bounded": False,
    }


def iter_live_export(
    *,
    kind: str,
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    sql: str,
    grantable: set[str],
    tls: bool = False,
    confirm_runaway: bool = False,
    cancel: threading.Event | None = None,
) -> Iterator[dict[str, Any]]:
    """Stream every row. No LIMIT. Stops on Cancel and says so."""
    try:
        with _session(
            kind=kind,
            host=host,
            port=port,
            database=database,
            user=user,
            password=password,
            tls=tls,
        ) as con:
            ready = _ready(
                con,
                kind=kind,
                sql=sql,
                grantable=grantable,
                confirm_runaway=confirm_runaway,
            )
            if isinstance(ready, dict):
                yield ready
                return
            statement, estimate = ready
            yield {
                "event": "header",
                "ok": True,
                "estimate": estimate,
                "truncated": False,
                "bounded": False,
            }
            cur = _live_cursor(con, kind)
            finished = False
            try:
                cur.execute(statement)
                columns = _columns(cur.description)
                while True:
                    if cancel is not None and cancel.is_set():
                        yield {
                            "event": "end",
                            "complete": False,
                            "cancelled": True,
                            "truncated": False,
                            "bounded": False,
                        }
                        return
                    batch = cur.fetchmany(_FETCH)
                    if not batch:
                        finished = True
                        break
                    for item in batch:
                        yield {"event": "row", "row": _row_dict(columns, tuple(item))}
            finally:
                _drop(con, cur, kind, finished=finished)
    except (ConnectProbeError, ConnectQueryError) as exc:
        yield {"event": "error", "error": exc.code, "truncated": False, "bounded": False}
        return
    except Exception as exc:
        yield {
            "event": "error",
            "error": classify_query_error(exc),
            "truncated": False,
            "bounded": False,
        }
        return
    yield {
        "event": "end",
        "complete": True,
        "cancelled": False,
        "truncated": False,
        "bounded": False,
    }
