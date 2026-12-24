"""The per-tenant daily limit on model calls DMS counts itself (HARNESS-BUDGET-01).

OpenVault serves no tenant budget route today, so without a limit of its own
``DMS_HARNESS_SEC=1`` had to refuse every call. This counts calls per tenant per
UTC day in a small SQLite file beside the serving database, so the count
survives a restart and is shared by every DMS process on the machine.

``DMS_BUDGET_CALLS_PER_DAY`` sets the limit (default 200, ``0`` allows none).
A value that is not a whole number, or a file that cannot be written, refuses
the call. When OpenVault serves a tenant budget, its answer is used instead and
this file is not read (founder decision F23).
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

LIMIT_ENV = "DMS_BUDGET_CALLS_PER_DAY"
DEFAULT_LIMIT = 200


def daily_limit() -> int:
    """The configured limit. A value that is not a whole number counts as 0."""
    raw = os.environ.get(LIMIT_ENV, "").strip()
    if not raw:
        return DEFAULT_LIMIT
    return int(raw) if raw.isascii() and raw.isdigit() else 0


def store_path() -> Path:
    warehouse = os.environ.get("DMS_WAREHOUSE_DB", "").strip()
    folder = Path(warehouse).parent if warehouse else Path.home() / ".dms"
    return folder / "model_calls.sqlite"


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def _open() -> sqlite3.Connection:
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    con.execute(
        "CREATE TABLE IF NOT EXISTS model_calls "
        "(tenant TEXT, day TEXT, used INTEGER NOT NULL, PRIMARY KEY (tenant, day))"
    )
    return con


def used_today(tenant: str) -> int:
    with closing(_open()) as con:
        row = con.execute(
            "SELECT used FROM model_calls WHERE tenant = ? AND day = ?", (tenant, _today())
        ).fetchone()
    return int(row[0]) if row else 0


def writable() -> bool:
    """False when the count cannot be stored, such as on a full disk."""
    try:
        with closing(_open()) as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute("INSERT OR REPLACE INTO model_calls VALUES ('_probe', '', 0)")
            con.execute("COMMIT")
    except (OSError, sqlite3.Error):
        return False
    return True


def reserve(tenant: str, cost: int = 1) -> bool:
    """Count ``cost`` calls and return True, or return False and count nothing."""
    limit = daily_limit()
    if cost < 1 or cost > limit:
        return False
    try:
        with closing(_open()) as con:
            con.execute("BEGIN IMMEDIATE")
            day = _today()
            row = con.execute(
                "SELECT used FROM model_calls WHERE tenant = ? AND day = ?", (tenant, day)
            ).fetchone()
            used = int(row[0]) if row else 0
            if used + cost > limit:
                con.execute("ROLLBACK")
                return False
            con.execute(
                "INSERT OR REPLACE INTO model_calls (tenant, day, used) VALUES (?, ?, ?)",
                (tenant, day, used + cost),
            )
            con.execute("COMMIT")
    except (OSError, sqlite3.Error):
        return False
    return True
