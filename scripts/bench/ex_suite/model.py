"""Pluggable OpenAI-compatible or Anthropic-compatible chat endpoint.

The key lives in the env named by ``DMS_BENCH_MODEL_KEY_ENV``. This module
reads that value for the request header and never returns it, logs it, or
writes it. The name of the env may appear; the value must not.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

KINDS = ("openai", "anthropic")
KEY_ENV_NAME = "DMS_BENCH_MODEL_KEY_ENV"
URL_ENV = "DMS_BENCH_MODEL_URL"
KIND_ENV = "DMS_BENCH_MODEL_KIND"
MODEL_ENV = "DMS_BENCH_MODEL"
_ANTHROPIC_VERSION = "2023-06-01"
_SECRET_NAME_MARKS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "AUTHORIZATION")
# These hold names or URLs, not the secret itself.
_NOT_SECRET_ENV = frozenset({KEY_ENV_NAME, URL_ENV, KIND_ENV, MODEL_ENV})
_SYSTEM = (
    "Write one SQLite SELECT that answers the question. "
    "Use only tables and columns in the schema. Return the SQL only."
)


class ModelConfigError(ValueError):
    """A short code. Never includes a secret value."""


@dataclass(frozen=True)
class Endpoint:
    url: str
    kind: str
    key_env: str
    model: str


def _secret_env_names(env: Mapping[str, str]) -> tuple[str, ...]:
    names: list[str] = []
    extra = str(env.get(KEY_ENV_NAME, "")).strip()
    if extra:
        names.append(extra)
    for name in env:
        if name in _NOT_SECRET_ENV:
            continue
        upper = name.upper()
        if any(mark in upper for mark in _SECRET_NAME_MARKS):
            names.append(name)
    return tuple(dict.fromkeys(names))


def secret_values(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Values that must never be printed. Names are not returned here."""
    source = os.environ if env is None else env
    out: list[str] = []
    for name in _secret_env_names(source):
        raw = str(source.get(name, "")).strip()
        if len(raw) >= 8:
            out.append(raw)
    return tuple(dict.fromkeys(out))


def redact(text: str, env: Mapping[str, str] | None = None) -> str:
    """Replace secret values. Names of env vars stay."""
    cleaned = text
    for value in secret_values(env):
        if value and value in cleaned:
            cleaned = cleaned.replace(value, "[redacted]")
    return cleaned


def load_endpoint(env: Mapping[str, str] | None = None) -> Endpoint:
    source = os.environ if env is None else env
    url = str(source.get(URL_ENV, "")).strip()
    kind = str(source.get(KIND_ENV, "")).strip().casefold()
    key_env = str(source.get(KEY_ENV_NAME, "")).strip()
    model = str(source.get(MODEL_ENV, "")).strip()
    if not url:
        raise ModelConfigError("model_url")
    if kind not in KINDS:
        raise ModelConfigError("model_kind")
    if not key_env:
        raise ModelConfigError("model_key_env")
    if key_env != key_env.replace(" ", "") or "/" in key_env or "\\" in key_env:
        raise ModelConfigError("model_key_env")
    if not model:
        raise ModelConfigError("model_id")
    key = str(source.get(key_env, "")).strip()
    if not key:
        raise ModelConfigError("model_key_missing")
    return Endpoint(url=url, kind=kind, key_env=key_env, model=model)


def _key(endpoint: Endpoint, env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    return str(source.get(endpoint.key_env, "")).strip()


def chat_url(base: str, kind: str) -> str:
    root = base.rstrip("/")
    if kind == "anthropic":
        if root.endswith("/v1/messages"):
            return root
        if root.endswith("/v1"):
            return root + "/messages"
        return root + "/v1/messages"
    if root.endswith("/chat/completions"):
        return root
    if root.endswith("/v1"):
        return root + "/chat/completions"
    return root + "/v1/chat/completions"


def user_prompt(question: str, schema_text: str) -> str:
    return json.dumps(
        {"schema": schema_text, "question": question},
        ensure_ascii=True,
        sort_keys=True,
    )


def openai_body(question: str, schema_text: str, model: str) -> dict[str, Any]:
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": user_prompt(question, schema_text)},
        ],
    }


def anthropic_body(question: str, schema_text: str, model: str) -> dict[str, Any]:
    return {
        "model": model,
        "max_tokens": 1024,
        "system": _SYSTEM,
        "messages": [{"role": "user", "content": user_prompt(question, schema_text)}],
    }


def request_body(endpoint: Endpoint, question: str, schema_text: str) -> dict[str, Any]:
    if endpoint.kind == "anthropic":
        return anthropic_body(question, schema_text, endpoint.model)
    return openai_body(question, schema_text, endpoint.model)


def request_headers(endpoint: Endpoint, env: Mapping[str, str] | None = None) -> dict[str, str]:
    key = _key(endpoint, env)
    if endpoint.kind == "anthropic":
        return {
            "Content-Type": "application/json",
            "x-api-key": key,
            "anthropic-version": _ANTHROPIC_VERSION,
        }
    return {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + key,
    }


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
    content = payload.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
            elif isinstance(item, str):
                parts.append(item)
        if parts:
            return "\n".join(parts)
    for key in ("sql", "text"):
        raw = payload.get(key)
        if isinstance(raw, str):
            return raw
    return ""


def sql_from_reply(payload: Any) -> str:
    """SQL text from an OpenAI or Anthropic completion. A fence is unwrapped."""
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


def _int_field(raw: Any) -> int | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    if raw != raw:
        return None
    return int(raw)


def _cost_field(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    if raw != raw:
        return None
    return float(raw)


def usage_of(payload: Any, envelope: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Token and cost numbers already on the reply. Absent stays null."""
    usage: Mapping[str, Any] | None = None
    if isinstance(payload, Mapping) and isinstance(payload.get("usage"), Mapping):
        usage = payload["usage"]
    prompt = None
    completion = None
    cost = None
    if usage is not None:
        prompt = _int_field(usage.get("prompt_tokens"))
        if prompt is None:
            prompt = _int_field(usage.get("input_tokens"))
        completion = _int_field(usage.get("completion_tokens"))
        if completion is None:
            completion = _int_field(usage.get("output_tokens"))
        for key in ("cost", "total_cost", "usd", "cost_usd"):
            cost = _cost_field(usage.get(key))
            if cost is not None:
                break
    if cost is None and isinstance(payload, Mapping):
        cost = _cost_field(payload.get("cost_usd"))
    if cost is None and isinstance(envelope, Mapping):
        cost = _cost_field(envelope.get("cost_usd"))
        env_usage = envelope.get("usage")
        if cost is None and isinstance(env_usage, Mapping):
            for key in ("cost", "total_cost", "usd", "cost_usd"):
                cost = _cost_field(env_usage.get(key))
                if cost is not None:
                    break
            if prompt is None:
                prompt = _int_field(env_usage.get("prompt_tokens")) or _int_field(
                    env_usage.get("input_tokens")
                )
            if completion is None:
                completion = _int_field(env_usage.get("completion_tokens")) or _int_field(
                    env_usage.get("output_tokens")
                )
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "cost_usd": cost,
    }


def post_json(
    url: str, body: dict[str, Any], headers: dict[str, str]
) -> tuple[int, Any]:
    """POST JSON. Error bodies are parsed when they are JSON. Keys are not logged."""
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=None) as response:
            raw = response.read()
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = int(exc.code)
    except urllib.error.URLError:
        return 0, {"error": "transport"}
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return status, {"error": "not_json"}
    return status, parsed
