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
from typing import Any

from sqlglot import exp, parse_one
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

log = logging.getLogger(__name__)

#: ``(statement, result column) -> its figures are not repeated by a join``.
AddsOnce = Callable[[str, str], bool]
_NO_SCHEMA = "main"
_WHOLE = (exp.DataType.INTEGER_TYPES, {exp.DataType.Type.DECIMAL})


def proof(state: Any) -> AddsOnce:
    """The proof for one ask, over its own file and its own granted tables."""
    known: dict[tuple[str, str], bool] = {}

    def adds_once(sql: str, column: str) -> bool:
        at = (sql, column)
        if at not in known:
            mapped = getattr(state, "mapped", None)
            try:
                known[at] = isinstance(mapped, Mapping) and _proved(sql, column, mapped)
            except Exception as exc:  # noqa: BLE001 - what cannot be checked is not proved
                log.info("join_adds could not check: %s", type(exc).__name__)
                known[at] = False
        return known[at]

    return adds_once


def _proved(sql: str, column: str, mapped: Mapping[str, Any]) -> bool:
    from dms_executor.demo_warehouse import SERVING_DIALECT
    from dms_executor.plain_path import join_fanout_reason

    path, tables = mapped.get("path"), mapped.get("tables") or {}
    if not path or not Path(str(path)).is_file():
        return False
    if any(info.get("in_place") for info in tables.values()):
        return False
    kind = str(mapped.get("dialect") or "")
    read = "sqlite" if kind == "sqlite" else SERVING_DIALECT
    tree = parse_one(sql, read=read)
    if not isinstance(tree, exp.Select) or any(item.is_star for item in tree.selects):
        return False
    name = column.casefold()
    own = [item for item in tree.selects if item.alias_or_name.casefold() == name]
    if len(own) != 1 or not isinstance(own[0], (exp.Alias, exp.Column)):
        return False
    whole = _found(tree, tables, read)
    if not all(_plain_keys(scope) for scope in traverse_scope(whole)):
        return False
    total = exp.select(exp.Sum(this=exp.column(own[0].alias_or_name, table="q", quoted=True)))
    for each in (tree, whole):  # as the model wrote it, and with every name spelled out
        over = total.copy().from_(
            exp.Subquery(this=each.copy(), alias=exp.TableAlias(this=exp.to_identifier("q")))
        )
        if join_fanout_reason(over.sql(dialect=read), Path(str(path)), kind, tables) is not None:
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
    """No join of this step compares a converted key."""
    select = scope.expression
    if not isinstance(select, exp.Select):
        return False
    joins = select.args.get("joins") or []
    if any(join.args.get("method") for join in joins):
        return False  # NATURAL, ASOF: the keys are not written down
    conditions = [join.args["on"] for join in joins if join.args.get("on") is not None]
    where = select.args.get("where")
    conditions += [where.this] if where is not None else []
    for condition in conditions:
        for equal in condition.find_all(exp.EQ, exp.NullSafeEQ):
            if equal.find_ancestor(exp.Select) is not select:
                continue
            read = {c.table for c in equal.find_all(exp.Column) if c.table in scope.sources}
            if len(read) < 2:
                continue
            sides = (equal.this, equal.expression)
            if not all(isinstance(side, exp.Column) for side in sides):
                return False
            kinds = [_kind(side) for side in sides]
            if kinds[0] is None or kinds[0] != kinds[1]:
                return False
            if not all(_as_stored(side, scope) for side in sides):
                return False
    return True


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


def _as_stored(column: exp.Column, scope: Scope) -> bool:
    """The key is a stored column, or what a step has one row for (GROUP BY)."""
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
        return _as_stored(made, source)
    group = select.args.get("group")
    return group is not None and any(
        key == made or (isinstance(key, exp.Literal) and key.this == str(at + 1))
        for key in group.expressions
    )
