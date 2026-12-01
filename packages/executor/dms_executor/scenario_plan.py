"""SCENARIO-PLAN-01 (dms#648). A typed plan of readings, scenarios and alternatives.

Flag ``DMS_SCENARIO_PLAN`` (digit 1 only, default off). On, one OpenVault call
(role ``reason``) returns a typed plan before any tool runs:

- ``readings``: what the question could mean, each with measure, filters and
  grain. When two or more readings give different results, the user gets one
  specific ask-back that lists them, on the existing clarify card. A reading
  with no measure is not offered (no generic Space reading, dms#620).
- ``scenarios``: for forecast and what_if, base / upside / downside with the
  driver named. The plan never carries a computed figure; the forecast tool
  computes each scenario.
- ``alternatives``: the paths that could answer it, with estimated tokens,
  USD and confidence. They feed CHEAP-PATH-01.

A plan that fails the schema, or a call that fails, falls through to today's
path. A plan never blocks an answer. The plan rides on the envelope as
``plan_v1`` so the UI can show what was considered.
"""

from __future__ import annotations

import os
import threading
from collections import deque
from collections.abc import Iterable
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Literal

from dms_core.ids import mint_id
from pydantic import BaseModel, ConfigDict, Field

from dms_executor.loop_call import (
    LoopCallError,
    Transport,
    granted_schema,
    is_granted,
    structured_call,
)

PLAN_ENV = "DMS_SCENARIO_PLAN"
#: OpenVault ROUTE_ROLES. Moves to ``plan`` once OpenVault routes it (COST-ROUTER-01).
ROLE = "reason"
SCHEMA_NAME = "ScenarioPlanV1"
PLAN_ASKBACK_CODE = "plan_readings_differ"
_MAX_READINGS = 4
_OFFERED_CAP = 256

PathName = Literal[
    "verified_example", "semantic_metric", "ai_sql", "forecast_tool", "external_data", "codegen"
]

_SYSTEM = (
    "Plan how to answer a business question before any query runs. "
    "You receive the question and the granted tables with their column names. "
    "readings: each distinct thing the question could mean, with the measure, "
    "the filters as short phrases, the grain, and why. List one reading when the "
    "meaning is clear. readings_differ is true only when two or more readings "
    "would return different figures or rows. "
    "intent is history, forecast, what_if, diagnose or vague. "
    "scenarios: only for forecast or what_if, a base, an upside and a downside, "
    "each naming the driver that moves it and the change in the user's words. "
    "Never put a computed or guessed figure in a scenario. "
    "alternatives: the paths that could answer it, cheapest first, from "
    "verified_example (a stored, user-confirmed query for this kind of question), "
    "semantic_metric (a governed metric definition), ai_sql (write SQL now), "
    "forecast_tool (fit a model on the granted history), with estimated tokens, "
    "USD and a confidence from 0 to 1. chosen is the path you would take. "
    "ask_back_if is the condition under which the user must be asked, or null. "
    "tables lists the granted tables the plan reads, using names from the schema only. "
    "Reply with one JSON object and nothing else."
)


class Reading(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: str = Field(min_length=1)
    measure: str | None = None
    filters: list[str] = []
    grain: str | None = None
    why: str | None = None


class Scenario(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: Literal["base", "upside", "downside"]
    driver: str = Field(min_length=1)
    change: str | None = None


class Alternative(BaseModel):
    model_config = ConfigDict(extra="ignore")
    path: PathName
    tools: list[str] = []
    est_tokens: int | None = Field(default=None, ge=0)
    est_usd: float | None = Field(default=None, ge=0)
    expected_confidence: float | None = Field(default=None, ge=0, le=1)


class PlanV1(BaseModel):
    """The schema sent as ``response_format``."""

    model_config = ConfigDict(extra="ignore")
    readings: list[Reading] = Field(min_length=1)
    readings_differ: bool = False
    intent: Literal["history", "forecast", "what_if", "diagnose", "vague"]
    scenarios: list[Scenario] = []
    alternatives: list[Alternative] = []
    chosen: PathName | None = None
    ask_back_if: str | None = None
    tables: list[str] = []


_CURRENT: ContextVar[tuple[str, dict[str, Any]] | None] = ContextVar(
    "dms_scenario_plan", default=None
)
_OFFERED: deque[str] = deque(maxlen=_OFFERED_CAP)
_OFFERED_LOCK = threading.Lock()


def scenario_plan_enabled() -> bool:
    """True only when ``DMS_SCENARIO_PLAN`` is the digit 1."""
    return os.environ.get(PLAN_ENV, "0").strip() == "1"


def _fold(text: str | None) -> str:
    return " ".join(str(text or "").split()).casefold()


def make_plan(
    question: str,
    *,
    warehouse: Path | None,
    grantable: Iterable[str] | None,
    transport: Transport | None = None,
) -> dict[str, Any] | None:
    """One plan, or None when the call or the schema check failed."""
    granted = None if grantable is None else list(grantable)
    schema = granted_schema(warehouse, granted)
    try:
        plan = structured_call(
            role=ROLE,
            schema_name=SCHEMA_NAME,
            model=PlanV1,
            system=_SYSTEM,
            user={"question": question or "", "schema": schema},
            transport=transport,
        )
    except LoopCallError:
        return None
    out = plan.model_dump()
    out["ungranted"] = [name for name in out.get("tables") or [] if not is_granted(name, granted)]
    _CURRENT.set((question or "", out))
    return out


def current_plan(question: str | None) -> dict[str, Any] | None:
    """This turn's plan for this question. Never calls the model."""
    held = _CURRENT.get()
    if held is None or held[0] != (question or ""):
        return None
    return held[1]


def clear_current_plan() -> None:
    """Start of a turn: no plan yet."""
    _CURRENT.set(None)


def reset_plan() -> None:
    _CURRENT.set(None)
    with _OFFERED_LOCK:
        _OFFERED.clear()


def public_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """``plan_v1`` as the envelope carries it."""
    keys = (
        "readings",
        "readings_differ",
        "intent",
        "scenarios",
        "alternatives",
        "chosen",
        "ask_back_if",
        "tables",
    )
    return {key: plan.get(key) for key in keys}


def offered_readings(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Readings worth an ask-back: specific (a measure is named) and distinct."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in plan.get("readings") or []:
        if not isinstance(item, dict):
            continue
        text = " ".join(str(item.get("text") or "").split())
        if not text or not str(item.get("measure") or "").strip():
            continue
        key = _fold(text)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out[:_MAX_READINGS]


def needs_askback(question: str, plan: dict[str, Any]) -> list[dict[str, Any]]:
    """The readings to ask about, or [] when the plan does not need an ask-back.

    A question that is itself one of the readings this process offered is the
    user's pick, so it is never asked back again.
    """
    if plan.get("readings_differ") is not True:
        return []
    with _OFFERED_LOCK:
        picked = _fold(question) in _OFFERED
    if picked:
        return []
    readings = offered_readings(plan)
    return readings if len(readings) >= 2 else []


def askback_envelope(
    question: str,
    plan: dict[str, Any],
    readings: list[dict[str, Any]],
    *,
    space_id: str | None,
    session_id: str | None,
    tables: list[str],
) -> dict[str, Any]:
    """The clarify card listing the plan's readings. Nothing was executed."""
    from dms_executor.abstain import build_abstain
    from dms_executor.clarify import save_question_readings
    from dms_executor.envelope import assert_envelope_valid, attach_clarify_block

    clarify_id = mint_id("clr")
    shown = [
        {"id": f"r{index}", "text": " ".join(str(item.get("text") or "").split())}
        for index, item in enumerate(readings, 1)
    ]
    lines = [
        f"Your question can be read {len(shown)} ways, and they give different results. "
        "Which one do you mean?"
    ]
    lines.extend(f"{index}. {item['text']}" for index, item in enumerate(shown, 1))
    env = build_abstain(
        reason=PLAN_ASKBACK_CODE,
        ticket_reason=PLAN_ASKBACK_CODE,
        question=question,
        stage="loop",
        answer_id="ans_plan_askback",
        text="\n".join(lines),
        abstain_reason=PLAN_ASKBACK_CODE,
        values=[],
        rows=[],
        sql_used=None,
        assumptions=[PLAN_ASKBACK_CODE],
        space_id=space_id,
        session_id=session_id,
        contributing_sources=[],
        ask_mode="live",
        route="needs_clarification",
    )
    attach_clarify_block(env, question=question, readings=shown, clarify_id=clarify_id)
    env["reason_code"] = PLAN_ASKBACK_CODE
    env["plan_v1"] = public_plan(plan)
    assert_envelope_valid(env)
    save_question_readings(
        clarify_id,
        question=question,
        readings=shown,
        space_id=space_id,
        session_id=session_id,
        tables=tables,
    )
    with _OFFERED_LOCK:
        _OFFERED.extend(_fold(item["text"]) for item in shown)
    return env


__all__ = [
    "PLAN_ASKBACK_CODE",
    "PLAN_ENV",
    "PlanV1",
    "askback_envelope",
    "clear_current_plan",
    "current_plan",
    "make_plan",
    "needs_askback",
    "offered_readings",
    "public_plan",
    "reset_plan",
    "scenario_plan_enabled",
]
