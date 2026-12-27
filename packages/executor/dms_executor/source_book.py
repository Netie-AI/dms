"""What the connect page asks for: test a source, say what is wrong in plain words,
and take the daily copy. ``DMS_SOURCES_PAGE``, off until the digit 1.

The page has one book: the Space's connected sources (``dms_core.people_map``). A
``live`` source is asked where it is (``inplace_query``). A ``daily`` one is copied to
the lake (``db_connector``, ``object_store``) and the copy is asked. The login is an
OpenVault reference in both cases. Nothing here stores, logs or returns a password.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from dms_core.people_map import InplaceSourceConfig, space_map_store

from dms_executor.connectors import ConnectProbeError, classify_read_error

FLAG = "DMS_SOURCES_PAGE"
#: A copy is due this long after the last good one. Ten minutes short of a day, so the
#: check that runs every ten minutes does not drift later each morning.
DUE_AFTER = timedelta(hours=23, minutes=50)
#: A copy that failed is tried again after this long.
RETRY_AFTER = timedelta(minutes=45)
#: Tables up to this many rows are counted. A longer one shows the server's own estimate,
#: because counting it can take minutes on somebody's live system.
COUNT_UP_TO = 1_000_000

Login = Callable[[str], tuple[str, str]]

#: kind, name on the page, default port, what the address and the name mean
KINDS: tuple[dict[str, Any], ...] = (
    {"kind": "postgresql", "label": "PostgreSQL", "port": 5432, "place": "Database name"},
    {"kind": "mysql", "label": "MySQL or MariaDB", "port": 3306, "place": "Database name"},
    {
        "kind": "sqlserver",
        "label": "SQL Server or Azure SQL",
        "port": 1433,
        "place": "Database name",
    },
    {"kind": "s3", "label": "Files in Amazon S3", "port": 443, "place": "Bucket, or bucket/folder"},
    {
        "kind": "azure_blob",
        "label": "Files in Azure Blob Storage",
        "port": 443,
        "place": "Container, or container/folder",
    },
)
_FILES = frozenset({"s3", "azure_blob"})

#: A code, what happened, and what to do. Every code the page can show.
EXPLAIN: dict[str, tuple[str, str]] = {
    "auth": (
        "The server refused the login.",
        "Check the user name and the password. Type the password again, without a space at the "
        "end. If they are right, ask the owner whether this login may connect from this machine.",
    ),
    "network": (
        "Nothing answered at that address.",
        "Check the address and the port. If the server is inside an office network, its firewall "
        "must let this machine in.",
    ),
    "tls": (
        "The secure connection could not be checked.",
        "The server's certificate does not match its address or is signed by nobody this machine "
        "knows. Use the exact name on the certificate, or choose Encrypted without the check.",
    ),
    "permission": (
        "The login works, but it may not read this.",
        "Ask the owner to give this login read access (SELECT) to the tables you need.",
    ),
    "bad_database": (
        "The server answered, and it has no database of that name.",
        "Check the spelling of the database name.",
    ),
    "no_tables": (
        "The login works and may read no table.",
        "Ask the owner to give this login read access (SELECT), or check the database name.",
    ),
    "bucket_not_found": (
        "There is no bucket or container of that name.",
        "Check the spelling. Capital letters count.",
    ),
    "wrong_region": (
        "The bucket is in another region.",
        "Use the address of its region, for example s3.ap-southeast-1.amazonaws.com.",
    ),
    "byte_limit": (
        "A table is larger than DMS is set to fetch.",
        "Leave it out, or ask the administrator to raise DMS_OBJECT_TABLE_MB.",
    ),
    "listing_cut": (
        "The folder holds more files than DMS lists, so part of it was not seen.",
        "Point the source at one folder of the bucket.",
    ),
    "files_do_not_match": (
        "The files of one folder do not have the same columns.",
        "Give each kind of file its own folder.",
    ),
    "changed_while_reading": (
        "A file was replaced while DMS was reading it.",
        "Nothing was changed in DMS. Try again when the upload is done.",
    ),
    "not_utf8": (
        "A CSV file is not saved as UTF-8.",
        "In Excel, save it as CSV UTF-8 and upload it again.",
    ),
    "bad_csv": ("A CSV file could not be read.", "Open it and look for a broken line."),
    "bad_parquet": ("A Parquet file could not be read.", "Ask whoever writes it to check it."),
    "table_gone": (
        "A table that was chosen is not there any more.",
        "Test the source again and choose the tables again.",
    ),
    "driver_missing": (
        "This machine has no driver for that kind of database.",
        "Ask the administrator to add it.",
    ),
    "vault": (
        "OpenVault did not keep or return the login.",
        "Ask the administrator to check that OpenVault is running and unsealed.",
    ),
    "refused": (
        "The compliance gate did not allow the copy.",
        "Ask the administrator to check that Cortex is running.",
    ),
    "error": (
        "Something went wrong that DMS has no name for.",
        "Try again. If it happens again, tell the administrator the time it happened.",
    ),
}


class SourceProblem(Exception):
    """A named failure. The message is the code only."""

    def __init__(self, code: str) -> None:
        self.code = code if code in EXPLAIN else "error"
        super().__init__(self.code)

    def as_dict(self) -> dict[str, str]:
        return problem(self.code)


def problem(code: str) -> dict[str, str]:
    known = code if code in EXPLAIN else "error"
    said, fix = EXPLAIN[known]
    return {"code": known, "said": said, "fix": fix}


def enabled() -> bool:
    return os.environ.get(FLAG, "").strip() == "1"


def kinds() -> list[dict[str, Any]]:
    """The kinds this installation can read, and why it cannot read the others."""
    import importlib.util

    from dms_executor.connectors import _driver

    out = []
    for item in KINDS:
        kind, why = item["kind"], ""
        if kind in _FILES:
            driver = _driver(kind)
            if driver is None or not driver.enabled():
                why = f"Off. The administrator turns it on with {driver.FLAG}=1." if driver else ""
        else:
            needs = {"postgresql": "psycopg", "mysql": "pymysql", "sqlserver": "pyodbc"}[kind]
            if importlib.util.find_spec(needs) is None:
                why = EXPLAIN["driver_missing"][0]
        out.append({**item, "available": not why, "why": why, "files": kind in _FILES})
    return out


def _db_config(
    kind: str, host: str, port: int, database: str, user: str, password: str, tls: str
) -> Any:
    from dms_executor.db_connector import SourceConfig

    return SourceConfig(
        kind="mysql" if kind == "mariadb" else kind,  # type: ignore[arg-type]
        host=host,
        port=port or None,
        database=database,
        user=user,
        password=password,
        encrypt=tls != "off",
        trust_server_certificate=tls == "encrypted",
        connect_timeout=10,
    )


@contextmanager
def _named() -> Any:
    """Turn whatever a driver raises into a code the page can explain."""
    from dms_executor.db_connector import SourceConnectionError
    from dms_executor.drivers import DriverError

    try:
        yield
    except SourceProblem:
        raise
    except (ConnectProbeError, DriverError) as exc:
        raise SourceProblem(exc.code) from None
    except SourceConnectionError as exc:
        missing = "not installed" in str(exc)
        raise SourceProblem("driver_missing" if missing else exc.code or "network") from None
    except Exception as exc:  # noqa: BLE001 - named, and the driver's text is not echoed
        code = classify_read_error(exc)
        raise SourceProblem(code if code != "other" else "error") from None


def look(
    *, kind: str, host: str, port: int, database: str, user: str, password: str, tls: str
) -> dict[str, Any]:
    """Connect, and list what the login may read with its size. No row is returned."""
    with _named():
        if kind in _FILES:
            return _look_at_files(kind, host, port, database, user, password, tls)
        return _look_at_database(_db_config(kind, host, port, database, user, password, tls))


def _look_at_database(cfg: Any) -> dict[str, Any]:
    from dms_executor.db_connector import connect, list_source_tables, list_source_views, tls_mode

    with connect(cfg) as con:
        tables = list_source_tables(cfg, con=con)
        views = list_source_views(cfg, con=con)
        if not tables and not views:
            raise SourceProblem("no_tables")
        guess = _estimates(cfg, con)
        shown = []
        for item, view in [(t, False) for t in tables] + [(v, True) for v in views]:
            rows, about = _count(cfg, con, item, guess.get((item.schema, item.name)), view)
            shown.append(
                {"name": item.qualified, "rows": rows, "about": about, "view": view, "problem": ""}
            )
    return {"tables": shown, "left_out": [], "line": tls_mode(cfg)}


def _estimates(cfg: Any, con: Any) -> dict[tuple[str, str], int]:
    """The server's own idea of each table's length. Free to ask, and rough."""
    sql = {
        "postgresql": "SELECT n.nspname, c.relname, greatest(c.reltuples, "
        "pg_relation_size(c.oid) / 400)::bigint FROM pg_catalog.pg_class c "
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind IN ('r', 'p')",
        "mysql": "SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_ROWS FROM INFORMATION_SCHEMA.TABLES "
        "WHERE TABLE_SCHEMA = DATABASE()",
        "sqlserver": "SELECT s.name, t.name, SUM(p.rows) FROM sys.tables t "
        "JOIN sys.schemas s ON s.schema_id = t.schema_id "
        "JOIN sys.partitions p ON p.object_id = t.object_id AND p.index_id IN (0, 1) "
        "GROUP BY s.name, t.name",
    }.get(cfg.kind)
    if sql is None:
        return {}
    cur = con.cursor()
    try:
        cur.execute(sql)
        return {(str(a), str(b)): int(n or 0) for a, b, n in cur.fetchall()}
    except Exception:  # noqa: BLE001 - no estimate means "not known", never a wrong number
        _recover(con)
        return {}
    finally:
        cur.close()


def _recover(con: Any) -> None:
    rollback = getattr(con, "rollback", None)
    if callable(rollback):
        rollback()


def _count(cfg: Any, con: Any, item: Any, guess: int | None, view: bool) -> tuple[int | None, bool]:
    """(rows, whether it is an estimate). ``None`` when nobody knows without a long read."""
    from dms_executor.db_connector import _quote_ident

    if view:
        return None, False  # counting a view runs it
    if guess is not None and guess > COUNT_UP_TO:
        return guess, True
    if guess is None and cfg.kind != "sqlite":
        return None, False
    cur = con.cursor()
    try:
        cur.execute(
            f"SELECT COUNT(*) FROM {_quote_ident(cfg, item.schema)}.{_quote_ident(cfg, item.name)}"
        )
        return int(cur.fetchone()[0]), False
    except Exception:  # noqa: BLE001 - one table this login may not read
        _recover(con)
        return None, False
    finally:
        cur.close()


def _store(
    kind: str, host: str, port: int, database: str, user: str, password: str, tls: str
) -> tuple[Any, str]:
    from dms_executor.connectors import _driver

    driver = _driver(kind)
    if driver is None or not driver.enabled():
        raise SourceProblem("driver_missing")
    return driver.open_store(
        host=host,
        port=port or driver.DEFAULT_PORT,
        database=database,
        user=user,
        password=password,
        tls=tls != "off",
        timeout=10,
    )  # type: ignore[no-any-return]


def _look_at_files(
    kind: str, host: str, port: int, database: str, user: str, password: str, tls: str
) -> dict[str, Any]:
    from dms_executor.drivers import object_store

    store, prefix = _store(kind, host, port, database, user, password, tls)
    found = object_store.listing(store, prefix=prefix)
    if not found.tables:
        raise SourceProblem("no_tables")
    shown = [
        {
            "name": t.name,
            "rows": None,
            "about": False,
            "view": False,
            "files": len(t.files),
            "bytes": t.size,
            "problem": t.problem,
        }
        for t in found.tables
    ]
    left = [{"name": k, "why": v} for k, v in sorted(found.left_out.items())]
    return {
        "tables": shown,
        "left_out": left[:50],
        "left_out_count": len(left),
        "listing_complete": found.complete,
        "line": "verified" if tls != "off" or port in {0, 443} else "not_required",
    }


# ------------------------------------------------------------------ the daily copy
_COPYING = threading.Lock()


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parsed(text: Any) -> datetime | None:
    try:
        return datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def due(cfg: InplaceSourceConfig, now: datetime | None = None) -> bool:
    if cfg.mode != "daily":
        return False
    at = now or _now()
    tried, read = (
        _parsed(cfg.settings.get("last_try_at")),
        _parsed(cfg.settings.get("last_read_at")),
    )
    if tried is not None and at - tried < RETRY_AFTER:
        return False
    return read is None or at - read >= DUE_AFTER


def copy_source(
    cfg: InplaceSourceConfig, *, login: Login, path: Path | None = None
) -> dict[str, Any]:
    """Copy the chosen tables now. The old copy stays until the new one is whole.

    The outcome is written on the source either way, so the page can say when it was
    last read and what went wrong.
    """
    store = space_map_store()
    started = _now()
    store.change_inplace(cfg.space_id, cfg.source_id, last_try_at=_stamp(started))
    try:
        # One copy at a time: two would only wait for each other at the lake file.
        with _COPYING, _named():
            user, password = _login(cfg, login)
            rows = _copy(cfg, user, password, path)
    except SourceProblem as exc:
        store.change_inplace(
            cfg.space_id, cfg.source_id, last_error=exc.code, last_error_at=_stamp(_now())
        )
        raise
    store.change_inplace(
        cfg.space_id,
        cfg.source_id,
        last_read_at=_stamp(started),
        last_error=None,
        last_error_at=None,
        copied=rows,
    )
    _clean_again(cfg, rows, path)
    return {"tables": rows, "read_at": _stamp(started)}


def _clean_again(cfg: InplaceSourceConfig, rows: list[dict[str, Any]], path: Path | None) -> None:
    """SPACE-CLEAN-01: a fresh copy gets the fixes the person approved (DMS_SPACE_CLEAN)."""
    from dms_executor import space_clean

    if not space_clean.enabled():
        return
    try:
        space_clean.after_copy(cfg.space_id, [str(r["table"]) for r in rows], path=path)
    except Exception as exc:  # noqa: BLE001 - the copy itself is whole; the page shows the receipt
        logging.getLogger(__name__).warning(
            "clean after copy %s: %s", cfg.source_id, type(exc).__name__
        )


def _login(cfg: InplaceSourceConfig, login: Login) -> tuple[str, str]:
    try:
        return login(cfg.cred_ref)
    except Exception:  # noqa: BLE001 - the vault's own text is not shown
        raise SourceProblem("vault") from None


def _copy(
    cfg: InplaceSourceConfig, user: str, password: str, path: Path | None
) -> list[dict[str, Any]]:
    tls = line(cfg)
    if cfg.kind in _FILES:
        return _copy_files(cfg, user, password, path, tls)
    from dms_executor.db_connector import COPY_MAX_ROWS, ingest_source_database

    source = _db_config(cfg.kind, cfg.host, cfg.port, cfg.database, user, password, tls)
    got = ingest_source_database(
        source,
        tables=list(cfg.tables),
        max_rows=COPY_MAX_ROWS,
        path=path,
        space_id=cfg.space_id,
    )
    if got.skipped:
        # A chosen table went missing. The rest was copied; saying nothing would leave
        # an old copy of that one answering.
        space_map_store().change_inplace(cfg.space_id, cfg.source_id, missing=got.skipped)
    else:
        space_map_store().change_inplace(cfg.space_id, cfg.source_id, missing=None)
    return [
        {
            "name": p.source.split("#", 1)[1],
            "table": p.bronze_table,
            "rows": p.row_count,
            "cut": p.truncated,
        }
        for p in got.pulls
    ]


def _copy_files(
    cfg: InplaceSourceConfig, user: str, password: str, path: Path | None, tls: str
) -> list[dict[str, Any]]:
    import uuid

    from dms_executor.bronze import claim_source_table_name, ident_safe, mint_extracted_at
    from dms_executor.drivers import object_store
    from dms_executor.source_land import Landing, ReadyTable, land

    store, prefix = _store(cfg.kind, cfg.host, cfg.port, cfg.database, user, password, tls)
    found = object_store.listing(store, prefix=prefix)
    local = object_store.fetch_named(store, found, cfg.tables)
    at = mint_extracted_at()
    landings = []
    for item in local:
        source = f"{cfg.origin_uri}#{item.name}"
        name, _note = claim_source_table_name(
            stem=ident_safe(f"{cfg.alias}_{item.name}"[:60]),
            source=source,
            path=path,
            space_id=cfg.space_id,
        )
        with object_store.opened([item]) as con:
            ((rows,),) = con.execute(f'SELECT count(*) FROM "{item.name}"').fetchall()
        landings.append(
            Landing(
                table=name,
                spool=ReadyTable(item.select, item.columns, int(rows)),
                source=source,
                ingest_id=str(uuid.uuid4()),
                ref_id=str(uuid.uuid4()),
                truncated=False,
                extracted_at=at,
                space_id=cfg.space_id,
            )
        )
    landed = land(landings, path=path)
    return [
        {"name": item.name, "table": table, "rows": landing.spool.rows, "cut": False}
        for item, landing, table in zip(local, landings, landed, strict=True)
    ]


def line(cfg: InplaceSourceConfig) -> str:
    """``verified``, ``encrypted`` or ``off``."""
    chosen = cfg.settings.get("tls")
    if chosen in {"verified", "encrypted", "off"}:
        return str(chosen)
    return "encrypted" if cfg.tls else "off"


def forget_schema(cfg: InplaceSourceConfig) -> None:
    """The next question reads the table list again."""
    from dms_executor.inplace_query import _CACHE_LOCK, _SCHEMA_CACHE, _SOURCE_DOWN

    with _CACHE_LOCK:
        _SCHEMA_CACHE.pop((cfg.space_id, cfg.source_id), None)
        _SOURCE_DOWN.pop((cfg.space_id, cfg.source_id), None)


def drop_copies(cfg: InplaceSourceConfig, names: Sequence[str], *, path: Path | None = None) -> int:
    """Take copied tables out of the lake, when a person unticks them. The source keeps
    its own. Returns how many went."""
    from dms_executor.source_land import unland

    gone = {n.casefold() for n in names}
    held = [c for c in cfg.settings.get("copied") or [] if str(c["name"]).casefold() in gone]
    if held:
        unland([str(c["table"]) for c in held], space_id=cfg.space_id, path=path)
        rest = [c for c in cfg.settings["copied"] if c not in held]
        space_map_store().change_inplace(cfg.space_id, cfg.source_id, copied=rest)
    return len(held)


def copy_due(
    *, login: Login, allowed: Callable[[InplaceSourceConfig], bool], path: Path | None = None
) -> dict[str, str]:
    """Copy every daily source that is due. One that fails does not stop the others."""
    done: dict[str, str] = {}
    store = space_map_store()
    for space_id in store.spaces_with_inplace():
        for cfg in store.list_inplace_sources(space_id):
            if not due(cfg):
                continue
            if not allowed(cfg):
                now = _stamp(_now())
                store.change_inplace(
                    space_id,
                    cfg.source_id,
                    last_try_at=now,
                    last_error="refused",
                    last_error_at=now,
                )
                done[cfg.source_id] = "refused"
                continue
            try:
                copy_source(cfg, login=login, path=path)
                done[cfg.source_id] = "ok"
            except SourceProblem as exc:
                done[cfg.source_id] = exc.code
            except Exception:  # noqa: BLE001 - the next source still gets its turn
                done[cfg.source_id] = "error"
    return done


def note_live_read(cfg: InplaceSourceConfig, code: str | None) -> None:
    """When a live source was last read, and what went wrong last. For sources of the page."""
    if not cfg.settings or cfg.mode != "live":
        return
    now = _now()
    store = space_map_store()
    if code is not None:
        store.change_inplace(
            cfg.space_id, cfg.source_id, last_error=code, last_error_at=_stamp(now)
        )
        return
    last = _parsed(cfg.settings.get("last_read_at"))
    if last is None or cfg.settings.get("last_error") or now - last > timedelta(minutes=1):
        store.change_inplace(
            cfg.space_id,
            cfg.source_id,
            last_read_at=_stamp(now),
            last_error=None,
            last_error_at=None,
        )
