"""PARSE-COVERAGE-01 (dms#947, TEXT-FIGURE-01 class B, P0 class): an aggregate over a
``TRY_CAST`` that parsed no selected row is not served as a figure.

``SUM(TRY_CAST(REPLACE(cost_myr, ',', '') AS DOUBLE))`` over rows whose cost is the text
``TBC`` is NULL: ``TRY_CAST`` turned every input into NULL. ``COALESCE(..., 0)`` then
makes that 0, "it cost nothing" (redteam D-014), and without it the one NULL cell still
comes back under a confident badge (D-015). One row returns, so the zero-row rule does
not fire.

The check is data-driven (DR-0012: a check, it does not write the answer). No word list
and no regex:

1. Each SUM, AVG, MIN or MAX in the outermost SELECT's projections whose argument holds a
   ``TRY_CAST`` is a target. A windowed aggregate, or one inside a CTE or a subquery, is
   not (stated residual).
2. Only a statement with a target opens the lake. It runs once more, read-only, with
   ``COUNT(<argument>)`` and ``COUNT(*)`` added per target (under the target's own
   ``FILTER``), its GROUP BY, HAVING, ORDER BY and LIMIT unchanged, so the probe sees the
   rows the answer would. An outer query keeps the first row where the selection is not
   empty but no input parsed: ``COUNT(arg) = 0 < COUNT(*)``.
3. Such a row refuses ``no_parseable_value:<sentence>``. The sentence names the output
   column and the source column it reads, never a value. It is the writer's repair hint
   and the customer text, as clause 1's is.

A probe that cannot run refuses with the "could not check" sentence: fail closed.

Flag ``DMS_PARSE_COVERAGE``, on only for the exact string ``1``, default off. The clause-1
entry point (``stated_values._after_filter_checks``) reads the flag (``enabled``) before
it calls into this module, so off, no probe runs and the output is byte-identical.

Not in v1: aggregates inside CTEs or subqueries; a partial parse (some rows parse, the
others drop silently); a plain ``CAST`` (that errors loudly, not silently).
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, build_scope, traverse_scope

from dms_executor.demo_warehouse import SERVING_DIALECT, connect_serving
from dms_executor.stated_values import _granted, _lake_relations, _resolve
from dms_executor.value_variants import _resolved_tables, _trace

FLAG = "DMS_PARSE_COVERAGE"
REASON_NO_PARSEABLE_VALUE = "no_parseable_value"

#: The aggregates whose result over no input is NULL, which COALESCE can make a figure.
_TARGETS = (exp.Sum, exp.Avg, exp.Min, exp.Max)
#: Probe column names. Double underscore: a model alias does not collide with them.
_PARSED = "__pc_parsed_{}"
_SELECTED = "__pc_selected_{}"


def enabled() -> bool:
    """On only for the exact raw string ``1``: ``true``, `` 1`` and unset are off."""
    return os.environ.get(FLAG) == "1"


@dataclass(frozen=True)
class _Target:
    """One aggregate the probe counts."""

    agg: exp.AggFunc
    #: The ``FILTER (WHERE ...)`` the aggregate carries, if any.
    where: exp.Where | None
    #: The projection's output name.
    output: str
    #: The TRY_CAST inside the argument.
    cast: exp.TryCast


def _windowed(node: exp.Expression, stop: exp.Expression) -> bool:
    parent = node.parent
    while parent is not None and parent is not stop:
        if isinstance(parent, exp.Window):
            return True
        parent = parent.parent
    return False


def _targets(root: exp.Select) -> list[_Target]:
    out: list[_Target] = []
    for i, proj in enumerate(root.expressions):
        output = proj.alias_or_name or f"column {i + 1}"
        for agg in proj.find_all(*_TARGETS):
            if agg.find_ancestor(exp.Select) is not root or _windowed(agg, proj):
                continue
            cast = agg.this.find(exp.TryCast) if agg.this is not None else None
            if cast is None:
                continue
            where = agg.parent.expression if isinstance(agg.parent, exp.Filter) else None
            out.append(_Target(agg, where, output, cast))
    return out


def _counted(count: exp.Expression, where: exp.Where | None) -> exp.Expression:
    if where is None:
        return count
    return exp.Filter(this=count, expression=where.copy())


def _probe_sql(root: exp.Select, targets: list[_Target]) -> str:
    """The statement with COUNT(arg) and COUNT(*) per target added, and an outer query
    that keeps the first row where some target parsed nothing it selected."""
    probe = root.copy()
    for i, t in enumerate(targets):
        parsed = _counted(exp.Count(this=t.agg.this.copy()), t.where)
        selected = _counted(exp.Count(this=exp.Star()), t.where)
        probe.append("expressions", exp.alias_(parsed, _PARSED.format(i), quoted=True))
        probe.append("expressions", exp.alias_(selected, _SELECTED.format(i), quoted=True))
    cols = ", ".join(
        f'"{_PARSED.format(i)}", "{_SELECTED.format(i)}"' for i in range(len(targets))
    )
    empty = " OR ".join(
        f'("{_PARSED.format(i)}" = 0 AND "{_SELECTED.format(i)}" > 0)'
        for i in range(len(targets))
    )
    inner = probe.sql(dialect=SERVING_DIALECT)
    return f"SELECT {cols} FROM ({inner}) AS __pc WHERE {empty} LIMIT 1"


def _reads_as(cast: exp.TryCast) -> str:
    to = cast.args.get("to")
    if isinstance(to, exp.DataType):
        if to.is_type(*exp.DataType.NUMERIC_TYPES):
            return "a number"
        if to.is_type(*exp.DataType.TEMPORAL_TYPES):
            return "a date or time"
    return "the type the query reads it as"


def _source(cast: exp.TryCast, scope: Scope, lake: dict[tuple[str, str], tuple[str, str]]) -> str:
    """``relation.column`` the cast reads, or a phrase when it is not one column."""
    traced = _trace(cast.this, scope)
    names = set()
    for table, column in traced:
        resolved = _resolve(table, lake)
        names.add(f"{resolved[1] if resolved else table.name}.{column}")
    if len(names) == 1:
        return next(iter(names))
    return "the column it reads"


def _sentence(target: _Target, source: str, grouped: bool) -> str:
    where = " in at least one of its groups" if grouped else ""
    return (
        f"The figure {target.output} reads {source}, and no selected row{where} holds a "
        f"value there that reads as {_reads_as(target.cast)}, so the figure would state "
        "an amount the data does not hold. No figure was returned."
    )


def _unchecked(output: str | None) -> str:
    what = f"the figure {output}" if output else "this figure"
    return (
        f"{REASON_NO_PARSEABLE_VALUE}:I could not check that {what} reads values that "
        "parse in the data, so no figure was returned."
    )


def no_parseable_value_reason(
    sql: str,
    warehouse: Path | None,
    *,
    grantable: Iterable[str] | None = None,
    dialect: str | None = None,
) -> str | None:
    """``no_parseable_value:<sentence>`` when an outermost SUM, AVG, MIN or MAX over a
    ``TRY_CAST`` parsed none of the rows it selected, else None.

    No target: None, and the lake is not opened. No lake file: None (the other gates
    refuse a statement with nothing to run on). A probe that cannot run: the "could not
    check" refusal. A relation the grant does not cover: None (the grant gate refuses it
    by name, as clause 1 leaves it).
    """
    if warehouse is None or not Path(warehouse).is_file():
        return None
    read = dialect or SERVING_DIALECT
    try:
        roots = [r for r in sqlglot.parse(sql, read=read) if r is not None]
    except Exception:  # noqa: BLE001 - the parse gates refuse SQL that does not parse
        return None
    if len(roots) != 1 or not isinstance(roots[0], exp.Select):
        return None
    root = roots[0]
    targets = _targets(root)
    if not targets:
        return None
    try:
        scopes = list(traverse_scope(root))
        scope = build_scope(root)
    except Exception:  # noqa: BLE001 - a statement we cannot walk cannot be vouched for
        return _unchecked(targets[0].output)
    if scope is None:
        return _unchecked(targets[0].output)
    try:
        con = connect_serving(Path(warehouse))
    except Exception:  # noqa: BLE001 - a lake we cannot open cannot vouch for a figure
        return _unchecked(targets[0].output)
    try:
        lake = _lake_relations(con)
        tables = [s for sc in scopes for s in sc.sources.values() if isinstance(s, exp.Table)]
        for table in tables:
            resolved = _resolve(table, lake)
            if resolved is not None and not _granted(*resolved, grantable):
                return None
        # Sentences are read before the table references are pointed at the lake.
        sources = [_source(t.cast, scope, lake) for t in targets]
        _resolved_tables(scopes, lake)
        row = con.execute(_probe_sql(root, targets)).fetchone()
        if row is None:
            return None
        grouped = root.args.get("group") is not None
        for i, target in enumerate(targets):
            if row[2 * i] == 0 and (row[2 * i + 1] or 0) > 0:
                return f"{REASON_NO_PARSEABLE_VALUE}:{_sentence(target, sources[i], grouped)}"
        return _unchecked(targets[0].output)
    except Exception:  # noqa: BLE001 - a probe that cannot finish proves nothing
        return _unchecked(targets[0].output)
    finally:
        con.close()


__all__ = ["FLAG", "REASON_NO_PARSEABLE_VALUE", "enabled", "no_parseable_value_reason"]
