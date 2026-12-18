"""Pure-AI action cards from verified forecast / SQL rows.

The model writes the recommendations. This module supplies the evidence,
asks for a fixed JSON shape, and refuses cards that invent numbers.
No industry, geography, or dataset is named in the prompt.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from typing import Any

from dms_core.studio_workflows.grounding import (
    NEXT_STEPS,
    PRIORITIES,
    card_invented_numbers,
    dump_evidence,
    evidence_is_sufficient,
    evidence_numbers,
)

CompleteFn = Callable[[list[dict[str, str]]], str]

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)

SYSTEM = (
    "You recommend what a data analyst should do next from verified evidence only. "
    "The evidence is tabular results the caller already ran. You never invent a "
    "figure that is not in <evidence>. If the evidence is empty or has no figures "
    "you can cite, abstain. "
    "Do not assume an industry, geography, product catalogue, or dataset. "
    "Write plain English that would still make sense on an unseen database. "
    "Return one JSON object and nothing else, with keys status and cards. "
    "status is ok or insufficient_evidence. "
    "When status is ok, cards has 2 to 5 objects. When you abstain, cards is []. "
    "Each card has id, title, priority (high, medium, or low), summary, "
    "rationale_numbers (strings that quote figures from the evidence), "
    "estimated_impact, assumptions (strings), suggested_next_step "
    "(deck, action_connector, or follow_up_sql), and optional action_hint "
    "(an object). rationale_numbers may only repeat figures that appear in "
    "<evidence>."
)


def recommend(
    *,
    question: str,
    forecast_summary: Any = None,
    verified_sql: str = "",
    columns: list[str] | None = None,
    rows: list[dict[str, Any]] | None = None,
    as_of: str = "",
    complete: CompleteFn | None = None,
) -> dict[str, Any]:
    """Synthesize 2-5 grounded action cards, or abstain with insufficient_evidence."""
    q = (question or "").strip()
    if not q:
        return _abstain("question_required")
    if not evidence_is_sufficient(rows=rows, forecast_summary=forecast_summary):
        return _abstain("insufficient_evidence")
    allowed = evidence_numbers(
        rows=rows,
        forecast_summary=forecast_summary,
        verified_sql=verified_sql,
        columns=columns,
        as_of=as_of,
    )
    if not allowed:
        return _abstain("insufficient_evidence")
    messages = [
        {"role": "system", "content": SYSTEM},
        {
            "role": "user",
            "content": dump_evidence(
                question=q,
                forecast_summary=forecast_summary,
                verified_sql=verified_sql,
                columns=columns,
                rows=rows,
                as_of=as_of,
            ),
        },
    ]
    try:
        raw = (complete or default_complete)(messages)
    except Exception as exc:  # noqa: BLE001 — model miss is an honest abstain
        return _abstain(_model_code(exc))
    parsed = _parse_payload(raw)
    if parsed.get("status") == "insufficient_evidence":
        return _abstain("insufficient_evidence")
    cards = _clean_cards(parsed.get("cards"), allowed)
    if not cards:
        return _abstain("insufficient_evidence")
    return {"status": "ok", "cards": cards}


def default_complete(messages: list[dict[str, str]]) -> str:
    """OpenVault / DMS_LLM_DIRECT hop. Role only. DMS does not name a model."""
    from dms_core.ov_chat import Egress, Sends, post_chat, reply_content

    reply = post_chat(
        {"role": "reason", "messages": messages, "max_tokens": 2500},
        egress=Egress(role="reason", sends=frozenset({Sends.QUESTION, Sends.ROWS})),
    )
    content = reply_content(reply)
    if isinstance(content, dict):
        return json.dumps(content)
    if isinstance(content, list):
        bits = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                bits.append(block["text"])
            elif isinstance(block, str):
                bits.append(block)
        return "".join(bits)
    return str(content or "")


def _abstain(reason: str) -> dict[str, Any]:
    return {"status": "insufficient_evidence", "reason": reason, "cards": []}


def _model_code(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code.strip():
        return code.strip()[:80]
    return "model_unavailable"


def _parse_payload(raw: str | dict[str, Any]) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    text = (raw or "").strip()
    if not text:
        return {}
    fenced = _FENCE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return {}
        try:
            obj = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return {}
    return obj if isinstance(obj, dict) else {}


def _clean_cards(raw: Any, allowed: set[str]) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            continue
        card = _one_card(item, index)
        if card is None:
            continue
        if card_invented_numbers(card, allowed):
            continue
        out.append(card)
        if len(out) >= 5:
            break
    return out


def _one_card(item: dict[str, Any], index: int) -> dict[str, Any] | None:
    title = str(item.get("title") or "").strip()
    summary = str(item.get("summary") or "").strip()
    priority = str(item.get("priority") or "").strip().lower()
    next_step = str(item.get("suggested_next_step") or "").strip()
    if not title or not summary or priority not in PRIORITIES or next_step not in NEXT_STEPS:
        return None
    rationale = _str_list(item.get("rationale_numbers"), cap=8)
    assumptions = _str_list(item.get("assumptions"), cap=8)
    impact = str(item.get("estimated_impact") or "").strip()
    hint = item.get("action_hint")
    cid = str(item.get("id") or "").strip() or f"card-{index}-{uuid.uuid4().hex[:8]}"
    card: dict[str, Any] = {
        "id": cid[:80],
        "title": title[:160],
        "priority": priority,
        "summary": summary[:800],
        "rationale_numbers": rationale,
        "estimated_impact": impact[:400],
        "assumptions": assumptions,
        "suggested_next_step": next_step,
    }
    if isinstance(hint, dict):
        card["action_hint"] = hint
    return card


def _str_list(raw: Any, *, cap: int) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        text = str(item).strip() if item is not None else ""
        if text:
            out.append(text[:240])
        if len(out) >= cap:
            break
    return out
