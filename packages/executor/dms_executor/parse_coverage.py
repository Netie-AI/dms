"""PARSE-COVERAGE-01 (dms#947, TEXT-FIGURE-01 class B): an aggregate over a ``TRY_CAST``
that parsed no selected row is not served as a figure.

``SUM``, ``AVG``, ``MIN`` or ``MAX`` over ``TRY_CAST(text AS DOUBLE)`` where every selected
cell is ``TBC`` is NULL. ``COALESCE(..., 0)`` makes it 0, and the one-row result passes
rule 12. That is "it cost nothing" under a confident badge (redteam D-014, D-015).

The check is the data's own answer, not a word list. For each such aggregate of the
outermost SELECT the statement runs once more, read-only, with ``COUNT(<argument>)`` and
``COUNT(*)`` beside it. A result row whose selection is not empty but where no input
parsed is refused ``no_parseable_value``, naming the output and the column it reads.
No value is echoed.

Flag ``DMS_PARSE_COVERAGE``, digit 1 only, default off. Off, clause 1 never calls in.

Not seen (stated residuals): aggregates inside CTEs or subqueries; a partial parse
(some rows parse, others drop silently); plain ``CAST``, which raises instead.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from dms_executor.demo_warehouse import SERVING_DIALECT, connect_serving

PARSE_ENV = "DMS_PARSE_COVERAGE"
REASON_NO_PARSEABLE = "no_parseable_value"
_AGGREGATES = (exp.Sum, exp.Avg, exp.Min, exp.Max)
#: Result rows read from the probe. More than this is not checked: refused.
_ROWS_READ = 10_000
_COUNT_ALIAS = "__dms_parsed_"
_ROWS_ALIAS = "__dms_selected"


def parse_coverage_on() -> bool:
    """``DMS_PARSE_COVERAGE`` is the digit 1."""
    return os.environ.get(PARSE_ENV, "0").strip() == "1"


@dataclass(frozen=True)
class _Target:
    """One aggregate of the outermost SELECT that reads through a ``TRY_CAST``."""

    output: str
    columns: tuple[str, ...]
    cast_to: str
    argument: exp.Expression


def _targets(select: exp.Select) -> list[_Target]:
    out: list[_Target] = []
    for i, proj in enumerate(select.expressions):
        for agg in proj.find_all(*_AGGREGATES):
            if agg.find_ancestor(exp.Select) is not select or isinstance(agg.parent, exp.Window):
                continue
            arg = agg.this
            cast = arg.find(exp.TryCast) if isinstance(arg, exp.Expression) else None
            if cast is None:
                continue
            to = cast.args.get("to")
            out.append(
                _Target(
                    output=proj.alias_or_name or f"column {i + 1}",
                    columns=tuple(sorted({c.name for c in arg.find_all(exp.Column)})),
                    cast_to=to.sql(dialect=SERVING_DIALECT) if to is not None else "a number",
                    argument=arg,
                )
            )
    return out


def _sentence(target: _Target, selected: int, grouped: bool) -> str:
    reads = ", ".join(target.columns) if target.columns else "its input"
    where = "in at least one group, " if grouped else ""
    rows = "row" if selected == 1 else "rows"
    return (
        f"The figure {target.output} reads {reads} through TRY_CAST, and {where}none of the "
        f"{selected} selected {rows} holds a value that parses as {target.cast_to}, so there "
        "is no figure to give. No figure was returned."
    )


def _could_not_check() -> str:
    return (
        f"{REASON_NO_PARSEABLE}:I could not check that this figure's values parse, "
        "so no figure was returned."
    )


def no_parseable_value_reason(
    sql: str,
    warehouse: Path | None,
    *,
    grantable: Iterable[str] | None = None,
    dialect: str | None = None,
) -> str | None:
    """``no_parseable_value:<sentence>`` when an aggregate of the outermost SELECT reads a
    ``TRY_CAST`` that parsed none of a non-empty selection, else None.

    None also when there is nothing to check: no lake, a statement that is not one
    SELECT, no such aggregate, or a base relation this lake does not hold or the grant
    does not cover (the other gates refuse those by name). A probe that cannot finish
    is refused: no figure is served unchecked.
    """
    from dms_executor.stated_values import _granted, _lake_relations, _resolve

    if warehouse is None or not Path(warehouse).is_file():
        return None
    read = dialect or SERVING_DIALECT
    try:
        roots = [r for r in sqlglot.parse(sql, read=read) if r is not None]
    except Exception:  # noqa: BLE001 - the parse gates refuse SQL that does not parse
        return None
    if len(roots) != 1 or not isinstance(roots[0], exp.Select):
        return None
    probe = roots[0].copy()
    targets = _targets(probe)
    if not targets:
        return None
    grouped = probe.args.get("group") is not None
    try:
        con = connect_serving(Path(warehouse))
    except Exception:  # noqa: BLE001 - a lake we cannot open cannot vouch for a figure
        return _could_not_check()
    try:
        lake = _lake_relations(con)
        for scope in traverse_scope(probe):
            for source in scope.sources.values():
                if not isinstance(source, exp.Table):
                    continue
                resolved = _resolve(source, lake)
                if resolved is None or not _granted(*resolved, grantable):
                    return None
                alias = source.alias_or_name
                source.set("this", exp.to_identifier(resolved[1], quoted=True))
                source.set("db", exp.to_identifier(resolved[0], quoted=True))
                source.set("catalog", None)
                if not source.alias:
                    source.set("alias", exp.TableAlias(this=exp.to_identifier(alias)))
        for i, target in enumerate(targets):
            probe.select(
                exp.alias_(exp.Count(this=target.argument.copy()), f"{_COUNT_ALIAS}{i}"),
                copy=False,
            )
        probe.select(exp.alias_(exp.Count(this=exp.Star()), _ROWS_ALIAS), copy=False)
        counted = ", ".join([_ROWS_ALIAS] + [f"{_COUNT_ALIAS}{i}" for i in range(len(targets))])
        rows = con.execute(
            f"SELECT {counted} FROM ({probe.sql(dialect=SERVING_DIALECT)}) AS _dms_parse "
            f"LIMIT {_ROWS_READ + 1}"
        ).fetchall()
    except Exception:  # noqa: BLE001 - a probe that cannot finish proves nothing
        return _could_not_check()
    finally:
        con.close()
    if len(rows) > _ROWS_READ:
        return _could_not_check()
    for row in rows:
        selected = int(row[0] or 0)
        if selected <= 0:
            continue
        for target, parsed in zip(targets, row[1:], strict=True):
            if int(parsed or 0) == 0:
                return f"{REASON_NO_PARSEABLE}:{_sentence(target, selected, grouped)}"
    return None
