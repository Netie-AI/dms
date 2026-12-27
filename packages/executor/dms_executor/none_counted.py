"""KEEP-NONE-01: ``COUNT(*)`` over a LEFT JOIN counts a record with no match as one.

"Open orders per late supplier" with a LEFT JOIN keeps the supplier that has no order, as
it should, and ``COUNT(*)`` then says that it has one. ``COUNT`` of the other table's key
says 0. Found in the statement, then asked of the data, so these stay as they are:

- the other table is only looked up (one row for each key): the rows counted are the left ones;
- every record has a match, or a filter on the other table drops those without one;
- ``WHERE other.key IS NULL``: the records without a match are what is counted.
"""

from __future__ import annotations

import contextvars
import logging
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from typing import Any

from sqlglot import exp, parse_one

from dms_executor.demo_warehouse import SERVING_DIALECT

REASON = "none_counted"
_KEY = "dms_other_key"
#: All questions to the data for one statement. After this the answer goes out unchecked.
BUDGET_S = 5.0

log = logging.getLogger(__name__)

Run = Callable[[str], Sequence[Sequence[Any]]]


def hint(sql: str, dialect: str, run: Run) -> str:
    """What to tell the writer, or '' when no record without a match is counted."""
    run = _within(run, time.monotonic() + BUDGET_S)
    try:
        root = parse_one(sql, read=dialect or SERVING_DIALECT)
        for select in root.find_all(exp.Select):
            if not _counts_rows(select):
                continue
            for joined, outer in _joined(select, root):
                for other, key, own in _may_be_missing(joined):
                    if _wrong(root, joined, outer, other, key, own, dialect, run):
                        return _words(other, key, own)
    except Exception as exc:  # noqa: BLE001 - the other checks still stand
        late = isinstance(exc, TimeoutError) or "timeout" in str(exc)
        log.warning(
            "%s error=%s", "none_counted_timeout" if late else "none_counted_unchecked",
            type(exc).__name__,
        )
    return ""


def _within(run: Run, until: float) -> Run:
    """``run``, not waited for after ``until``. Its own statement limit then stops it."""

    def asked(sql: str) -> Sequence[Sequence[Any]]:
        got: list[Any] = []
        here = contextvars.copy_context()

        def read() -> None:
            try:
                got.append(here.run(run, sql))
            except Exception as exc:  # noqa: BLE001 - handed over to the waiting side
                got.append(exc)

        left = until - time.monotonic()
        if left > 0:
            worker = threading.Thread(target=read, name="none-counted", daemon=True)
            worker.start()
            worker.join(left)
        if not got:
            raise TimeoutError("none_counted_budget")
        if isinstance(got[0], Exception):
            raise got[0]
        rows: Sequence[Sequence[Any]] = got[0]
        return rows

    return asked


def _words(other: exp.Expression, key: exp.Column, own: exp.Column | None) -> str:
    name = other.name if isinstance(other, exp.Table) else other.alias_or_name
    distinct = f" To count the records themselves, use COUNT(DISTINCT {own.sql()})." if own else ""
    return (
        f"{REASON}: COUNT(*) over this LEFT JOIN counts a record with nothing in {name} as 1. "
        f"Use COUNT({key.sql()}) to count {name}, never COUNT(*).{distinct}"
    )


def _own(select: exp.Select) -> Iterator[exp.Expression]:
    """The nodes of this SELECT, without those of a SELECT inside it."""
    for part in ("expressions", "having", "order", "qualify"):
        held = select.args.get(part) or []
        for node in held if isinstance(held, list) else [held]:
            yield from node.walk(prune=lambda n: isinstance(n, exp.Query))


def _counts_rows(select: exp.Select) -> bool:
    return any(
        isinstance(node, exp.Count)
        and isinstance(node.this, (exp.Star, exp.Literal))
        and not isinstance(node.parent, exp.Filter)
        for node in _own(select)
    )


def _relations(select: exp.Select) -> tuple[exp.Expression | None, list[exp.Join]]:
    head = select.args.get("from") or select.args.get("from_")
    return (head.this if head is not None else None), list(select.args.get("joins") or [])


def _joined(
    select: exp.Select, root: exp.Expression
) -> Iterator[tuple[exp.Select, exp.Select | None]]:
    """The SELECT that joins: this one, or the plain step whose rows it counts."""
    source, joins = _relations(select)
    if joins:
        yield select, None
        return
    step: exp.Expression | None = None
    if isinstance(source, exp.Subquery):
        step = source.this
    elif isinstance(source, exp.Table) and not source.db:
        named = [c for c in root.find_all(exp.CTE) if c.alias_or_name == source.name]
        step = named[0].this if len(named) == 1 else None
    if (
        isinstance(step, exp.Select)
        and not any(step.args.get(k) for k in ("group", "distinct", "limit", "having"))
        and not any(isinstance(n, exp.AggFunc) for n in _own(step))
    ):
        yield step, select


def _may_be_missing(
    select: exp.Select,
) -> Iterator[tuple[exp.Expression, exp.Column, exp.Column | None]]:
    """Each outer-joined relation, its key, and the column of the other side it equals."""
    head, joins = _relations(select)
    for join in joins:
        side = str(join.args.get("side") or "").upper()
        missing = {"LEFT": [join.this], "RIGHT": [head], "FULL": [join.this, head]}.get(side, [])
        for other in missing:
            if other is None:
                continue
            alias = other.alias_or_name
            on = join.args.get("on")
            for equal in on.find_all(exp.EQ) if on is not None else []:
                # A key may be converted on one side: o.day = CAST(cal.d AS DATE).
                columns = [list(part.find_all(exp.Column)) for part in equal.args.values() if part]
                if [len(found) for found in columns] != [1, 1]:
                    continue
                pair = [columns[0][0], columns[1][0]]
                inside = [c for c in pair if c.table.casefold() == alias.casefold()]
                if len(inside) == 1:
                    yield other, inside[0], next(c for c in pair if c is not inside[0])
                    break
            else:
                for name in join.args.get("using") or []:
                    yield other, exp.column(name.name, table=alias), None
                    break


def _wrong(
    root: exp.Expression,
    joined: exp.Select,
    outer: exp.Select | None,
    other: exp.Expression,
    key: exp.Column,
    own: exp.Column | None,
    dialect: str,
    run: Run,
) -> bool:
    for select in (joined, outer):
        where = select.args.get("where") if select is not None else None
        for test in where.find_all(exp.Is) if where is not None else []:
            if isinstance(test.expression, exp.Null) and not isinstance(test.parent, exp.Not):
                return False
    rows = joined.copy()
    for part in ("group", "having", "order", "limit", "offset", "distinct", "qualify", "with"):
        rows.set(part, None)
    rows.set("with_", None)
    after = outer.args.get("where") if outer is not None else None
    grouped: exp.Select | None = None
    if outer is None or after is None:
        # Asked straight of the join: a connected source takes no sub-query over one, and
        # a LEFT JOIN to a table with several rows for each key only when it is grouped.
        if own is not None:
            matches = exp.Count(this=key.copy())
            rows.set("expressions", [own.copy(), exp.alias_(matches.copy(), "n")])
            grouped = rows.group_by(own.copy()).having(exp.EQ(
                this=matches, expression=exp.Literal.number(0)
            )).limit(1)
        rows.set("expressions", [exp.alias_(exp.Literal.number(1), "n")])
        none = rows.where(exp.Is(this=key.copy(), expression=exp.Null())).limit(1)
    else:
        rows.set("expressions", [*rows.expressions, exp.alias_(key.copy(), _KEY)])
        source, _joins = _relations(outer)
        name = source.alias_or_name if source is not None else "q"
        none = exp.select("1").from_(exp.alias_(rows.subquery(), name, table=True))
        none = none.where(after.this.copy()).where(f"{_KEY} IS NULL").limit(1)
    several = (
        exp.select("1").from_(other.copy()).where(exp.Not(this=exp.Is(
            this=key.copy(), expression=exp.Null()
        ))).group_by(key.copy()).having("COUNT(*) > 1").limit(1)
    )

    def found(probe: exp.Select) -> bool:
        _with_steps(probe, root, joined)
        return bool(run(probe.sql(dialect=dialect or SERVING_DIALECT)))

    try:
        missing = found(none)
    except Exception:  # noqa: BLE001 - the same question, grouped
        if grouped is None:
            raise
        missing = found(grouped)
    return missing and found(several)


def _with_steps(probe: exp.Select, root: exp.Expression, joined: exp.Select) -> None:
    """The steps the statement names before the SELECT that joins."""
    steps = list(root.find_all(exp.CTE))
    around = joined.find_ancestor(exp.CTE)
    if around is not None:
        steps = steps[: next(at for at, step in enumerate(steps) if step is around)]
    for step in steps:
        probe.with_(step.alias_or_name, as_=step.this.copy(), copy=False)
