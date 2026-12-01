"""CHEAP-PATH-01 (dms#649). Take the cheapest rung that is sufficient and proven.

Flag ``DMS_CHEAP_PATH`` (digit 1 only, default off). The ladder, cheapest first:

1. verified example: a user-confirmed, question-specific query, re-executed
   live through Cortex submit (never a stored figure);
2. semantic metric: a governed metric or the ontology compile;
3. live AI SQL (one shot, then the repair loop);
4. the forecast tool (FORECAST-TOOL-01).

Rungs 1 and 2 are the existing ``exact`` lane; rung 3 is the ``generative``
lane. No model runs on rungs 1 and 2.

The start rung comes from measured history and the plan:

- the Cortex OSR band, read over HTTP (``POST /api/engine/osr``): ``known``
  with a proven winner starts at rungs 1-2, ``open`` starts at rung 3;
- else the SCENARIO-PLAN-01 ``chosen`` path, when its confidence is at least
  ``MIN_CONFIDENCE``;
- else today's product path, unchanged.

A rung serves only if its checks pass: not abstained, an executed query, at
least one row, no ask-back. A failed rung climbs one rung and records why.
Rungs 1-2 are reported as rule-served (``counts_as: rule``) so grade52 can
show the AI/rule split did not move toward rule.

Every gated turn carries ``cost_v1``: the start, each climb, the rung that
served, and each loop call's OpenVault stamps (tokens in/out, est USD).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

CHEAP_ENV = "DMS_CHEAP_PATH"
MIN_CONFIDENCE = 0.6
CHEAP_LANE = "exact"
AI_LANE = "generative"
RUNG_NAMES = {1: "verified_example", 2: "semantic_metric", 3: "ai_sql", 4: "forecast_tool"}
_BANDS = frozenset({"known", "near", "open"})
_CHEAP_PATHS = frozenset({"verified_example", "semantic_metric"})
_VERIFIED_ROUTES = frozenset({"verified_query"})

Live = Callable[..., dict[str, Any]]


def cheap_path_enabled() -> bool:
    """True only when ``DMS_CHEAP_PATH`` is the digit 1."""
    return os.environ.get(CHEAP_ENV, "0").strip() == "1"


def osr_band(cortex: Any, question: str) -> dict[str, Any] | None:
    """The Cortex OSR band, or None when Cortex cannot say."""
    read = getattr(cortex, "engine_osr", None)
    if not callable(read):
        return None
    try:
        got = read(question)
    except Exception:  # noqa: BLE001 -- no band is today's path
        return None
    if not isinstance(got, dict) or got.get("band") not in _BANDS:
        return None
    winner = got.get("winner")
    return {
        "band": got["band"],
        "winner": winner if isinstance(winner, str) and winner else None,
        "similarity": got.get("similarity")
        if isinstance(got.get("similarity"), (int, float))
        else None,
    }


def _chosen(plan: dict[str, Any] | None) -> tuple[str | None, float | None]:
    if not isinstance(plan, dict):
        return None, None
    chosen = plan.get("chosen")
    for alt in plan.get("alternatives") or []:
        if isinstance(alt, dict) and alt.get("path") == chosen:
            conf = alt.get("expected_confidence")
            return chosen, float(conf) if isinstance(conf, (int, float)) else None
    return (chosen if isinstance(chosen, str) else None), None


def choose_start(
    *, osr: dict[str, Any] | None, plan: dict[str, Any] | None
) -> dict[str, Any]:
    """Where the ladder starts: ``cheap`` (rungs 1-2), ``ai_sql`` (rung 3) or ``product``."""
    if osr is not None:
        if osr["band"] == "known" and osr.get("winner"):
            return {"start": "cheap", "why": "osr_known_proven_winner"}
        if osr["band"] == "open":
            return {"start": "ai_sql", "why": "osr_open_set"}
    chosen, conf = _chosen(plan)
    if chosen is not None and conf is not None and conf >= MIN_CONFIDENCE:
        if chosen in _CHEAP_PATHS:
            return {"start": "cheap", "why": f"plan_chosen_{chosen}"}
        if chosen == "ai_sql":
            return {"start": "ai_sql", "why": "plan_chosen_ai_sql"}
    return {"start": "product", "why": "no_proven_history"}


def _executed(sql: Any) -> bool:
    from dms_executor.envelope import _executed_query

    return _executed_query(sql if isinstance(sql, str) else None)


def check_served(env: Any) -> str | None:
    """None when this rung may serve, else why it may not."""
    if not isinstance(env, dict):
        return "no_envelope"
    if env.get("abstained") is True or str(env.get("badge") or "").upper() == "ABSTAIN":
        return "abstained"
    if isinstance(env.get("clarify"), dict) or isinstance(env.get("reconfirm"), dict):
        return "asked_back"
    if not _executed(env.get("sql_used")):
        return "no_executed_query"
    rows = env.get("rows")
    if not isinstance(rows, list) or not rows:
        return "no_rows"
    return None


def _cheap_rung(env: dict[str, Any]) -> int:
    route = str(env.get("route") or env.get("served_route") or "")
    return 1 if route in _VERIFIED_ROUTES else 2


def run_ladder(live: Live, decision: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run from the start rung, climbing one rung on a failed check.

    Returns the envelope and the ladder record for ``cost_v1``.
    """
    climbed: list[dict[str, Any]] = []
    start = decision.get("start")
    if start == "cheap":
        env = live(CHEAP_LANE)
        why = check_served(env)
        if why is None:
            rung = _cheap_rung(env)
            return env, {"rung": rung, "climbed": climbed}
        climbed.append({"from": "semantic_metric", "to": "ai_sql", "why": why})
        return live(AI_LANE), {"rung": 3, "climbed": climbed}
    if start == "ai_sql":
        return live(AI_LANE), {"rung": 3, "climbed": climbed}
    return live(), {"rung": None, "climbed": climbed}


def cost_record(
    *,
    decision: dict[str, Any],
    ladder: dict[str, Any],
    osr: dict[str, Any] | None,
    plan: dict[str, Any] | None,
    steps: list[dict[str, Any]],
    answer_model_calls: int | None = None,
) -> dict[str, Any]:
    """``cost_v1``: the ladder taken and what each loop call cost, as OpenVault stamped it."""
    rung = ladder.get("rung")
    tokens_in = sum(s["tokens_in"] for s in steps if isinstance(s.get("tokens_in"), int))
    tokens_out = sum(s["tokens_out"] for s in steps if isinstance(s.get("tokens_out"), int))
    priced = [s["est_usd"] for s in steps if isinstance(s.get("est_usd"), (int, float))]
    unknown = len(steps) - len(priced)
    chosen, _conf = _chosen(plan)
    estimate = None
    for alt in (plan or {}).get("alternatives") or []:
        if isinstance(alt, dict) and alt.get("path") == chosen:
            estimate = {
                "path": chosen,
                "est_tokens": alt.get("est_tokens"),
                "est_usd": alt.get("est_usd"),
            }
    return {
        "start": decision.get("start"),
        "why": decision.get("why"),
        "osr_band": (osr or {}).get("band"),
        "rung": rung,
        "rung_name": RUNG_NAMES.get(rung) if isinstance(rung, int) else None,
        "counts_as": "rule" if rung in (1, 2) else ("ai" if rung in (3, 4) else None),
        "climbed": list(ladder.get("climbed") or []),
        "steps": steps,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "est_usd": round(sum(priced), 6) if priced else None,
        "cost_unknown_steps": unknown,
        "answer_model_calls": answer_model_calls,
        "plan_estimate": estimate,
    }


__all__ = [
    "AI_LANE",
    "CHEAP_ENV",
    "CHEAP_LANE",
    "MIN_CONFIDENCE",
    "RUNG_NAMES",
    "check_served",
    "cheap_path_enabled",
    "choose_start",
    "cost_record",
    "osr_band",
    "run_ladder",
]
