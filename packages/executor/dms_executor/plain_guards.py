"""The plain path's SQL checks: the ones every other model-SQL door already runs.

When the plain path is on it answers the ask before any other door (``plain_path.take_plain``),
so a check the generative doors and the AI floor run on model SQL does not run there
unless this module runs it. Nothing here detects anything new. Each check is the shared
entry point those doors call, in their order:

- TOTAL-GUARD-01 (dms#531): ``total_guard.repeated_input_reason``. A statement that can
  hand one input value to an aggregate twice (ROLLUP, CUBE, GROUPING SETS, UNPIVOT, a
  window total summed per row) is ``repeated_input``.
- Clause 1, IMPOSSIBLE-FILTER-ZERO-01 (F-TBD-110, dms#876):
  ``stated_values.missing_filter_value_reason``. A string filter no row holds, or an
  exclusion that removes no row, is ``value_not_found``. The same entry point refuses a
  filter, GROUP BY or COUNT(DISTINCT) split by spellings of one value (F-TBD-116,
  F-TBD-117, dms#894) as ``value_split``. Run as
  ``stated_values.normalise_filter_values`` (F-TBD-115, dms#892), as at the generative
  doors: a literal that differs from exactly one stored value only by case or
  separators, or a LIKE that differs only by case, is read as that value under its
  guards, and every other miss still refuses.

A read statement is not the statement that was checked, so it is checked again before
it runs: clause 1 inside ``normalise_filter_values``, then the door's own grant and
join check (``recheck``) and the total guard here. The plain path runs the statement
``vet`` returns and serves the rows that statement returned, saying each read in the
text and as a ``value_normalised:`` assumption. It never serves a statement that did
not run.

The refusal is the ``run_sql`` tool error, so the model's one retry gets the sentence
(the column and its stored values, masked by ``_listable``). A second refusal is the
plain path's abstain with the named gap in its assumptions. A check that cannot finish
refuses, by each check's own rule.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from dms_executor.stated_values import ValueRead, normalise_filter_values
from dms_executor.total_guard import repeated_input_reason


@dataclass(frozen=True)
class Vetted:
    """The statement the plain path may run, or why it may not."""

    #: The statement to run: as written, or with its literals read (F-TBD-115).
    sql: str
    refusal: str | None = None
    #: Each literal read as the stored value it spells.
    reads: tuple[ValueRead, ...] = ()


def vet(
    sql: str,
    warehouse: Path | None,
    grantable: Iterable[str],
    dialect: str | None,
    *,
    recheck: Callable[[str], str | None],
    once: frozenset[str] = frozenset(),
) -> Vetted:
    """Run the door checks on ``sql``, probed on ``warehouse``, the file it runs on.

    ``recheck`` is the door's own check (grant, read-only, rule 16) for a read statement.
    ``once`` is passed on to the total guard.
    """
    why = repeated_input_reason(sql, dialect, once=once)
    if why:
        return Vetted(sql, why)
    # PARSE-COVERAGE-02 (dms#947) is the caller's: it offers the person the choices.
    norm = normalise_filter_values(
        sql, warehouse, grantable=set(grantable), dialect=dialect, coverage=False
    )
    if norm.refusal:
        return Vetted(sql, norm.refusal)
    if not norm.reads:
        return Vetted(sql)
    why = recheck(norm.sql) or repeated_input_reason(norm.sql, dialect, once=once)
    return Vetted(sql, why) if why else Vetted(norm.sql, reads=norm.reads)
