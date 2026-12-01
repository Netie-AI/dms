"""ASKBACK-DIFF-01 (dms#654, plan P16, ledger F-TBD-66). Ask back only when readings disagree.

Flag ``DMS_ASKBACK_DIFF`` (digit 1 only, default off). It works with
``DMS_AI_INTENT=1`` (the model intent verdict, FORECAST-INTENT-01) and
``DMS_ASKBACK_SPECIFIC=1`` (probed readings).

Two pieces:

* The model verdict stands in for the regex pre-gates. With the flag on and
  a verdict for the turn, ``vague_question``, the 2099 year check and the
  predictive word rule do not decide; the verdict's ``kind`` does. The regex
  sites are bypassed, not deleted: retiring them waits on AMEND-F-TBD-19 Q2
  (PRD Wave 7, EPIC-006). No verdict (flag off, call failed): today's gates.
* Execution contrast. Probed readings whose result sets hash equal are one
  answer, so it is served through the normal gate instead of asking. Empty
  or failed probes are never agreement (CLAUDE.md rule 12): a filter that
  matches nothing must not become a plausible figure.

AI_CLARIFY / SCALE_MISS: with this flag on the probed ask-back is the one
ask-back. ``clarify_before_sql`` stays off when SCALE-MISS generates first;
its readings were never probed, so they cannot show a difference.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

DIFF_ENV = "DMS_ASKBACK_DIFF"
AGREE = "agree"
DIFFER = "differ"
SINGLE = "single"
EMPTY = "empty"
#: Clarify schema slice under the flag. ponytail: a fixed budget.
#: Upgrade: CONTEXT-PICK-01's ranked context.
CLARIFY_TABLES = 24
CLARIFY_COLUMNS = 12
CLARIFY_CHARS = 8000


def diff_enabled() -> bool:
    """True only when ``DMS_ASKBACK_DIFF`` is the digit 1."""
    return os.environ.get(DIFF_ENV, "0").strip() == "1"


def turn_verdict(
    question: str,
    *,
    warehouse: Path | None,
    grantable: Iterable[str] | None,
) -> dict[str, Any] | None:
    """The turn's intent verdict when the flag is on. None keeps today's gates."""
    if not diff_enabled():
        return None
    from dms_executor.ask_intent import cached_verdict, intent_ai_enabled, intent_for

    if not intent_ai_enabled():
        return None
    verdict = cached_verdict(question)
    if verdict is None:
        verdict = intent_for(question, warehouse=warehouse, grantable=grantable)
    return verdict if isinstance(verdict, dict) and verdict.get("kind") else None


def is_vague(verdict: dict[str, Any] | None) -> bool:
    return isinstance(verdict, dict) and verdict.get("kind") == "vague"


def result_hash(rows: list[dict[str, Any]]) -> str:
    """Order- and alias-blind hash of a result set: sorted row values."""
    cells = sorted(
        json.dumps([row[key] for key in sorted(row)], sort_keys=True, default=str)
        for row in rows
        if isinstance(row, dict)
    )
    return hashlib.sha256("\n".join(cells).encode("utf-8")).hexdigest()


def _has_values(rows: list[dict[str, Any]]) -> bool:
    return any(
        isinstance(row, dict) and any(value is not None for value in row.values()) for row in rows
    )


def agreement(runnable: list[dict[str, Any]]) -> str:
    """``agree`` only for two or more probes with rows, values and one hash."""
    if len(runnable) < 2:
        return SINGLE
    rows = [list(item.get("rows") or []) for item in runnable]
    if not all(_has_values(item) for item in rows):
        return EMPTY
    hashes = {result_hash(item) for item in rows}
    return AGREE if len(hashes) == 1 else DIFFER


def clarify_table_order(names: Iterable[str], verdict: dict[str, Any] | None) -> list[str]:
    """Tables the verdict names first, then the rest in name order."""
    picked = [str(name) for name in (verdict or {}).get("tables") or []]
    wanted = {name.casefold() for name in picked}
    rest = sorted(str(name) for name in names)
    first = [name for name in rest if name.casefold() in wanted]
    return first + [name for name in rest if name.casefold() not in wanted]
