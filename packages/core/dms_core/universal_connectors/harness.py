"""Model hop chain: shim -> Claude API -> Cursor shim, with provenance.

Primary is the local NAS Claude Code Sonnet shim that ``dms_core.ov_chat``
uses when no other hop is configured. Then Anthropic Messages. Then the
Cursor agent shim. No keyword fallback: every hop failing is a typed error.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

HOP_SHIM = "shim"
HOP_CLAUDE_API = "claude_api"
HOP_CURSOR_SHIM = "cursor_shim"
HOP_ORDER: tuple[str, ...] = (HOP_SHIM, HOP_CLAUDE_API, HOP_CURSOR_SHIM)

DEFAULT_SHIM_URL = "http://127.0.0.1:8091/v1/chat/completions"
DEFAULT_SHIM_MODEL = "claude"
DEFAULT_CURSOR_MODEL = "cursor-agent"
DEFAULT_CLAUDE_API_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_CLAUDE_MODEL = "claude-sonnet-4-20250514"
DEFAULT_TIMEOUT_S = 20.0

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
    url = os.environ.get("DMS_UC_SHIM_URL", DEFAULT_SHIM_URL).strip() or DEFAULT_SHIM_URL
    model = os.environ.get("DMS_UC_SHIM_MODEL", DEFAULT_SHIM_MODEL).strip() or DEFAULT_SHIM_MODEL
    return _openai_complete(url, model, prompt, hop=HOP_SHIM)


def hop_cursor_shim(prompt: str) -> str:
    url = os.environ.get("DMS_UC_CURSOR_SHIM_URL", "").strip() or (
        os.environ.get("DMS_UC_SHIM_URL", DEFAULT_SHIM_URL).strip() or DEFAULT_SHIM_URL
    )
    model = (
        os.environ.get("DMS_UC_CURSOR_MODEL", DEFAULT_CURSOR_MODEL).strip()
        or DEFAULT_CURSOR_MODEL
    )
    return _openai_complete(url, model, prompt, hop=HOP_CURSOR_SHIM)


def hop_claude_api(prompt: str) -> str:
    url = (
        os.environ.get("DMS_UC_CLAUDE_API_URL", DEFAULT_CLAUDE_API_URL).strip()
        or DEFAULT_CLAUDE_API_URL
    )
    model = (
        os.environ.get("DMS_UC_CLAUDE_MODEL", DEFAULT_CLAUDE_MODEL).strip()
        or DEFAULT_CLAUDE_MODEL
    )
    env_name = (
        os.environ.get("DMS_UC_CLAUDE_API_KEY_ENV", "ANTHROPIC_API_KEY").strip()
        or "ANTHROPIC_API_KEY"
    )
    key = os.environ.get(env_name, "").strip()
    if not key:
        raise HarnessHopError("claude_api_key_missing")
    body = json.dumps(
        {
            "model": model,
            "max_tokens": 4096,
            "messages": [{"role": "user", "content": prompt}],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "content-type": "application/json",
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
        },
    )
    raw = _http_json(req, hop=HOP_CLAUDE_API)
    text = _anthropic_text(raw)
    if not text:
        raise HarnessHopError("claude_api_empty")
    return text


def _openai_complete(url: str, model: str, prompt: str, *, hop: str) -> str:
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 4096,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"content-type": "application/json"},
    )
    raw = _http_json(req, hop=hop)
    text = _openai_text(raw)
    if not text:
        raise HarnessHopError(f"{hop}_empty")
    return text


def _http_json(req: urllib.request.Request, *, hop: str) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(req, timeout=DEFAULT_TIMEOUT_S) as resp:
            blob = resp.read()
    except urllib.error.HTTPError as exc:
        raise HarnessHopError(f"{hop}_http_{exc.code}") from None
    except urllib.error.URLError:
        raise HarnessHopError(f"{hop}_unreachable") from None
    except TimeoutError:
        raise HarnessHopError(f"{hop}_timeout") from None
    try:
        data = json.loads(blob.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HarnessHopError(f"{hop}_unreadable") from None
    if not isinstance(data, dict):
        raise HarnessHopError(f"{hop}_unreadable")
    return data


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


def _anthropic_text(payload: Mapping[str, Any]) -> str:
    content = payload.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, Mapping) and item.get("type") in {None, "text"}:
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts).strip()
    return ""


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
