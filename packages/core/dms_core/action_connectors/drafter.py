"""Pure-AI payload drafter. Reuses ``dms_core.ov_chat.post_chat``.

The model writes the payload. DMS supplies the connector input schema, the
natural-language request, and caller-supplied evidence rows, then validates
the object against that schema. No per-connector templates.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from dms_core.action_connectors.schema import (
    ConnectorManifest,
    SchemaError,
    compute_total_amount,
    validate_instance,
)

CompleteFn = Callable[[str, str], str]


class DraftError(ValueError):
    """The model did not return a payload that matches the input schema."""


_SYSTEM = (
    "You draft a JSON object for a governed action connector. "
    "Match the <input_schema> exactly. Use only facts from <request> and "
    "<evidence_rows>. Do not invent identifiers or amounts that are not in "
    "those tags. Reply with a JSON object only."
)


def draft_payload(
    *,
    request: str,
    evidence_rows: Sequence[Mapping[str, Any]] | None,
    manifest: ConnectorManifest,
    complete: CompleteFn | None = None,
) -> dict[str, Any]:
    """Call the existing LLM path and strictly validate the result."""
    user = _user_prompt(request, evidence_rows, manifest)
    fn = complete or default_complete
    try:
        raw = fn(_SYSTEM, user)
    except DraftError:
        raise
    except Exception as exc:
        raise DraftError("draft_model_unavailable") from exc
    payload = parse_json_object(raw)
    try:
        validate_instance(payload, manifest.input_schema)
    except SchemaError as exc:
        raise DraftError(f"draft_schema:{exc}") from exc
    return payload


def default_complete(system: str, user: str) -> str:
    """NAS CLI shim / direct hops via ``post_chat``; OpenVault when direct is off.

    Does not invent an API key and does not require ``OPENVAULT_URL`` when
    ``DMS_LLM_DIRECT=1`` is on a demo tenant (existing ov_chat behaviour).
    """
    from dms_core.ov_chat import (
        Egress,
        OvCallError,
        Sends,
        direct_enabled,
        post_chat,
        reply_content,
    )

    try:
        reply = post_chat(
            {
                "role": "reason",
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            },
            egress=Egress(
                role="reason",
                sends=frozenset({Sends.QUESTION, Sends.ROWS}),
                local=direct_enabled(),
            ),
        )
    except OvCallError as exc:
        raise DraftError(exc.code) from exc
    content = reply_content(reply)
    if isinstance(content, dict):
        return json.dumps(content)
    if isinstance(content, str) and content.strip():
        return content
    raise DraftError("draft_unreadable")


def parse_json_object(text: str) -> dict[str, Any]:
    raw = text.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[-1]
        if raw.endswith("```"):
            raw = raw[: raw.rfind("```")]
        raw = raw.strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start < 0 or end <= start:
            raise DraftError("draft_not_json") from None
        try:
            data = json.loads(raw[start : end + 1])
        except json.JSONDecodeError as exc:
            raise DraftError("draft_not_json") from exc
    if not isinstance(data, dict):
        raise DraftError("draft_not_object")
    return data


def payload_total(payload: Mapping[str, Any]) -> float | None:
    return compute_total_amount(payload)


def _user_prompt(
    request: str,
    evidence_rows: Sequence[Mapping[str, Any]] | None,
    manifest: ConnectorManifest,
) -> str:
    rows = list(evidence_rows or [])
    clipped: list[Mapping[str, Any]] = []
    for row in rows[:50]:
        if isinstance(row, Mapping):
            clipped.append(dict(list(row.items())[:32]))
    schema_text = json.dumps(manifest.input_schema, sort_keys=True)
    rows_text = json.dumps(clipped, sort_keys=True, default=str)
    return (
        f"<connector_id>{manifest.connector_id}</connector_id>\n"
        f"<input_schema>{schema_text}</input_schema>\n"
        f"<evidence_rows>{rows_text}</evidence_rows>\n"
        f"<request>{request}</request>"
    )
