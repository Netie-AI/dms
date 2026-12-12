"""Confidence label on every answer: verified, checked, or unsure.

verified: a saved verified query re-ran live, or the figure matches a source
total already in the include rows.
checked: model SQL ran, a second independent SQL agreed within a value
tolerance, and the existing checker passed.
unsure: anything else. When ``DMS_ANSWER_BAR`` is set, unsure (or a score
below the bar) becomes the existing ask-back card and ships no number.

Hard refuse stays a refuse: no permission, or the data is not there.
Preview cut-offs are not a complete answer.

Not a word rule. The model still writes the SQL. This module only labels
and, when the bar is on, withholds an unchecked number.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

FLAG = "DMS_ANSWER_BAR"
LABELS = ("verified", "checked", "unsure")
SCORE_VERIFIED = 1.0
SCORE_CHECKED = 0.85
SCORE_UNSURE = 0.0
# Same whisker as scripts/score_answers.py. A cent, or a relative whisker.
ABS_TOL = 0.011
REL_TOL = 1e-6
_HARD_REFUSE = frozenset(
    {
        "ungranted",
        "sql_relation_not_granted",
        "sql_not_in_space",
        "pii",
        "destructive_sql",
        "empty_result",
        "demo_scope",
        "outside_grounded_scope",
        "db_missing",
        "space_missing",
    }
)
_ASKBACK_TEXT = "I am not sure enough to give a number. Pick one of these, or ask in another way."
_ASKBACK_READINGS = (
    {"id": "r1", "text": "Check this question again", "kind": "define"},
    {"id": "r2", "text": "I will rephrase", "kind": "define"},
)


def answer_bar(env: Mapping[str, str] | None = None) -> float | None:
    """Operator threshold in ``[0, 1]``, or None when the bar is off."""
    source = os.environ if env is None else env
    raw = str(source.get(FLAG) or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    if value < 0 or value > 1:
        return None
    return value


def numbers_close(left: float, right: float) -> bool:
    return abs(left - right) <= ABS_TOL or abs(left - right) / max(abs(right), 1e-9) <= REL_TOL


def _cell_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def rows_close(left: list[dict[str, Any]] | None, right: list[dict[str, Any]] | None) -> bool:
    """True when two executed row sets match, with a numeric whisker.

    Column names may differ. Empty sets do not agree.
    """
    a = [row for row in (left or []) if isinstance(row, dict)]
    b = [row for row in (right or []) if isinstance(row, dict)]
    if not a or not b or len(a) != len(b):
        return False

    def cells(row: dict[str, Any]) -> tuple[tuple[str, Any], ...]:
        out: list[tuple[str, Any]] = []
        for value in row.values():
            num = _cell_float(value)
            out.append(("n", num) if num is not None else ("s", value))
        return tuple(out)

    def sort_key(item: tuple[tuple[str, Any], ...]) -> tuple[Any, ...]:
        return tuple((kind, round(val, 6) if kind == "n" else val) for kind, val in item)

    left_cells = sorted((cells(row) for row in a), key=sort_key)
    right_cells = sorted((cells(row) for row in b), key=sort_key)
    for left_row, right_row in zip(left_cells, right_cells):
        if len(left_row) != len(right_row):
            return False
        for left_cell, right_cell in zip(left_row, right_row):
            if left_cell[0] != right_cell[0]:
                return False
            if left_cell[0] == "n":
                if not numbers_close(float(left_cell[1]), float(right_cell[1])):
                    return False
            elif left_cell[1] != right_cell[1]:
                return False
    return True


def _cut_off(env: Mapping[str, Any]) -> bool:
    sources = env.get("contributing_sources") or []
    if any(isinstance(item, dict) and item.get("truncated") is True for item in sources):
        return True
    assumptions = env.get("assumptions") or []
    return any("cut_off_source" in str(item) for item in assumptions)


def _hard_refuse(env: Mapping[str, Any]) -> bool:
    if not env.get("abstained"):
        return False
    parts = [
        str(env.get("abstain_reason") or ""),
        str(env.get("reason_code") or ""),
    ]
    reconfirm = env.get("reconfirm")
    if isinstance(reconfirm, dict):
        parts.append(str(reconfirm.get("reason_code") or ""))
    blob = " ".join(parts).lower()
    return any(code in blob for code in _HARD_REFUSE)


def _source_total_match(env: Mapping[str, Any]) -> bool:
    """True when a served figure equals a column total of the include rows."""
    if env.get("abstained"):
        return False
    rows = [row for row in (env.get("rows") or []) if isinstance(row, dict)]
    if len(rows) < 2:
        return False
    values = [item for item in (env.get("values") or []) if isinstance(item, dict)]
    figures: list[float] = []
    for item in values:
        num = _cell_float(item.get("value"))
        if num is not None:
            figures.append(num)
    if not figures:
        return False
    keys = list(rows[0].keys())
    for key in keys:
        total = 0.0
        n = 0
        for row in rows:
            cell = _cell_float(row.get(key))
            if cell is None:
                n = 0
                break
            total += cell
            n += 1
        if n >= 2 and any(numbers_close(total, figure) for figure in figures):
            return True
    return False


def _vote_agreed(env: Mapping[str, Any]) -> bool:
    vote = env.get("self_consistency")
    if not isinstance(vote, dict):
        return False
    if vote.get("agreed") is True:
        return True
    left = vote.get("rows_a") if isinstance(vote.get("rows_a"), list) else None
    right = vote.get("rows_b") if isinstance(vote.get("rows_b"), list) else None
    return rows_close(left, right)


def _checker_passed(env: Mapping[str, Any]) -> bool:
    badge = str(env.get("badge") or "")
    if badge == "L2_VALIDATED":
        return True
    checks = env.get("sell_checks") or env.get("checks")
    if not isinstance(checks, list) or not checks:
        return False
    return "grant" in checks and "read_only" in checks


def _ai_sql_ran(env: Mapping[str, Any]) -> bool:
    if env.get("abstained"):
        return False
    rows = env.get("rows") or []
    sql = str(env.get("sql_used") or "").strip()
    if not rows or not sql or sql.startswith("--"):
        return False
    route = str(env.get("route") or "")
    badge = str(env.get("badge") or "")
    if route in {"verified_query", "l1_governed_metric"}:
        return False
    return badge in {"L2_VALIDATED", "AI_SQL_RAN", "L2_ANOMALOUS"} or route in {
        "ai",
        "generative",
        "ai_floor",
        "plain",
    }


def classify(env: Mapping[str, Any]) -> dict[str, Any]:
    """Label, numeric score, and reasons. Never invents a figure."""
    reasons: list[str] = []
    if _hard_refuse(env):
        reasons.append("hard_refuse")
        return {"label": "unsure", "score": SCORE_UNSURE, "reasons": reasons}
    if _cut_off(env):
        reasons.append("cut_off_source")
        return {"label": "unsure", "score": SCORE_UNSURE, "reasons": reasons}
    route = str(env.get("route") or "")
    if env.get("learned_memory_rerun") is True or route == "verified_query":
        reasons.append("verified_query_rerun")
        return {"label": "verified", "score": SCORE_VERIFIED, "reasons": reasons}
    if str(env.get("badge") or "") == "L0_CERTIFIED" and not env.get("abstained"):
        reasons.append("verified_query_rerun")
        return {"label": "verified", "score": SCORE_VERIFIED, "reasons": reasons}
    if _source_total_match(env):
        reasons.append("source_total")
        return {"label": "verified", "score": SCORE_VERIFIED, "reasons": reasons}
    if _ai_sql_ran(env) and _vote_agreed(env) and _checker_passed(env):
        reasons.append("self_consistency")
        reasons.append("checker")
        return {"label": "checked", "score": SCORE_CHECKED, "reasons": reasons}
    if env.get("abstained"):
        reasons.append("abstained")
    else:
        reasons.append("unchecked")
    return {"label": "unsure", "score": SCORE_UNSURE, "reasons": reasons}


def stamp_confidence(env: dict[str, Any]) -> dict[str, Any]:
    """Write ``confidence`` on the envelope. Does not change the figure."""
    env["confidence"] = classify(env)
    return env


def _ask_back(env: dict[str, Any]) -> dict[str, Any]:
    """Existing ask-back card. No number. Full rows are dropped, not previewed."""
    from dms_core.ids import mint_id

    from dms_executor.abstain import build_abstain
    from dms_executor.envelope import (
        assert_envelope_valid,
        attach_clarify_block,
        build_audit_receipt,
    )

    question = str(env.get("question") or "")
    if not question:
        assumptions = env.get("assumptions") or []
        for item in assumptions:
            text = str(item)
            if text.startswith("question:"):
                question = text.split(":", 1)[1].strip()
                break
    build_abstain(
        reason="unsure",
        question=question,
        sql=None,
        retries=0,
        stage="confidence",
        abstain_reason="unsure",
        demote=env,
        text=_ASKBACK_TEXT,
    )
    env["values"] = []
    env["rows"] = []
    env["sql_used"] = None
    env["text"] = _ASKBACK_TEXT
    env["contributing_sources"] = []
    env["drillthrough_token"] = None
    env["chart"] = None
    sql_used = env.get("sql_used")
    env["audit_receipt"] = build_audit_receipt(
        abstained=bool(env.get("abstained")),
        badge=str(env.get("badge") or ""),
        rows=list(env.get("rows") or []) if isinstance(env.get("rows"), list) else [],
        sql_used=sql_used if isinstance(sql_used, str) else None,
        assumptions=list(env.get("assumptions") or []),
        exclude_reasons=None,
    )
    if not isinstance(env.get("clarify"), dict):
        attach_clarify_block(
            env,
            question=question or _ASKBACK_TEXT,
            readings=list(_ASKBACK_READINGS),
            clarify_id=mint_id("clr"),
        )
    env["reconfirm"] = {
        "reason_code": "unsure",
        "reason_text": "This result was not checked against a second query.",
        "suggested_question": question,
        "closest_question": question,
        "missing": "a checked reading",
    }
    stamp_confidence(env)
    env["confidence"]["reasons"] = list(env["confidence"].get("reasons") or []) + ["below_bar"]
    assert_envelope_valid(env)
    return env


def apply_answer_bar(env: dict[str, Any], *, bar: float | None = None) -> dict[str, Any]:
    """Withhold a number when the score is below the operator bar."""
    stamp_confidence(env)
    threshold = answer_bar() if bar is None else bar
    if threshold is None:
        return env
    if _hard_refuse(env):
        return env
    conf = env.get("confidence") or {}
    score = conf.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        numeric = SCORE_UNSURE
    else:
        numeric = float(score)
    if numeric + 1e-12 >= threshold and conf.get("label") in {"verified", "checked"}:
        return env
    if env.get("abstained") and isinstance(env.get("clarify"), dict):
        return env
    return _ask_back(env)


def finalize_confidence(env: dict[str, Any]) -> dict[str, Any]:
    """Stamp the label, then apply the bar on the ask path."""
    return apply_answer_bar(env)
