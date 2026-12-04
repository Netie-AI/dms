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
- SCENARIO-PLAN-01 (dms#648, ``DMS_SCENARIO_PLAN``): a typed plan of readings,
  scenarios and alternatives. A plan naming an ungranted table refuses. Two or
  more readings that differ get one specific ask-back on the clarify card.
  Otherwise the plan rides on the envelope as ``plan_v1``. A failed plan
  continues.
- FORECAST-TOOL-01 (dms#640, ``DMS_FORECAST_TOOL``): a forecast verdict runs
  the backtested forecast tool on governed history instead of the honest
  no-forecast reply. A what_if verdict still gets that reply.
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
    reset_intent_cache,
    reset_intent_scope,
)
from dms_executor.cheap_path import (
    cheap_path_enabled,
    choose_start,
    cost_record,
    osr_band,
    run_ladder,
)
from dms_executor.forecast_tool import forecast_tool_enabled, forecast_turn
from dms_executor.loop_call import begin_loop_ledger, loop_ledger
from dms_executor.scenario_plan import (
    askback_envelope,
    clear_current_plan,
    current_plan,
    make_plan,
    needs_askback,
    public_plan,
    scenario_plan_enabled,
)

FORECAST_OFF_CODE = "forecast_tool_off"
INTENT_UNGRANTED_CODE = "intent_ungranted"
PLAN_UNGRANTED_CODE = "plan_ungranted"


def loop_enabled() -> bool:
    """True when any loop step is on."""
    return intent_ai_enabled() or scenario_plan_enabled() or cheap_path_enabled()


def _forecast_runs(verdict: dict[str, Any] | None) -> bool:
    if not forecast_tool_enabled() or not verdict:
        return False
    return verdict.get("kind") == "forecast"


def stamp_loop(env: Any, question: str) -> Any:
    """Put this turn's verdict and plan on the envelope. Calls no model."""
    if not isinstance(env, dict):
        return env
    verdict = cached_verdict(question)
    if verdict is not None and "intent_v1" not in env:
        env["intent_v1"] = _public(verdict)
    plan = current_plan(question)
    if plan is not None and "plan_v1" not in env:
        env["plan_v1"] = public_plan(plan)
    return env


def loop_turn(
    service: Any,
    question: str,
    *,
    live: Callable[..., dict[str, Any]],
    space_id: str | None = None,
    session_id: str | None = None,
    confirm: str | None = None,
    caller_path: str | None = None,
) -> dict[str, Any]:
    """The one ask-path call site. Gate, else the live ask, then the loop stamps.

    ``live()`` runs today's ask; ``live(lane)`` runs one lane of it
    (CHEAP-PATH-01). A lane the caller named (``caller_path``) is never
    overridden. With every loop flag off this is ``live()`` and nothing else.
    """
    if not loop_enabled():
        return live()
    begin_loop_ledger()
    env = loop_answer(
        service, question, space_id=space_id, session_id=session_id, confirm=confirm
    )
    lane_free = (caller_path or "product").strip().lower() == "product"
    cheap = cheap_path_enabled() and confirm is None and lane_free
    if env is not None:
        if cheap:
            env["cost_v1"] = cost_record(
                decision={"start": "loop", "why": str(env.get("reason_code") or "")},
                ladder={"rung": None, "climbed": []},
                osr=None,
                plan=current_plan(question),
                steps=loop_ledger(),
            )
        return env
    verdict = cached_verdict(question)
    if confirm is None and _forecast_runs(verdict):
        return stamp_loop(
            forecast_turn(
                question,
                dict(verdict or {}),
                live,
                space_id=space_id,
                session_id=session_id,
                envelope=_envelope,
            ),
            question,
        )
    if not cheap:
        return stamp_loop(live(), question)
    from cortex_client.compute import recorded_model_calls

    osr = osr_band(getattr(service, "_cortex", None), question)
    plan = current_plan(question)
    decision = choose_start(osr=osr, plan=plan)
    env, ladder = run_ladder(live, decision)
    stamp_loop(env, question)
    if isinstance(env, dict):
        env["cost_v1"] = cost_record(
            decision=decision,
            ladder=ladder,
            osr=osr,
            plan=plan,
            steps=loop_ledger(),
            answer_model_calls=recorded_model_calls(),
        )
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
    # F-TBD-145: the live Executor has no warehouse_path, so this was None and
    # the intent call read ``schema: []``. The loop reads the lake the ask runs
    # on, as the AI floor does.
    from dms_executor.warehouse_identity import ask_lake

    lake = ask_lake(Path(warehouse) if warehouse else None)
    reset_intent_cache()
    clear_current_plan()
    verdict = None
    if intent_ai_enabled():
        token = bind_intent_scope(lake, grantable)
        try:
            verdict = intent_for(question, warehouse=lake, grantable=grantable)
        finally:
            reset_intent_scope(token)
        if verdict is not None and verdict.get("ungranted"):
            return ungranted_envelope(
                question, verdict, space_id=space_id, session_id=session_id
            )
    if scenario_plan_enabled():
        plan = make_plan(question, warehouse=lake, grantable=grantable)
        if plan is not None and plan.get("ungranted"):
            return plan_ungranted_envelope(
                question, plan, space_id=space_id, session_id=session_id
            )
        readings = needs_askback(question, plan) if plan is not None else []
        if plan is not None and readings:
            return stamp_loop(
                askback_envelope(
                    question,
                    plan,
                    readings,
                    space_id=space_id,
                    session_id=session_id,
                    tables=grantable,
                ),
                question,
            )
    if verdict is not None and is_forward(verdict) and not _forecast_runs(verdict):
        return stamp_loop(
            forecast_off_envelope(question, verdict, space_id=space_id, session_id=session_id),
            question,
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


def plan_ungranted_envelope(
    question: str,
    plan: dict[str, Any],
    *,
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    tables = ", ".join(_clean(name) for name in plan.get("ungranted") or [])
    return _envelope(
        question,
        reason=PLAN_UNGRANTED_CODE,
        text=f"I can't answer that here: it needs {tables}, which this Space is not granted.",
        fallback_text="I can't answer that here: it needs a table this Space is not granted.",
        assumptions=["plan named a table outside this Space's grant"],
        space_id=space_id,
        session_id=session_id,
        extra={"plan_v1": public_plan(plan)},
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
    keys = (
        "kind", "measure", "grain", "horizon", "horizon_steps", "tables", "history_question", "why"
    )
    return {key: verdict.get(key) for key in keys}


__all__ = [
    "FORECAST_OFF_CODE",
    "INTENT_UNGRANTED_CODE",
    "PLAN_UNGRANTED_CODE",
    "forecast_off_envelope",
    "loop_enabled",
    "loop_answer",
    "loop_turn",
    "plan_ungranted_envelope",
    "stamp_loop",
    "ungranted_envelope",
]
