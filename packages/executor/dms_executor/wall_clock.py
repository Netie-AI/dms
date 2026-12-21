"""WALL-CLOCK-01 (F-TBD-133): a figure that depends on today is not served on old data.

Found by the real-inference proof run 2026-12-04. The planner wrote
``expected_arrival < CURRENT_DATE`` on a lake whose newest date is 2026-07-09 while
the clock read 2026-12-04, so every shipment not yet delivered counted as late:
"how many J&T shipments are delayed" was served as 1471 under a green badge
(140 are DELAYED), "how many shipments are late" as 9005 (1031 or 2986).

The rule reads the SQL and the data, never the question. The served SQL calls the
wall clock. The columns the clock judges (``expected_arrival < CURRENT_DATE``) may be
forward dates, so they do not say when the data ends; the other date and timestamp
columns of the tables it reads do (``actual_arrival``, ``last_restocked``). When the
newest value among those is more than a day behind today, a row's outcome after
that date is not in the data, and the figure counts the gap as if it had happened,
so it is withheld. One day of slack covers a lake loaded in UTC and read in UTC+8.

When a table has no date column besides the judged one ("which items are expired"
over an expiry date alone), or the lake, a type or a maximum cannot be read, the
rule stays silent: it names a cause it can prove and never guesses one.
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
    return any(_is_clock(n) for n in tree.walk())  # type: ignore[attr-defined]


def _is_clock(node: object) -> bool:
    from sqlglot import exp

    if isinstance(node, (exp.CurrentDate, exp.CurrentTimestamp, exp.CurrentTime)):
        return True
    if isinstance(node, exp.Anonymous) and str(node.name).lower() in _CLOCK_FUNCS:
        return True
    return isinstance(node, exp.Func) and str(node.sql_name()).lower() in _CLOCK_FUNCS


def _judged(tree: object) -> set[str]:
    """Names of the columns the clock is compared with or subtracted from.

    From each clock call up to the nearest comparison (or, with none, the item
    of the SELECT, WHERE or ON it sits in): every column under that node.
    """
    from sqlglot import exp

    out: set[str] = set()
    stops = (exp.Select, exp.Where, exp.Having, exp.Join, exp.Qualify, exp.Subquery)
    for node in tree.walk():  # type: ignore[attr-defined]
        if not _is_clock(node):
            continue
        top = node
        while top.parent is not None and not isinstance(top, exp.Predicate):
            if isinstance(top.parent, stops):
                break
            top = top.parent
        out |= {str(c.name).lower() for c in top.find_all(exp.Column) if c.name}
    return out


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
    """``Stale`` when ``sql`` reads the clock and the data it reads ends before today.

    The data's end is the newest value of the date and timestamp columns of the
    tables ``sql`` reads, leaving out the columns the clock judges.
    """
    if not sql or lake is None or not Path(lake).is_file():
        return None
    try:
        import sqlglot

        from dms_executor.demo_warehouse import SERVING_DIALECT

        tree = sqlglot.parse_one(sql, read=SERVING_DIALECT)
    except Exception:  # noqa: BLE001 -- unreadable SQL: no cause is proven
        return None
    if tree is None or not _reads_clock(tree):
        return None
    tables = _tables(tree)
    if not tables:
        return None
    judged = _judged(tree)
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
            (t, c) for t, c, dt in typed if str(dt).startswith(_TEMPORAL) and c not in judged
        ]
        if not temporal:
            return None
        ends: list[date] = []
        used: list[tuple[str, str]] = []
        for t, c in temporal:
            row = con.execute(f'SELECT max("{c}") FROM "{t}"').fetchone()
            top = row[0] if row else None
            if top is None:
                continue  # an empty column says nothing about where the data ends
            ends.append(top.date() if isinstance(top, datetime) else top)
            used.append((t, c))
        if not ends:
            return None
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
    columns = tuple(f"{t}.{c}" for t, c in sorted(used))
    return Stale(today=now, data_end=data_end, columns=columns)
