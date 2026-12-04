"""The plain path's SQL checks: the ones every other model-SQL door already runs.

``DMS_PLAIN_PATH=1`` answers the ask before any other door (``plain_path.take_plain``),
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
  F-TBD-117, dms#894) as ``value_split``.

The refusal is the ``run_sql`` tool error, so the model's one retry gets the sentence
(the column and its stored values, masked by ``_listable``). A second refusal is the
plain path's abstain with the named gap in its assumptions. A check that cannot finish
refuses, by each check's own rule.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from dms_executor.stated_values import missing_filter_value_reason
from dms_executor.total_guard import repeated_input_reason


@dataclass(frozen=True)
class Vetted:
    """The statement the plain path may run, or why it may not."""

    sql: str
    refusal: str | None = None


def vet(
    sql: str,
    warehouse: Path | None,
    grantable: Iterable[str],
    dialect: str | None,
) -> Vetted:
    """Run the door checks on ``sql``, probed on ``warehouse``, the file it runs on."""
    why = repeated_input_reason(sql, dialect) or missing_filter_value_reason(
        sql, warehouse, grantable=set(grantable), dialect=dialect
    )
    return Vetted(sql, why)
