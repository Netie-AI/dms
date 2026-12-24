"""Which outputs of a statement may show a value read from a pay column (TRIAL-01).

Default deny. A statement that reads a table holding pay is read column by column
against the real schema: stars are expanded and every output is traced through
CTEs, subqueries and every UNION branch to base columns. An output that traces to
a pay column, or that cannot be traced, is withheld. A statement that cannot be
read at all (PIVOT, UNPIVOT, a table function, an unparsed form) withholds every
output.

The one exception is a pay total: SUM or AVG of pay and constants alone, no
filter or grouping that names a person, and for each group at least
``MIN_PEOPLE`` different people contributing a non-zero amount, counted from the
data. Only a figure the counting probe proves is shown: a smaller group's total,
and every total when the probe fails or returns nothing, is withheld.

Ceiling: two totals over overlapping groups can still be subtracted (all staff,
then all staff outside a one-person department). Closing that needs query
history, which a single statement does not have.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from dms_core.pii import classify_column, pay_columns
from sqlglot import exp, parse_one
from sqlglot.optimizer.merge_subqueries import merge_subqueries
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, build_scope

MIN_PEOPLE = 3
_PERSON_KEY = re.compile(
    r"(?i)(?:^|_)(?:(?:emp|employee|staff|worker|person)_?(?:no|id|code|cd)|employee|staff|worker)$"
)
#: What may stand inside SUM or AVG over pay: pay columns and constants, added,
#: scaled or rounded. A comparison, another column or a function that drops
#: values could weight one person out of the crowd, so none is allowed.
_PLAIN_AMOUNT = (
    exp.Column,
    exp.Identifier,
    exp.Literal,
    exp.Add,
    exp.Sub,
    exp.Mul,
    exp.Div,
    exp.Neg,
    exp.Paren,
    exp.Cast,
    exp.DataType,
    exp.DataTypeParam,
    exp.Coalesce,
    exp.Round,
)
_DEFAULT_DB = "main"

#: Output name (casefolded) to what it may still show. ``None`` withholds every
#: value. A list is a proven pay total: only those group values are shown.
Withheld = dict[str, "list[Any] | None"]
Run = Callable[[str], Sequence[Sequence[Any]]]


class _Unread(Exception):
    """The statement cannot be traced to base columns."""


def pay_withheld(
    sql: str,
    columns_of: Mapping[str, Sequence[str]],
    outputs: Sequence[str],
    run: Run | None,
    *,
    dialect: str,
) -> Withheld:
    """What each output of ``sql`` may not show. ``outputs`` are the result columns."""
    pay = {
        str(table).casefold(): {
            c.casefold() for c in pay_columns(str(table), [str(c) for c in columns])
        }
        for table, columns in columns_of.items()
    }
    bare = {table.split(".")[-1] for table, columns in pay.items() if columns}
    if not bare:
        return {}
    every: Withheld = {str(name).casefold(): None for name in outputs}
    words = set(re.findall(r"\w+", sql.casefold()))
    try:
        tree = _qualified(sql, columns_of, dialect)
        read = {
            _full(table)
            for table in tree.find_all(exp.Table)
            if table.name.casefold() in bare
        }
        if not read and not bare & words:
            return {}
        tainted = _tainted(build_scope(tree), columns_of, pay, {})
        if len(tainted) != len(outputs):
            raise _Unread("output count")
    except Exception:  # noqa: BLE001 - an unread statement proves nothing
        return every if bare & words else {}
    held: Withheld = {
        str(name).casefold(): None for name, dirty in zip(outputs, tainted, strict=True) if dirty
    }
    if held and run is not None:
        try:
            for position, values in _totals(tree, columns_of, pay, run, dialect).items():
                name = str(outputs[position]).casefold()
                if name in held:
                    held[name] = values
        except Exception:  # noqa: BLE001 - no proof, so no figure
            pass
    return held


def is_withheld(shown: list[Any] | None, value: Any) -> bool:
    """Whether ``value`` may not be shown; ``shown`` is what the output may show."""
    if value is None:
        return False
    return not any(_same(value, other) for other in shown or [])


def _same(value: Any, other: Any) -> bool:
    try:
        return math.isclose(float(value), float(other), rel_tol=1e-9, abs_tol=1e-9)
    except (TypeError, ValueError):
        return str(value) == str(other)


def _full(table: exp.Table) -> str:
    """``db.name`` as the schema spells it; a bare table has no ``db`` there."""
    db = table.db.casefold()
    name = table.name.casefold()
    return name if db in {"", _DEFAULT_DB} else f"{db}.{name}"


def _qualified(
    sql: str, columns_of: Mapping[str, Sequence[str]], dialect: str
) -> exp.Expression:
    tree = parse_one(sql, read=dialect)
    if not isinstance(tree, exp.Select | exp.SetOperation):
        raise _Unread("not a query")
    for node in (exp.Pivot, exp.Lateral, exp.Unnest, exp.Columns, exp.PositionalColumn):
        if tree.find(node):
            raise _Unread(node.__name__)
    if any(union.args.get("by_name") for union in tree.find_all(exp.SetOperation)):
        raise _Unread("union by name")
    schema: dict[str, dict[str, dict[str, str]]] = {}
    for table, columns in columns_of.items():
        db, _, name = str(table).rpartition(".")
        schema.setdefault(db or _DEFAULT_DB, {})[name] = {str(c): "VARCHAR" for c in columns}
    return qualify(tree, schema=schema, db=_DEFAULT_DB, dialect=dialect, identify=False)


def _tainted(
    scope: Scope | None,
    columns_of: Mapping[str, Sequence[str]],
    pay: Mapping[str, set[str]],
    seen: dict[int, list[bool]],
) -> list[bool]:
    """For each output of ``scope``: may it carry a pay value?"""
    if scope is None:
        raise _Unread("no scope")
    if id(scope) in seen:
        return seen[id(scope)]
    if scope.union_scopes:
        branches = [_tainted(s, columns_of, pay, seen) for s in scope.union_scopes]
        if len({len(b) for b in branches}) != 1:
            raise _Unread("union width")
        out = [any(column) for column in zip(*branches, strict=True)]
        seen[id(scope)] = out
        return out
    known = {str(t).casefold(): {str(c).casefold() for c in cols} for t, cols in columns_of.items()}

    def source_of(alias: str) -> Any:
        at: Scope | None = scope
        while at is not None:
            if alias in at.sources:
                return at.sources[alias]
            at = at.parent
        return None

    def reads_pay(query: exp.Expression, *, selects: bool) -> bool:
        """Does any column of a subquery resolve to pay, or to nothing known?

        ``selects`` is False for EXISTS, whose own projection is never read.
        """
        if isinstance(query, exp.Subquery):
            query = query.this
        inner = next((s for s in scope.subquery_scopes if s.expression is query), None)
        if inner is None:
            return True
        read_back = [] if selects else list(getattr(query, "selects", []))
        skipped = {id(n) for p in read_back for n in p.walk()}
        sources: dict[str, list[Any]] = {}
        at: Scope | None = scope
        while at is not None:
            for alias, source in at.sources.items():
                sources.setdefault(alias, []).append(source)
            at = at.parent
        for part in inner.traverse():
            for alias, source in part.sources.items():
                sources.setdefault(alias, []).append(source)
        for node in query.walk():
            if id(node) in skipped:
                continue
            if isinstance(node, exp.Star) and not isinstance(node.parent, exp.Count):
                return True
            if not isinstance(node, exp.Column):
                continue
            found = sources.get(node.table)
            if not found or any(column_of(s, node.name.casefold()) for s in found):
                return True
        return False

    def column_of(source: Any, name: str) -> bool:
        """Whether ``name`` read from ``source`` may carry pay."""
        if isinstance(source, exp.Table):
            table = _full(source)
            if name not in known.get(table, set()):
                return True
            return name in pay.get(table, set())
        if isinstance(source, Scope):
            names = [str(n).casefold() for n in _names(source)]
            if names.count(name) != 1:
                return True
            return _tainted(source, columns_of, pay, seen)[names.index(name)]
        return True

    def dirty(node: exp.Expression) -> bool:
        if isinstance(node, exp.Count):
            return False
        if isinstance(node, exp.Exists):
            return reads_pay(node.this, selects=False)
        if isinstance(node, exp.Query):
            return reads_pay(node, selects=True)
        if isinstance(node, exp.Star | exp.Struct):
            return True
        if isinstance(node, exp.Column):
            return column_of(source_of(node.table), node.name.casefold())
        return any(dirty(child) for child in node.iter_expressions())

    out = [dirty(projection) for projection in scope.expression.selects]
    seen[id(scope)] = out
    return out


def _names(scope: Scope) -> list[str]:
    if scope.union_scopes:
        return _names(scope.union_scopes[0])
    return [projection.alias_or_name for projection in scope.expression.selects]


def _totals(
    qualified: exp.Expression,
    columns_of: Mapping[str, Sequence[str]],
    pay: Mapping[str, set[str]],
    run: Run,
    dialect: str,
) -> dict[int, list[Any]]:
    """Output positions that are pay totals, with the group values to withhold."""
    # A CTE or subquery that only passes rows on is folded into one SELECT.
    tree = merge_subqueries(qualified.copy())
    tree.set("with_" if "with_" in tree.arg_types else "with", None)
    wrapped = _passthrough(qualified)
    if wrapped is not None:
        inner, positions = wrapped
        found = _totals(inner, columns_of, pay, run, dialect)
        return {out: found[at] for out, at in enumerate(positions) if at in found}
    if not isinstance(tree, exp.Select) or len(list(tree.find_all(exp.Select))) != 1:
        return {}
    if tree.find(exp.Window) or any(
        not isinstance(star.parent, exp.Count) for star in tree.find_all(exp.Star)
    ):
        return {}
    group = tree.args.get("group")
    if group is not None and any(
        group.args.get(k) for k in ("all", "rollup", "cube", "grouping_sets", "totals")
    ):
        return {}
    known = {str(t).casefold(): [str(c) for c in cols] for t, cols in columns_of.items()}
    sources: dict[str, str] = {}
    for table in tree.find_all(exp.Table):
        full = _full(table)
        if full not in known:
            return {}
        sources[table.alias_or_name.casefold()] = full
        if table.db.casefold() == _DEFAULT_DB and full == table.name.casefold():
            table.set("db", None)

    def kind(column: exp.Column) -> str | None:
        return classify_column(column.name, [], table=sources.get(column.table.casefold()))

    def is_pay(column: exp.Column) -> bool:
        return column.name.casefold() in pay.get(sources.get(column.table.casefold(), ""), set())

    pay_tables = {sources.get(c.table.casefold()) for c in tree.find_all(exp.Column) if is_pay(c)}
    if len(pay_tables) != 1 or None in pay_tables:
        return {}
    pay_table = str(pay_tables.pop())
    keys = [c for c in known[pay_table] if _PERSON_KEY.search(c)]
    aliases = [alias for alias, table in sources.items() if table == pay_table]
    if len(keys) != 1 or len(aliases) != 1:
        return {}

    # WHERE, GROUP BY and HAVING may not pick or split out a person. An equality
    # between two columns in a join is how the tables meet, not a filter.
    chosen: list[exp.Expression] = [
        node for node in (tree.args.get("where"), group, tree.args.get("having"))
        if node is not None
    ]
    for join in tree.args.get("joins") or []:
        on = join.args.get("on")
        parts = list(on.flatten()) if isinstance(on, exp.And) else [on]
        chosen.extend(
            p for p in parts
            if p is not None
            and not (
                isinstance(p, exp.EQ)
                and isinstance(p.this, exp.Column)
                and isinstance(p.expression, exp.Column)
            )
        )
    by_name = {s.alias_or_name.casefold(): s for s in tree.selects}

    def real(item: exp.Expression) -> exp.Expression:
        """GROUP BY 1 or an output alias, as the expression it stands for."""
        if isinstance(item, exp.Literal) and item.is_int:
            item = tree.selects[int(item.this) - 1]
        elif isinstance(item, exp.Column) and not item.table:
            item = by_name.get(item.name.casefold(), item)
        return item.this if isinstance(item, exp.Alias) else item

    for node in chosen:
        for column in node.find_all(exp.Column):
            if not column.table:
                continue
            person = _PERSON_KEY.search(column.name) or kind(column) in {"name", "nric"}
            if person or is_pay(column):
                return {}
    if group is not None:
        for item in group.expressions:
            for column in real(item).find_all(exp.Column):
                if (
                    _PERSON_KEY.search(column.name)
                    or is_pay(column)
                    or kind(column) in {"name", "nric"}
                ):
                    return {}

    safe: dict[int, list[exp.Expression]] = {}
    for position, projection in enumerate(tree.selects):
        read = [c for c in projection.find_all(exp.Column) if is_pay(c)]
        if not read or projection.find(exp.Case, exp.If, exp.Filter):
            continue
        holders = [c.find_ancestor(exp.AggFunc) for c in read]
        if not all(isinstance(node, exp.Sum | exp.Avg) for node in holders):
            continue
        arguments = [node.this for node in holders if node is not None]
        if all(
            isinstance(node, _PLAIN_AMOUNT) and (not isinstance(node, exp.Column) or is_pay(node))
            for argument in arguments
            for node in argument.walk()
        ):
            safe[position] = arguments
    if not safe:
        return {}

    key = exp.column(keys[0], table=aliases[0])

    def contributors(amount: exp.Expression) -> exp.Expression:
        """People whose value in this aggregate is neither missing nor zero."""
        counts = exp.and_(
            exp.Not(this=exp.Is(this=exp.Paren(this=amount.copy()), expression=exp.Null())),
            exp.NEQ(this=exp.Paren(this=amount.copy()), expression=exp.Literal.number(0)),
        )
        return exp.Count(this=exp.Distinct(expressions=[exp.case().when(counts, key.copy())]))

    probe = tree.copy()
    if group is not None:
        probe.args["group"].set("expressions", [real(i).copy() for i in group.expressions])
    values: list[exp.Expression] = []
    counted: list[exp.Expression] = []
    widths: list[int] = []
    for at, (position, arguments) in enumerate(safe.items()):
        values.append(exp.alias_(real(tree.selects[position]).copy(), f"v{at}"))
        widths.append(len(arguments))
        for n, amount in enumerate(arguments):
            counted.append(exp.alias_(contributors(amount), f"n{at}_{n}"))
    probe.set("expressions", [*values, *counted])
    for clause in ("order", "limit", "offset", "having", "distinct"):
        probe.set(clause, None)
    proven: dict[int, list[Any]] = {position: [] for position in safe}
    small: dict[int, list[Any]] = {position: [] for position in safe}
    for row in run(probe.sql(dialect=dialect)):
        offset = len(safe)
        for at, position in enumerate(safe):
            counts = row[offset : offset + widths[at]]
            offset += widths[at]
            enough = all(n is not None and int(n) >= MIN_PEOPLE for n in counts)
            if row[at] is not None:
                (proven if enough else small)[position].append(row[at])
    # A figure a small group also has could be that group's: not shown.
    return {
        position: [v for v in values if not any(_same(v, o) for o in small[position])]
        for position, values in proven.items()
    }


def _passthrough(tree: exp.Expression) -> tuple[exp.Expression, list[int]] | None:
    """``SELECT cols FROM (grouped select)``: the inner select and the column map.

    Only an outer select that renames, orders or limits counts. A filter on a
    total would say something about the total, so it is not one.
    """
    if not isinstance(tree, exp.Select):
        return None
    if any(tree.args.get(k) for k in ("where", "joins", "group", "having", "distinct")):
        return None
    source = tree.args.get("from_") or tree.args.get("from")
    if source is None or not all(isinstance(s, exp.Column) or (
        isinstance(s, exp.Alias) and isinstance(s.this, exp.Column)
    ) for s in tree.selects):
        return None
    table = source.this
    ctes = {cte.alias_or_name: cte.this for cte in tree.ctes}
    if isinstance(table, exp.Subquery):
        inner = table.this
    elif isinstance(table, exp.Table) and not table.db and table.name in ctes:
        inner = ctes[table.name]
    else:
        return None
    if not isinstance(inner, exp.Select):
        return None
    grouped = inner.args.get("group") or any(s.find(exp.AggFunc) for s in inner.selects)
    if not grouped or inner.find(exp.Subquery) or len(ctes) > 1:
        return None
    names = [s.alias_or_name for s in inner.selects]
    wanted = [(s.this if isinstance(s, exp.Alias) else s).name for s in tree.selects]
    if any(names.count(w) != 1 for w in wanted):
        return None
    return inner.copy(), [names.index(w) for w in wanted]
