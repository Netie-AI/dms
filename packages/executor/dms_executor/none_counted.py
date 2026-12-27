"""KEEP-NONE-01: ``COUNT(*)`` over a LEFT JOIN counts a record with no match as one.

"Open orders per late supplier" with a LEFT JOIN keeps the supplier that has no order, as
it should, and ``COUNT(*)`` then says that it has one. ``COUNT`` of the other table's key
says 0. Found in the statement, then asked of the data, so these stay as they are:

- the other table is only looked up (one row for each key, all columns of ON together): the
  rows counted are the left ones;
- every record has a match, or a filter on the other table drops those without one;
- ``WHERE other.key IS NULL``: the records without a match are what is counted;
- counting the key gives the same rows: "the supplier with the most orders", "more than one".

When ON holds more than plain equalities and conditions on the other table, nothing is said.
"""

from __future__ import annotations

import contextvars
import logging
import math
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
            by_itself = _ranks_by_its_own_key(select)
            if by_itself is None and not _counts_rows(select):
                continue
            for joined, outer in _joined(select, root):
                for other, key, own in _may_be_missing(joined):
                    if not _wrong(root, joined, outer, other, key, own, dialect, run):
                        continue
                    if by_itself is not None:
                        table = by_itself.this.expressions[0].table.casefold()
                        if (
                            select is joined
                            and table not in ("", other.alias_or_name.casefold())
                            and not _found(_above_one(select, by_itself), root, joined, dialect,
                                           run)
                        ):
                            return _words(other, key, None, by_itself)
                        continue
                    if not _same(root, select, joined, key, own, dialect, run):
                        # In a rank every record would count one of itself.
                        offered = not _in_order_by(root, select) and _alone(
                            root, joined, own, dialect, run
                        )
                        return _words(other, key, own if offered else None)
    except Exception as exc:  # noqa: BLE001 - the other checks still stand
        log.warning(
            "%s error=%s", "none_counted_timeout" if _late(exc) else "none_counted_unchecked",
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


def _words(
    other: exp.Expression,
    key: exp.Column,
    own: exp.Column | None,
    by_itself: exp.Expression | None = None,
) -> str:
    name = other.name if isinstance(other, exp.Table) else other.alias_or_name
    if by_itself is not None:
        return (
            f"{REASON}: {by_itself.sql()} is 1 for every row here, so ORDER BY it ranks nothing. "
            f"Use COUNT({key.sql()}) to count {name}."
        )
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


def _meant(select: exp.Select, term: exp.Expression) -> exp.Expression:
    """What a term of ORDER BY or GROUP BY stands for: an alias or a place is looked up."""
    what = term.this if isinstance(term, exp.Ordered) else term
    if isinstance(what, exp.Column) and not what.table:
        given = {e.alias.casefold(): e.unalias() for e in select.expressions if e.alias}
        return given.get(what.name.casefold(), what)
    if isinstance(what, exp.Literal) and not what.is_string:
        return select.expressions[int(what.this) - 1].unalias()
    return what


def _in_order_by(root: exp.Expression, select: exp.Select) -> bool:
    """The rows counted by ``select`` are used in an ORDER BY, here or in a later step."""

    def counts(node: exp.Expression) -> bool:
        return any(isinstance(c.this, (exp.Star, exp.Literal)) for c in node.find_all(exp.Count))

    names = {e.alias.casefold() for e in select.expressions if e.alias and counts(e)}
    for term in root.find_all(exp.Ordered):
        at = term.find_ancestor(exp.Select)
        meant = _meant(at, term) if at is not None else term.this
        if counts(meant) or any(c.name.casefold() in names for c in meant.find_all(exp.Column)):
            return True
    return False


def _ranks_by_its_own_key(select: exp.Select) -> exp.Expression | None:
    """``ORDER BY COUNT(DISTINCT m.id) LIMIT 3``: the count that such a cut ranks by."""
    order = select.args.get("order")
    if order is None or not select.args.get("limit") or not select.args.get("group"):
        return None
    first = _meant(select, order.expressions[0])
    if not isinstance(first, exp.Count) or not isinstance(first.this, exp.Distinct):
        return None
    held = first.this.expressions
    return first if len(held) == 1 and isinstance(held[0], exp.Column) else None


def _above_one(select: exp.Select, count: exp.Expression) -> exp.Select:
    """Is there a group where ``count`` is not 1?"""
    probe = select.copy()
    for part in ("order", "limit", "offset", "with", "with_"):
        probe.set(part, None)
    more = exp.GT(this=count.copy(), expression=exp.Literal.number(1))
    return probe.having(more).limit(1)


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
    held = _on_of(joined, other, key)
    if held is None:
        return False
    keys, only = held

    def found(probe: exp.Select) -> bool:
        return _found(probe, root, joined, dialect, run)

    if _missing_wanted(joined, outer, other, key, keys, found):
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
    several = exp.select("1").from_(other.copy())
    for test in (exp.Not(this=exp.Is(this=key.copy(), expression=exp.Null())), *only):
        several = several.where(test.copy())
    several = several.group_by(*[k.copy() for k in keys]).having("COUNT(*) > 1").limit(1)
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


def _found(
    probe: exp.Select, root: exp.Expression, joined: exp.Select, dialect: str, run: Run
) -> bool:
    _with_steps(probe, root, joined)
    return bool(run(probe.sql(dialect=dialect or SERVING_DIALECT)))


def _late(exc: Exception) -> bool:
    return isinstance(exc, TimeoutError) or "timeout" in str(exc)


def _on_of(
    joined: exp.Select, other: exp.Expression, key: exp.Column
) -> tuple[list[exp.Expression], list[exp.Expression]] | None:
    """What of ``other`` must be single for it to be a look-up, and ON's conditions on it alone.

    ``p.sku = o.sku AND p.lang = 'en'`` is a look-up when (sku, lang) is unique in ``p``. None
    when ON holds something else, such as a range between both tables: that cannot be told.
    """
    head, joins = _relations(joined)
    alias = other.alias_or_name.casefold()
    join = next(
        (j for j in joins if j.this is other)
        if other is not head
        else (j for j in joins if str(j.args.get("side") or "").upper() in ("RIGHT", "FULL")),
        None,
    )
    if join is None:
        return None
    on = join.args.get("on")
    if on is None:
        return [exp.column(n.name, table=key.table) for n in join.args.get("using") or []], []
    keys: list[exp.Expression] = [key]
    only: list[exp.Expression] = []

    def tables(part: exp.Expression) -> set[str]:
        return {c.table.casefold() for c in part.find_all(exp.Column)}

    for part in on.flatten() if isinstance(on, exp.And) else [on]:
        part = part.unnest()
        sides = tables(part)
        if alias not in sides and "" not in sides:
            continue
        equal = isinstance(part, exp.EQ)
        if sides <= {alias, ""}:
            # Of this table alone. A fixed value picks one of several rows for each key.
            columns = list(part.find_all(exp.Column))
            (keys if equal and len(columns) == 1 else only).append(
                columns[0] if equal and len(columns) == 1 else part
            )
            continue
        inside = [side for side in (part.this, part.expression) if tables(side) == {alias}]
        if not equal or len(inside) != 1 or alias in tables(
            part.expression if inside[0] is part.this else part.this
        ):
            return None
        if inside[0].sql() != key.sql():
            keys.append(inside[0])
    return keys, only


def _missing_wanted(
    joined: exp.Select,
    outer: exp.Select | None,
    other: exp.Expression,
    key: exp.Column,
    keys: Sequence[exp.Expression],
    found: Callable[[exp.Select], bool],
) -> bool:
    """A filter ``IS NULL`` on ``other`` that only a record without a match can pass.

    On the join key, or on a column that is always filled there. "Not cancelled"
    (``cancelled_on IS NULL``) and a filter on the record's own table are plain filters.
    """
    alias = other.alias_or_name.casefold()
    given = {e.alias_or_name.casefold(): e.unalias() for e in joined.expressions}
    for select in (joined, outer):
        where = select.args.get("where") if select is not None else None
        if where is None:
            continue
        for test in where.walk(prune=lambda n: isinstance(n, exp.Query)):
            if not isinstance(test, exp.Is) or not isinstance(test.expression, exp.Null):
                continue
            if isinstance(test.find_ancestor(exp.Or, exp.Select), exp.Or):
                continue  # "open, or none at all" keeps the others too
            above = test.parent
            while isinstance(above, exp.Paren):
                above = above.parent
            column = test.this
            if select is outer and isinstance(column, exp.Column):
                column = given.get(column.name.casefold())
                if column is None:
                    return True  # a column of a star: not known whose it is
            if isinstance(above, exp.Not) or not isinstance(column, exp.Column):
                continue
            if column.table.casefold() not in (alias, ""):
                continue
            if any(column.name.casefold() == k.name.casefold() for k in (key, *keys)):
                return True
            empty = exp.select("1").from_(other.copy()).where(
                exp.Is(this=column.copy(), expression=exp.Null())
            )
            try:
                if not found(empty.limit(1)):
                    return True
            except Exception as exc:  # noqa: BLE001 - not a column of this table
                if _late(exc) or column.table:
                    raise
    return False


def _same(
    root: exp.Expression,
    select: exp.Select,
    joined: exp.Select,
    key: exp.Column,
    own: exp.Column | None,
    dialect: str,
    run: Run,
) -> bool:
    """Counting the key gives the same rows, so nothing wrong is shown.

    If that cannot be asked, no: a record without a match is known to be counted by then,
    and the advice, to count the key, is right for these questions too.
    """
    counted: exp.Expression = key
    if select is not joined:
        # The step hands the key on under a name of its own.
        names = [e.alias_or_name for e in joined.expressions if e.unalias() == key]
        if not names:
            return False
        counted = exp.column(names[0])
    marked = [
        (node, node.this)
        for node in _own(select)
        if isinstance(node, exp.Count)
        and isinstance(node.this, (exp.Star, exp.Literal))
        and not isinstance(node.parent, exp.Filter)
    ]
    shown = {id(e.unalias()) for e in select.expressions}
    if (
        select is root
        and not any(select.args.get(k) for k in ("having", "limit", "qualify", "distinct"))
        and any(id(node) in shown for node, _was in marked)
    ):
        return False  # every count is shown as it is, that of the record without a match too

    def same() -> bool:
        before = root.sql(dialect=dialect or SERVING_DIALECT)
        for node, _was in marked:
            node.set("this", counted.copy())
        after = root.sql(dialect=dialect or SERVING_DIALECT)
        for node, was in marked:
            node.set("this", was)
        return _same_rows(run(before), run(after))

    def one_record() -> bool:
        return select is joined and _alone(root, joined, own, dialect, run)

    try:
        reached = _reaches_the_cut(root, select, [node for node, _was in marked], counted,
                                   own, one_record, dialect or SERVING_DIALECT, run)
        return same() if reached is None else not reached
    except Exception as exc:  # noqa: BLE001 - see above
        log.info("none_counted_not_compared error=%s", type(exc).__name__)
        return False


def _reaches_the_cut(
    root: exp.Expression,
    select: exp.Select,
    stars: Sequence[exp.Expression],
    counted: exp.Expression,
    own: exp.Column | None,
    one_record: Callable[[], bool],
    dialect: str,
    run: Run,
) -> bool | None:
    """Ranked by the count and cut off: may a record without a match be among those shown?

    Which of several with the same count is shown can change from run to run, so running the
    statement again proves nothing. None when it is not such a rank, or when ORDER BY settles
    every tie: running it again is then the better question.
    """
    order, limit = select.args.get("order"), select.args.get("limit")
    if order is None or limit is None or not isinstance(limit.expression, exp.Literal):
        return None
    first, *then = order.expressions
    if not any(_meant(select, first) is star for star in stars):
        return None
    group = select.args.get("group")
    settled = {_meant(select, term).sql() for term in then}
    if group is not None and group.expressions:
        parts = [_meant(select, term) for term in group.expressions]
        if {part.sql() for part in parts} <= settled:
            return None
        # The record's own key settles them too, when each group is of one record.
        if own is not None and own.sql() in settled and all(
            isinstance(part, exp.Column) and part.table.casefold() == own.table.casefold()
            for part in parts
        ) and one_record():
            return None

    def asked(*extra: exp.Expression) -> exp.Select:
        probe = select.copy()
        for part in ("with", "with_"):
            probe.set(part, None)
        probe.set("expressions", [*probe.expressions, *extra])
        _with_steps(probe, root, select)
        return probe

    size, star = int(limit.expression.this), stars[0].copy()
    rows = run(asked(exp.alias_(star, "dms_star")).limit(size + 1).sql(dialect=dialect))
    if len(rows) <= size:
        return None  # nothing is cut off
    if not (isinstance(first, exp.Ordered) and first.args.get("desc")):
        return True  # the fewest first: a record with nothing belongs on top
    last = sorted((row[-1] for row in rows), reverse=True)[size - 1]
    more = asked()
    for part in ("order", "limit", "offset"):
        more.set(part, None)
    more = more.having(exp.NEQ(this=star.copy(), expression=exp.Count(this=counted.copy())))
    more = more.having(exp.GTE(this=star.copy(), expression=exp.Literal.number(last)))
    return bool(run(more.limit(1).sql(dialect=dialect)))


def _same_rows(before: Sequence[Sequence[Any]], after: Sequence[Sequence[Any]]) -> bool:
    """The same rows in any order. Counts, whole numbers and DECIMAL are compared exactly.

    A DOUBLE sum added up in another order differs in its last digits, so a float may be off
    by one part in 10**12. Nine digits hid a count added to a large sum.
    """

    def parts(row: Sequence[Any]) -> tuple[str, list[float]]:
        # NaN is not close to itself, so it stays with the exact part.
        near = [v for v in row if isinstance(v, float) and not math.isnan(v)]
        exact = [None if isinstance(v, float) and not math.isnan(v) else v for v in row]
        return repr(exact), near

    one, two = sorted(map(parts, before)), sorted(map(parts, after))
    return len(one) == len(two) and all(
        a[0] == b[0] and all(math.isclose(x, y, rel_tol=1e-12)
                             for x, y in zip(a[1], b[1], strict=True))
        for a, b in zip(one, two, strict=True)
    )


def _alone(
    root: exp.Expression,
    joined: exp.Select,
    own: exp.Column | None,
    dialect: str,
    run: Run,
) -> bool:
    """``own`` names one record of its table, so COUNT(DISTINCT own) counts the records."""
    head, joins = _relations(joined)
    table = next(
        (
            r
            for r in (head, *[j.this for j in joins])
            if own is not None and r is not None
            and r.alias_or_name.casefold() == own.table.casefold()
        ),
        None,
    )
    if own is None or table is None:
        return False
    twice = exp.select("1").from_(table.copy()).group_by(own.copy()).having("COUNT(*) > 1")
    try:
        return not _found(twice.limit(1), root, joined, dialect, run)
    except Exception:  # noqa: BLE001 - then the advice leaves it out
        return False
