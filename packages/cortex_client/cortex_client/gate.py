"""Compliance / F5 gate — HTTP call-through to Cortex only.

F5 lives at POST /dms/tasks/choose (not on contract 1.1 allowlist). Choose records
the task event and returns Cortex's verdict in one call. The older gate/check route
expects an event that already exists, so a mutation's random event id was unknown to
it, and gate/check accepted that id as a pass without recording anything.

GATE-CARRY-01: the event says what the request was about. ``filled_template`` is
the caller's explicit ``filled_template`` plus every other metadata key the caller
passed (the question or text, the Space or scope, the MCP tool, the resource, SQL),
so F5 records the request, not only its task id. See ``carry_template``.

Cortex F5 holds no rule for any read task (``packs/dms/compliance/dms_rules_v1.yaml``
covers send_quote, schedule_pickup and send_outbound only). A read's or an ask's
gate call is therefore an audited pass, not a policy check, until founder
decision F21 says what F5 should refuse on a read.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

import httpx

#: Routing, not content. ``task_id`` picks the Cortex task; ``filled_template``
#: is merged on its own terms. Neither is copied into the template as a key.
_ROUTING_KEYS = frozenset({"task_id", "filled_template"})

#: Keys Cortex F5 reads to decide a verdict: ``evaluate_template`` and
#: ``check_task`` in ``packs/dms/tasks/gate.py`` (doc_type, value_myr,
#: human_acknowledged, verdict, force_pass) and the three rules in
#: ``dms_rules_v1.yaml`` (task_action, quote_total_myr, pickup_address,
#: customer_verified). Only an explicit ``filled_template`` may set them, so a
#: carried key can never turn a pass into a refusal or the reverse.
_VERDICT_KEYS = frozenset(
    {
        "doc_type",
        "task_action",
        "quote_total_myr",
        "pickup_address",
        "customer_verified",
        "value_myr",
        "human_acknowledged",
        "verdict",
        "force_pass",
    }
)

#: A key whose lower-cased name contains one of these is dropped at any depth.
#: Dropped, not redacted: the key and its value never leave DMS.
_SECRET_PARTS = (
    "token",
    "secret",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "bearer",
    "credential",
    "private_key",
)

_MAX_STR = 4000  # characters per string value
_MAX_KEYS = 32  # carried keys per mapping
_MAX_ITEMS = 32  # items per list
_MAX_DEPTH = 3  # nested containers below a carried key; deeper is stringified
_MAX_CHARS = 16_000  # string characters carried per gate call, all keys together


@dataclass(frozen=True)
class ComplianceDecision:
    allowed: bool
    reason: str
    action: str
    event_id: str | None = None


def is_secret_key(name: object) -> bool:
    """True when a metadata key names a secret, so it must not leave DMS.

    Substrings (case-insensitive): token, secret, password, passwd, api_key,
    apikey, authorization, cookie, bearer, credential, private_key.

    Plain ``key`` matches the whole name or a suffix: ``key``, ``*_key``,
    ``*-key`` and camelCase ``*Key`` (signing_key, x-api-key, accessKey). A name
    that ends in key names a key. ``key`` as a prefix or infix (key_id, keys,
    keyword, monkey) names something about a key, or nothing to do with one, and
    is carried. ``primary_key`` is dropped as a false positive; that is the safe
    side of the line.
    """
    raw = str(name)
    low = raw.lower()
    if any(part in low for part in _SECRET_PARTS):
        return True
    if low == "key" or low.endswith(("_key", "-key")):
        return True
    return len(raw) > 3 and raw.endswith("Key") and raw[-4].islower()


class _Budget:
    def __init__(self) -> None:
        self.chars = _MAX_CHARS


def _clip(text: str, budget: _Budget) -> str:
    limit = max(0, min(_MAX_STR, budget.chars))
    if len(text) <= limit:
        budget.chars -= len(text)
        return text
    budget.chars -= limit
    return f"{text[:limit]}...[truncated {len(text) - limit} of {len(text)} chars]"


def _bounded(value: Any, budget: _Budget, depth: int) -> Any:
    """A JSON-safe, size-bounded copy of one carried value."""
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        return _clip(value, budget)
    if isinstance(value, bytes | bytearray | memoryview):
        return f"<{len(bytes(value))} bytes>"
    if isinstance(value, dict | list | tuple | set | frozenset) and depth >= _MAX_DEPTH:
        try:
            flat = json.dumps(value, default=str, sort_keys=True)
        except (TypeError, ValueError):
            flat = str(value)
        return _clip(flat, budget)
    if isinstance(value, dict):
        return _bounded_mapping(value, budget, depth + 1, skip=frozenset())
    if isinstance(value, list | tuple | set | frozenset):
        items = sorted(value, key=str) if isinstance(value, set | frozenset) else list(value)
        out = [_bounded(item, budget, depth + 1) for item in items[:_MAX_ITEMS]]
        if len(items) > _MAX_ITEMS:
            out.append(f"[+{len(items) - _MAX_ITEMS} more]")
        return out
    return _clip(str(value), budget)


def _bounded_mapping(
    mapping: dict[Any, Any], budget: _Budget, depth: int, *, skip: frozenset[str]
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    kept = 0
    dropped = 0
    for raw_key, value in mapping.items():
        key = str(raw_key)
        if key in skip or is_secret_key(key):
            continue
        if kept >= _MAX_KEYS:
            dropped += 1
            continue
        out[_clip(key, budget) if len(key) > 200 else key] = _bounded(value, budget, depth)
        kept += 1
    if dropped:
        out["__more_keys__"] = dropped
    return out


def _drop_secrets(value: Any) -> Any:
    """Remove secret-like keys at any depth. Every other value is untouched."""
    if isinstance(value, dict):
        return {k: _drop_secrets(v) for k, v in value.items() if not is_secret_key(k)}
    if isinstance(value, list):
        return [_drop_secrets(v) for v in value]
    return value


def carry_template(meta: dict[str, Any], resource: str | None) -> dict[str, Any]:
    """The ``filled_template`` F5 records for this call.

    1. The caller's explicit ``filled_template``, values as given (secret-like
       keys removed). Existing callers that set it get the same keys and bytes.
    2. ``resource``, unless the template already set one (unchanged rule).
    3. Every other metadata key, bounded, unless the template already set it
       (the caller's template wins a collision). Never carried: ``task_id`` and
       ``filled_template`` (routing), the keys Cortex F5 reads to decide a
       verdict (``_VERDICT_KEYS``), and secret-like keys (``is_secret_key``).
    """
    explicit = meta.get("filled_template")
    filled: dict[str, Any] = _drop_secrets(dict(explicit)) if isinstance(explicit, dict) else {}
    if resource:
        filled.setdefault("resource", resource)
    loose = {k: v for k, v in meta.items() if str(k) not in filled}
    filled.update(_bounded_mapping(loose, _Budget(), 0, skip=_ROUTING_KEYS | _VERDICT_KEYS))
    return filled


def compliance_gate(
    *,
    action: str,
    actor: str | None = None,
    resource: str | None = None,
    metadata: dict[str, Any] | None = None,
    client: Any | None = None,
) -> ComplianceDecision:
    """Call through to Cortex F5. DMS must not evaluate allow/deny locally."""
    meta = metadata or {}
    if client is None:
        return ComplianceDecision(
            allowed=False,
            reason="gate_unavailable",
            action=action,
        )

    base = getattr(client, "base_url", None)
    if not base:
        return ComplianceDecision(allowed=False, reason="gate_unavailable", action=action)

    task_id = str(meta.get("task_id") or action)
    filled = carry_template(meta, resource)
    payload = {
        "task_id": task_id,
        "filled_template": filled,
        "actor": actor or "user",
        # Choose defaults to accepted=true, which records a suggestion acceptance.
        # A mutation is not a suggestion, so only the event and the verdict are wanted.
        "accepted": False,
    }
    headers: dict[str, str] = {}
    key = getattr(client, "api_key", None)
    if key:
        headers["X-API-Key"] = str(key)
    try:
        with httpx.Client(base_url=str(base).rstrip("/"), timeout=10.0) as http:
            r = http.post(
                "/dms/tasks/choose",
                json=payload,
                headers=headers or None,
            )
    except httpx.HTTPError:
        return ComplianceDecision(allowed=False, reason="gate_unavailable", action=action)

    if r.status_code >= 500:
        return ComplianceDecision(allowed=False, reason="gate_unavailable", action=action)
    if r.status_code == 404:
        # Task catalog miss — fail closed for mutations; chat.ask may soft-fallback
        return ComplianceDecision(allowed=False, reason="gate_task_unknown", action=action)
    if r.status_code >= 400:
        return ComplianceDecision(allowed=False, reason="gate_refused", action=action)

    body: dict[str, Any] = r.json() if r.content else {}
    # Choose wraps the verdict; a bare {"status", "executable"} body is read as-is.
    verdict = body.get("verdict")
    if not isinstance(verdict, dict):
        verdict = body
    status = str(verdict.get("status") or "").lower()
    executable = verdict.get("executable")
    allowed = executable is True or status in {"ok", "allowed", "pass", "passed"}
    reason = status or ("allowed" if allowed else "denied")
    return ComplianceDecision(
        allowed=allowed,
        reason=reason,
        action=action,
        event_id=body.get("event_id") or verdict.get("event_id"),
    )
