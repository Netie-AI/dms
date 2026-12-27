"""Local demo serving warehouse — duckdb.execute lives only in this package.

Synthetic tables (no PII) for personal stress-test. Path via DMS_WAREHOUSE_DB.
Demo uses txn_type='outbound' (Cortex warehouse uses 'OUT' — do not point demo at
Cortex's duckdb file). Uploaded bronze is copied to the engine file by
``warehouse_identity.sync_bronze_to_serving`` instead.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import duckdb

logger = logging.getLogger(__name__)

# Product SQL may not bind this. Oracle and scorer calls may.
RESERVED_PARAM_AS_OF = "reserved_param:as_of"

# The serving file is DuckDB. Callers read this name. They do not write it.
SERVING_DIALECT = "duckdb"

_SEEDED: set[str] = set()

# Last successful execute_sql on this process. Pending until an envelope stamps it.
# ponytail: process-global, one in-flight ask. Upgrade: pass the clock on the call.
_ENGINE_CLOCK: dict[str, str] | None = None
_CLOCK_PENDING = False


class ReservedParamError(Exception):
    """Product SQL named $as_of. The statement was not executed."""


def sql_has_reserved_as_of(sql: str) -> bool:
    """True when sqlglot sees a real $as_of placeholder.

    A `$` inside a string, an identifier, or a comment is not a placeholder.
    Tokenizer only. No regex and no substring scan of the SQL text.
    """
    from sqlglot import tokenize
    from sqlglot.tokens import TokenType

    try:
        tokens = tokenize(sql or "", read=SERVING_DIALECT)
    except Exception:  # noqa: BLE001 - unreadable SQL is not a placeholder
        return False
    saw_param = False
    for tok in tokens:
        if saw_param and tok.token_type == TokenType.VAR and tok.text.lower() == "as_of":
            return True
        saw_param = tok.token_type == TokenType.PARAMETER and tok.text == "$"
    return False


def clear_engine_clock() -> None:
    global _ENGINE_CLOCK, _CLOCK_PENDING
    _ENGINE_CLOCK = None
    _CLOCK_PENDING = False


# Survives clear_engine_clock. stamp copies the clock onto the envelope and
# then drops the process clock, so the scorer reads this log instead.
_CONNECTION_LOG: list[dict[str, str] | None] = []


def clear_connection_log() -> None:
    _CONNECTION_LOG.clear()


def connection_log_len() -> int:
    return len(_CONNECTION_LOG)


def case_connection_read(start: int) -> dict[str, str] | str | None:
    """Connection read published since ``start``.

    None: this case did not connect. ``missing``: ``_read_con_clock`` returned
    no date. A dict is that read (date plus zone).
    """
    new = _CONNECTION_LOG[start:]
    if not new:
        return None
    last = new[-1]
    if last is None:
        return "missing"
    return last


def current_engine_clock() -> dict[str, str] | None:
    if not _ENGINE_CLOCK:
        return None
    return dict(_ENGINE_CLOCK)


def stamp_engine_clock(env: dict[str, Any]) -> dict[str, Any]:
    """Copy this answer's pending SQL clock onto its envelope, then drop it.

    A later answer, including one that ran no SQL, must not inherit it.
    """
    clock = _ENGINE_CLOCK
    if _CLOCK_PENDING and clock and clock.get("engine_as_of") and clock.get("engine_as_of_after"):
        for key in (
            "engine_as_of",
            "engine_as_of_after",
            "engine_timezone",
            "engine_timezone_after",
        ):
            val = clock.get(key)
            if val:
                env[key] = val
    clear_engine_clock()
    return env


def _read_con_clock(con: Any) -> tuple[str | None, str | None]:
    try:
        row = con.execute(
            "SELECT CAST(CURRENT_DATE AS VARCHAR), current_setting('TimeZone')"
        ).fetchone()
    except Exception:  # noqa: BLE001 - clock must not fail the query
        return None, None
    if not row:
        return None, None
    as_of = str(row[0]).strip() if row[0] is not None else ""
    tz = str(row[1]).strip() if row[1] is not None else ""
    return (as_of or None, tz or None)


def _publish_engine_clock(
    before: str | None,
    before_tz: str | None,
    after: str | None,
    after_tz: str | None,
) -> None:
    global _ENGINE_CLOCK, _CLOCK_PENDING
    if not before or not after:
        _CONNECTION_LOG.append(None)
        return
    clock = {
        "engine_as_of": before,
        "engine_as_of_after": after,
        "engine_timezone": before_tz or "",
        "engine_timezone_after": after_tz or "",
    }
    _ENGINE_CLOCK = {k: v for k, v in clock.items() if v}
    _CLOCK_PENDING = True
    _CONNECTION_LOG.append(dict(_ENGINE_CLOCK))


def read_health_engine_clock() -> dict[str, str]:
    """Point read so /health can open a live round. Not the answer SQL connection.

    The case clock is the before/after pair on the connection that ran the SQL.
    """
    try:
        con = connect_readonly()
    except Exception:  # noqa: BLE001 - health must stay up
        return {}
    try:
        as_of, tz = _read_con_clock(con)
    finally:
        con.close()
    if not as_of:
        return {}
    out = {
        "engine_as_of": as_of,
        "engine_as_of_after": as_of,
        "engine_timezone": tz or "",
        "engine_timezone_after": tz or "",
    }
    return {k: v for k, v in out.items() if v}

# Lake handles live in lake_registry: one connection per file, cursors for callers.

DEFAULT_REL = Path("data") / "dms_demo.duckdb"
SCHEMA_VERSION = 5
# Seeder-only marker in a reserved schema. A customer ``meta`` or
# ``_dms_demo_seed`` table in main cannot collide (SCALE-11 spoof guard).
DEMO_SEED_MARKER_SCHEMA = "dms_internal"
DEMO_SEED_MARKER_TABLE = "seed_marker"
DEMO_SEED_MARKER_ROW = "dms_demo_warehouse"
DEMO_SEED_META_KEY = "demo_seed"
REFUSE_UNMARKED_OPERATOR_FILE = "demo_warehouse_refuse:unmarked_operator_file"
_LEGACY_MAIN_MARKER_TABLE = "_dms_demo_seed"

# Tables allowlisted on demo/live manifests
DEMO_TABLES = (
    "transactions",
    "locations",
    "inventory",
    "suppliers",
    "shipments",
    "alerts",
)

#: Origin of a row read from the seeded demo warehouse, not a customer source.
DEMO_WAREHOUSE_ORIGIN = "duckdb://dms_demo/"


def is_demo_warehouse_origin(uri: object) -> bool:
    """True when ``uri`` names the seeded demo warehouse."""
    return str(uri or "").startswith(DEMO_WAREHOUSE_ORIGIN)

_REVENUE_SQL = """
SELECT COALESCE(SUM(quantity_kg * unit_cost_myr), 0)::DOUBLE AS revenue_myr
FROM transactions
WHERE txn_type = 'outbound'
"""


def demo_fixture_path() -> Path:
    """Repo ``data/dms_demo.duckdb``. Not an operator lake."""
    here = Path(__file__).resolve()
    return here.parents[3] / DEFAULT_REL  # packages/executor/dms_executor -> repo


def warehouse_path() -> Path:
    raw = os.environ.get("DMS_WAREHOUSE_DB")
    if raw:
        return Path(raw)
    return demo_fixture_path()


def connect_file(path: Path, *, write: bool = True) -> duckdb.DuckDBPyConnection:
    """Ingest cursor. Caller must close it, or use it as a context manager.

    The default writes. Callers that only read from chat, schema, or value
    paths use ``connect_serving`` instead. ``write=False`` is that same
    serving cursor, for a caller that already has the flag.
    """
    from dms_executor.lake_registry import open_lake

    return open_lake(path, write=write)  # type: ignore[return-value]


def connect_serving(path: Path) -> duckdb.DuckDBPyConnection:
    """Serving cursor. DuckDB opened it read-only, external access off, config locked."""
    from dms_executor.lake_registry import open_lake

    return open_lake(path, write=False)  # type: ignore[return-value]


def _main_table_count(con: duckdb.DuckDBPyConnection) -> int:
    row = con.execute(
        """
        SELECT COUNT(*) FROM information_schema.tables
         WHERE table_schema NOT IN ('information_schema', 'pg_catalog')
        """
    ).fetchone()
    return int(row[0]) if row else 0


def _has_demo_seed_marker(con: duckdb.DuckDBPyConnection) -> bool:
    try:
        has_marker = con.execute(
            """
            SELECT 1 FROM information_schema.tables
             WHERE table_schema = ? AND lower(table_name) = ?
            """,
            [DEMO_SEED_MARKER_SCHEMA, DEMO_SEED_MARKER_TABLE.lower()],
        ).fetchone()
        if not has_marker:
            return False
        return (
            con.execute(
                f"SELECT 1 FROM {DEMO_SEED_MARKER_SCHEMA}.{DEMO_SEED_MARKER_TABLE}"
                " WHERE seeder = ?",
                [DEMO_SEED_MARKER_ROW],
            ).fetchone()
            is not None
        )
    except duckdb.Error:
        return False


def _may_seed_demo_file(con: duckdb.DuckDBPyConnection, *, existed_before: bool) -> bool:
    if not existed_before:
        return True
    if _main_table_count(con) == 0:
        return True
    return _has_demo_seed_marker(con)


def ensure_demo_warehouse(path: Path | None = None) -> Path:
    """Thin-reseed the DMS local demo file. Idempotent within one process.

    Seeds only when the file is missing, has no tables, or carries the
    ``dms_internal.seed_marker`` table this seeder wrote. Never DROP tables in
    an operator file without that marker; logs
    ``REFUSE_UNMARKED_OPERATOR_FILE``.
    A missing path, including a missing ``DMS_WAREHOUSE_DB``, is created.
    The ask path does not use this for a real lake. It uses ``ask_lake``.
    """
    db = path or warehouse_path()
    key = str(db.resolve())
    if key in _SEEDED and db.is_file():
        return db
    db.parent.mkdir(parents=True, exist_ok=True)
    existed_before = db.is_file()

    def _refuse() -> Path:
        logger.warning(REFUSE_UNMARKED_OPERATOR_FILE)
        _SEEDED.add(key)
        return db

    if existed_before:
        con_ro = connect_serving(db)
        try:
            if not _may_seed_demo_file(con_ro, existed_before=True):
                return _refuse()
        finally:
            con_ro.close()

    # Exclusive lease so a concurrent reader does not see a half-seeded file.
    con = connect_file(db, write=True)
    try:
        if key in _SEEDED and db.is_file():
            return db
        if not _may_seed_demo_file(con, existed_before=existed_before):
            return _refuse()
        _seed(con)
        _SEEDED.add(key)
        return db
    finally:
        con.close()


def _seed(con: duckdb.DuckDBPyConnection) -> None:
    for table in (*DEMO_TABLES, "meta", _LEGACY_MAIN_MARKER_TABLE):
        con.execute(f"DROP TABLE IF EXISTS {table}")
    con.execute(f"CREATE SCHEMA IF NOT EXISTS {DEMO_SEED_MARKER_SCHEMA}")
    con.execute(
        f"DROP TABLE IF EXISTS {DEMO_SEED_MARKER_SCHEMA}.{DEMO_SEED_MARKER_TABLE}"
    )

    con.execute("CREATE TABLE meta (key VARCHAR PRIMARY KEY, value VARCHAR)")
    con.execute(
        "INSERT INTO meta VALUES ('schema_version', ?)",
        [str(SCHEMA_VERSION)],
    )
    con.execute(
        "INSERT INTO meta VALUES (?, '1')",
        [DEMO_SEED_META_KEY],
    )
    con.execute(
        f"CREATE TABLE {DEMO_SEED_MARKER_SCHEMA}.{DEMO_SEED_MARKER_TABLE}"
        " (seeder VARCHAR PRIMARY KEY)"
    )
    con.execute(
        f"INSERT INTO {DEMO_SEED_MARKER_SCHEMA}.{DEMO_SEED_MARKER_TABLE}"
        " VALUES (?)",
        [DEMO_SEED_MARKER_ROW],
    )

    con.execute(
        """
        CREATE TABLE locations (
          location_id VARCHAR PRIMARY KEY,
          name VARCHAR,
          capacity_kg DOUBLE,
          current_load_kg DOUBLE,
          location_code VARCHAR,
          is_cold_storage BOOLEAN,
          cctv_camera_id VARCHAR
        )
        """
    )
    con.execute(
        """
        INSERT INTO locations VALUES
          ('WH-A', 'Warehouse A', 100000, 72000, 'WH-A', FALSE, 'CAM-A-01'),
          ('WH-B', 'Warehouse B', 80000, 45000, 'WH-B', FALSE, 'CAM-B-01'),
          ('WH-C', 'Warehouse C', 60000, 58000, 'WH-C', TRUE, 'CAM-C-01'),
          ('WH-D', 'Warehouse D', 120000, 31000, 'WH-D', FALSE, 'CAM-D-01'),
          ('WH-E', 'Warehouse E', 90000, 88000, 'WH-E', FALSE, 'CAM-E-01')
        """
    )

    con.execute(
        """
        CREATE TABLE suppliers (
          supplier_id VARCHAR PRIMARY KEY,
          supplier_name VARCHAR,
          country VARCHAR,
          lead_time_days INTEGER,
          risk_score DOUBLE,
          last_audit_date DATE
        )
        """
    )
    con.execute(
        """
        INSERT INTO suppliers VALUES
          ('SUP-01', 'Northshore Materials', 'MY', 7, 0.22, '2025-01-01'),
          ('SUP-02', 'Peninsula Polymers', 'SG', 12, 0.41, '2026-08-01'),
          ('SUP-03', 'Delta Logistics Co', 'MY', 5, 0.18, '2024-06-01'),
          ('SUP-04', 'Orbit Packing', 'TH', 9, 0.55, '2026-09-01')
        """
    )

    con.execute(
        """
        CREATE TABLE inventory (
          sku VARCHAR,
          location_id VARCHAR,
          quantity_kg DOUBLE,
          reorder_level_kg DOUBLE,
          unit_cost_myr DOUBLE,
          supplier_id VARCHAR,
          category VARCHAR,
          expiry_date DATE
        )
        """
    )
    con.execute(
        """
        INSERT INTO inventory VALUES
          ('RS622XK', 'WH-A', 1200, 500, 4.50, 'SUP-01', 'RAW', NULL),
          ('RS622XKR', 'WH-A', 80, 200, 5.20, 'SUP-01', 'RAW', NULL),
          ('SKU-ALPHA', 'WH-B', 3400, 1000, 2.10, 'SUP-02', 'PACKAGING', NULL),
          ('SKU-BETA', 'WH-B', 900, 400, 8.75, 'SUP-03', 'PACKAGING', NULL),
          ('SKU-GAMMA', 'WH-C', 150, 300, 12.00, 'SUP-04', 'CHEMICALS', '2020-01-15'),
          ('SKU-DELTA', 'WH-D', 60, 250, 6.40, 'SUP-02', 'PARTS', NULL),
          ('SKU-EPSILON', 'WH-E', 2100, 800, 3.25, 'SUP-03', 'PARTS', NULL)
        """
    )

    con.execute(
        """
        CREATE TABLE shipments (
          shipment_id VARCHAR PRIMARY KEY,
          sku VARCHAR,
          destination_location_id VARCHAR,
          quantity_kg DOUBLE,
          status VARCHAR,
          cost_myr DOUBLE
        )
        """
    )
    con.execute(
        """
        INSERT INTO shipments VALUES
          ('SH-100', 'SKU-ALPHA', 'WH-B', 400, 'in_transit', 820),
          ('SH-101', 'SKU-BETA', 'WH-B', 120, 'delivered', 310),
          ('SH-102', 'RS622XK', 'WH-A', 250, 'delayed', 540),
          ('SH-103', 'SKU-GAMMA', 'WH-C', 80, 'in_transit', 190),
          ('SH-104', 'SKU-DELTA', 'WH-D', 200, 'delayed', 460)
        """
    )

    con.execute(
        """
        CREATE TABLE alerts (
          alert_id VARCHAR PRIMARY KEY,
          severity VARCHAR,
          location_id VARCHAR,
          message VARCHAR,
          resolved BOOLEAN
        )
        """
    )
    con.execute(
        """
        INSERT INTO alerts VALUES
          ('AL-1', 'high', 'WH-C', 'Load near capacity', FALSE),
          ('AL-2', 'medium', 'WH-A', 'SKU RS622XKR below reorder', FALSE),
          ('AL-3', 'low', 'WH-B', 'Inbound delayed 1 day', TRUE),
          ('AL-4', 'high', 'WH-E', 'Load near capacity', FALSE),
          ('AL-5', 'medium', 'WH-D', 'SKU-DELTA below reorder', FALSE)
        """
    )

    con.execute(
        """
        CREATE TABLE transactions (
          txn_id VARCHAR PRIMARY KEY,
          sku VARCHAR,
          location_id VARCHAR,
          txn_type VARCHAR,
          quantity_kg DOUBLE,
          unit_cost_myr DOUBLE,
          ts TIMESTAMP
        )
        """
    )
    # Deterministic outbound sales — keep original T001–T008 totals for tests,
    # then add richer rows for charts.
    rows = [
        ("T001", "RS622XK", "WH-A", "outbound", 400.0, 4.50, "2026-06-02 10:00:00"),
        ("T002", "RS622XK", "WH-A", "outbound", 350.0, 4.50, "2026-06-15 11:00:00"),
        ("T003", "RS622XKR", "WH-A", "outbound", 200.0, 5.20, "2026-06-20 09:00:00"),
        ("T004", "SKU-ALPHA", "WH-B", "outbound", 1500.0, 2.10, "2026-07-01 08:00:00"),
        ("T005", "SKU-ALPHA", "WH-B", "outbound", 800.0, 2.10, "2026-07-10 14:00:00"),
        ("T006", "SKU-BETA", "WH-B", "outbound", 600.0, 8.75, "2026-07-12 16:00:00"),
        ("T007", "SKU-GAMMA", "WH-C", "outbound", 220.0, 12.00, "2026-07-18 12:00:00"),
        ("T008", "SKU-BETA", "WH-B", "outbound", 100.0, 8.75, "2026-07-22 10:00:00"),
        ("T009", "RS622XK", "WH-A", "inbound", 500.0, 4.50, "2026-07-05 07:00:00"),
        ("T010", "SKU-ALPHA", "WH-B", "inbound", 2000.0, 2.10, "2026-07-08 07:00:00"),
        ("T011", "SKU-DELTA", "WH-D", "outbound", 180.0, 6.40, "2026-07-20 09:00:00"),
        ("T012", "SKU-EPSILON", "WH-E", "outbound", 900.0, 3.25, "2026-07-21 11:00:00"),
        ("T013", "SKU-BETA", "WH-B", "outbound", 250.0, 8.75, "2026-07-23 15:00:00"),
        ("T014", "RS622XK", "WH-A", "outbound", 120.0, 4.50, "2026-07-24 10:00:00"),
        ("T015", "SKU-ALPHA", "WH-B", "outbound", 400.0, 2.10, "2026-07-25 13:00:00"),
    ]
    con.executemany(
        "INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


def connect_readonly(path: Path | None = None) -> duckdb.DuckDBPyConnection:
    """Serving cursor. DuckDB opened the parent read-only."""
    db = ensure_demo_warehouse(path)
    return connect_serving(db)


def execute_sql(
    sql: str,
    *,
    path: Path | None = None,
    params: Mapping[str, Any] | None = None,
    product: bool = False,
    answer_clock: bool = False,
) -> list[dict[str, Any]]:
    """Run SELECT-shaped SQL; returns list of row dicts.

    product=True refuses a real $as_of placeholder before any execute.
    A $as_of inside a string or comment is not a placeholder. The default
    path auto-binds only a real placeholder, for oracle calls on this file.
    Only an answer publishes the process clock. A later live() must not
    adopt a clock from oracle or serving SQL that never became an answer.
    """
    real_as_of = sql_has_reserved_as_of(sql)
    if product and real_as_of:
        raise ReservedParamError(RESERVED_PARAM_AS_OF)
    from dms_executor.sql_loop import align_star_union_sql

    sql = align_star_union_sql(sql, SERVING_DIALECT)
    con = connect_readonly(path)
    try:
        before, before_tz = _read_con_clock(con)
        bind: dict[str, Any] = dict(params) if params else {}
        if not product and real_as_of and "as_of" not in bind:
            # ponytail: omitted as_of uses this connection's CURRENT_DATE.
            # Offline only (same DuckDB file as submit()). Live must pass the
            # recorded answer-engine date; missing live date is INVALID.
            row = con.execute("SELECT CURRENT_DATE").fetchone()
            bind["as_of"] = row[0] if row else None
        rel = con.execute(sql, bind) if bind else con.execute(sql)
        cols = [d[0] for d in rel.description]
        rows = [dict(zip(cols, row, strict=True)) for row in rel.fetchall()]
        if product:
            try:
                from dms_executor.result_store import store_rows

                store_rows(cols, rows, sql=sql)
            except Exception:
                pass
        after, after_tz = _read_con_clock(con)
        if product or answer_clock:
            _publish_engine_clock(before, before_tz, after, after_tz)
        return rows
    finally:
        con.close()


def total_outbound_revenue(*, path: Path | None = None, answer_clock: bool = False) -> float:
    rows = execute_sql(_REVENUE_SQL, path=path, answer_clock=answer_clock)
    return float(rows[0]["revenue_myr"]) if rows else 0.0
