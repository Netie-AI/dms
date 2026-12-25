"""PERIOD-01: an answer counted over dates says which dates it used.

"Total sales last month" was answered with a figure and no month. The dates are
read from the database, not from the model: the statement's own date conditions are
re-run as ``MIN``/``MAX`` of the date column over the same rows. The model only
declares the period it meant (``period_from``, ``period_to``), which is checked
against those rows and against the last date the data holds. No question text is
read here (DR-0012).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from dms_core.pii import classify_column
from sqlglot import exp, parse_one

from dms_executor.demo_warehouse import SERVING_DIALECT

#: Runs a read-only probe where the data is and returns its rows as lists.
Run = Callable[[str], Sequence[Sequence[Any]]]

_ISO = re.compile(r"^\d{4}-\d{2}(-\d{2})?")
_PARTS = (
    exp.Year,
    exp.Month,
    exp.Quarter,
    exp.Week,
    exp.Day,
    exp.Extract,
    exp.DateTrunc,
    exp.TimestampTrunc,
    exp.TimeToStr,
    exp.DayOfMonth,
    exp.WeekOfYear,
)
_PART_NAMES = {"strftime", "date_part", "datepart", "julianday", "date", "year", "month"}
_COMPARE = (exp.EQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between, exp.In)
MAX_PROBES = 6


@dataclass(frozen=True)
class Used:
    """One date column the statement limited: the rows' range and the data's."""

    label: str
    first: date | None
    last: date | None
    data_first: date | None
    data_last: date | None


@dataclass(frozen=True)
class Found:
    #: the statement compares a date with something
    dated: bool
    used: tuple[Used, ...]


def window(start: Any, end: Any) -> tuple[date, date] | None:
    """The period the model declared, or None when it declared none or nonsense."""
    first, last = _day(start), _day(end)
    if first is None or last is None or first > last:
        return None
    return first, last


def _day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or "").strip()[:10])
    except ValueError:
        return None


def spoken(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def _span(first: date, last: date) -> str:
    return spoken(first) if first == last else f"{spoken(first)} to {spoken(last)}"


def _arg(node: exp.Expression, key: str) -> Any:
    return node.args.get(key) or node.args.get(f"{key}_")


def _own(node: exp.Expression, select: exp.Select) -> bool:
    return node.find_ancestor(exp.Select) is select


def _conjuncts(node: exp.Expression) -> list[exp.Expression]:
    if isinstance(node, exp.Paren):
        return _conjuncts(node.this)
    if isinstance(node, exp.And):
        return [*_conjuncts(node.this), *_conjuncts(node.expression)]
    return [node]


def _case_conditions(select: exp.Select) -> list[exp.Expression]:
    """``CASE WHEN`` and ``FILTER (WHERE)`` conditions of this select's own output."""
    out: list[exp.Expression] = []
    for item in select.expressions:
        for case in item.find_all(exp.Case):
            if _own(case, select) or case.find_ancestor(exp.Select) is select:
                out.extend(branch.this for branch in case.args.get("ifs") or [])
        for kept in item.find_all(exp.Filter):
            where = kept.expression
            if isinstance(where, exp.Where) and kept.find_ancestor(exp.Select) is select:
                out.append(where.this)
    return out


def _sources(select: exp.Select) -> dict[str, str]:
    """alias -> table name of this select's own FROM and JOINs."""
    out: dict[str, str] = {}
    start = _arg(select, "from")
    parts = [start.this] if start is not None else []
    parts += [join.this for join in select.args.get("joins") or []]
    for part in parts:
        if isinstance(part, exp.Table):
            out[(part.alias or part.name).casefold()] = part.name.casefold()
    return out


def _catalog(tables: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for key, info in (tables or {}).items():
        columns = info.get("columns") or []
        typed = {
            str(c.get("name") or "").casefold(): str(c.get("type") or c.get("dtype") or "")
            for c in columns
            if isinstance(c, Mapping)
        }
        for name in {str(key), str(info.get("name") or key), str(info.get("bare_name") or key)}:
            out[name.casefold().split(".")[-1]] = typed
    return out


def _constant_side(predicate: exp.Expression) -> bool:
    if isinstance(predicate, exp.Between):
        sides = [predicate.args.get("low"), predicate.args.get("high")]
    elif isinstance(predicate, exp.In):
        sides = list(predicate.expressions)
    else:
        sides = [predicate.args.get("this"), predicate.args.get("expression")]
    return any(s is not None and s.find(exp.Column, exp.Select) is None for s in sides)


def _date_looking(predicate: exp.Expression) -> bool:
    if predicate.find(exp.CurrentDate, exp.CurrentTimestamp):
        return True
    if any(x.is_string and _ISO.match(str(x.this)) for x in predicate.find_all(exp.Literal)):
        return True
    if any(
        str(c.to.sql()).upper().startswith(("DATE", "TIMESTAMP"))
        for c in predicate.find_all(exp.Cast)
    ):
        return True
    if predicate.find(*_PARTS):
        return True
    return any(str(f.this).casefold() in _PART_NAMES for f in predicate.find_all(exp.Anonymous))


def _date_columns(
    predicate: exp.Expression, sources: Mapping[str, str], catalog: Mapping[str, Any]
) -> list[tuple[str, str, str]]:
    """(qualifier, table or '', column) of the dates this predicate limits."""
    if not any(predicate.find_all(*_COMPARE)) and not isinstance(predicate, _COMPARE):
        return []
    compares = [predicate] if isinstance(predicate, _COMPARE) else predicate.find_all(*_COMPARE)
    out: list[tuple[str, str, str]] = []
    for compare in compares:
        if not _constant_side(compare):
            continue
        looks = _date_looking(compare)
        for column in compare.find_all(exp.Column):
            name, qualifier = column.name.casefold(), column.table.casefold()
            if qualifier:
                owners = [sources.get(qualifier, "")]
            else:
                owners = [t for t in sources.values() if name in catalog.get(t, {})] or [""]
            kind = str(catalog.get(owners[0], {}).get(name, "")).upper()
            if "DATE" in kind or "TIMESTAMP" in kind or looks:
                out.append((column.table, owners[0], column.name))
    return out


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _range(run: Run, sql: str) -> tuple[date | None, date | None]:
    rows = run(sql)
    if not rows:
        return None, None
    return _day(rows[0][0]), _day(rows[0][1])


def find(sql: str, dialect: str | None, tables: Mapping[str, Any], run: Run) -> Found:
    """Every date the statement limits, with the range of the rows it kept."""
    read = dialect or SERVING_DIALECT
    try:
        root = parse_one(sql, read=read)
    except Exception:  # noqa: BLE001 - other gates refuse what cannot be read
        return Found(False, ())
    catalog = _catalog(tables)
    ctes = _arg(root, "with")
    dated = False
    used: list[Used] = []
    probes = 0
    for select in list(root.find_all(exp.Select)):
        sources = _sources(select)
        where = select.args.get("where")
        kept = _conjuncts(where.this) if where is not None else []
        cases = _case_conditions(select)
        columns: dict[tuple[str, str], str] = {}
        for predicate in [*kept, *cases]:
            for qualifier, table, column in _date_columns(predicate, sources, catalog):
                columns.setdefault((qualifier, column), table)
        if not columns:
            continue
        dated = True
        for (qualifier, column), table in columns.items():
            if probes >= MAX_PROBES or classify_column(column, [], table=table or None):
                continue
            probes += 1
            ref = exp.column(column, table=qualifier or None, quoted=True)
            probe = select.copy()
            probe.set("expressions", [exp.Min(this=ref), exp.Max(this=ref.copy())])
            for key in ("group", "having", "order", "limit", "offset", "distinct", "qualify"):
                probe.set(key, None)
            wanted = [p.copy() for p in kept]
            mine = [
                c.copy()
                for c in cases
                if any(k[2] == column for k in _date_columns(c, sources, catalog))
            ]
            if mine:
                wanted.append(exp.paren(exp.or_(*mine)))
            probe.set("where", exp.Where(this=exp.and_(*wanted)) if wanted else None)
            if ctes is not None and select is not root:
                for key in ("with_", "with"):
                    if key in probe.arg_types:
                        probe.set(key, ctes.copy())
                        break
            try:
                first, last = _range(run, probe.sql(dialect=read))
                low, high = (None, None)
                if table:
                    source = next(
                        t for t in select.find_all(exp.Table) if t.name.casefold() == table
                    ).copy()
                    source.set("alias", None)
                    low, high = _range(
                        run,
                        f"SELECT MIN({_quote(column)}), MAX({_quote(column)}) "
                        f"FROM {source.sql(dialect=read)}",
                    )
            except Exception:  # noqa: BLE001 - a probe that cannot run states nothing
                continue
            label = " ".join(column.replace("_", " ").split()).lower()
            used.append(Used(label, first, last, low, high))
    return Found(dated, tuple(used))


def lines(found: Found, asked: tuple[date, date] | None, today: date) -> str:
    """What the person is told about the dates, or ''."""
    spans: dict[str, list[str]] = {}
    ends: list[str] = []
    for item in found.used:
        if item.first and item.last:
            span = _span(item.first, item.last)
            if span not in spans.setdefault(item.label, []):
                spans[item.label].append(span)
        if asked is None or item.data_last is None or item.data_first is None:
            continue
        start, end = asked
        due = min(end, today)
        if item.data_last < start:
            said = (
                f"The latest {item.label} on record is {spoken(item.data_last)}, so there "
                f"is nothing for {_span(start, end)}."
            )
        elif item.data_last < due:
            said = (
                f"The latest {item.label} on record is {spoken(item.data_last)}, before the "
                f"period asked ends ({spoken(end)})."
            )
        elif item.data_first > start:
            said = (
                f"The earliest {item.label} on record is {spoken(item.data_first)}, after "
                f"the period asked starts ({spoken(start)})."
            )
        else:
            continue
        if said not in ends:
            ends.append(said)
    out = [f"Dates used ({label}): {' and '.join(got)}." for label, got in spans.items()]
    if not found.used and asked is not None:
        out.append(
            f"Period the query was written for: {_span(*asked)}."
            if found.dated
            else f"The query did not limit any date, so this is not only {_span(*asked)}."
        )
    return " ".join([*out, *ends])


def refusal(found: Found, asked: tuple[date, date] | None) -> str:
    """Why the writer is asked again, once. Empty when the statement fits its period."""
    if asked is None:
        return ""
    if not found.dated:
        return (
            f"period_not_applied: you declared {asked[0]} to {asked[1]} but the statement "
            "does not limit any date. Limit it to that period, or send empty period_from "
            "and period_to if the question names no period."
        )
    ranged = [u for u in found.used if u.first and u.last]
    if ranged and not any(
        u.first and u.last and u.first >= asked[0] and u.last <= asked[1] for u in ranged
    ):
        got = ", ".join(f"{u.label} {u.first} to {u.last}" for u in ranged)
        return (
            f"rows_outside_period: the rows counted are dated {got}, outside the period you "
            f"declared ({asked[0]} to {asked[1]}). Correct the statement or the period."
        )
    return ""
