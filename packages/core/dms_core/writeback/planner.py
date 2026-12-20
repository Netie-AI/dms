"""Pure-AI action drafter. Structural validation only; never executes."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from dms_core.writeback.models import (
    HOPS,
    Operation,
    OperationKind,
    Provenance,
    TargetSchema,
    WritebackError,
    canonical_dumps,
    sha256_hex,
)

HopFn = Callable[[str], str]

_SYSTEM = (
    "You draft a governed write-back action for a data steward. "
    "Read the target schema and the user's request. "
    "Reply with one JSON object only, with keys operations and reason. "
    "operations is an array of objects {kind, selector, changes}. "
    "kind is insert, update, delete, or upsert. "
    "selector and changes use only column names from the schema. "
    "Do not invent columns. If you cannot draft a valid action, "
    'reply {"operations":[],"reason":"cannot_draft"}.'
)


@dataclass(frozen=True)
class Hop:
    hop: str
    provider: str
    model: str
    call: HopFn

    def __post_init__(self) -> None:
        if self.hop not in HOPS:
            raise WritebackError("provenance_hop_invalid", 422)


def default_hops() -> list[Hop]:
    """NAS Claude Code shim, then Claude API, then Cursor shim."""
    return [
        Hop("shim", "claude-code", "sonnet", _call_shim),
        Hop("claude_api", "anthropic", "claude-sonnet", _call_claude_api),
        Hop("cursor_shim", "cursor-agent", "cursor-agent", _call_cursor_shim),
    ]


def draft_from_plain(
    text: str,
    schema: TargetSchema,
    *,
    hops: Sequence[Hop] | None = None,
    include_samples: bool = False,
    samples: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[Operation], str, Provenance]:
    """Map plain language to operations via the model. Never executes them."""
    prompt = _prompt(text, schema, include_samples=include_samples, samples=samples)
    prompt_sha = sha256_hex(prompt)
    chain = list(hops) if hops is not None else default_hops()
    if not chain:
        raise WritebackError("harness_failed", 503)
    last_code = "harness_failed"
    for index, hop in enumerate(chain):
        started = time.monotonic()
        try:
            raw = hop.call(prompt)
        except WritebackError as exc:
            last_code = exc.code
            continue
        except Exception:
            last_code = "harness_hop_failed"
            continue
        latency_ms = (time.monotonic() - started) * 1000.0
        provenance = Provenance(
            provider=hop.provider,
            model=hop.model,
            hop=hop.hop,
            fallback_used=index > 0,
            prompt_sha256=prompt_sha,
            response_sha256=sha256_hex(raw if isinstance(raw, str) else canonical_dumps(raw)),
            latency_ms=round(latency_ms, 3),
        )
        operations, reason = parse_and_validate(raw, schema)
        return operations, reason, provenance
    raise WritebackError(last_code, 503)


def parse_and_validate(
    raw: str | Mapping[str, Any], schema: TargetSchema
) -> tuple[list[Operation], str]:
    payload = _parse_json_object(raw)
    ops_raw = payload.get("operations")
    if not isinstance(ops_raw, list) or not ops_raw:
        raise WritebackError("planner_output_invalid", 422)
    reason = str(payload.get("reason") or "").strip()
    operations = [Operation.from_dict(item) for item in ops_raw]
    for op in operations:
        validate_operation(op, schema)
    return operations, reason


def validate_operation(op: Operation, schema: TargetSchema) -> None:
    names = schema.column_names
    for field_map, label in ((op.selector, "selector"), (op.changes, "changes")):
        extra = set(field_map) - names
        if extra:
            raise WritebackError("planner_output_invalid", 422)
        for col_name, value in field_map.items():
            col = schema.column(col_name)
            if col is None:
                raise WritebackError("planner_output_invalid", 422)
            if not _type_ok(col.type, value):
                raise WritebackError("planner_output_invalid", 422)
            del label
    if op.kind is OperationKind.DELETE:
        if not op.selector:
            raise WritebackError("planner_output_invalid", 422)
        return
    if op.kind is OperationKind.INSERT:
        if not op.changes:
            raise WritebackError("planner_output_invalid", 422)
        return
    if not op.selector or not op.changes:
        raise WritebackError("planner_output_invalid", 422)


def _type_ok(declared: str, value: Any) -> bool:
    if value is None:
        return True
    kind = declared.lower()
    if kind in {"int", "integer"}:
        return isinstance(value, int) and not isinstance(value, bool)
    if kind in {"number"}:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind in {"bool", "boolean"}:
        return isinstance(value, bool)
    return isinstance(value, str)


def _prompt(
    text: str,
    schema: TargetSchema,
    *,
    include_samples: bool,
    samples: Sequence[Mapping[str, Any]] | None,
) -> str:
    schema_xml = canonical_dumps(schema.to_dict())
    parts = [
        _SYSTEM,
        f"<schema>{schema_xml}</schema>",
    ]
    if include_samples and samples:
        masked = [_mask_row(row) for row in samples]
        parts.append(f"<samples>{canonical_dumps(masked)}</samples>")
    parts.append(f"<question>{text}</question>")
    return "\n".join(parts)


def _mask_row(row: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in row.items():
        if isinstance(value, str):
            out[key] = "***"
        else:
            out[key] = value
    return out


def _parse_json_object(raw: str | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    text = str(raw).strip()
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            return value
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            value = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            raise WritebackError("planner_output_invalid", 422) from None
        if isinstance(value, dict):
            return value
    raise WritebackError("planner_output_invalid", 422)


def _chat_url(base: str) -> str:
    return base.rstrip("/") + "/chat/completions"


def _openai_content(model: str, prompt: str, url: str) -> str:
    import httpx

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 4096,
    }
    try:
        response = httpx.post(url, json=payload, timeout=30.0)
    except httpx.HTTPError:
        raise WritebackError("harness_hop_failed", 503) from None
    if response.status_code >= 400:
        raise WritebackError("harness_hop_failed", 503)
    try:
        data = response.json()
    except ValueError:
        raise WritebackError("harness_hop_failed", 503) from None
    from dms_core.ov_chat import reply_content

    content = reply_content(data)
    if isinstance(content, dict):
        return canonical_dumps(content)
    text = str(content or "").strip()
    if not text:
        raise WritebackError("harness_hop_failed", 503)
    return text


def _call_shim(prompt: str) -> str:
    from dms_core.ov_chat import DEFAULT_SHIM_BASE

    return _openai_content("claude", prompt, _chat_url(DEFAULT_SHIM_BASE))


def _call_cursor_shim(prompt: str) -> str:
    from dms_core.ov_chat import DEFAULT_SHIM_BASE

    return _openai_content("cursor-agent", prompt, _chat_url(DEFAULT_SHIM_BASE))


def _call_claude_api(prompt: str) -> str:
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        raise WritebackError("harness_hop_failed", 503)
    import httpx

    model = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5").strip() or "claude-sonnet-4-5"
    headers = {
        "x-api-key": key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    payload = {
        "model": model,
        "max_tokens": 4096,
        "messages": [{"role": "user", "content": prompt}],
    }
    try:
        response = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers=headers,
            json=payload,
            timeout=30.0,
        )
    except httpx.HTTPError:
        raise WritebackError("harness_hop_failed", 503) from None
    if response.status_code >= 400:
        raise WritebackError("harness_hop_failed", 503)
    try:
        data = response.json()
    except ValueError:
        raise WritebackError("harness_hop_failed", 503) from None
    blocks = data.get("content") if isinstance(data, dict) else None
    if not isinstance(blocks, list) or not blocks:
        raise WritebackError("harness_hop_failed", 503)
    first = blocks[0] if isinstance(blocks[0], dict) else {}
    text = str(first.get("text") or "").strip()
    if not text:
        raise WritebackError("harness_hop_failed", 503)
    return text
