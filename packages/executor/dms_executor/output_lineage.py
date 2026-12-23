"""Which outputs of one statement carry a personal column (PII-LINEAGE-02).

The output name is the writer's choice, so it proves nothing. Each output
expression is followed, through aliases, CTEs, derived tables, unions and
scalar subqueries, to the granted columns it reads. An output is clean only
when every one of those columns is proven and none is personal. Anything that
cannot be followed is ``unknown`` and the caller masks it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from sqlglot import exp, parse_one
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, build_scope

UNKNOWN = "unknown"

#: These return a count, a rank or a flag, never a value of the column.
_NO_VALUE = (exp.Count, exp.Exists, exp.RowNumber)
_MAX_DEPTH = 24


class _Unproven(Exception):
    pass


def output_kinds(
    sql: str,
    tables: Mapping[str, Sequence[str]],
    kind_of: Callable[[str, str], str | None],
    *,
    dialect: str = "duckdb",
) -> list[str | None] | None:
    """One PII kind (or None) per output position.

    ``tables`` is table name to column names for the granted data.
    ``kind_of(table, column)`` classifies one source column. None as the whole
    answer means the statement could not be read: mask every output.
    """
    known = {str(t).casefold(): {str(c).casefold(): str(c) for c in cols} for t, cols in
             tables.items()}
    names = {str(t).casefold(): str(t) for t in tables}
    try:
        tree = qualify(
            parse_one(sql, read=dialect),
            schema={t: {c: "VARCHAR" for c in cols} for t, cols in tables.items()},
            dialect=dialect,
            validate_qualify_columns=False,
            identify=False,
        )
        root = build_scope(tree)
    except Exception:  # noqa: BLE001 - an unread statement fails closed
        return None
    if root is None:
        return None

    def reads_personal() -> bool:
        ctes = {cte.alias_or_name.casefold() for cte in tree.find_all(exp.CTE)}
        for table in tree.find_all(exp.Table):
            key = table.name.casefold()
            if key in ctes and not table.db:
                continue
            if key not in known:
                return True
            if any(kind_of(names[key], col) for col in known[key].values()):
                return True
        return False

    def selects(scope: Scope) -> list[exp.Expression]:
        first = scope
        while first.union_scopes:
            first = first.union_scopes[0]
        query = first.expression
        if not isinstance(query, exp.Select):
            raise _Unproven
        return list(query.selects)

    def output(scope: Scope, index: int, depth: int) -> set[str]:
        if depth > _MAX_DEPTH:
            raise _Unproven
        if scope.union_scopes:
            found: set[str] = set()
            for branch in scope.union_scopes:
                found |= output(branch, index, depth + 1)
            return found
        projections = selects(scope)
        if index >= len(projections):
            raise _Unproven
        return walk(projections[index], scope, depth + 1)

    def column(node: exp.Column, scope: Scope, depth: int) -> set[str]:
        table, name = node.table.casefold(), node.name.casefold()
        if not table or not name:
            raise _Unproven
        current: Scope | None = scope
        while current is not None:
            for alias, source in current.sources.items():
                if alias.casefold() != table:
                    continue
                if isinstance(source, exp.Table):
                    key = source.name.casefold()
                    real = known.get(key, {}).get(name)
                    if real is None:
                        raise _Unproven
                    kind = kind_of(names[key], real)
                    return {kind} if kind else set()
                for index, item in enumerate(selects(source)):
                    if item.alias_or_name.casefold() == name:
                        return output(source, index, depth + 1)
                raise _Unproven
            current = current.parent
        raise _Unproven

    def walk(node: exp.Expression, scope: Scope, depth: int) -> set[str]:
        if isinstance(node, _NO_VALUE):
            return set()
        if isinstance(node, (exp.Star, exp.Columns, exp.Lambda)):
            raise _Unproven
        if isinstance(node, exp.Column):
            return column(node, scope, depth)
        if isinstance(node, exp.Query):
            for sub in scope.subquery_scopes:
                if sub.expression is node:
                    found: set[str] = set()
                    for index in range(len(selects(sub))):
                        found |= output(sub, index, depth + 1)
                    return found
            raise _Unproven
        found = set()
        for child in node.iter_expressions():
            found |= walk(child, scope, depth + 1)
        return found

    try:
        width = len(selects(root))
        if not reads_personal():
            return [None] * width
    except Exception:  # noqa: BLE001
        return None
    out: list[str | None] = []
    for index in range(width):
        try:
            kinds = output(root, index, 0)
        except Exception:  # noqa: BLE001 - this output could not be followed
            kinds = {UNKNOWN}
        out.append(sorted(kinds)[0] if kinds else None)
    return out
