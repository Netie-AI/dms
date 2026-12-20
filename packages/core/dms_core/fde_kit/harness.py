"""Pure-AI hops: NAS Claude Code shim, then Claude API, then Cursor shim.

Every result records provider provenance. If every hop fails, a typed error
is raised. There is no keyword fallback.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from dms_core.fde_kit.stages import FdeKitError, sha256_hex

HOP_SHIM = "shim"
HOP_CLAUDE_API = "claude_api"
HOP_CURSOR = "cursor_shim"
HOP_ORDER = (HOP_SHIM, HOP_CLAUDE_API, HOP_CURSOR)

HopCall = Callable[[str], str]


class HarnessExhausted(FdeKitError):
    """Every configured hop failed. Never interpret the prompt in code."""

    def __init__(self, code: str = "harness_exhausted") -> None:
        super().__init__(code)


class HarnessHopError(RuntimeError):
    def __init__(self, code: str = "harness_hop_failed") -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Hop:
    name: str
    provider: str
    model: str
    call: HopCall


@dataclass(frozen=True)
class Provenance:
    provider: str
    model: str
    hop: str
    fallback_used: bool
    prompt_sha256: str
    response_sha256: str
    latency_ms: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "hop": self.hop,
            "fallback_used": self.fallback_used,
            "prompt_sha256": self.prompt_sha256,
            "response_sha256": self.response_sha256,
            "latency_ms": self.latency_ms,
        }


@dataclass
class HarnessResult:
    text: str
    data: Any
    provenance: Provenance


def prompt_for(task: str, payload: dict[str, Any]) -> str:
    """Stable prompt: task and sorted context. Return one JSON object."""
    context = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return (
        "Return one JSON object and nothing else.\n"
        f"<task>{task}</task>\n"
        f"<context>{context}</context>\n"
    )


def parse_json_object(text: str) -> Any:
    raw = text.strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HarnessHopError("harness_unparseable") from exc
    return data


class Harness:
    """Try hops in order. First parsed JSON object wins."""

    def __init__(
        self,
        hops: list[Hop] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.hops = hops if hops is not None else live_hops()
        self.clock = clock

    def complete(self, prompt: str, *, task: str) -> HarnessResult:
        prompt_digest = sha256_hex(prompt.encode())
        errors: list[str] = []
        for index, hop in enumerate(self.hops):
            started = self.clock()
            try:
                text = hop.call(prompt)
                data = parse_json_object(text)
            except Exception:
                errors.append(hop.name)
                continue
            latency_ms = int((self.clock() - started) * 1000)
            provenance = Provenance(
                provider=hop.provider,
                model=hop.model,
                hop=hop.name,
                fallback_used=index > 0 or bool(errors),
                prompt_sha256=prompt_digest,
                response_sha256=sha256_hex(text.encode()),
                latency_ms=latency_ms,
            )
            return HarnessResult(text=text, data=data, provenance=provenance)
        raise HarnessExhausted("harness_exhausted")


class FakeHarness(Harness):
    """Offline harness. Replies are keyed by task. Hops can be scripted to fail."""

    def __init__(
        self,
        replies: dict[str, Any],
        *,
        fail_hops: tuple[str, ...] = (),
        latency_ms: int = 0,
    ) -> None:
        self.replies = replies
        self.fail_hops = frozenset(fail_hops)
        self._latency_ms = latency_ms
        hops = [
            Hop(HOP_SHIM, "claude-code", "sonnet", self._call_for(HOP_SHIM)),
            Hop(HOP_CLAUDE_API, "anthropic", "claude-sonnet", self._call_for(HOP_CLAUDE_API)),
            Hop(HOP_CURSOR, "cursor-agent", "cursor-shim", self._call_for(HOP_CURSOR)),
        ]
        super().__init__(hops, clock=lambda: 0.0)

    def _call_for(self, name: str) -> HopCall:
        def _call(prompt: str) -> str:
            if name in self.fail_hops:
                raise HarnessHopError("harness_hop_failed")
            task = _task_from_prompt(prompt)
            if task not in self.replies:
                raise HarnessHopError("harness_no_reply")
            payload = self.replies[task]
            if isinstance(payload, str):
                return payload
            return json.dumps(payload, sort_keys=True, separators=(",", ":"))

        return _call

    def complete(self, prompt: str, *, task: str) -> HarnessResult:
        result = super().complete(prompt, task=task)
        prov = result.provenance
        result.provenance = Provenance(
            provider=prov.provider,
            model=prov.model,
            hop=prov.hop,
            fallback_used=prov.fallback_used,
            prompt_sha256=prov.prompt_sha256,
            response_sha256=prov.response_sha256,
            latency_ms=self._latency_ms,
        )
        return result


def _task_from_prompt(prompt: str) -> str:
    start = prompt.find("<task>")
    end = prompt.find("</task>")
    if start == -1 or end == -1 or end <= start:
        return ""
    return prompt[start + 6 : end].strip()


def _extract_text(reply: Any) -> str:
    if isinstance(reply, str):
        return reply
    if not isinstance(reply, dict):
        raise HarnessHopError("harness_unparseable")
    choices = reply.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            message = first.get("message")
            if isinstance(message, dict) and isinstance(message.get("content"), str):
                return message["content"]
            if isinstance(first.get("text"), str):
                return first["text"]
    content = reply.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        if parts:
            return "\n".join(parts)
    raise HarnessHopError("harness_unparseable")


def _hop_shim(prompt: str) -> str:
    from dms_core.ov_chat import CHAT_PATH, DEFAULT_SHIM_BASE, Egress, Sends, post_chat

    body = {
        "model": "claude",
        "messages": [{"role": "user", "content": prompt}],
        "role": "reason",
    }
    url = DEFAULT_SHIM_BASE.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = url + CHAT_PATH if url.endswith("/v1") else url + CHAT_PATH
    reply = post_chat(
        body,
        egress=Egress(role="reason", sends=frozenset({Sends.SCHEMA}), local=True),
        url=url,
        auth=False,
        default_wait_s=8.0,
        upstream_s=8.0,
    )
    return _extract_text(reply)


def _hop_claude_api(prompt: str) -> str:
    import os

    import httpx

    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        raise HarnessHopError("harness_hop_failed")
    try:
        response = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": "claude-sonnet-4-5",
                "max_tokens": 1024,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=8.0,
        )
    except httpx.HTTPError as exc:
        raise HarnessHopError("harness_hop_failed") from exc
    if response.status_code >= 400:
        raise HarnessHopError("harness_hop_failed")
    try:
        return _extract_text(response.json())
    except ValueError as exc:
        raise HarnessHopError("harness_unparseable") from exc


def _hop_cursor_shim(prompt: str) -> str:
    from dms_core.ov_chat import CHAT_PATH, DEFAULT_SHIM_BASE, Egress, Sends, post_chat

    body = {
        "model": "cursor-agent",
        "messages": [{"role": "user", "content": prompt}],
        "role": "reason",
    }
    url = DEFAULT_SHIM_BASE.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = url + CHAT_PATH if url.endswith("/v1") else url + CHAT_PATH
    reply = post_chat(
        body,
        egress=Egress(role="reason", sends=frozenset({Sends.SCHEMA}), local=True),
        url=url,
        auth=False,
        default_wait_s=8.0,
        upstream_s=8.0,
    )
    return _extract_text(reply)


def live_hops() -> list[Hop]:
    return [
        Hop(HOP_SHIM, "claude-code", "sonnet", _hop_shim),
        Hop(HOP_CLAUDE_API, "anthropic", "claude-sonnet", _hop_claude_api),
        Hop(HOP_CURSOR, "cursor-agent", "cursor-shim", _hop_cursor_shim),
    ]


_factory: Callable[[], Harness] | None = None


def set_harness_factory(factory: Callable[[], Harness] | None) -> None:
    global _factory
    _factory = factory


def build_harness() -> Harness:
    if _factory is not None:
        return _factory()
    return Harness()
