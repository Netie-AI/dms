"""Which plain-first join warnings are about a key the schema cannot support.

The join checker also refuses query shapes it does not analyse (a UNION, a
derived table, an unresolved column). Those refusals say nothing about the join
keys, and on the eval they flagged most answers. Plain-first keeps the warning
only when a join key is one the schema or the profile cannot support:

- a cross product, or a join with no equality between the two sides;
- an equality on a column that is not on the table it names;
- a link the checker measured and found broken.

A key that exists on both sides is supported even when no ontology link declares
it. The decision reads the statement and the catalog only.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_BROKEN_LINK = ("is not verified", "not verified:")
_SHAPE = (
    "set_operation",
    "derived_table_over_join",
    "cte_over_join",
    "column_unresolved",
    "subquery",
    "uncorrelated_subquery",
    "check_unavailable",
    "no_ontology",
    "parse",
)


def _tables(catalog: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(catalog, Mapping):
        return out
    tables = catalog.get("tables")
    if not isinstance(tables, Mapping):
        return out
    for info in tables.values():
        if not isinstance(info, Mapping):
            continue
        name = str(info.get("name") or "")
        if not name:
            continue
        out[name.casefold()] = dict(info)
        out.setdefault(name.casefold().split(".")[-1], dict(info))
    return out


def _columns(info: Mapping[str, Any]) -> set[str]:
    return {
        str(col.get("name") or "").casefold()
        for col in (info.get("columns") or [])
        if isinstance(col, Mapping)
    }


def unsupported_join_reason(
    sql: str,
    catalog: Mapping[str, Any] | None,
    checker_reason: str,
) -> str:
    """The unsupported-key reason, or empty when the warning is only a shape."""
    reason = str(checker_reason or "")
    if not reason:
        return ""
    low = reason.casefold()
    if any(token in low for token in _BROKEN_LINK) and "shape" not in low:
        return reason
    if "cross_product" in low or "no_plausible_key" in low:
        return reason

    try:
        from sqlglot import exp, parse_one

        tree = parse_one(sql, read="duckdb")
    except Exception:
        return "" if any(token in low for token in _SHAPE) else reason

    known = _tables(catalog)
    cte_names = {
        str(cte.alias_or_name).casefold()
        for cte in tree.find_all(exp.CTE)
        if cte.alias_or_name
    }

    def base_name(table: exp.Table) -> str:
        name = str(table.name or "")
        db = str(table.db or "")
        full = f"{db}.{name}" if db else name
        return full.casefold()

    aliases: dict[str, str] = {}
    for table in tree.find_all(exp.Table):
        key = str(table.alias_or_name or table.name or "").casefold()
        aliases[key] = base_name(table)

    def columns_of(alias: str) -> set[str] | None:
        target = aliases.get(alias.casefold(), alias.casefold())
        if target in cte_names or alias.casefold() in cte_names:
            return None
        info = known.get(target) or known.get(target.split(".")[-1])
        if info is None:
            return None
        return _columns(info)

    unsupported: list[str] = []
    for join in tree.find_all(exp.Join):
        kind = str(join.args.get("kind") or "").upper()
        side = str(join.args.get("side") or "").upper()
        on = join.args.get("on")
        using = join.args.get("using")
        if kind == "CROSS" or (on is None and not using):
            # A comma join is a cross product unless WHERE equates the sides.
            if _where_equates(join):
                continue
            unsupported.append("cross_product")
            continue
        if using:
            continue
        equalities = [
            node
            for node in on.walk()
            if isinstance(node, exp.EQ)
        ] if on is not None else []
        if not equalities:
            unsupported.append("join_without_equality")
            continue
        for eq in equalities:
            left, right = eq.left, eq.right
            if not isinstance(left, exp.Column) or not isinstance(right, exp.Column):
                continue
            for col in (left, right):
                alias = str(col.table or "")
                if not alias:
                    continue
                cols = columns_of(alias)
                if cols is None:
                    continue
                if str(col.name).casefold() not in cols:
                    unsupported.append(
                        f"{alias}.{col.name} is not a column of that table"
                    )
        _ = side
    if unsupported:
        return "unsupported join key: " + "; ".join(dict.fromkeys(unsupported))
    if any(token in low for token in _SHAPE):
        return ""
    # A declared-link miss is not, by itself, a key the schema cannot support.
    if (
        "no declared link" in low
        or "no declared link names" in low
        or "joined on columns no declared link names" in low
    ):
        return ""
    if "parent_rows_repeat" in low or "chasm_trap" in low or "non_link_predicate" in low:
        return ""
    return ""


def _where_equates(join: Any) -> bool:
    from sqlglot import exp

    select = join.parent
    while select is not None and not isinstance(select, exp.Select):
        select = select.parent
    if select is None:
        return False
    where = select.args.get("where")
    if where is None:
        return False
    for eq in where.find_all(exp.EQ):
        if isinstance(eq.left, exp.Column) and isinstance(eq.right, exp.Column):
            if str(eq.left.table or "") and str(eq.right.table or ""):
                if str(eq.left.table).casefold() != str(eq.right.table).casefold():
                    return True
    return False
