"""Pure-AI readiness action planner with explicit provider provenance.

Primary: NAS Claude Code Sonnet shim (``DMS_LLM_DIRECT=1`` / ``CLAUDE_SHIM_URL``).
Fallback: Claude API (``ANTHROPIC_API_KEY``), then Cursor shim
(``CURSOR_SHIM_URL``). Offline deterministic plan when nothing is configured.
Sends go through ``post_chat``. Never requires ``OPENVAULT_URL``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

from dms_core.onto_readiness.models import (
    ActionStep,
    ReadinessActionPlan,
    ReadinessReport,
)
from dms_core.ov_chat import Egress, OvCallError, Sends, post_chat

SYSTEM_PROMPT = (
    "You sequence ontology-readiness remediation. You receive a JSON readiness "
    "report for an unnamed Space. Return JSON only of the form "
    '{"steps":[{"id":"s1","priority":1,"pillar":"<pillar_id>",'
    '"action":"<imperative>","why":"<gap codes>","depends_on":[]}]}. '
    "Order by lowest pillar score first, then by gap count. Do not invent "
    "facts that are not in the report. Use only the report's pillar ids, scores, "
    "signals, and gaps."
)

PROVIDER_NAS = "nas_claude_code_shim"
PROVIDER_CLAUDE = "claude_api"
PROVIDER_CURSOR = "cursor_shim"
PROVIDER_OFFLINE = "offline_deterministic"

PLAN_EGRESS = Egress(role="reason", sends=frozenset({Sends.SCHEMA}))

CompleteFn = Callable[[str, str], str]


def _env_on(name: str) -> bool:
    return os.environ.get(name, "").strip() == "1"


def _env_set(name: str) -> bool:
    return bool(os.environ.get(name, "").strip())


def _cursor_configured() -> bool:
    return _env_set("CURSOR_SHIM_URL") or _env_set("CURSOR_SHIM_CMD")


def select_provider() -> tuple[str, str, list[str]]:
    """Return (primary, route, fallbacks). Route names the env that selected it."""
    fallbacks: list[str] = []
    if _env_set("ANTHROPIC_API_KEY"):
        fallbacks.append(PROVIDER_CLAUDE)
    if _cursor_configured():
        fallbacks.append(PROVIDER_CURSOR)
    fallbacks.append(PROVIDER_OFFLINE)

    nas = _env_on("DMS_LLM_DIRECT") or _env_set("CLAUDE_SHIM_URL") or _env_set("CLAUDE_SHIM_CMD")
    if nas:
        route = "DMS_LLM_DIRECT" if _env_on("DMS_LLM_DIRECT") else "CLAUDE_SHIM_URL"
        if _env_set("CLAUDE_SHIM_CMD") and not _env_set("CLAUDE_SHIM_URL"):
            route = "CLAUDE_SHIM_CMD"
        return PROVIDER_NAS, route, fallbacks
    if _env_set("ANTHROPIC_API_KEY"):
        rest = [item for item in fallbacks if item != PROVIDER_CLAUDE]
        return PROVIDER_CLAUDE, "ANTHROPIC_API_KEY", rest
    if _cursor_configured():
        rest = [item for item in fallbacks if item != PROVIDER_CURSOR]
        return PROVIDER_CURSOR, "CURSOR_SHIM_URL", rest
    return PROVIDER_OFFLINE, "offline", []


def _extract_text(data: dict[str, Any]) -> str:
    if isinstance(data.get("text"), str):
        return data["text"]
    if isinstance(data.get("content"), str):
        return data["content"]
    content = data.get("content")
    if isinstance(content, list) and content:
        first = content[0]
        if isinstance(first, dict) and isinstance(first.get("text"), str):
            return first["text"]
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            return message["content"]
    completion = data.get("completion")
    if isinstance(completion, str):
        return completion
    raise ValueError("provider response has no text")


def default_complete(prompt: str, provider: str) -> str:
    """One model call through ``post_chat``. Shim URL from env; no OV required."""
    body: dict[str, Any] = {
        "role": "reason",
        "messages": [{"role": "user", "content": prompt}],
    }
    kwargs: dict[str, Any] = {}
    if provider == PROVIDER_NAS and _env_set("CLAUDE_SHIM_URL"):
        kwargs["url"] = os.environ.get("CLAUDE_SHIM_URL", "").strip()
        kwargs["auth"] = False
    elif provider == PROVIDER_CURSOR and _env_set("CURSOR_SHIM_URL"):
        kwargs["url"] = os.environ.get("CURSOR_SHIM_URL", "").strip()
        kwargs["auth"] = False
    elif provider == PROVIDER_CLAUDE:
        if _env_set("ANTHROPIC_API_URL"):
            kwargs["url"] = os.environ.get("ANTHROPIC_API_URL", "").strip()
        if _env_set("ANTHROPIC_API_KEY"):
            kwargs["api_key"] = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    data = post_chat(body, egress=PLAN_EGRESS, **kwargs)
    if not isinstance(data, dict):
        raise ValueError("unreadable")
    return _extract_text(data)


def _parse_steps(text: str) -> list[ActionStep]:
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no_json")
    data = json.loads(text[start : end + 1])
    raw = data.get("steps")
    if not isinstance(raw, list):
        raise ValueError("steps_missing")
    steps: list[ActionStep] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            continue
        steps.append(
            ActionStep(
                id=str(item.get("id") or f"s{index}"),
                priority=int(item.get("priority") or index),
                pillar=str(item.get("pillar") or "schema_coverage"),
                action=str(item.get("action") or ""),
                why=str(item.get("why") or ""),
                depends_on=[str(dep) for dep in (item.get("depends_on") or [])],
            )
        )
    if not steps:
        raise ValueError("steps_empty")
    return steps


def _offline_plan(report: ReadinessReport) -> list[ActionStep]:
    ordered = sorted(report.pillars, key=lambda item: (item.score, item.pillar.value))
    steps: list[ActionStep] = []
    prev: str | None = None
    for index, pillar in enumerate(ordered, start=1):
        gaps = pillar.gaps or (["raise_score"] if pillar.score < 100 else [])
        if not gaps:
            continue
        step_id = f"s{index}"
        steps.append(
            ActionStep(
                id=step_id,
                priority=index,
                pillar=pillar.pillar.value,
                action=f"Close gaps on pillar {pillar.pillar.value}",
                why=",".join(gaps),
                depends_on=[prev] if prev else [],
            )
        )
        prev = step_id
    if not steps:
        steps.append(
            ActionStep(
                id="s1",
                priority=1,
                pillar="schema_coverage",
                action="Maintain current ontology readiness",
                why="no_gaps",
            )
        )
    return steps


def plan_actions(
    report: ReadinessReport,
    *,
    complete: CompleteFn | None = None,
) -> ReadinessActionPlan:
    """Build a sequenced remediation plan. Always returns provenance."""
    primary, route, fallbacks = select_provider()
    attempts: list[str] = []
    complete_fn = complete or default_complete
    prompt = SYSTEM_PROMPT + "\n<report>\n" + report.model_dump_json() + "\n</report>"
    provenance: dict[str, Any] = {
        "primary": primary,
        "route": route,
        "openvault_required": False,
    }
    chain = [primary, *fallbacks]
    last_error = ""
    for index, provider in enumerate(chain):
        attempts.append(provider)
        if provider == PROVIDER_OFFLINE:
            steps = _offline_plan(report)
            return ReadinessActionPlan(
                space_id=report.space_id,
                score=report.score,
                steps=steps,
                provider=PROVIDER_OFFLINE,
                model=None,
                route=route if index == 0 else "offline",
                fallback_used=index > 0,
                attempts=attempts,
                provenance={**provenance, "error": last_error} if last_error else provenance,
            )
        try:
            text = complete_fn(prompt, provider)
            steps = _parse_steps(text)
        except (
            ValueError,
            RuntimeError,
            TimeoutError,
            json.JSONDecodeError,
            OvCallError,
            OSError,
        ) as exc:
            last_error = f"{provider}:{type(exc).__name__}"
            continue
        model = "sonnet" if provider in {PROVIDER_NAS, PROVIDER_CLAUDE} else "cursor"
        return ReadinessActionPlan(
            space_id=report.space_id,
            score=report.score,
            steps=steps,
            provider=provider,
            model=model,
            route=route if index == 0 else provider,
            fallback_used=index > 0,
            attempts=attempts,
            provenance=provenance,
        )
    steps = _offline_plan(report)
    return ReadinessActionPlan(
        space_id=report.space_id,
        score=report.score,
        steps=steps,
        provider=PROVIDER_OFFLINE,
        model=None,
        route="offline",
        fallback_used=True,
        attempts=attempts,
        provenance={**provenance, "error": last_error},
    )
