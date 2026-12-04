"""WALL-CLOCK-01 (F-TBD-133): a figure that depends on today is not served on old data.

Found by the real-inference proof run 2026-12-04. The planner wrote
``expected_arrival < CURRENT_DATE`` on a lake whose newest date is 2026-07-09 while
the clock read 2026-12-04, so every shipment not yet delivered counted as late:
"how many J&T shipments are delayed" was served as 1471 under a green badge
(140 are DELAYED), "how many shipments are late" as 9005 (1031 or 2986).

The rule reads the SQL and the data, never the question: when the served SQL calls
the wall clock and the newest value of every date or timestamp column it reads is
more than a day behind today, the figure counts the gap between the data and the
clock, so it is withheld. One day of slack covers a lake loaded in UTC and read in
UTC+8. When the lake, a column type or a maximum cannot be read, the rule stays
silent: it names a cause it can prove and never guesses one.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

#: Wall-clock functions DuckDB reads as "now". Lower-case, as sqlglot names them.
_CLOCK_FUNCS = frozenset(
    {
        "now",
        "today",
        "current_date",
        "current_timestamp",
        "current_time",
        "current_localtimestamp",
        "current_localtime",
        "get_current_timestamp",
        "get_current_time",
        "transaction_timestamp",
    }
)
_TEMPORAL = ("DATE", "TIMESTAMP")
#: Data this far behind the clock still counts as current (load in UTC, read in UTC+8).
SLACK = timedelta(days=1)


@dataclass(frozen=True)
class Stale:
    today: date
    data_end: date
    columns: tuple[str, ...]


def _reads_clock(tree: object) -> bool:
    from sqlglot import exp

    for node in tree.walk():  # type: ignore[attr-defined]
        if isinstance(node, (exp.CurrentDate, exp.CurrentTimestamp, exp.CurrentTime)):
            return True
        if isinstance(node, exp.Anonymous) and str(node.name).lower() in _CLOCK_FUNCS:
            return True
        if isinstance(node, exp.Func) and str(node.sql_name()).lower() in _CLOCK_FUNCS:
            return True
    return False


def _tables(tree: object) -> dict[str, str]:
    """Alias or name -> physical table, for tables that are not CTE names."""
    from sqlglot import exp

    ctes = {str(c.alias_or_name).lower() for c in tree.find_all(exp.CTE)}  # type: ignore[attr-defined]
    out: dict[str, str] = {}
    for t in tree.find_all(exp.Table):  # type: ignore[attr-defined]
        name = str(t.name or "").lower()
        if not name or name in ctes:
            continue
        out[name] = name
        alias = str(t.alias or "").lower()
        if alias:
            out[alias] = name
    return out


def stale_clock(sql: str | None, lake: Path | None, *, today: date | None = None) -> Stale | None:
    """``Stale`` when ``sql`` reads the clock and every temporal column it reads ends early."""
    if not sql or lake is None or not Path(lake).is_file():
        return None
    try:
        import sqlglot
        from sqlglot import exp

        from dms_executor.demo_warehouse import SERVING_DIALECT

        tree = sqlglot.parse_one(sql, read=SERVING_DIALECT)
    except Exception:  # noqa: BLE001 -- unreadable SQL: no cause is proven
        return None
    if tree is None or not _reads_clock(tree):
        return None
    tables = _tables(tree)
    if not tables:
        return None
    wanted: set[tuple[str | None, str]] = set()
    for col in tree.find_all(exp.Column):
        name = str(col.name or "").lower()
        if name:
            qual = str(col.table or "").lower() or None
            wanted.add((tables.get(qual) if qual else None, name))
    if not wanted:
        return None
    from dms_executor.demo_warehouse import connect_serving

    physical = sorted(set(tables.values()))
    try:
        con = connect_serving(Path(lake))
    except Exception:  # noqa: BLE001 -- unreadable lake: no cause is proven
        return None
    try:
        marks = ",".join("?" for _ in physical)
        typed = con.execute(
            "SELECT lower(table_name), lower(column_name), upper(data_type) "
            "FROM information_schema.columns "
            f"WHERE lower(table_name) IN ({marks})",
            physical,
        ).fetchall()
        temporal = [
            (t, c)
            for t, c, dt in typed
            if str(dt).startswith(_TEMPORAL)
            and ((t, c) in wanted or (None, c) in wanted)
        ]
        if not temporal:
            return None
        ends: list[date] = []
        for t, c in temporal:
            row = con.execute(f'SELECT max("{c}") FROM "{t}"').fetchone()
            top = row[0] if row else None
            if top is None:
                return None
            ends.append(top.date() if isinstance(top, datetime) else top)
    except Exception:  # noqa: BLE001 -- a column that cannot be read proves nothing
        return None
    finally:
        try:
            con.close()
        except Exception:  # noqa: BLE001
            pass
    now = today or datetime.now(UTC).date()
    data_end = max(ends)
    if data_end >= now - SLACK:
        return None
    columns = tuple(f"{t}.{c}" for t, c in sorted(temporal))
    return Stale(today=now, data_end=data_end, columns=columns)
