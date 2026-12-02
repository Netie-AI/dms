"""One request per arm. Model calls go to OpenVault. No provider key is stored.

Plain Claude, DeepSeek, and Qwen are OpenVault roles. The body has the question
and a compact schema map, and no model id. DB-GPT is the upstream
``chat_with_db_execute`` request, not a prompt written here. DMS flags are the
server process: flags off and flags on are two base URLs.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any

PLAIN_ARMS = ("claude", "deepseek", "qwen")
DMS_ARMS = ("dms_off", "dms_on")
ARMS = PLAIN_ARMS + ("dbgpt",) + DMS_ARMS
# Bake-off isolates the harness. The same OpenVault role is used for each arm.
HARNESS_ARMS = ("dms", "plain", "langgraph", "dsh")
BAKEOFF_SECRETS = ("OPENVAULT_URL", "OPENVAULT_API_KEY")
# Digit-1 keys of grade52.AI_FIRST_FLAGS. The flags-on server is started with these.
DMS_FLAGS_ON = (
    "DMS_AI_FIRST",
    "DMS_ASK_LADDER",
    "DMS_CLOOP_B",
    "DMS_RECONFIRM_RUN_HELD",
)
REQUIRED_SECRETS = (
    "OPENVAULT_URL",
    "OPENVAULT_API_KEY",
    "DMS_API_BASE",
    "DMS_API_BASE_FLAGS_ON",
    "DBGPT_API_BASE",
    "DMS_SQLITE_SOURCE_ROOT",
)
FLAG = "DMS_HELDOUT_VAULT"
_FORBIDDEN = frozenset(
    {"model", "provider", "served_model", "served_provider", "strict", "temperature", "api_key"}
)
_SYSTEM = (
    "Write one SQLite SELECT that answers the question. "
    "Use only tables and columns in the schema. Return the SQL only."
)
# Upstream DB-GPT Text2SQL scene. proxyllm is that project's name for the
# configured OpenAI-compatible proxy, which the operator points at OpenVault.
DBGPT_MODE = "chat_with_db_execute"
DBGPT_MODEL = "proxyllm"

# Cited box measurement. Not a score from this checkout.
PRIOR_BOX = {
    "n": 98,
    "plain_ex": "0.7350",
    "dms_flags_off_ex": "0.0710",
    "status": "not_reproduced",
}


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only for the exact string ``1``. ``true`` and a blank stay off."""
    source = os.environ if env is None else env
    return source.get(FLAG) == "1"


def missing_secrets(env: Mapping[str, str] | None = None) -> list[str]:
    """Names that are unset. Values are not returned."""
    source = os.environ if env is None else env
    return [name for name in REQUIRED_SECRETS if not str(source.get(name, "")).strip()]


def _reject(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).casefold() in _FORBIDDEN:
                raise ValueError(str(key))
            _reject(item)
    elif isinstance(value, list):
        for item in value:
            _reject(item)


def plain_body(role: str, question: str, schema: str) -> dict[str, Any]:
    """Schema map and question. Role is the OpenVault route. No model id."""
    if role not in PLAIN_ARMS:
        raise ValueError("arm")
    body: dict[str, Any] = {
        "role": role,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {
                "role": "user",
                "content": json.dumps(
                    {"schema": schema, "question": question},
                    ensure_ascii=True,
                    sort_keys=True,
                ),
            },
        ],
    }
    _reject(body)
    return body


def dbgpt_body(question: str, db_id: str) -> dict[str, Any]:
    """Upstream Text2SQL fields only. No prompt and no provider key."""
    body = {
        "chat_mode": DBGPT_MODE,
        "user_input": question,
        "select_param": db_id,
        "model_name": DBGPT_MODEL,
    }
    _reject(body)
    return body


def dms_body(question: str, space_id: str) -> dict[str, Any]:
    """Product ask. Flags are the process that serves ``space_id``, not this JSON."""
    body = {"question": question, "space_id": space_id}
    _reject(body)
    return body


def reject_route_fields(value: Any) -> None:
    """Refuse a body that names a model, provider, or key."""
    _reject(value)


def sql_from_reply(payload: Any) -> str:
    """SQL text from one completion. A fence is unwrapped. The question is not read."""
    text = _content(payload).strip()
    if text.startswith("```"):
        lines = text.splitlines()
        inner: list[str] = []
        for line in lines[1:]:
            if line.strip().startswith("```"):
                break
            inner.append(line)
        text = "\n".join(inner).strip()
    return text


def parse_reply(payload: Any) -> dict[str, str]:
    """SQL and decision from a completion. JSON keys win. Raw SQL is an answer."""
    if isinstance(payload, dict):
        direct_sql = payload.get("sql")
        direct_decision = payload.get("decision")
        sql = direct_sql.strip() if isinstance(direct_sql, str) else ""
        decision = direct_decision.strip().lower() if isinstance(direct_decision, str) else ""
        if sql or decision:
            text = sql or _content(payload)
            return {"sql": sql, "decision": decision, "text": text}
    text = sql_from_reply(payload)
    decision = ""
    sql = text
    blob = text.strip()
    if blob.startswith("{") and blob.endswith("}"):
        try:
            parsed = json.loads(blob)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            if isinstance(parsed.get("sql"), str):
                sql = parsed["sql"].strip()
            if isinstance(parsed.get("decision"), str):
                decision = parsed["decision"].strip().lower()
    return {"sql": sql, "decision": decision, "text": text}


def _content(payload: Any) -> str:
    if isinstance(payload, str):
        return payload
    if not isinstance(payload, dict):
        return ""
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            message = first.get("message")
            if isinstance(message, dict) and isinstance(message.get("content"), str):
                return message["content"]
            if isinstance(first.get("text"), str):
                return first["text"]
    for key in ("content", "sql", "text"):
        raw = payload.get(key)
        if isinstance(raw, str):
            return raw
    return ""


def cost_of(payload: Any) -> float | None:
    """OpenVault ``est_cost_usd`` when present, otherwise a usage cost. Missing stays unknown."""
    from evals.heldout.cost import est_cost_usd

    stamped = est_cost_usd(payload)
    if stamped is not None:
        return stamped
    if not isinstance(payload, dict):
        return None
    usage = payload.get("usage")
    if isinstance(usage, dict):
        for key in ("cost", "usd"):
            raw = usage.get(key)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                return float(raw)
    raw = payload.get("cost")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    return None
