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

The score is measured, never a constant. ``scripts/score_calib.py`` grades
a calibration run (``DMS_EVAL_MODE=1``) and writes per-label counts, for
example verified 38/40. ``DMS_CALIBRATION_FILE`` points at that file. The
score of a label is its measured selective accuracy. The file holds counts
only: no question, id, SQL, or row, so the answer path never reads a
held-out question. No file (or an unreadable one) means the score is None
and the reason ``uncalibrated``; with the bar on, an uncalibrated number is
withheld. Swap scenario: an FDE measures a tenant's own pack and swaps the
file. No code change.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import Any

FLAG = "DMS_ANSWER_BAR"
CALIBRATION_FLAG = "DMS_CALIBRATION_FILE"
CALIBRATION_KIND = "dms.calibration"
LABELS = ("verified", "checked", "unsure")
# Labels the bar may serve. ``unsure`` never clears the bar.
SERVABLE = frozenset({"verified", "checked"})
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
    {"id": "r1", "text": "Check this question again"},
    {"id": "r2", "text": "I will rephrase", "kind": "neither"},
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


_CAL_LOCK = threading.Lock()
_CAL_CACHE: dict[str, tuple[float, dict[str, tuple[int, int]] | None]] = {}


def parse_calibration(doc: Any) -> dict[str, tuple[int, int]] | None:
    """``{label: (correct, answered)}`` from a calibration document, or None.

    Only the per-label counts are read. A document that is not
    ``dms.calibration``, or any label whose counts are not whole numbers with
    ``0 <= correct <= answered``, makes the whole file invalid. Labels with
    ``answered == 0`` are left out: nothing was measured.
    """
    if not isinstance(doc, dict) or doc.get("kind") != CALIBRATION_KIND:
        return None
    labels = doc.get("labels")
    if not isinstance(labels, dict):
        return None
    out: dict[str, tuple[int, int]] = {}
    for label in LABELS:
        item = labels.get(label)
        if item is None:
            continue
        if not isinstance(item, dict):
            return None
        correct = item.get("correct")
        answered = item.get("answered")
        if (
            isinstance(correct, bool)
            or isinstance(answered, bool)
            or not isinstance(correct, int)
            or not isinstance(answered, int)
            or correct < 0
            or answered < 0
            or correct > answered
        ):
            return None
        if answered > 0:
            out[label] = (correct, answered)
    return out or None


def load_calibration(
    env: Mapping[str, str] | None = None,
) -> dict[str, tuple[int, int]] | None:
    """Measured counts from ``DMS_CALIBRATION_FILE``. None when unset or bad.

    Cached by path and mtime so a swapped file is picked up without restart.
    """
    source = os.environ if env is None else env
    raw = str(source.get(CALIBRATION_FLAG) or "").strip()
    if not raw:
        return None
    path = Path(raw)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    key = str(path)
    with _CAL_LOCK:
        hit = _CAL_CACHE.get(key)
        if hit is not None and hit[0] == mtime:
            return hit[1]
    try:
        parsed = parse_calibration(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        parsed = None
    with _CAL_LOCK:
        _CAL_CACHE[key] = (mtime, parsed)
    return parsed


def reset_calibration_cache() -> None:
    with _CAL_LOCK:
        _CAL_CACHE.clear()


def _scored(label: str, reasons: list[str]) -> dict[str, Any]:
    """Label plus its measured score. Never a hard-coded number."""
    counts = (load_calibration() or {}).get(label)
    if counts is None:
        return {
            "label": label,
            "score": None,
            "measured": None,
            "reasons": reasons + ["uncalibrated"],
        }
    correct, answered = counts
    return {
        "label": label,
        "score": correct / answered,
        "measured": f"{correct}/{answered}",
        "reasons": reasons,
    }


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
        return _scored("unsure", reasons)
    if _cut_off(env):
        reasons.append("cut_off_source")
        return _scored("unsure", reasons)
    route = str(env.get("route") or "")
    if env.get("learned_memory_rerun") is True or route == "verified_query":
        reasons.append("verified_query_rerun")
        return _scored("verified", reasons)
    if str(env.get("badge") or "") == "L0_CERTIFIED" and not env.get("abstained"):
        reasons.append("verified_query_rerun")
        return _scored("verified", reasons)
    if _source_total_match(env):
        reasons.append("source_total")
        return _scored("verified", reasons)
    if _ai_sql_ran(env) and _vote_agreed(env) and _checker_passed(env):
        reasons.append("self_consistency")
        reasons.append("checker")
        return _scored("checked", reasons)
    if env.get("abstained"):
        reasons.append("abstained")
    else:
        reasons.append("unchecked")
    return _scored("unsure", reasons)


def stamp_confidence(env: dict[str, Any]) -> dict[str, Any]:
    """Write ``confidence`` on the envelope. Does not change the figure."""
    env["confidence"] = classify(env)
    return env


#: The question of the ask in flight. An envelope does not carry it.
_ASKED: ContextVar[str] = ContextVar("dms_confidence_question", default="")


def note_question(question: str) -> None:
    _ASKED.set(" ".join(str(question or "").split()))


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
    question = question or _ASKED.get()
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
        from dms_executor.clarify import save_question_readings

        clarify_id = mint_id("clr")
        # "Check again" re-asks the question. With none known it asks for one instead.
        again, rephrase = (dict(item) for item in _ASKBACK_READINGS)
        if question:
            again["ask_question"] = question
        else:
            again["kind"] = "neither"
        readings = [again, rephrase]
        attach_clarify_block(
            env,
            question=question or _ASKBACK_TEXT,
            readings=readings,
            clarify_id=clarify_id,
        )
        space_id, session_id = env.get("space_id"), env.get("session_id")
        save_question_readings(
            clarify_id,
            question=question or _ASKBACK_TEXT,
            readings=readings,
            space_id=space_id if isinstance(space_id, str) else None,
            session_id=session_id if isinstance(session_id, str) else None,
            tables=None,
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
    # No measured score (uncalibrated) never clears the bar.
    if (
        isinstance(score, (int, float))
        and not isinstance(score, bool)
        and float(score) + 1e-12 >= threshold
        and conf.get("label") in SERVABLE
    ):
        return env
    if env.get("abstained") and isinstance(env.get("clarify"), dict):
        return env
    return _ask_back(env)


def finalize_confidence(env: dict[str, Any]) -> dict[str, Any]:
    """Stamp the label, then apply the bar on the ask path."""
    return apply_answer_bar(env)
