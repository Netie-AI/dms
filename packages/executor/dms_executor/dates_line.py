"""DATES-LINE-01: DMS writes the dates of the rows behind an answer (``DMS_DATES_LINE``).

A figure over 18 months read like one of today, because the model's warning held a year
that no row holds and the figure check refused it. The check is right to. So DMS reads
the dates itself, with ``period_used``, and says them in fixed words before the answer.

Nothing here reads the question, the model never sees the line, and it changes no row,
no figure and no badge. It says what was counted, not whether that was the right period.
"""

from __future__ import annotations

import contextvars
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from dms_core import pii
from sqlglot import exp, parse_one

from dms_executor import personal_output
from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.join_measured import _shown
from dms_executor.period_used import (
    MAX_NAMED,
    SAMPLE_ROWS,
    Found,
    Run,
    Span,
    find,
    key_of,
    range_of,
)

FLAG = "DMS_DATES_LINE"
#: All reading for one answer. Longer than this, and DMS says that it could not check them.
BUDGET_S = 2.0
UNKNOWN = "DMS could not check the dates of the rows behind this answer."
NO_DATES = "DMS found no date it can read in this data."
NO_TIME = "DMS did not have time to check the dates of the rows behind this answer."
EITHER_WAY = (
    "Some dates in this data can be read day first or month first, such as 03/04, so DMS "
    "cannot say which dates this covers."
)
MORE = "Other dates were limited too."
#: These return a value of some of the rows they read, not of all.
_PICKING = (exp.Window, exp.ArgMax, exp.ArgMin, exp.First, exp.Last, exp.FirstValue, exp.LastValue)
_PICKING_NAMES = frozenset({"arg_max", "arg_min", "max_by", "min_by", "first", "last", "any_value"})

#: Digits written like a date, in any order, long or short: 11/26, 3.11.2026.
_DATE_LIKE = re.compile(r"^\d{1,4}[-/.]\d{1,2}(?:[-/.]\d{1,4})?$")

log = logging.getLogger(__name__)


def enabled() -> bool:
    """Exact digit 1. PERIOD-02 writes a fuller line of its own when it is on."""
    return os.environ.get(FLAG, "") == "1" and os.environ.get("DMS_ANSWER_DATES", "") != "1"


def line(
    state: Any,
    sql: str,
    dialect: str,
    rows: Sequence[Mapping[str, Any]] | None,
    reader: Callable[[float], Run],
) -> str:
    """The dates line of an answer, or '' when the flag is off or no row came back.

    ``reader`` gets the moment by which all reading has to be done.
    """
    if not enabled() or not rows or not sql:
        return ""
    late = False

    def timed(sql: str) -> Any:
        nonlocal late
        try:
            return run(sql)
        except Exception:
            # A read is stopped at the limit, and a timer may wake a moment early.
            late = late or time.monotonic() >= until - 0.05
            raise

    try:
        until = time.monotonic() + BUDGET_S
        run = reader(until)
        tables = state.mapped.get("tables") or {}
        judge = personal_output.Judge(
            tables,
            run=timed,
            dialect=dialect,
            space_id=state.space_id,
            unmask=getattr(state, "base_unmask", state.unmask_columns),
        )
        said = _said(sql, dialect, tables, timed, judge)
        from dms_executor.envelope import orphan_money_figures

        if orphan_money_figures(said, [], []):
            said = UNKNOWN
    except Exception as exc:  # noqa: BLE001 - the answer goes out, without its dates
        log.info("dates_line could not read: %s", type(exc).__name__)
        said = UNKNOWN
    return NO_TIME if late and said == UNKNOWN else said


def _personal(judge: personal_output.Judge, table: str, column: str, step: str) -> bool:
    """Is this somebody's own date? The one place here that decides it.

    ``before`` any reading: a steward's mark or the name says so. ``read``: in a table about
    people every date is theirs, unless its name is a plain date name. ``one day``: a single
    day left of a table about people is one person's day.
    """
    if step == "before":
        return judge.kind(table, column, read=False) in ("dob", personal_output.UNKNOWN)
    if step == "one day":
        return pii._table_points_to_birth(table)
    return (
        not judge.cleared(table, column)
        and pii.date_may_be_birth(column, table)
        and not pii._typed_date_column(column)
    )


def _said(
    sql: str,
    dialect: str,
    tables: Mapping[str, Any],
    run: Run,
    judge: personal_output.Judge,
) -> str:
    # A column whose name or whose mark is personal is not read at all.
    shown: dict[str, Any] = {}
    held: set[str] = set()
    for key, info in tables.items():
        if not isinstance(info, Mapping):
            continue
        name = str(info.get("name") or key)
        kept = [
            c
            for c in info.get("columns") or []
            if not _personal(judge, name, str(c["name"]), "before")
        ]
        shown[key] = {**info, "columns": kept}
        held |= {str(c["name"]).casefold() for c in info.get("columns") or [] if c not in kept}

    def private(table: str, column: str) -> bool:
        return _personal(judge, table, column, "read")

    root = parse_one(sql, read=dialect or SERVING_DIALECT)
    named = {column.name.casefold() for column in root.find_all(exp.Column)}
    if named & held:
        # The answer goes by a date that is not said. Another date would mislead.
        return UNKNOWN
    found, _wide = find(sql, dialect, shown, run, widen=False, private=private)
    if named & found.held:
        return UNKNOWN
    if found.unread:
        return EITHER_WAY if found.unread == "order" else UNKNOWN
    spans = found.spans()
    # A customer's own "since" date says nothing about these rows. A date that is written
    # but not readable ("TBC") belongs to a row that was counted.
    if any(s.looked_up or s.undated or not s.days for s in spans):
        return UNKNOWN
    if found.missed:
        return ""  # dates that nobody limited are true, and would pass for the limited one
    if not spans:
        kept_back = found.held or _dates_kept_back(root, tables, run, judge)
        return UNKNOWN if kept_back else NO_DATES
    if len({(s.table, s.column) for s in spans if s.loose}) > MAX_NAMED:
        return UNKNOWN
    if any(_one_day(s) and _personal(judge, s.table, s.column, "one day") for s in spans):
        return UNKNOWN
    if not found.dated:
        # "How many products": the one expiry date among them would pass for the figure's age.
        spans = [s for s in spans if s.blank * 2 <= s.counted]
        if not spans:
            return ""
    # "Billed and paid": the bills that were paid are among the bills that were counted.
    whole = {(s.table, s.column) for s in spans if not s.narrowed}
    spans = [s for s in spans if not s.narrowed or (s.table, s.column) not in whole]
    picked = _picks(root, found)
    named_in = _tables_named(root)
    said = []
    for span in spans:
        label = span.label + named_in(span.table)
        said.append(_picked(span, label) if picked else _counted(span, label))
    if found.more:
        said.append(MORE)
    for span in spans:
        if span.blank and not span.unsure:
            said.append(_blank(span, picked, named_in(span.table)))
    return " ".join(dict.fromkeys(said))


def _one_day(span: Span) -> bool:
    return min(k[0] for k in span.days) == max(k[1] for k in span.days)


def _tables_named(root: exp.Expression) -> Callable[[str], str]:
    """`` in sales orders``: whose date it is, when the statement reads several stored tables.

    Two tables that would be written alike (an eight-digit end) are written as stored, and
    with their schema when that is all that tells them apart.
    """
    steps = {c.alias_or_name.casefold() for c in root.find_all(exp.CTE)}
    read = {
        ".".join(part for part in (t.db, t.name) if part).casefold()
        for t in root.find_all(exp.Table)
        if t.db or t.name.casefold() not in steps
    }
    # "sales" beside "bronze.sales" is one table, written two ways.
    read -= {n for n in read if any(other.endswith(f".{n}") for other in read)}

    def named(table: str) -> str:
        if len(read) < 2:
            return ""
        full = next((n for n in read if table in (n, n.rsplit(".", 1)[-1])), table)
        bare = full.rsplit(".", 1)[-1]
        if any(n != full and n.rsplit(".", 1)[-1] == bare for n in read):
            return f" in {full}"
        alike = [n for n in read if _shown(n) == _shown(full)]
        return f" in {bare if len(alike) > 1 else _shown(full)}"

    return named


def _counted(span: Span, label: str) -> str:
    dates = range_of(span.days)
    whole = not (span.limited or span.loose or span.blank) and span.days == span.full
    return f"Dates counted ({label}): {dates}{', all dates in the data' if whole else ''}."


def _blank(span: Span, picked: bool, where: str) -> str:
    """No number: after a join, rows are not records."""
    share = "Most" if span.blank * 2 > span.counted else "Some"
    rows = "the records DMS looked at" if picked else "the rows counted"
    return f'{share} of {rows} have no date under "{span.label}"{where}.'


def _picked(span: Span, label: str) -> str:
    # Some shapes measure what was compared, others what was kept. DMS looked at both.
    return f"DMS looked at records dated {range_of(span.days)} ({label})."


def _dates_kept_back(
    root: exp.Expression, tables: Mapping[str, Any], run: Run, judge: personal_output.Judge
) -> bool:
    """A table here has a date that is not read (a birth date) or not of these rows.

    Also True for a table that DMS holds no columns of, and for one with a text that is
    written like a date: one "TBC" among four dates is no proof that there are none.
    """
    steps = {c.alias_or_name.casefold() for c in root.find_all(exp.CTE)}
    names = {t.name.casefold() for t in root.find_all(exp.Table)}
    held = {
        str(info.get("name") or key).split(".")[-1].casefold()
        for key, info in tables.items()
        if isinstance(info, Mapping) and info.get("columns")
    }
    if names - steps - held:
        return True
    for key, info in tables.items():
        if not isinstance(info, Mapping):
            continue
        name = str(info.get("name") or key).split(".")[-1]
        if name.casefold() not in names:
            continue
        for col in info.get("columns") or []:
            kind = str(col.get("type") or col.get("dtype") or "").upper()
            if "DATE" in kind or "TIME" in kind:
                return True
            if _personal(judge, str(info.get("name") or key), str(col["name"]), "before"):
                return True
        if _written_dates(root, name, info, run):
            return True
    return False


def _written_dates(
    root: exp.Expression, name: str, info: Mapping[str, Any], run: Run
) -> bool:
    node = next(t for t in root.find_all(exp.Table) if t.name.casefold() == name.casefold())
    where = {k: node.args[k].copy() for k in ("this", "db", "catalog") if node.args.get(k)}
    bare = exp.Table(**where)
    names = [str(c["name"]) for c in info.get("columns") or []]
    probe = exp.select(*(exp.column(n, quoted=True) for n in names)).from_(bare).limit(SAMPLE_ROWS)
    return any(
        isinstance(cell, str)
        and (_DATE_LIKE.match(cell.strip()) or key_of(cell, "dmy") is not None)
        for row in run(probe.sql(dialect=SERVING_DIALECT))
        for cell in row
    )


def _picks(root: exp.Expression, found: Found) -> bool:
    """The query keeps only some of what it read, so the range is that of the candidates.

    In doubt True: "the records behind this answer" holds for every query.
    """
    if root.find(exp.Except, exp.Intersect, exp.Having, exp.Qualify, *_PICKING) is not None:
        return True
    if any(str(f.name).casefold() in _PICKING_NAMES for f in root.find_all(exp.Anonymous)):
        return True
    if any(d.args.get("on") for d in root.find_all(exp.Distinct)):
        return True
    dated = {n.casefold() for n in found.names} | {s.column for s in found.spans()}
    ctes = {c.alias_or_name.casefold() for c in root.find_all(exp.CTE)}
    for select in root.find_all(exp.Select):
        head = select.args.get("from") or select.args.get("from_")
        joins = select.args.get("joins") or []
        sources = [head.this] if head is not None else []
        sources += [j.this for j in joins]
        steps = any(
            not isinstance(s, exp.Table) or (not s.db and s.name.casefold() in ctes)
            for s in sources
        )
        adds = select.args.get("group") is not None or any(
            isinstance(n, exp.AggFunc) for item in select.expressions for n in item.walk()
        )
        if (steps or adds) and any(select.args.get(k) for k in ("limit", "offset", "fetch")):
            return True
        if not steps:
            continue
        # A condition or an inner join on an earlier step drops some of its rows. Only a
        # condition on the date itself is seen in the dates that are left.
        kept = [select.args["where"].this] if select.args.get("where") is not None else []
        for join in joins:
            if join.args.get("on") is not None and not join.args.get("side"):
                kept.append(join.args["on"])
            if join.args.get("using") and not join.args.get("side"):
                kept += [exp.column(name.name) for name in join.args["using"]]
        for condition in kept:
            if any(c.name.casefold() not in dated for c in condition.find_all(exp.Column)):
                return True
    if isinstance(root, exp.Union) and (root.args.get("limit") or root.args.get("offset")):
        return True
    return False


def stored(path: Any, dialect: str) -> Callable[[float], Run]:
    """Reads the Space's own copy. One slow read is stopped when the time is up."""

    def reader(until: float) -> Run:
        from dms_executor.ai_floor_direct import Db

        def run(sql: str) -> list[list[Any]]:
            left = until - time.monotonic()
            if left <= 0 or path is None:
                raise TimeoutError("dates_line_budget")
            db = Db(path, dialect)
            timer = threading.Timer(left, db.con.interrupt)
            timer.daemon = True
            timer.start()
            try:
                return [list(row) for row in db.con.execute(sql).fetchall()]
            finally:
                timer.cancel()
                db.close()

        return run

    return reader


def connected(catalog: Mapping[str, Any]) -> Callable[[float], Run]:
    """Reads the customer's database, the way the answer was read. It is not kept waiting."""

    def reader(until: float) -> Run:
        from dms_executor.inplace_query import execute_space_sql

        def run(sql: str) -> list[list[Any]]:
            left = until - time.monotonic()
            if left <= 0:
                raise TimeoutError("dates_line_budget")
            got: list[Any] = []
            here = contextvars.copy_context()

            def read() -> None:
                try:
                    got.append(here.run(execute_space_sql, sql, catalog).rows)
                except Exception as exc:  # noqa: BLE001 - handed over to the waiting side
                    got.append(exc)

            worker = threading.Thread(target=read, name="dates-line", daemon=True)
            worker.start()
            worker.join(left)
            if not got:
                raise TimeoutError("dates_line_budget")
            if isinstance(got[0], Exception):
                raise got[0]
            return [list(dict(row).values()) for row in got[0]]

        return run

    return reader
