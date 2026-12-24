"""Which outputs of a statement are pay totals that name nobody (TRIAL-01).

A pay column is personal data row by row, and HR still reports on payroll by
department. An output is such a total only when the data proves it: every pay
value reaches it through SUM or AVG, no filter or grouping names a person, and
every group it returns covers at least ``MIN_PEOPLE`` different people.
Anything this module cannot read is not a total, so it stays masked.

Ceiling: two totals over overlapping groups can still be subtracted. Closing
that needs query history, which a single statement does not have.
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
    for projection in tree.selects:
        pay = [c for c in projection.find_all(exp.Column) if kind(c) == "pay"]
        if not pay:
            continue
        if projection.find(exp.Case) or projection.find(exp.If) or projection.find(exp.Filter):
            continue
        if all(isinstance(c.find_ancestor(exp.AggFunc), exp.Sum | exp.Avg) for c in pay):
            safe.add(projection.alias_or_name.casefold())
    if not safe:
        return none
    probe = tree.copy()
    people = exp.Count(
        this=exp.Distinct(expressions=[exp.column(keys[0], table=aliases[0])])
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
    probe.set("expressions", [exp.alias_(people, "n")])
    for clause in ("order", "limit", "offset", "having", "distinct"):
        probe.set(clause, None)
    fewest = run(f"SELECT MIN(n) FROM ({probe.sql(dialect=dialect)}) q")
    if not fewest or fewest[0][0] is None or int(fewest[0][0]) < MIN_PEOPLE:
        return none
    return frozenset(safe)
