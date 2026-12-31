"""REPEAT-TOTAL-01: may a column be added up after a join? Only when DMS has proved it.

The proof is the double-count check that every query passes (``join_fanout_reason``), run on
the SUM of that one column. "Nothing found" is also what that check answers when it cannot
read the statement, has no file or does not know the column. So before it is asked, every
column of the statement must be found in a granted table, the column must carry its own name
once, and each join must compare two stored keys as they are stored: a converted key ("01"
read as 1) can match twice where the stored one is unique.

Not for a connected database: its keys are not measured here.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from sqlglot import exp, parse_one
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

from dms_executor.join_grain import _conjuncts_equal

log = logging.getLogger(__name__)

#: ``(statement, result column) -> its figures are not repeated by a join``.
AddsOnce = Callable[[str, str], bool]
_NO_SCHEMA = "main"
_WHOLE = (exp.DataType.INTEGER_TYPES, {exp.DataType.Type.DECIMAL})


class _Statement(NamedTuple):
    """One statement that may be proved: read once, each of its keys measured once."""

    tree: exp.Select
    whole: exp.Expression
    read: str
    keys: dict[Any, bool]


def proof(state: Any) -> AddsOnce:
    """The proof for one ask, over its own file and its own granted tables."""
    known: dict[tuple[str, str], bool] = {}
    statements: dict[str, _Statement | None] = {}

    def adds_once(sql: str, column: str) -> bool:
        at = (sql, column)
        if at not in known:
            mapped = getattr(state, "mapped", None)
            known[at] = False  # what cannot be checked is not proved
            try:
                if sql not in statements:
                    statements[sql] = None
                    if isinstance(mapped, Mapping):
                        statements[sql] = _statement(sql, mapped)
                held = statements[sql]
                if held is not None and mapped is not None:
                    known[at] = _proved(held, column, mapped)
            except Exception as exc:  # noqa: BLE001
                log.info("join_adds could not check: %s", type(exc).__name__)
        return known[at]

    return adds_once


def _statement(sql: str, mapped: Mapping[str, Any]) -> _Statement | None:
    """The statement, when no join of it stands in the way of a proof."""
    from dms_executor.demo_warehouse import SERVING_DIALECT

    path, tables = mapped.get("path"), mapped.get("tables") or {}
    if not path or not Path(str(path)).is_file():
        return None
    if any(info.get("in_place") for info in tables.values()):
        return None
    read = "sqlite" if str(mapped.get("dialect") or "") == "sqlite" else SERVING_DIALECT
    tree = parse_one(sql, read=read)
    if not isinstance(tree, exp.Select) or any(item.is_star for item in tree.selects):
        return None
    whole = _found(tree, tables, read)
    if not all(_plain_keys(scope) for scope in traverse_scope(whole)):
        return None
    return _Statement(tree, whole, read, {})


def _proved(held: _Statement, column: str, mapped: Mapping[str, Any]) -> bool:
    from dms_executor.plain_path import join_fanout_reason

    name = column.casefold()
    own = [item for item in held.tree.selects if item.alias_or_name.casefold() == name]
    if len(own) != 1 or not isinstance(own[0], (exp.Alias, exp.Column)):
        return False
    path, kind = Path(str(mapped["path"])), str(mapped.get("dialect") or "")
    total = exp.select(exp.Sum(this=exp.column(own[0].alias_or_name, table="q", quoted=True)))
    for each in (held.tree, held.whole):  # as it was written, and with every name spelled out
        over = total.copy().from_(
            exp.Subquery(this=each.copy(), alias=exp.TableAlias(this=exp.to_identifier("q")))
        )
        text = over.sql(dialect=held.read)
        if join_fanout_reason(text, path, kind, mapped["tables"], held=held.keys) is not None:
            return False
    return True


def _found(tree: exp.Select, tables: Mapping[str, Any], read: str) -> exp.Expression:
    """The statement with every column traced to its table and typed. Raises when one is not."""
    schema: dict[str, dict[str, dict[str, str]]] = {}
    for key, info in tables.items():
        db, _, name = str(info.get("name") or key).rpartition(".")
        schema.setdefault(db or _NO_SCHEMA, {})[name] = {
            str(c["name"]): str(c.get("type") or c.get("dtype") or "UNKNOWN")
            for c in info.get("columns") or []
        }
    whole = qualify(
        tree.copy(), schema=schema, db=_NO_SCHEMA, dialect=read, identify=False,
        validate_qualify_columns=True,
    )
    return annotate_types(whole, schema=schema, dialect=read)


def _plain_keys(scope: Scope) -> bool:
    """No join of this step compares a converted key, or holds two earlier tables together."""
    select = scope.expression
    if not isinstance(select, exp.Select):
        return False
    joins = select.args.get("joins") or []
    if any(join.args.get("method") for join in joins):
        return False  # NATURAL, ASOF: the keys are not written down
    conditions = []
    for join in joins:
        on = join.args.get("on")
        if on is None:
            continue
        conditions.append(on)
        for equal in on.find_all(exp.EQ, exp.NullSafeEQ):
            read = _reads(equal, scope)
            if len(read) > 1 and join.alias_or_name not in read:
                return False  # LEFT JOIN c ON a.k = b.k AND ...: every pair of a and b stays
    where = select.args.get("where")
    conditions += [where.this] if where is not None else []
    compared = {
        (side.table, side.name)
        for condition in conditions
        for equal in _conjuncts_equal(condition)
        if len(_reads(equal, scope)) > 1
        for side in (equal.this, equal.expression)
        if isinstance(side, exp.Column)
    }
    for condition in conditions:
        for equal in condition.find_all(exp.EQ, exp.NullSafeEQ):
            if equal.find_ancestor(exp.Select) is not select:
                continue
            if len(_reads(equal, scope)) < 2:
                continue
            sides = (equal.this, equal.expression)
            if not all(isinstance(side, exp.Column) for side in sides):
                return False
            kinds = [_kind(side) for side in sides]
            if kinds[0] is None or kinds[0] != kinds[1]:
                return False
            if not all(_as_stored(side, scope, compared) for side in sides):
                return False
    return True


def _reads(node: exp.Expression, scope: Scope) -> set[str]:
    return {c.table for c in node.find_all(exp.Column) if c.table in scope.sources}


def _kind(column: exp.Expression) -> str | None:
    """Two keys of one kind are compared without converting either."""
    type_ = column.type
    if type_ is None or type_.this in (exp.DataType.Type.UNKNOWN, exp.DataType.Type.NULL):
        return None
    if type_.this in exp.DataType.TEXT_TYPES:
        return "text"
    if any(type_.this in kinds for kinds in _WHOLE):
        return "whole"
    return str(type_.this)


def _as_stored(column: exp.Column, scope: Scope, compared: set[tuple[str, str]]) -> bool:
    """The key is a stored column, or what a step has one row for (GROUP BY).

    A step grouped by a worked-out key and a second one has several rows for each key
    ("1" and "01" are two names and one number), unless the join compares both.
    """
    source = scope.sources.get(column.table)
    if isinstance(source, exp.Table):
        return True
    if not isinstance(source, Scope) or not isinstance(source.expression, exp.Select):
        return False
    select = source.expression
    at = next(
        (n for n, i in enumerate(select.selects) if i.alias_or_name == column.name), None
    )
    if at is None:
        return False
    made = select.selects[at].unalias()
    if isinstance(made, exp.Column):
        return _as_stored(made, source, set())
    group = select.args.get("group")
    if group is None:
        return False
    keys = [
        select.selects[int(key.this) - 1].unalias()
        if isinstance(key, exp.Literal) and key.is_int
        else key
        for key in group.expressions
    ]
    held = [i.unalias() for i in select.selects if (column.table, i.alias_or_name) in compared]
    return made in keys and (len(keys) == 1 or all(key in held for key in keys))
