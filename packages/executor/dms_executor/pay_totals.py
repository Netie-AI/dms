"""Which outputs of a statement are pay totals that name nobody (TRIAL-01).

A pay column is personal data row by row, and HR still reports on payroll by
department. An output is such a total only when the data proves it: every pay
value reaches it through SUM or AVG of pay and constants alone, no filter or
grouping names a person, and in every group it returns at least ``MIN_PEOPLE``
different people contribute a non-zero amount. Anything this module cannot read
is not a total, so it stays masked.

Ceiling: two totals over overlapping groups can still be subtracted (all staff,
then all staff outside a one-person department). Closing that needs query
history, which a single statement does not have.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from dms_core.pii import classify_column
from sqlglot import exp, parse_one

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


def _expands_columns(tree: exp.Expression) -> bool:
    """``*`` or ``COLUMNS(...)``: the columns read are not written out."""
    if tree.find(exp.Columns):
        return True
    return any(not isinstance(star.parent, exp.Count) for star in tree.find_all(exp.Star))


def unsafe_pay_read(
    sql: str,
    columns_of: Mapping[str, Sequence[str]],
    run: Callable[[str], Sequence[Sequence[Any]]],
    *,
    dialect: str,
) -> bool:
    """True when a pay column reaches an output any other way than as a pay total."""
    try:
        tree = parse_one(sql, read=dialect)
        known = {str(t).casefold(): str(t) for t in columns_of}
        named = [
            known[full]
            for table in tree.find_all(exp.Table)
            if (full := ".".join(p for p in (table.db, table.name) if p).casefold()) in known
        ]
        pay = {
            str(column).casefold()
            for table in named
            for column in columns_of[table]
            if classify_column(str(column), [], table=table) == "pay"
        }
        if pay and _expands_columns(tree):
            return True
        if not any(c.name.casefold() in pay for c in tree.find_all(exp.Column)):
            return False
        if not isinstance(tree, exp.Select):
            return True
        safe = pay_totals(sql, columns_of, run, dialect=dialect)
        return not safe or any(
            projection.alias_or_name.casefold() not in safe
            and any(c.name.casefold() in pay for c in projection.find_all(exp.Column))
            for projection in tree.selects
        )
    except Exception:  # noqa: BLE001 - an unread statement proves nothing
        return True


def pay_totals(
    sql: str,
    columns_of: Mapping[str, Sequence[str]],
    run: Callable[[str], Sequence[Sequence[Any]]],
    *,
    dialect: str,
) -> frozenset[str]:
    """Casefolded output names of ``sql`` that are pay totals. Errors give none."""
    try:
        return _totals(sql, columns_of, run, dialect)
    except Exception:  # noqa: BLE001 - an unread statement proves nothing
        return frozenset()


def _totals(
    sql: str,
    columns_of: Mapping[str, Sequence[str]],
    run: Callable[[str], Sequence[Sequence[Any]]],
    dialect: str,
) -> frozenset[str]:
    none: frozenset[str] = frozenset()
    tree = parse_one(sql, read=dialect)
    # One flat SELECT: a subquery or CTE can narrow the people out of sight.
    if not isinstance(tree, exp.Select) or len(list(tree.find_all(exp.Select))) != 1:
        return none
    if tree.find(exp.Window) or tree.find(exp.Star):
        return none
    known = {str(t).casefold(): [str(c) for c in cols] for t, cols in columns_of.items()}
    sources: dict[str, str] = {}
    for table in tree.find_all(exp.Table):
        full = ".".join(p for p in (table.db, table.name) if p).casefold()
        if full not in known:
            return none
        sources[table.alias_or_name.casefold()] = full

    def owner(column: exp.Column) -> str | None:
        if column.table:
            return sources.get(column.table.casefold())
        name = column.name.casefold()
        holding = {t for t in sources.values() if name in (c.casefold() for c in known[t])}
        return holding.pop() if len(holding) == 1 else None

    def kind(column: exp.Column) -> str | None:
        return classify_column(column.name, [], table=owner(column))

    pay_tables: set[str] = set()
    for column in tree.find_all(exp.Column):
        if kind(column) == "pay":
            holder = owner(column)
            if holder is None:
                return none
            pay_tables.add(holder)
    if len(pay_tables) != 1:
        return none
    pay_table = pay_tables.pop()
    keys = [c for c in known[pay_table] if _PERSON_KEY.search(c)]
    aliases = [alias for alias, table in sources.items() if table == pay_table]
    if len(keys) != 1 or len(aliases) != 1:
        return none

    # WHERE, GROUP BY and HAVING may not pick or split out a person. An equality
    # between two columns in a join is how the tables meet, not a filter.
    chosen: list[exp.Expression] = [
        node for node in (tree.args.get("where"), tree.args.get("group"), tree.args.get("having"))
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
    outputs = {s.alias_or_name.casefold() for s in tree.selects}
    for node in chosen:
        for column in node.find_all(exp.Column):
            if not column.table and column.name.casefold() in outputs:
                continue
            if _PERSON_KEY.search(column.name) or kind(column) in {"name", "nric", "pay"}:
                return none

    safe: set[str] = set()
    amounts: list[exp.Expression] = []
    for projection in tree.selects:
        pay = [c for c in projection.find_all(exp.Column) if kind(c) == "pay"]
        if not pay:
            continue
        if projection.find(exp.Case) or projection.find(exp.If) or projection.find(exp.Filter):
            continue
        holders = [c.find_ancestor(exp.AggFunc) for c in pay]
        if not all(isinstance(node, exp.Sum | exp.Avg) for node in holders):
            continue
        arguments = [node.this for node in holders if node is not None]
        if all(
            isinstance(node, _PLAIN_AMOUNT) and (
                not isinstance(node, exp.Column) or kind(node) == "pay"
            )
            for argument in arguments
            for node in argument.walk()
        ):
            safe.add(projection.alias_or_name.casefold())
            amounts.extend(arguments)
    if not safe:
        return none
    probe = tree.copy()
    key = exp.column(keys[0], table=aliases[0])

    def contributors(amount: exp.Expression) -> exp.Expression:
        """People whose value in this aggregate is neither missing nor zero."""
        counts = exp.and_(
            exp.Not(this=exp.Is(this=exp.Paren(this=amount.copy()), expression=exp.Null())),
            exp.NEQ(this=exp.Paren(this=amount.copy()), expression=exp.Literal.number(0)),
        )
        return exp.Count(
            this=exp.Distinct(expressions=[exp.case().when(counts, key.copy())])
        )
    group = probe.args.get("group")
    if group is not None:
        # GROUP BY 1 or an output alias points at a projection that is leaving.
        by_name = {s.alias_or_name.casefold(): s for s in tree.selects}
        resolved = []
        for item in group.expressions:
            if isinstance(item, exp.Literal) and item.is_int:
                item = tree.selects[int(item.this) - 1]
            elif isinstance(item, exp.Column) and not item.table:
                item = by_name.get(item.name.casefold(), item)
            resolved.append((item.this if isinstance(item, exp.Alias) else item).copy())
        group.set("expressions", resolved)
    probe.set(
        "expressions",
        [exp.alias_(contributors(amount), f"n{at}") for at, amount in enumerate(amounts)],
    )
    for clause in ("order", "limit", "offset", "having", "distinct"):
        probe.set(clause, None)
    lows = ", ".join(f"MIN(n{at})" for at in range(len(amounts)))
    fewest = run(f"SELECT {lows} FROM ({probe.sql(dialect=dialect)}) q")
    if not fewest or any(n is None or int(n) < MIN_PEOPLE for n in fewest[0]):
        return none
    return frozenset(safe)
