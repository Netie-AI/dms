"""FDE-ADVISOR-01 (dms#651): "what an FDE would do next", from measured state.

``DMS_FDE_ADVISOR`` defaults off. Only the digit 1 turns it on. Off,
:func:`advise` returns status ``off`` and calls nothing.

On, DMS measures the Space and lists facts, each with a stable id:

- the granted tables, and which have no confirmed key (no approved object);
- how many tables a confirmed link reaches (link coverage, e.g. 3 of 14);
- whether any measure is confirmed;
- how many drafted ontology items still wait for a steward;
- abstain and reconfirm reason codes from the Space's recent asks (counts and
  codes only; question text is never read into the prompt).

One OpenVault call (role ``reason``, no model or provider named) ranks next
steps from those facts. The posture is the Cortex seeker's: propose, never
send, publish or apply. Each step must cite fact ids that exist; a step that
cites none, or only unknown ids, is dropped. At most ``MAX_ACTIONS`` are
returned. Nothing is written: every action is a suggestion a steward or FDE
carries out through the existing gated routes (AUTONOMY_ROADMAP L1).
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar, Token
from typing import Any

FLAG = "DMS_FDE_ADVISOR"
ROLE = "reason"
PROMPT_VERSION = "fde-advisor-01/v1"
MAX_ACTIONS = 3
#: Output tokens asked of OpenVault (F-TBD-89). With none sent it holds 1024,
#: and a ranked reply with its reasons can be cut at finish_reason=length.
ADVISOR_MAX_TOKENS = 2048
ACTION_KINDS = (
    "confirm_proposals",
    "propose_ontology",
    "confirm_link",
    "add_definition",
    "connect_source",
    "ask_follow_up",
)

SYSTEM_PROMPT = (
    "You are a forward-deployed engineer looking at one customer's data Space. "
    "You get measured facts, each with an id. Recommend at most 3 next steps "
    "that would most improve the answers this Space can give, best first. "
    "Each step: kind (one of " + ", ".join(ACTION_KINDS) + "), title (one short "
    "imperative sentence), why (one sentence), evidence (the fact ids it rests "
    "on). Use only the facts given; never invent a table, column or number. "
    'Return JSON: {"actions": [...]}. Do not name a model or a provider.'
)

Transport = Callable[[dict[str, Any]], Any]
_TRANSPORT: ContextVar[Transport | None] = ContextVar("dms_fde_advisor_transport", default=None)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def enabled() -> bool:
    return os.environ.get(FLAG, "").strip() == "1"


def bind_advisor_transport(transport: Transport) -> Token[Transport | None]:
    return _TRANSPORT.set(transport)


def reset_advisor_transport(token: Token[Transport | None]) -> None:
    _TRANSPORT.reset(token)


def measure_facts(
    *,
    tables: Sequence[str],
    approved: Sequence[Mapping[str, Any]],
    proposed: int,
    abstain_reasons: Sequence[str],
    asks: int,
) -> list[dict[str, Any]]:
    """Facts with stable ids. Pure: every number is counted from the inputs."""
    granted = sorted({str(t) for t in tables if str(t).strip()})
    objects = {
        str(i["payload"].get("name") or "")
        for i in approved
        if i.get("kind") == "object" and isinstance(i.get("payload"), dict)
    }
    links = [
        i["payload"]
        for i in approved
        if i.get("kind") == "link" and isinstance(i.get("payload"), dict)
    ]
    measures = sorted(
        str(i["payload"].get("name") or "")
        for i in approved
        if i.get("kind") == "measure" and isinstance(i.get("payload"), dict)
    )
    linked = {str(p.get("from_object") or "") for p in links} | {
        str(p.get("to_object") or "") for p in links
    }
    linked &= set(granted)
    facts: list[dict[str, Any]] = [
        {"id": "F1", "fact": "granted_tables", "value": len(granted), "tables": granted},
    ]
    keyless = [t for t in granted if t not in objects]
    facts.append(
        {
            "id": "F2",
            "fact": "tables_without_confirmed_key",
            "value": len(keyless),
            "tables": keyless,
        }
    )
    facts.append(
        {
            "id": "F3",
            "fact": "tables_reached_by_a_confirmed_link",
            "value": len(linked),
            "of": len(granted),
        }
    )
    facts.append(
        {"id": "F4", "fact": "confirmed_measures", "value": len(measures), "names": measures}
    )
    facts.append({"id": "F5", "fact": "proposals_awaiting_steward", "value": int(proposed)})
    facts.append({"id": "F6", "fact": "recent_asks", "value": int(asks)})
    families = Counter(_family(r) for r in abstain_reasons if str(r).strip())
    for n, (family, count) in enumerate(families.most_common(5), start=7):
        facts.append(
            {"id": f"F{n}", "fact": "recent_abstain_reason", "code": family, "value": count}
        )
    return facts


def _family(reason: str) -> str:
    """``unverified_join:a x b ...`` -> ``unverified_join``. Codes only, no text."""
    head = re.split(r"[:\s]", str(reason).strip(), maxsplit=1)[0]
    return head[:64]


def advise(facts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Rank next steps from ``facts``. Off: status ``off``. Never writes."""
    if not enabled():
        return {"status": "off", "actions": [], "facts": []}
    body = {
        "role": ROLE,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps({"facts": list(facts)}, sort_keys=True)},
        ],
    }
    transport = _TRANSPORT.get()
    if transport is None:
        from dms_executor.qualifier_ai import default_transport

        transport = default_transport
    from dms_core.ov_chat import output_budget

    try:
        with output_budget(ADVISOR_MAX_TOKENS):
            reply = transport(body)
        payload = _content(reply)
    except Exception as exc:  # noqa: BLE001 - no advice is better than invented advice
        code = getattr(exc, "code", None)
        return {
            "status": "refused",
            "reason": str(code) if code else type(exc).__name__,
            "actions": [],
            "facts": list(facts),
        }
    actions, dropped = _keep(payload, facts)
    return {
        "status": "ok",
        "prompt": PROMPT_VERSION,
        "actions": actions,
        "dropped": dropped,
        "facts": list(facts),
    }


def _content(payload: Any) -> Any:
    if (
        isinstance(payload, dict)
        and isinstance(payload.get("choices"), list)
        and payload["choices"]
    ):
        message = payload["choices"][0].get("message") or {}
        payload = message.get("content")
    if isinstance(payload, str):
        payload = json.loads(_FENCE.sub("", payload.strip()))
    return payload


def _keep(
    payload: Any, facts: Sequence[Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    known = {str(f.get("id")) for f in facts}
    raw = payload.get("actions") if isinstance(payload, dict) else None
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, str]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:200]
        kind = str(item.get("kind") or "").strip()
        cited = [str(e) for e in item.get("evidence") or [] if str(e) in known]
        if kind not in ACTION_KINDS:
            dropped.append({"title": title, "reason": "kind_unknown"})
            continue
        if not cited:
            dropped.append({"title": title, "reason": "no_measured_evidence"})
            continue
        if not title:
            dropped.append({"title": title, "reason": "no_title"})
            continue
        if len(kept) >= MAX_ACTIONS:
            dropped.append({"title": title, "reason": "over_limit"})
            continue
        kept.append(
            {
                "kind": kind,
                "title": title,
                "why": str(item.get("why") or "").strip()[:300],
                "evidence": cited,
                "applied": False,
            }
        )
    return kept, dropped
