"""The date a Space counts from, and saying which date an answer used (TRIAL-01).

A books extract stops at a month end. Aged from the server's clock, every open
invoice is weeks older than the company says it is, and the answer did not say
which day it used. A steward sets the Space's date; the model is told it, the
statement may not read the clock, and any answer counted from a date says so.
"""

from __future__ import annotations

import threading
from datetime import date
from pathlib import Path

from sqlglot import exp, parse_one

from dms_executor.demo_grants import canonical_space_id
from dms_executor.demo_warehouse import (
    SERVING_DIALECT,
    connect_file,
    connect_serving,
    warehouse_path,
)

_TABLE = "main._space_period"
_LOCK = threading.Lock()
_CLOCK = {"now", "today", "get_current_date", "getdate", "sysdate", "current_date"}


def set_period_end(
    *, space_id: str, day: str | None, actor: str, path: Path | None = None
) -> str | None:
    """Store (or with ``day=None`` clear) the Space's date. ISO ``YYYY-MM-DD`` only."""
    value = None if day is None else date.fromisoformat(day.strip()).isoformat()
    space = canonical_space_id(space_id)
    target = Path(path) if path else warehouse_path()
    with _LOCK:
        con = connect_file(target, write=True)
        try:
            con.execute(
                f"CREATE TABLE IF NOT EXISTS {_TABLE} "
                "(space_id VARCHAR PRIMARY KEY, day VARCHAR, set_by VARCHAR)"
            )
            con.execute(f"DELETE FROM {_TABLE} WHERE space_id = ?", [space])
            if value:
                con.execute(f"INSERT INTO {_TABLE} VALUES (?, ?, ?)", [space, value, actor])
        finally:
            con.close()
    return value


def period_end(space_id: str | None, path: Path | None = None) -> str | None:
    """The steward's date for this Space, or None when none is set."""
    if not space_id:
        return None
    target = Path(path) if path else warehouse_path()
    if not target.exists():
        return None
    try:
        con = connect_serving(target)
        try:
            row = con.execute(
                f"SELECT day FROM {_TABLE} WHERE space_id = ?",
                [canonical_space_id(space_id)],
            ).fetchone()
        finally:
            con.close()
    except Exception:  # noqa: BLE001 - no table means no date was ever set
        return None
    return str(row[0]) if row and row[0] else None


def prompt_block(day: str) -> str:
    return (
        f"<today>\n{day}\nA steward set this as today's date for this Space. Count ages, "
        f"overdue days and words like this month from DATE '{day}'. Do not read the "
        "clock (CURRENT_DATE, now).\n</today>"
    )


def reads_clock(sql: str, dialect: str) -> bool:
    """True when the statement asks the server what day it is."""
    try:
        tree = parse_one(sql, read=dialect or SERVING_DIALECT)
    except Exception:  # noqa: BLE001 - other gates refuse what cannot be read
        return False
    if tree.find(exp.CurrentDate, exp.CurrentTimestamp, exp.CurrentDatetime):
        return True
    if any(
        str(n.this).casefold() in _CLOCK and not n.expressions for n in tree.find_all(exp.Anonymous)
    ):
        return True
    # SQLite reads the clock through the word itself: date('now'), julianday('now').
    return any(x.is_string and x.this.casefold() == "now" for x in tree.find_all(exp.Literal))


def counted_from(sql: str, dialect: str, day: str | None, *, today: date | None = None) -> str:
    """The sentence naming the date this statement counted from, or ''."""
    now = today or date.today()
    if reads_clock(sql, dialect):
        return f"Counted as of {_spoken(now)}, today's date."
    try:
        tree = parse_one(sql, read=dialect or SERVING_DIALECT)
    except Exception:  # noqa: BLE001
        return ""
    written = {x.this[:10] for x in tree.find_all(exp.Literal) if x.is_string}
    if day and day in written:
        return f"Counted as of {_spoken(date.fromisoformat(day))}, the date set for this Space."
    if now.isoformat() in written:
        return f"Counted as of {_spoken(now)}, today's date."
    return ""


def _spoken(day: date) -> str:
    return f"{day.day} {day:%B %Y}"
