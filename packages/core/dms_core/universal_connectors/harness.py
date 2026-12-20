"""Model hop chain: shim -> Claude API -> Cursor shim, with provenance.

Primary is the local NAS Claude Code Sonnet shim that ``dms_core.ov_chat``
uses when no other hop is configured. Then OpenVault Claude (Sonnet). Then
the Cursor agent shim. Every hop calls ``post_chat``. No keyword fallback:
every hop failing is a typed error.
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from dms_core.ov_chat import (
    DEFAULT_SHIM_BASE,
    Egress,
    OvCallError,
    Sends,
    post_chat,
)

HOP_SHIM = "shim"
HOP_CLAUDE_API = "claude_api"
HOP_CURSOR_SHIM = "cursor_shim"
HOP_ORDER: tuple[str, ...] = (HOP_SHIM, HOP_CLAUDE_API, HOP_CURSOR_SHIM)

DEFAULT_SHIM_MODEL = "claude"
DEFAULT_CURSOR_MODEL = "cursor-agent"
DEFAULT_CLAUDE_MODEL = "claude-sonnet-4-20250514"
ROLE = "ontology"
_SENDS = frozenset({Sends.SCHEMA, Sends.SAMPLES})

HopFn = Callable[[str], str]


class HarnessError(ValueError):
    def __init__(self, code: str, hops_attempted: Sequence[str] | None = None) -> None:
        self.code = code
        self.hops_attempted = list(hops_attempted or [])
        super().__init__(code)


class HarnessHopError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass
class Provenance:
    provider: str
    model: str
    hop: str
    fallback_used: bool
    prompt_sha256: str
    response_sha256: str
    latency_ms: int
    hops_attempted: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return dict(asdict(self))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def complete(
    prompt: str,
    *,
    hop_fns: Mapping[str, HopFn] | None = None,
    hop_order: Sequence[str] | None = None,
) -> tuple[str, Provenance]:
    """Run hops in order. First success wins. All failures -> ``all_hops_failed``."""
    order = list(hop_order or HOP_ORDER)
    fns = dict(hop_fns or default_hop_fns())
    prompt_hash = sha256_text(prompt)
    attempted: list[str] = []
    for index, hop in enumerate(order):
        fn = fns.get(hop)
        attempted.append(hop)
        if fn is None:
            continue
        started = time.perf_counter()
        try:
            text = fn(prompt)
        except HarnessHopError:
            continue
        except Exception:
            continue
        if not isinstance(text, str) or not text.strip():
            continue
        latency_ms = int((time.perf_counter() - started) * 1000)
        provider, model = _identity(hop)
        return text, Provenance(
            provider=provider,
            model=model,
            hop=hop,
            fallback_used=index > 0,
            prompt_sha256=prompt_hash,
            response_sha256=sha256_text(text),
            latency_ms=latency_ms,
            hops_attempted=attempted,
        )
    raise HarnessError("all_hops_failed", hops_attempted=attempted) from None


def default_hop_fns() -> dict[str, HopFn]:
    return {
        HOP_SHIM: hop_shim,
        HOP_CLAUDE_API: hop_claude_api,
        HOP_CURSOR_SHIM: hop_cursor_shim,
    }


def hop_shim(prompt: str) -> str:
    model = os.environ.get("DMS_UC_SHIM_MODEL", DEFAULT_SHIM_MODEL).strip() or DEFAULT_SHIM_MODEL
    return _via_post_chat(prompt, model=model, url=_shim_url(), local=True)


def hop_cursor_shim(prompt: str) -> str:
    model = (
        os.environ.get("DMS_UC_CURSOR_MODEL", DEFAULT_CURSOR_MODEL).strip()
        or DEFAULT_CURSOR_MODEL
    )
    url = os.environ.get("DMS_UC_CURSOR_SHIM_URL", "").strip() or _shim_url()
    return _via_post_chat(prompt, model=model, url=url, local=True)


def hop_claude_api(prompt: str) -> str:
    model = (
        os.environ.get("DMS_UC_CLAUDE_MODEL", DEFAULT_CLAUDE_MODEL).strip()
        or DEFAULT_CLAUDE_MODEL
    )
    return _via_post_chat(prompt, model=model, url="", local=False)


def _shim_url() -> str:
    raw = os.environ.get("DMS_UC_SHIM_URL", "").strip()
    if raw:
        return raw
    return DEFAULT_SHIM_BASE.rstrip("/") + "/chat/completions"


def _via_post_chat(prompt: str, *, model: str, url: str, local: bool) -> str:
    body: dict[str, Any] = {
        "role": ROLE,
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 4096,
    }
    try:
        reply = post_chat(
            body,
            egress=Egress(role=ROLE, sends=_SENDS, local=local),
            url=url or None,
            auth=not local,
            default_wait_s=20.0,
            upstream_s=20.0,
        )
    except OvCallError as exc:
        raise HarnessHopError(exc.code) from exc
    text = _openai_text(reply) if isinstance(reply, Mapping) else ""
    if not text:
        raise HarnessHopError("hop_empty")
    return text


def _openai_text(payload: Mapping[str, Any]) -> str:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        content = payload.get("content")
        return content.strip() if isinstance(content, str) else ""
    first = choices[0] if isinstance(choices[0], dict) else {}
    message = first.get("message") if isinstance(first.get("message"), dict) else first
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    return content.strip() if isinstance(content, str) else ""


def _identity(hop: str) -> tuple[str, str]:
    if hop == HOP_SHIM:
        model = os.environ.get("DMS_UC_SHIM_MODEL", DEFAULT_SHIM_MODEL) or DEFAULT_SHIM_MODEL
        return "claude-code", model
    if hop == HOP_CLAUDE_API:
        model = os.environ.get("DMS_UC_CLAUDE_MODEL", DEFAULT_CLAUDE_MODEL)
        return "anthropic", model or DEFAULT_CLAUDE_MODEL
    if hop == HOP_CURSOR_SHIM:
        model = os.environ.get("DMS_UC_CURSOR_MODEL", DEFAULT_CURSOR_MODEL)
        return "cursor-agent", model or DEFAULT_CURSOR_MODEL
    return hop, hop
