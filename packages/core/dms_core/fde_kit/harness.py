"""Pure-AI harness: one selected model through one selected route.

The operator selects the route and model before the run. The provider must report
serving that exact model. Any error or mismatch stops the run. There is no
fallback to another model or route. Live calls never read a provider key.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from dms_core.fde_kit.stages import FdeKitError, sha256_hex

HOP_SHIM = "shim"
HOP_CLAUDE_API = "claude_api"
HOP_CURSOR = "cursor_shim"


@dataclass(frozen=True)
class HopReply:
    text: str
    served_model: str


HopCall = Callable[[str], str | HopReply]


class HarnessExhausted(FdeKitError):
    """The selected route failed. No other route is called."""

    def __init__(self, code: str = "harness_exhausted") -> None:
        super().__init__(code)


class HarnessModelError(FdeKitError):
    """The model selection is missing or the served model does not match it."""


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
        raise HarnessExhausted("harness_unparseable") from exc
    return data


class Harness:
    """Call exactly one selected route with exactly one selected model."""

    def __init__(
        self,
        hops: list[Hop] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        engagement: Mapping[str, Any] | None = None,
    ):
        self._engagement = engagement or {}
        self.hops: list[Hop] | None = hops
        self.clock = clock
        if hops is not None and len(hops) != 1:
            raise HarnessModelError("harness_requires_one_route")

    def complete(self, prompt: str, *, task: str) -> HarnessResult:
        if self.hops is None:
            # Resolve lazily so inventory-only runs do not need a model.
            self.hops = live_hops(self._engagement)
        if len(self.hops) != 1:
            raise HarnessModelError("harness_requires_one_route")
        hop = self.hops[0]
        started = self.clock()
        try:
            reply = hop.call(prompt)
        except FdeKitError:
            raise
        except Exception as exc:
            raise HarnessExhausted("harness_exhausted") from exc
        if not isinstance(reply, HopReply) or not hop.model or reply.served_model != hop.model:
            raise HarnessModelError("harness_model_mismatch")
        try:
            data = parse_json_object(reply.text)
        except Exception as exc:
            raise HarnessExhausted("harness_unparseable") from exc
        if not isinstance(data, dict):
            raise HarnessExhausted("harness_unparseable")
        latency_ms = int((self.clock() - started) * 1000)
        provenance = Provenance(
            provider=hop.provider,
            model=reply.served_model,
            hop=hop.name,
            fallback_used=False,
            prompt_sha256=sha256_hex(prompt.encode()),
            response_sha256=sha256_hex(reply.text.encode()),
            latency_ms=latency_ms,
        )
        return HarnessResult(text=reply.text, data=data, provenance=provenance)


class FakeHarness(Harness):
    """Offline harness. Replies are keyed by task."""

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
        super().__init__(
            [Hop(HOP_SHIM, "claude-code", "fake-model", self._call)],
            clock=lambda: 0.0,
        )

    def _call(self, prompt: str) -> HopReply:
        if HOP_SHIM in self.fail_hops:
            raise HarnessExhausted("harness_exhausted")
        task = _task_from_prompt(prompt)
        if task not in self.replies:
            raise HarnessExhausted("harness_no_reply")
        payload = self.replies[task]
        text = (
            payload
            if isinstance(payload, str)
            else json.dumps(payload, sort_keys=True, separators=(",", ":"))
        )
        return HopReply(text=text, served_model="fake-model")

    def complete(self, prompt: str, *, task: str) -> HarnessResult:
        result = super().complete(prompt, task=task)
        prov = result.provenance
        result.provenance = Provenance(
            provider=prov.provider,
            model=prov.model,
            hop=prov.hop,
            fallback_used=False,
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
        raise HarnessExhausted("harness_unparseable")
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
    raise HarnessExhausted("harness_unparseable")


def _shim_chat_url() -> str:
    from dms_core.ov_chat import CHAT_PATH, DEFAULT_SHIM_BASE

    url = DEFAULT_SHIM_BASE.rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    return url + CHAT_PATH if url.endswith("/v1") else url + CHAT_PATH


def _served_model(reply: Any) -> str:
    from dms_core import model_pin

    if isinstance(reply, dict) and (reply.get("fallback_used") or reply.get("model_fallback")):
        raise HarnessModelError("harness_model_mismatch")
    return model_pin.served_name(reply)


def _hop_post_chat(
    prompt: str,
    *,
    local: bool,
    model: str,
    url: str | None = None,
    auth: bool = True,
    provider: str | None = None,
) -> HopReply:
    from dms_core.ov_chat import Egress, OvCallError, Sends, direct_enabled, post_chat

    if direct_enabled():
        # Direct mode can walk several endpoints. The FDE kit uses one route only.
        raise HarnessModelError("harness_direct_mode_refused")
    body: dict[str, Any] = {
        "messages": [{"role": "user", "content": prompt}],
        "role": "reason",
        "model": model,
    }
    try:
        reply = post_chat(
            body,
            egress=Egress(role="reason", sends=frozenset({Sends.SCHEMA}), local=local),
            url=url,
            auth=auth,
            default_wait_s=8.0,
            upstream_s=8.0,
        )
    except OvCallError as exc:
        raise HarnessExhausted("harness_exhausted") from exc
    served = _served_model(reply)
    if served != model:
        raise HarnessModelError("harness_model_mismatch")
    if provider and isinstance(reply, dict):
        reported = reply.get("served_provider")
        if reported and reported != provider:
            raise HarnessModelError("harness_provider_mismatch")
    return HopReply(text=_extract_text(reply), served_model=served)


def live_hops(engagement: Mapping[str, Any] | None = None) -> list[Hop]:
    """Build the one route named by the engagement. Nothing is chosen automatically."""
    from dms_core import model_pin

    selected = (engagement or {}).get("ai")
    if not isinstance(selected, Mapping):
        raise HarnessModelError("harness_model_not_selected")
    route = selected.get("route")
    model_value = selected.get("model")
    if route not in (HOP_SHIM, "openvault", HOP_CURSOR):
        raise HarnessModelError("harness_route_not_selected")
    if model_value is not None and not isinstance(model_value, str):
        raise HarnessModelError("harness_model_not_selected")
    model = (model_value or "").strip()
    try:
        pin = model_pin.load()
    except model_pin.PinInvalid as exc:
        raise HarnessModelError("harness_model_pin_invalid") from exc
    if pin is not None:
        if model and model != pin.model:
            raise HarnessModelError("harness_model_pin_conflict")
        model = pin.model
    if not model:
        raise HarnessModelError("harness_model_not_selected")

    if route == "openvault":

        def openvault(prompt: str) -> HopReply:
            # OpenVault holds the key. DMS does not hold or send a provider key.
            return _hop_post_chat(prompt, local=False, model=model, auth=True)

        return [Hop(HOP_CLAUDE_API, "openvault", model, openvault)]

    cursor = route == HOP_CURSOR
    provider = "cursor-agent" if cursor else "claude-code"

    def shim(prompt: str) -> HopReply:
        # Loopback CLI shim: no credential.
        return _hop_post_chat(
            prompt,
            local=True,
            url=_shim_chat_url(),
            model=model,
            auth=False,
            provider=provider,
        )

    return [Hop(HOP_CURSOR if cursor else HOP_SHIM, provider, model, shim)]


_factory: Callable[[], Harness] | None = None


def set_harness_factory(factory: Callable[[], Harness] | None) -> None:
    global _factory
    _factory = factory


def build_harness(engagement: Mapping[str, Any] | None = None) -> Harness:
    if _factory is not None:
        return _factory()
    return Harness(engagement=engagement)
