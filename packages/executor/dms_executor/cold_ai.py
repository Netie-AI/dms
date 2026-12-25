"""DMS_COLD_AI_ONLY. Default off. The digit 1 only.

On, a cold Space cannot fall through to a legacy rule lane. The AI path
(plain path, then AI floor / sell when those flags are on) still runs.
If that path returns nothing (flag off, no model, or a dead first hop),
this module returns a named abstain instead of L1 / compile / word lanes.
The caller runs this only after ``take_plain`` was entered. An empty grant
skips it so a document-only Space still reaches the Cortex ask.

A Space is cold when it has no steward-approved structural ontology
(object, link, measure, grain), no verified queries, and no learned SQL
examples. Proposed or revoked ontology does not count. Another Space's
items do not count. PII marks and ``non_personal`` tags do not count.
Store read failure is not cold: the ask keeps today's rule fall-through.

Off, callers return None and the ask path is unchanged.
This module does not read the question.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

FLAG = "DMS_COLD_AI_ONLY"
REASON = "ai_path_unavailable"
STAGE = "cold_ai"
TEXT = (
    "I cannot answer this: the AI path was unavailable (no model, or the "
    "first hop failed), and a cold Space cannot fall through to a rule lane. "
    "No figure was returned."
)


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_COLD_AI_ONLY`` is the digit 1. Unset is off."""
    source = os.environ if env is None else env
    return str(source.get(FLAG) or "").strip() == "1"


def is_cold_space(
    space_id: str | None,
    *,
    warehouse: Path | None = None,
) -> bool:
    """True when this Space has no approved ontology, VQs, or learned SQL.

    Does not read the question. Eval isolation that hides VQs and learned
    rows cannot prove cold, so that case is not cold.
    """
    sid = (space_id or "").strip()
    if not sid:
        return False
    try:
        from dms_executor.eval_mode import blocks_memory

        if blocks_memory():
            return False
    except Exception:
        return False
    try:
        if _has_approved_ontology(sid):
            return False
        if _has_verified_queries(sid, warehouse):
            return False
        if _has_learned_examples(sid):
            return False
    except Exception:
        return False
    return True


def take_cold_ai(
    question: str,
    *,
    space_id: str | None,
    session_id: str | None,
    warehouse: Path | None = None,
) -> dict[str, Any] | None:
    """Named abstain when the flag is on and the Space is cold. Else None."""
    if not enabled():
        return None
    if not is_cold_space(space_id, warehouse=warehouse):
        return None
    return unavailable_envelope(question, space_id=space_id, session_id=session_id)


def unavailable_envelope(
    question: str,
    *,
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    """Ask-back abstain: the AI path was unavailable on a cold Space."""
    from dms_executor.abstain import build_abstain

    env = build_abstain(
        reason=REASON,
        question=question,
        stage=STAGE,
        abstain_reason=REASON,
        answer_id="ans_cold_ai",
        text=TEXT,
        values=[],
        rows=[],
        sql_used=None,
        assumptions=[REASON, "cold_space", "no rule fall-through"],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="abstain",
    )
    env["reconfirm"] = {
        "why": REASON,
        "reason_code": REASON,
        "suggested_question": question,
        "closest_question": question,
    }
    return env


def _has_approved_ontology(space_id: str) -> bool:
    from dms_core.control_plane.onto_data import has_approved_ontology_for_space

    return has_approved_ontology_for_space(space_id)


def _has_verified_queries(space_id: str, warehouse: Path | None) -> bool:
    from dms_executor.demo_warehouse import warehouse_path
    from dms_executor.verified_queries import list_verified_queries

    db = Path(warehouse) if warehouse is not None else warehouse_path()
    if db is None or not Path(db).is_file():
        return False
    return bool(list_verified_queries(space_id=space_id, path=Path(db)))


def _has_learned_examples(space_id: str) -> bool:
    from dms_executor.learned_memory import has_saved_for_space

    return has_saved_for_space(space_id)
