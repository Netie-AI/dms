"""The analyst loop: the one place the loop steps hook into the ask path.

``loop_turn`` wraps the live ask in ``Executor.live_ask``. ``loop_answer`` runs
before it. It returns an envelope when a loop step
answers the turn, or None to leave the turn to today's path. Every step is
behind its own flag, default off, digit 1 only. With every flag off it reads
nothing, calls nothing and returns None.

Steps wired here:

- FORECAST-INTENT-01 (dms#639, ``DMS_AI_INTENT``): a model intent verdict.
  A verdict naming an ungranted table refuses. A forecast or what_if verdict
  gets the honest no-forecast reply, with the closest history question, until
  the forecast tool is on. Every other verdict, and a failed one, continues.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from dms_executor.ask_intent import (
    bind_intent_scope,
    cached_verdict,
    intent_ai_enabled,
    intent_for,
    is_forward,
    reset_intent_scope,
)

FORECAST_OFF_CODE = "forecast_tool_off"
INTENT_UNGRANTED_CODE = "intent_ungranted"


def loop_enabled() -> bool:
    """True when any loop step that can answer at the gate is on."""
    return intent_ai_enabled()


def loop_turn(
    service: Any,
    question: str,
    *,
    live: Callable[[], dict[str, Any]],
    space_id: str | None = None,
    session_id: str | None = None,
    confirm: str | None = None,
) -> dict[str, Any]:
    """The one ask-path call site. Gate, else the live ask, then the loop stamps.

    With every loop flag off this is ``live()`` and nothing else.
    """
    if not loop_enabled():
        return live()
    env = loop_answer(
        service, question, space_id=space_id, session_id=session_id, confirm=confirm
    )
    if env is not None:
        return env
    env = live()
    verdict = cached_verdict(question)
    if isinstance(env, dict) and verdict is not None and "intent_v1" not in env:
        env["intent_v1"] = _public(verdict)
    return env


def loop_answer(
    service: Any,
    question: str,
    *,
    space_id: str | None = None,
    session_id: str | None = None,
    confirm: str | None = None,
) -> dict[str, Any] | None:
    """An envelope when a loop step answers this turn, else None.

    ``confirm`` is the user's Yes or No to a reconfirm. That turn already
    passed the gate, so it is not gated again.
    """
    if not loop_enabled() or confirm is not None:
        return None
    try:
        grantable = list(service.grantable_tables(space_id=space_id))
    except Exception:  # noqa: BLE001 -- the live path reports a grant it cannot read
        return None
    warehouse = getattr(service, "_warehouse", None)
    lake = Path(warehouse) if warehouse else None
    token = bind_intent_scope(lake, grantable)
    try:
        verdict = intent_for(question, warehouse=lake, grantable=grantable)
    finally:
        reset_intent_scope(token)
    if verdict is None:
        return None
    if verdict.get("ungranted"):
        return ungranted_envelope(
            question, verdict, space_id=space_id, session_id=session_id
        )
    if is_forward(verdict):
        return forecast_off_envelope(
            question, verdict, space_id=space_id, session_id=session_id
        )
    return None


def _clean(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return text[:200]


def _envelope(
    question: str,
    *,
    reason: str,
    text: str,
    fallback_text: str,
    assumptions: list[str],
    space_id: str | None,
    session_id: str | None,
    suggested: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from dms_executor.abstain import build_abstain
    from dms_executor.envelope import assert_envelope_valid

    def build(body: str) -> dict[str, Any]:
        env = build_abstain(
            reason=reason,
            question=question,
            stage="loop",
            abstain_reason=reason,
            answer_id=f"ans_{reason}",
            text=body,
            values=[],
            rows=[],
            sql_used=None,
            assumptions=list(assumptions),
            space_id=space_id,
            session_id=session_id,
            contributing_sources=[],
            ask_mode="live",
            route="abstain",
        )
        env["reason_code"] = reason
        if suggested:
            env["reconfirm"] = {
                "reason_code": reason,
                "why": reason,
                "suggested_question": suggested,
                "closest_question": suggested,
            }
        if extra:
            env.update(extra)
        assert_envelope_valid(env)
        return env

    try:
        return build(text)
    except Exception:  # noqa: BLE001 -- model words that fail E1-E9 are dropped
        return build(fallback_text)


def ungranted_envelope(
    question: str,
    verdict: dict[str, Any],
    *,
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    tables = ", ".join(_clean(name) for name in verdict.get("ungranted") or [])
    generic = "I can't answer that here: it needs a table this Space is not granted."
    return _envelope(
        question,
        reason=INTENT_UNGRANTED_CODE,
        text=f"I can't answer that here: it needs {tables}, which this Space is not granted.",
        fallback_text=generic,
        assumptions=["intent verdict named a table outside this Space's grant"],
        space_id=space_id,
        session_id=session_id,
        extra={"intent_v1": _public(verdict)},
    )


def forecast_off_envelope(
    question: str,
    verdict: dict[str, Any],
    *,
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    measure = _clean(verdict.get("measure"))
    horizon = _clean(verdict.get("horizon"))
    what = "a what-if" if verdict.get("kind") == "what_if" else "a forecast"
    subject = f" of {measure}" if measure else ""
    reach = f" for {horizon}" if horizon else ""
    closest = _clean(verdict.get("history_question")) or None
    lead = (
        f"You asked for {what}{subject}{reach}. Forecasting is not switched on here, "
        "so I won't turn past figures into a future one."
    )
    tail = f" I can answer the closest question about past data: {closest}" if closest else ""
    return _envelope(
        question,
        reason=FORECAST_OFF_CODE,
        text=lead + tail,
        fallback_text=(
            "You asked about a future or hypothetical period. Forecasting is not "
            "switched on here, so I won't turn past figures into a future one."
        ),
        assumptions=[f"intent verdict: {verdict.get('kind')}", "forecast tool is off"],
        space_id=space_id,
        session_id=session_id,
        suggested=closest,
        extra={"intent_v1": _public(verdict)},
    )


def _public(verdict: dict[str, Any]) -> dict[str, Any]:
    keys = ("kind", "measure", "grain", "horizon", "tables", "history_question", "why")
    return {key: verdict.get(key) for key in keys}


__all__ = [
    "FORECAST_OFF_CODE",
    "INTENT_UNGRANTED_CODE",
    "forecast_off_envelope",
    "loop_enabled",
    "loop_answer",
    "loop_turn",
    "ungranted_envelope",
]
