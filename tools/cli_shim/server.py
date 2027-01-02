#!/usr/bin/env python3
"""OpenAI-compatible chat shim for DMS demo/test hops.

POST /v1/chat/completions (stream and non-stream) runs ``claude -p`` then
fails over to ``cursor-agent -p``. It never calls the Anthropic API and
refuses to start when ANTHROPIC_API_KEY is set. Bind is 127.0.0.1 only.

A bounded worker pool (DMS_SHIM_CONCURRENCY, default 6) plus a request queue
keep CLI processes off the HTTP threads. Concurrency is guarded by plan-limit
detection and exponential backoff (AIMD). Comma-separated shim backends
(CLI_SHIM_CLAUDE binaries or DMS_SHIM_HOPS loopback URLs) use least-busy
routing. Workers reuse a CLI session when the binary returns a session_id.
Logs name backend and latency_ms, never prompt bodies.

Swap: a customer install leaves this process off and uses OpenVault.
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import logging
import math
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

LOG = logging.getLogger("cli_shim")
BIND_HOST = "127.0.0.1"
DEFAULT_PORT = 8091
DEFAULT_TIMEOUT_S = 120.0
DEFAULT_CONCURRENCY = 6
DEFAULT_BACKOFF_S = 2.0
DEFAULT_MAX_BACKOFF_S = 60.0
MAX_ARGV_PROMPT_BYTES = 90_000
ANTHROPIC_ENV = "ANTHROPIC_API_KEY"
CLAUDE_ENV = "CLI_SHIM_CLAUDE"
CURSOR_ENV = "CLI_SHIM_CURSOR_AGENT"
CONCURRENCY_ENVS = ("DMS_SHIM_CONCURRENCY", "CLI_SHIM_CONCURRENCY")
QUEUE_ENVS = ("DMS_SHIM_QUEUE", "CLI_SHIM_QUEUE")
BACKOFF_ENVS = ("DMS_SHIM_BACKOFF_S", "CLI_SHIM_BACKOFF_S")
MAX_BACKOFF_ENVS = ("DMS_SHIM_MAX_BACKOFF_S", "CLI_SHIM_MAX_BACKOFF_S")
HOPS_ENVS = ("DMS_SHIM_HOPS", "CLI_SHIM_HOPS")
JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)
FAILOVER_STATUSES = frozenset({429, 502, 504})
RATE_MARKERS = (
    "rate limit",
    "rate_limit",
    "overloaded",
    "too many requests",
    "usage limit",
    "plan limit",
    "session limit",
    "five-hour limit",
    "5-hour limit",
    "weekly limit",
    "daily limit",
    "quota exceeded",
    "limit reached",
    "hit your limit",
)
RETRY_AFTER_RE = re.compile(
    r"(?:retry[-_\s]+after|try\s+again\s+in|resets?\s+in)\s+"
    r"(\d+(?:\.\d+)?)\s*(s|sec|seconds|m|min|minutes)?",
    re.IGNORECASE,
)

_TOOLS_INSTRUCTION = (
    "Reply with one JSON object and nothing else. "
    'To call tools: {"tool_calls":[{"id":"call_1","name":"NAME","arguments":{}}]}. '
    'To answer: {"content":"..."}.'
)


#: Agent mode, for a chat agent with its own tools (Netie Crew). Off by default.
AGENT_ENV = "CLI_SHIM_AGENT"
AGENT_MODELS = frozenset({"opus", "sonnet", "haiku", "fable"})
#: Resume the last CLI session on a like request. Off: the next request, which may be
#: another person's, would otherwise see the earlier prompts and rows.
RESUME_ENV = "CLI_SHIM_RESUME"
#: Processes kept started per command line. 0: every request starts its own.
WARM_ENV = "CLI_SHIM_WARM"
WARM_MAX_IDLE_S = 600.0
MODEL_ENV = "DMS_SHIM_MODEL"  # the model when the caller names none, for example claude-sonnet-5-6
_AGENT_INSTRUCTION = (
    "You are the model behind an assistant. The tools listed here are the only tools that "
    "exist. You cannot run them yourself: name them, and their results come back to you.\n"
    "When you need a tool, reply with one JSON object and nothing else: "
    '{"tool_calls":[{"id":"call_1","name":"NAME","arguments":{}}]}. '
    "Never write tags such as <invoke>, and never write a tool result yourself. "
    "Several independent calls may go in one list. Escape line breaks inside strings as \\n.\n"
    "When you are finished, reply to the person in plain text. Do not wrap it in JSON."
)
_AGENT_REPAIR = (
    "\n\nYour last reply was a tool call that is not valid JSON, so it did not run. "
    "Send it again as one valid JSON object."
)
#: The last line of an agent request. Without it a chat that ends on a tool result
#: sometimes got a turn with no words in it.
_YOUR_TURN = (
    "\n\n[It is your turn: send one tool call object, "
    "or your answer to the person in plain words.]"
)
_BLANK_REPAIR = (
    "\n\n[Your last turn was empty. Send one tool call object now, "
    "or your answer to the person in plain words.]"
)
_PARSE_REPAIR = (
    "\n\n[Your last reply could not be parsed as a valid tool call or final answer. "
    "Send either one valid JSON object "
    '{"tool_calls":[{"id":"call_1","name":"NAME","arguments":{}}]} '
    "with no surrounding prose, or your final answer to the person in plain words.]"
)
PARSE_FAIL_LOG_ENV = "DMS_SHIM_PARSE_FAIL_LOG"
_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._-]{8,}"
    r"|(?:api[_-]?key|token|secret)\s*[=:]\s*\S+)",
    re.IGNORECASE,
)


def _redact_preview(raw: str, limit: int = 500) -> str:
    text = _SECRET_RE.sub("[REDACTED]", str(raw or ""))
    if len(text) > limit:
        return text[:limit] + "...(truncated)"
    return text


def _capture_parse_failure(kind: str, backend: str, served: str, raw: str) -> None:
    preview = _redact_preview(raw)
    LOG.warning(
        "%s backend=%s served_model=%s raw_preview=%r",
        kind,
        backend,
        served or "unknown",
        preview,
    )
    log_path = os.environ.get(PARSE_FAIL_LOG_ENV, "").strip()
    if log_path:
        try:
            with open(log_path, "a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "t": time.time(),
                            "kind": kind,
                            "backend": backend,
                            "served_model": served or "unknown",
                            "raw_preview": preview,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        except OSError:
            pass



def agent_mode() -> bool:
    return os.environ.get(AGENT_ENV, "").strip() == "1"


_FULL_MODEL_RE = re.compile(r"^claude-[a-z0-9][a-z0-9._-]*$")
_NO_MODEL = frozenset({"", "claude", "cursor", "cursor-agent"})


def model_recognised(asked: str) -> bool:
    """True when the caller named no model, an alias, or a full claude-* name."""
    name = (asked or "").strip().lower()
    return name in _NO_MODEL or name in AGENT_MODELS or bool(_FULL_MODEL_RE.match(name))


def pick_model(asked: str) -> str:
    """The caller's pick, else DMS_SHIM_MODEL, else "": the CLI's own default.

    A full name such as claude-opus-5-6 is passed through. An unrecognised name
    is rejected by the request handler before this runs.
    """
    name = (asked or "").strip().lower()
    if name in AGENT_MODELS or _FULL_MODEL_RE.match(name):
        return name
    return os.environ.get(MODEL_ENV, "").strip()


def unknown_model_error(asked: str) -> dict[str, Any] | None:
    if model_recognised(asked):
        return None
    return {
        "error": {
            "type": "invalid_request",
            "message": f"unrecognised model: {asked}",
        }
    }


def served_name(raw: str, backend: str) -> str:
    """The model the CLI named, else the backend that ran. Never the requested pin."""
    return answered_by(raw) or backend


def answered_by(raw: str) -> str:
    """The model that wrote most of the reply, as the CLI reports it. "" when it does not say."""
    envelope = _extract_json(raw)
    used = envelope.get("modelUsage") if isinstance(envelope, dict) else None
    if not isinstance(used, dict) or not used:
        return ""

    def wrote(name: str) -> float:
        row = used[name]
        count = row.get("outputTokens") if isinstance(row, dict) else 0
        return float(count) if isinstance(count, (int, float)) else 0.0

    return str(max(used, key=wrote))


def _env_int(names: tuple[str, ...] | str, default: int) -> int:
    keys = (names,) if isinstance(names, str) else names
    for name in keys:
        raw = os.environ.get(name, "").strip()
        if not raw:
            continue
        try:
            return max(0, int(raw))
        except ValueError:
            return default
    return default


def _env_opt_int(names: tuple[str, ...] | str) -> int | None:
    keys = (names,) if isinstance(names, str) else names
    for name in keys:
        raw = os.environ.get(name, "").strip()
        if not raw:
            continue
        try:
            return max(0, int(raw))
        except ValueError:
            return None
    return None


def _env_float(names: tuple[str, ...] | str, default: float) -> float:
    keys = (names,) if isinstance(names, str) else names
    for name in keys:
        raw = os.environ.get(name, "").strip()
        if not raw:
            continue
        try:
            value = float(raw)
        except ValueError:
            return default
        if math.isfinite(value) and value > 0:
            return value
        return default
    return default


def _env_str(names: tuple[str, ...] | str, default: str = "") -> str:
    keys = (names,) if isinstance(names, str) else names
    for name in keys:
        raw = os.environ.get(name, "").strip()
        if raw:
            return raw
    return default


def _is_loopback_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def _chat_url(base: str) -> str:
    url = base.strip().rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    if url.endswith("/v1"):
        return url + "/chat/completions"
    return url + "/v1/chat/completions"


class BackendSlot:
    def __init__(
        self,
        *,
        index: int,
        backend: str,
        kind: str,
        target: str,
        model: str,
        label: str,
    ) -> None:
        self.index = index
        self.backend = backend
        self.kind = kind
        self.target = target
        self.model = model
        self.label = label
        self.in_flight = 0
        self.cooldown_until = 0.0
        self.consecutive_limits = 0
        self.seq = -1


def _parse_slot_list(
    claude_bin: str | Sequence[str],
    cursor_bin: str,
    hops: str | Sequence[str] | None,
) -> list[BackendSlot]:
    slots: list[BackendSlot] = []
    hop_items: list[str] = []
    if isinstance(hops, str):
        hop_items = [item.strip() for item in hops.split(",") if item.strip()]
    elif isinstance(hops, Sequence):
        hop_items = [str(item).strip() for item in hops if str(item).strip()]
    for raw in hop_items:
        bits = [bit.strip() for bit in raw.split("|")]
        url = bits[0]
        model = bits[1] if len(bits) > 1 and bits[1] else "claude"
        if not _is_loopback_url(url):
            raise SystemExit(
                f"cli_shim: hop URL must be loopback (127.0.0.1/localhost), got {url}"
            )
        backend = choose_backend(model)
        idx = len(slots)
        slots.append(
            BackendSlot(
                index=idx,
                backend=backend,
                kind="http",
                target=_chat_url(url),
                model=model,
                label=f"{backend}@{url}",
            )
        )
    if not any(s.backend == "claude" for s in slots):
        if isinstance(claude_bin, str):
            bins = [part.strip() for part in claude_bin.split(",") if part.strip()] or ["claude"]
        else:
            bins = [str(part).strip() for part in claude_bin if str(part).strip()] or ["claude"]
        for pos, binary in enumerate(bins):
            idx = len(slots)
            label = "claude" if len(bins) == 1 else f"claude#{pos}"
            slots.append(
                BackendSlot(
                    index=idx,
                    backend="claude",
                    kind="cli",
                    target=binary,
                    model="claude",
                    label=label,
                )
            )
    if not any(s.backend == "cursor-agent" for s in slots):
        for pos, binary in enumerate(
            [part.strip() for part in cursor_bin.split(",") if part.strip()] or ["cursor-agent"]
        ):
            idx = len(slots)
            label = "cursor-agent" if pos == 0 else f"cursor-agent#{pos}"
            slots.append(
                BackendSlot(
                    index=idx,
                    backend="cursor-agent",
                    kind="cli",
                    target=binary,
                    model="cursor-agent",
                    label=label,
                )
            )
    return slots


class ShimConfig:
    def __init__(
        self,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        concurrency: int = DEFAULT_CONCURRENCY,
        queue_size: int | None = None,
        claude_bin: str | Sequence[str] = "claude",
        cursor_bin: str = "cursor-agent",
        backoff_s: float = DEFAULT_BACKOFF_S,
        max_backoff_s: float = DEFAULT_MAX_BACKOFF_S,
        hops: str | Sequence[str] | None = None,
    ) -> None:
        self.timeout_s = max(0.2, float(timeout_s))
        self.concurrency = max(1, int(concurrency))
        extra = max(32, self.concurrency * 8) if queue_size is None else max(0, int(queue_size))
        self.queue_size = extra
        if isinstance(claude_bin, str):
            first_claude = next(
                (part.strip() for part in claude_bin.split(",") if part.strip()), "claude"
            )
        else:
            first_claude = next((str(p).strip() for p in claude_bin if str(p).strip()), "claude")
        self.claude_bin = first_claude
        self.cursor_bin = cursor_bin
        self.backoff_s = max(0.05, float(backoff_s))
        self.max_backoff_s = max(self.backoff_s, float(max_backoff_s))
        self.backend_slots = _parse_slot_list(claude_bin, cursor_bin, hops)
        self.effective_concurrency = self.concurrency
        self.active_runs = 0
        self.plan_limit_hits = 0
        self._seq_counter = 0
        self.guard_cond = threading.Condition()
        self.slots = threading.BoundedSemaphore(self.concurrency + self.queue_size)
        self.pool = WorkerPool(self)

    def acquire_slot(
        self, backend: str, tried: set[int], deadline: float
    ) -> tuple[BackendSlot | None, float | None]:
        """Atomically wait for an active concurrency slot and pick the least-busy backend."""
        with self.guard_cond:
            while self.active_runs >= self.effective_concurrency:
                left = deadline - time.monotonic()
                if left <= 0:
                    return None, None
                self.guard_cond.wait(timeout=min(0.25, left))
            now = time.monotonic()
            candidates = [
                slot
                for slot in self.backend_slots
                if slot.backend == backend and slot.index not in tried
            ]
            if not candidates:
                return None, None
            ready = [slot for slot in candidates if now >= slot.cooldown_until]
            if not ready:
                retry_in = min(max(0.05, slot.cooldown_until - now) for slot in candidates)
                return None, retry_in
            chosen = min(ready, key=lambda slot: (slot.in_flight, slot.seq, slot.index))
            self._seq_counter += 1
            chosen.in_flight += 1
            chosen.seq = self._seq_counter
            self.active_runs += 1
            return chosen, None

    def release_slot(
        self,
        slot: BackendSlot,
        *,
        status: int,
        raw: str = "",
    ) -> float | None:
        """Release slot, updating AIMD concurrency and plan-limit cooldown."""
        delay: float | None = None
        with self.guard_cond:
            slot.in_flight = max(0, slot.in_flight - 1)
            self.active_runs = max(0, self.active_runs - 1)
            now = time.monotonic()
            if status == 200:
                slot.consecutive_limits = 0
                slot.cooldown_until = 0.0
                if self.effective_concurrency < self.concurrency and not any(
                    now < item.cooldown_until for item in self.backend_slots
                ):
                    self.effective_concurrency += 1
            elif status == 429 or _looks_rate_limited(raw):
                slot.consecutive_limits += 1
                delay = _compute_backoff(
                    raw,
                    base_s=self.backoff_s,
                    max_s=self.max_backoff_s,
                    attempt=slot.consecutive_limits,
                )
                slot.cooldown_until = max(slot.cooldown_until, now + delay)
                self.effective_concurrency = max(1, self.effective_concurrency // 2)
                self.plan_limit_hits += 1
                LOG.warning(
                    "plan_limit_backoff backend=%s effective_concurrency=%s backoff_s=%.2f",
                    slot.label,
                    self.effective_concurrency,
                    delay,
                )
            self.guard_cond.notify_all()
        return delay

    def health_snapshot(self) -> dict[str, Any]:
        with self.guard_cond:
            now = time.monotonic()
            cooling = [
                slot.label for slot in self.backend_slots if now < slot.cooldown_until
            ]
            claude_pool = sum(1 for slot in self.backend_slots if slot.backend == "claude")
            return {
                "effective_concurrency": self.effective_concurrency,
                "in_flight": self.active_runs,
                "queued": self.pool.queue.qsize(),
                "pool_size": claude_pool,
                "plan_limit_hits": self.plan_limit_hits,
                "cooling_backends": cooling,
            }


class Job:
    def __init__(
        self,
        prompt: str,
        model: str,
        had_tools: bool,
        raw_body: dict[str, Any] | None = None,
        *,
        tools: list[Any] | None = None,
        session_scope: str = "",
    ) -> None:
        self.prompt = prompt
        self.model = model
        self.had_tools = had_tools
        self.raw_body = raw_body
        self.tools = tools
        self.session_scope = session_scope
        self.event = threading.Event()
        self.status = 502
        self.payload: dict[str, Any] | None = None
        self.backend = "none"
        self.served_model = ""
        self.served_provider = ""
        self.latency_ms = 0.0
        self.failover = 0
        self.retry_after_s: float | None = None
        self.progress = "queued"
        self.agent_system: str | None = None
        if agent_mode() and raw_body is not None:
            self.agent_system, self.prompt = split_agent_prompt(
                raw_body.get("messages") or [], tools
            )
            self.session_scope = ""


class WorkerPool:
    def __init__(self, config: ShimConfig) -> None:
        self.config = config
        self.queue: queue.Queue[Job | None] = queue.Queue()
        self._started = False
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            for index in range(self.config.concurrency):
                thread = threading.Thread(
                    target=self._worker,
                    args=(index,),
                    daemon=True,
                    name=f"cli-shim-{index}",
                )
                thread.start()
            self._started = True

    def submit(self, job: Job) -> bool:
        """False when the process is at concurrency + queue_size."""
        self.start()
        if not self.config.slots.acquire(blocking=False):
            return False
        self.queue.put(job)
        return True

    def _worker(self, wid: int) -> None:
        _ = wid
        sessions: dict[str, str] = {}
        while True:
            job = self.queue.get()
            if job is None:
                return
            try:
                _run_job(job, self.config, sessions)
            except Exception:
                job.status = 502
                job.payload = _cli_error_payload(job)
            finally:
                job.event.set()
                self.config.slots.release()
                self.queue.task_done()


def refuse_anthropic_key() -> None:
    """Exit if ANTHROPIC_API_KEY is set. The Anthropic API is not this shim."""
    if ANTHROPIC_ENV in os.environ:
        raise SystemExit(
            "cli_shim: ANTHROPIC_API_KEY is set. Refusing to start. "
            "This shim runs `claude -p` on the local CLI subscription, "
            "never the Anthropic API."
        )


def choose_backend(model: str) -> str:
    name = (model or "").strip().lower()
    if name.startswith("cursor") or name == "cursor-agent":
        return "cursor-agent"
    return "claude"


def model_is_pinned(model: str) -> bool:
    """True when the caller or DMS_SHIM_MODEL named a concrete model."""
    env = os.environ.get(MODEL_ENV, "").strip()
    asked = (model or "").strip()
    low = asked.lower()
    if env and (not asked or low in {"claude", env.lower()} or asked == env):
        return True
    if not asked or low in {"claude", "cursor", "cursor-agent"}:
        return False
    return True


def backend_chain(model: str) -> list[str]:
    first = choose_backend(model)
    if model_is_pinned(model):
        return [first]
    if first == "claude":
        return ["claude", "cursor-agent"]
    return ["cursor-agent"]


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return json.dumps(value, ensure_ascii=True)


def _tool_names(tools: list[Any] | None) -> list[str]:
    names: list[str] = []
    for item in tools or []:
        if not isinstance(item, dict):
            continue
        fn = item.get("function")
        if isinstance(fn, dict) and isinstance(fn.get("name"), str) and fn["name"]:
            names.append(fn["name"])
        elif isinstance(item.get("name"), str) and item["name"]:
            names.append(item["name"])
    return names


def _session_scope(messages: list[Any], tools: list[Any] | None) -> str:
    """Scope warm CLI session reuse by system prompt + tool set; skip multi-turn."""
    if len(messages) > 2:
        return ""
    sys_parts = [
        _text(item.get("content"))
        for item in messages
        if isinstance(item, dict) and str(item.get("role") or "") == "system"
    ]
    joined_sys = "\n".join(p for p in sys_parts if p).strip()
    tool_names = _tool_names(tools)
    if not joined_sys and not tool_names:
        return "default"
    raw_scope = joined_sys + "\n::tools::" + ",".join(sorted(tool_names))
    return hashlib.sha256(raw_scope.encode("utf-8")).hexdigest()[:16]


def _schema_rule(response_format: Any) -> str:
    """The CLI takes text only, so a requested JSON schema goes in the prompt."""
    if not isinstance(response_format, dict):
        return ""
    wrapped = response_format.get("json_schema")
    schema = wrapped.get("schema") if isinstance(wrapped, dict) else None
    if not isinstance(schema, dict):
        return ""
    return (
        "Reply with one JSON object and nothing else. It must match this JSON Schema:\n"
        + json.dumps(schema, ensure_ascii=True)
    )


def _as_asked(calls: list[Any]) -> str:
    """Earlier calls in the one form the rules ask for.

    In another form the model copied it, and wrote its next call as text.
    """
    out = []
    for call in calls:
        fn = (call.get("function") if isinstance(call, dict) else None) or {}
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}", strict=False)
            except json.JSONDecodeError:
                args = {"text": args}
        out.append({"id": call.get("id"), "name": fn.get("name"), "arguments": args or {}})
    return json.dumps({"tool_calls": out}, ensure_ascii=False)


def build_prompt(
    messages: list[Any],
    tools: list[Any] | None,
    response_format: Any = None,
    *,
    agent: bool = False,
) -> str:
    parts: list[str] = []
    if tools:
        parts.append("You may call tools. Tool schemas:")
        parts.append(json.dumps(tools, ensure_ascii=True))
        parts.append(_TOOLS_INSTRUCTION)
    for item in messages:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "")
        if role == "system":
            parts.append("System:\n" + _text(item.get("content")))
        elif role == "user":
            parts.append("User:\n" + _text(item.get("content")))
        elif role == "assistant":
            calls = item.get("tool_calls")
            if calls and agent:
                parts.append("Assistant:\n" + _as_asked(calls))
            elif calls:
                parts.append("Assistant tool_calls:\n" + json.dumps(calls, ensure_ascii=True))
            content = _text(item.get("content"))
            if content:
                parts.append("Assistant:\n" + content)
        elif role == "tool":
            call_id = str(item.get("tool_call_id") or "")
            parts.append(f"Tool result id={call_id}:\n" + _text(item.get("content")))
        else:
            parts.append(f"{role}:\n" + _text(item.get("content")))
    rule = _schema_rule(response_format)
    if rule:
        parts.append(rule)
    return "\n\n".join(parts)


def split_agent_prompt(messages: list[Any], tools: list[Any] | None) -> tuple[str, str]:
    """``(system, conversation)``: the rules go where the CLI keeps rules."""
    rules = [
        _text(m.get("content"))
        for m in messages
        if isinstance(m, dict) and m.get("role") == "system"
    ]
    if tools:
        rules.append(_AGENT_INSTRUCTION + "\n\nTools:\n" + json.dumps(tools, ensure_ascii=False))
    rest = [m for m in messages if not (isinstance(m, dict) and m.get("role") == "system")]
    return "\n\n".join(r for r in rules if r), build_prompt(rest, None, agent=True) + _YOUR_TURN


def _first_object(text: str) -> dict[str, Any] | None:
    """The first JSON object in ``text``. Real line breaks inside strings are fine."""
    decoder = json.JSONDecoder(strict=False)
    at = text.find("{")
    while at >= 0:
        try:
            data, _end = decoder.raw_decode(text, at)
        except json.JSONDecodeError:
            at = text.find("{", at + 1)
            continue
        if isinstance(data, dict):
            return data
        at = text.find("{", at + 1)
    return None


SLOW_S = 20.0
_INVOKE = re.compile(r"<(?:\w+:)?invoke name=\"([^\"]+)\">(.*?)</(?:\w+:)?invoke>", re.DOTALL)
_PARAM = re.compile(
    r"<(?:\w+:)?parameter name=\"([^\"]+)\"[^>]*>(.*?)</(?:\w+:)?parameter>", re.DOTALL
)


def _tagged_calls(text: str, tools: list[Any] | None) -> list[dict[str, Any]] | None:
    """Calls written as ``<invoke>`` tags, the model's own style. None: there are none.

    Only the first run of tags counts. What follows it would be a result the model
    made up, since nothing has run yet.
    """
    first = re.search(r"<(?:\w+:)?invoke name=", text)
    if first is None:
        return None
    kinds: dict[str, dict[str, Any]] = {}
    for item in tools or []:
        fn = item.get("function") if isinstance(item, dict) else None
        if isinstance(fn, dict):
            kinds[str(fn.get("name"))] = (fn.get("parameters") or {}).get("properties") or {}
    calls: list[dict[str, Any]] = []
    at = first.start()
    while found := _INVOKE.match(text, at):
        name, body = found.groups()
        args: dict[str, Any] = {}
        for key, value in _PARAM.findall(body):
            if (kinds.get(name, {}).get(key) or {}).get("type", "string") != "string":
                try:
                    value = json.loads(value, strict=False)
                except json.JSONDecodeError:
                    return []
            args[key] = value
        calls.append({"id": f"call_{len(calls) + 1}", "name": name, "arguments": args})
        at = found.end()
        while at < len(text) and text[at].isspace():
            at += 1
    return calls


def _once(message: dict[str, Any] | None) -> dict[str, Any] | None:
    """The same call written twice in one reply is one call."""
    if message and message.get("tool_calls"):
        kept = {
            (c["function"]["name"], c["function"]["arguments"]): c for c in message["tool_calls"]
        }
        message["tool_calls"] = [{**c, "id": f"call_{i}"} for i, c in enumerate(kept.values(), 1)]
    return message


def parse_agent_output(raw: str, tools: list[Any] | None) -> dict[str, Any] | None:
    """A tool call, or the answer in plain text. None only for a broken tool call."""
    return _once(_parse_agent_output(raw, tools))


def _parse_agent_output(raw: str, tools: list[Any] | None) -> dict[str, Any] | None:
    text = raw.strip()
    known = set(_tool_names(tools))
    tagged = _tagged_calls(text, tools) if known else None
    if tagged is not None:
        if not tagged or any(c["name"] not in known for c in tagged):
            return None
        return parse_cli_output(json.dumps({"tool_calls": tagged}), had_tools=True, tools=tools)
    if known and ('"tool_calls"' in text or text.startswith(("{", "```json"))):
        data = _first_object(text)
        if data is not None:
            message = parse_cli_output(json.dumps(data), had_tools=True, tools=tools)
            calls = (message or {}).get("tool_calls") or []
            if calls and all(c["function"]["name"] in known for c in calls):
                return message
            if message and not calls and isinstance(message.get("content"), str):
                return message
        if '"tool_calls"' in text:
            return None
    return {"role": "assistant", "content": text}


def _usage(raw: str) -> dict[str, int]:
    used = (_extract_json(raw) or {}).get("usage")
    if not isinstance(used, dict):
        return {}
    read = sum(
        int(used.get(k) or 0)
        for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    )
    wrote = int(used.get("output_tokens") or 0)
    return {"prompt_tokens": read, "completion_tokens": wrote, "total_tokens": read + wrote}


def _extract_json(raw: str) -> dict[str, Any] | None:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        match = JSON_OBJECT.search(text)
        if not match:
            return None
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None


def unwrap_cli_envelope(raw: str) -> tuple[str, str | None]:
    """Peel Claude ``--output-format json`` (session_id + result) when present."""
    data = _extract_json(raw)
    if data is None:
        return raw, None
    sid = data.get("session_id")
    sid_s = str(sid) if sid else None
    if "result" in data and sid_s:
        inner = data["result"]
        if isinstance(inner, str):
            return inner, sid_s
        if isinstance(inner, dict):
            return json.dumps(inner, ensure_ascii=True), sid_s
    return raw, sid_s


def _arguments_string(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value if value is not None else {}, ensure_ascii=True)


def _message_empty(message: dict[str, Any] | None) -> bool:
    if not message:
        return True
    if message.get("tool_calls"):
        return False
    content = message.get("content")
    return not (isinstance(content, str) and content.strip())


def _single_tool_spec(tools: list[Any] | None) -> tuple[str, set[str], set[str]] | None:
    if not tools or len(tools) != 1 or not isinstance(tools[0], dict):
        return None
    item = tools[0]
    fn = item.get("function") if isinstance(item.get("function"), dict) else item
    if not isinstance(fn, dict):
        return None
    name = str(fn.get("name") or "").strip()
    if not name:
        return None
    params = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}
    props = params.get("properties") if isinstance(params.get("properties"), dict) else {}
    req = params.get("required") if isinstance(params.get("required"), list) else []
    prop_keys = {str(k) for k in props}
    req_keys = {str(k) for k in req}
    return name, prop_keys, req_keys


def _repair_tool_json(text: str) -> str | None:
    """Repair two reply defects, or None when nothing changes.

    1. A backslash before a single quote inside a JSON string, which JSON does
       not allow. The quote itself is kept.
    2. A closing bracket that does not match the open bracket, for example one
       extra closing brace before the bracket that ends tool_calls. Only a
       mismatched closer is dropped, and only outside strings.
    Returns None when the text is not changed, so valid replies are untouched.
    """
    bs = chr(92)
    out: list[str] = []
    stack: list[str] = []
    in_str = False
    changed = False
    i = 0
    n = len(text)
    pairs = {chr(125): chr(123), chr(93): chr(91)}
    while i < n:
        ch = text[i]
        if in_str:
            if ch == bs and i + 1 < n:
                nxt = text[i + 1]
                if nxt == chr(39):
                    out.append(chr(39))
                    changed = True
                else:
                    out.append(ch)
                    out.append(nxt)
                i += 2
                continue
            if ch == chr(34):
                in_str = False
            out.append(ch)
            i += 1
            continue
        if ch == chr(34):
            in_str = True
        elif ch in (chr(123), chr(91)):
            stack.append(ch)
        elif ch in (chr(125), chr(93)):
            if stack and stack[-1] == pairs[ch]:
                stack.pop()
            else:
                changed = True
                i += 1
                continue
        out.append(ch)
        i += 1
    return ''.join(out) if changed else None


def _iter_json_candidates(raw: str) -> list[Any]:
    """Extract JSON only from whole-reply JSON or explicit fenced blocks."""
    out: list[Any] = []
    text = raw.strip()
    if not text:
        return out
    try:
        out.append(json.loads(text))
        return out
    except json.JSONDecodeError:
        pass
    for m in re.finditer(r"```(?:json)?\s*(.*?)\s*```", text, re.S | re.I):
        chunk = m.group(1).strip()
        if not chunk:
            continue
        try:
            out.append(json.loads(chunk))
        except json.JSONDecodeError:
            pass
    if not out and text.lstrip('```').lstrip().startswith((chr(123), chr(91))):
        repaired = _repair_tool_json(text)
        if repaired is not None:
            body = repaired.strip()
            if body.startswith('```'):
                body = body.strip('```')
                if body[:4].lower() == 'json':
                    body = body[4:]
                body = body.strip()
            try:
                out.append(json.loads(body))
            except json.JSONDecodeError:
                pass
    return out


def _shape_tool_calls(
    calls: list[Any], *, allowed: set[str] | None = None
) -> list[dict[str, Any]]:
    shaped: list[dict[str, Any]] = []
    for index, call in enumerate(calls):
        if not isinstance(call, dict):
            continue
        fn = call.get("function") if isinstance(call.get("function"), dict) else call
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        if allowed is not None and name not in allowed:
            continue
        if "arguments" in fn:
            args = fn.get("arguments")
        elif "input" in fn:
            args = fn.get("input")
        elif "parameters" in fn:
            args = fn.get("parameters")
        elif "args" in fn:
            args = fn.get("args")
        else:
            args = {}
        shaped.append(
            {
                "id": str(call.get("id") or f"call_{index + 1}"),
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": _arguments_string(args),
                },
            }
        )
    return shaped


def _looks_like_broken_tool_call(text: str) -> bool:
    stripped = text.strip()
    if stripped.startswith("{") and not stripped.endswith("}"):
        return True
    if stripped.startswith("[") and not stripped.endswith("]"):
        return True
    if stripped.startswith("<invoke") or stripped.startswith("<tool_call"):
        return True
    return False


def parse_cli_output(
    raw: str, *, had_tools: bool, tools: list[Any] | None = None
) -> dict[str, Any] | None:
    """OpenAI message dict, or None when output is empty or a broken tool call."""
    text = str(raw or "").strip()
    if not text:
        return None
    if not had_tools:
        try:
            whole = json.loads(text)
        except json.JSONDecodeError:
            return {"role": "assistant", "content": text}
        if isinstance(whole, dict) and isinstance(whole.get("content"), str):
            return {"role": "assistant", "content": whole["content"]}
        return {"role": "assistant", "content": text}
    if _looks_like_broken_tool_call(text):
        return None
    allowed_names = set(_tool_names(tools)) if tools else None
    single = _single_tool_spec(tools)
    candidates = _iter_json_candidates(text)
    for item in candidates:
        if isinstance(item, dict):
            calls = item.get("tool_calls")
            if isinstance(calls, list) and calls:
                shaped = _shape_tool_calls(calls, allowed=allowed_names)
                if shaped:
                    return {"role": "assistant", "content": None, "tool_calls": shaped}
            if isinstance(item.get("name"), str) and any(
                k in item for k in ("arguments", "input", "parameters", "args")
            ):
                shaped = _shape_tool_calls([item], allowed=allowed_names)
                if shaped:
                    return {"role": "assistant", "content": None, "tool_calls": shaped}
        elif isinstance(item, list) and item and all(isinstance(x, dict) for x in item):
            shaped = _shape_tool_calls(item, allowed=allowed_names)
            if shaped:
                return {"role": "assistant", "content": None, "tool_calls": shaped}
    for item in candidates:
        if not isinstance(item, dict):
            continue
        if single is not None:
            tool_name, prop_keys, req_keys = single
            data_keys = set(item.keys()) - {"role", "type"}
            if prop_keys and data_keys and data_keys <= prop_keys and req_keys <= data_keys:
                return {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": tool_name,
                                "arguments": _arguments_string(item),
                            },
                        }
                    ],
                }
        content = item.get("content")
        if isinstance(content, str):
            return {"role": "assistant", "content": content}
        for key in ("text", "answer", "message"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return {"role": "assistant", "content": value.strip()}
    if text.startswith("{") or text.startswith("["):
        return None
    return {"role": "assistant", "content": text}


def openai_completion(
    message: dict[str, Any], *, model: str = "", backend: str = ""
) -> dict[str, Any]:
    reason = "tool_calls" if message.get("tool_calls") else "stop"
    if (model or "").strip().lower() == "deterministic-test" or backend == "deterministic-test":
        provider = "deterministic-test"
        served = "deterministic-test"
    elif backend == "cursor-agent":
        provider = "cursor-agent"
        served = model or backend
    elif backend == "claude":
        provider = "claude-code"
        served = model or backend or "claude"
    else:
        provider = "cli-shim"
        served = model or backend or "claude"
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "model": f"{provider}/{served}",
        "served_provider": provider,
        "served_model": served,
        "choices": [{"index": 0, "message": message, "finish_reason": reason}],
    }


def openai_chunks(message: dict[str, Any]) -> list[dict[str, Any]]:
    reason = "tool_calls" if message.get("tool_calls") else "stop"
    delta: dict[str, Any] = {"role": "assistant"}
    if message.get("tool_calls"):
        # A reader joins fragments by index: without one, two calls become one.
        delta["tool_calls"] = [
            {"index": i, **call} for i, call in enumerate(message["tool_calls"])
        ]
    else:
        delta["content"] = message.get("content") or ""
    return [
        {
            "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
        }
    ]


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop(ANTHROPIC_ENV, None)
    env.pop("ANTHROPIC_AUTH_TOKEN", None)
    return env


def _looks_rate_limited(raw: str) -> bool:
    blob = raw.lower()
    return any(marker in blob for marker in RATE_MARKERS)


def _compute_backoff(raw: str, *, base_s: float, max_s: float, attempt: int) -> float:
    match = RETRY_AFTER_RE.search(raw or "")
    if match:
        try:
            parsed = float(match.group(1))
            unit = (match.group(2) or "").lower()
            if unit.startswith("m"):
                parsed *= 60.0
            if math.isfinite(parsed) and parsed > 0:
                return max(base_s, min(max_s, parsed))
        except ValueError:
            pass
    exp = base_s * (2 ** max(0, attempt - 1))
    return max(base_s, min(max_s, exp))


# How ``build_prompt`` labels turns. In a reply they mean it is inventing the next ones.
_NEXT_TURN = re.compile(
    r"\n\n(?:User|System|Assistant|Assistant tool_calls|Tool result id=[^\n]{0,80}):\n"
)
MAX_CALLS = 12
#: Turns of the model without a word or a call before a request is given up.
MAX_BLANK_TURNS = 3


def _call_is_complete(text: str) -> bool:
    """True once a whole tool call is in, so anything more would be made up."""
    tag = re.search(r"<(?:\w+:)?invoke name=", text)
    if tag is not None:
        if re.search(r"</(?:\w+:)?function_calls>", text[tag.start():]):
            return True
        calls = [m.group(0) for m in _INVOKE.finditer(text, tag.start())]
        if len(calls) >= MAX_CALLS or len(set(calls)) < len(calls):
            return True
        last = None
        for last in _INVOKE.finditer(text, tag.start()):
            pass
        if last is None:
            return False
        rest = re.sub(r"</(?:\w+:)?function_calls>", "", text[last.end():]).lstrip()
        # Another call may follow, perhaps half written. Anything else ends the turn.
        if re.match(r"</?(?:\w+:)?(?:invoke|function_calls)\b", rest):
            return False
        return len(rest) >= 24 or bool(rest) and not rest.startswith("<")
    at = text.find('{"tool_calls"')
    if at < 0:
        return False
    try:
        json.JSONDecoder(strict=False).raw_decode(text, at)
    except json.JSONDecodeError:
        return False
    return True


def _run_agent(argv: list[str], prompt: str, timeout_s: float) -> tuple[int, str, str]:
    """``(exit code, envelope or raw text, errors)``. Stops the CLI once a call is complete."""
    child = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_child_env(),
    )
    assert child.stdin is not None and child.stdout is not None and child.stderr is not None
    late = threading.Event()

    def stop() -> None:
        late.set()
        child.kill()

    clock = threading.Timer(timeout_s, stop)
    clock.daemon = True
    clock.start()
    errors: list[str] = []
    drain = threading.Thread(target=lambda: errors.append(child.stderr.read()), daemon=True)
    drain.start()
    text, used, other = "", {}, []
    done: dict[str, Any] | None = None
    rounds = 0
    began, marks = time.monotonic(), []
    heard, gap = began, 0.0
    native: list[dict[str, str]] = []  # calls written in the CLI's own form, not ours

    def only_this_reply() -> tuple[int, str, str]:
        """One request is one model reply. Kill the CLI and hand back what it said."""
        said = text
        if native:
            calls = [{"name": c["name"], "arguments": c["json"] or "{}"} for c in native]
            said = json.dumps({"tool_calls": calls})
        child.kill()
        child.wait()
        # Output is estimated: the real count comes only at the end.
        spent = {**used, "output_tokens": len(said) // 4}
        return 0, json.dumps({"session_id": "stopped", "result": said, "usage": spent}), ""

    try:
        try:
            child.stdin.write(prompt)
            child.stdin.close()
        except BrokenPipeError:
            pass  # it ended early; its own message says why
        for line in child.stdout:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                other.append(line)
                continue
            kind = ":".join(
                str(x)
                for x in (
                    row.get("type"),
                    row.get("subtype"),
                    (row.get("event") or {}).get("type"),
                    ((row.get("event") or {}).get("content_block") or {}).get("type"),
                    ((row.get("event") or {}).get("delta") or {}).get("type"),
                )
                if x
            )
            gap, heard = max(gap, time.monotonic() - heard), time.monotonic()
            if not marks or marks[-1][1] != kind:
                marks.append((round(time.monotonic() - began, 1), kind))
            if row.get("type") == "result":
                done = row
                break
            event = row.get("event") if row.get("type") == "stream_event" else None
            if not isinstance(event, dict):
                continue
            if event.get("type") == "message_start":
                if rounds and (text.strip() or native or rounds >= MAX_BLANK_TURNS):
                    # The CLI is answering itself: it sends the whole chat again for each
                    # round. One request once cost a million tokens this way (2026-12-22).
                    # A turn without a word or a call is no reply yet, so it may go on from
                    # that, a few times. Stopping there gave an empty reply (2026-12-23).
                    return only_this_reply()
                rounds += 1
                used = (event.get("message") or {}).get("usage") or {}
            block = event.get("content_block") or {}
            if event.get("type") == "content_block_start" and block.get("type") == "tool_use":
                native.append({"name": str(block.get("name") or ""), "json": ""})
            delta = event.get("delta") or {}
            if delta.get("type") == "input_json_delta" and native:
                native[-1]["json"] += str(delta.get("partial_json") or "")
            if event.get("type") == "message_stop" and native:
                return only_this_reply()
            if delta.get("type") == "text_delta":
                text += str(delta.get("text") or "")
                invented = _NEXT_TURN.search(text)
                if invented and text[: invented.start()].strip():
                    text = text[: invented.start()]
                    return only_this_reply()
                if _call_is_complete(text):
                    return only_this_reply()
        code = child.wait()
        drain.join(2)
    finally:
        clock.cancel()
        if time.monotonic() - began > SLOW_S:
            # Kinds and times only. Never what was said.
            LOG.warning(
                "slow call: %d letters, longest silence %.1f s, %s",
                len(text),
                gap,
                " ".join(f"{t}:{k}" for t, k in marks[:60]),
            )
        if child.poll() is None:
            child.kill()
            child.wait()
        child.stdout.close()
    if late.is_set():
        raise subprocess.TimeoutExpired(argv, timeout_s)
    return code, json.dumps(done) if done else "".join(other), "".join(errors)


class WarmPool:
    """``claude`` processes started before their request arrives. Off unless CLI_SHIM_WARM.

    Each one serves a single request and is then thrown away, so no request can
    see another's text. What is saved is the wait for the CLI to start.
    """

    def __init__(self) -> None:
        self._ready: dict[tuple[str, ...], list[tuple[float, subprocess.Popen[str]]]] = {}
        self._lock = threading.Lock()

    def take(self, argv: tuple[str, ...], size: int) -> subprocess.Popen[str] | None:
        """A waiting process for this command line, or None. Starts the next ones."""
        found = None
        with self._lock:
            waiting = self._ready.setdefault(argv, [])
            while waiting and found is None:
                born, child = waiting.pop(0)
                if child.poll() is None and time.monotonic() - born < WARM_MAX_IDLE_S:
                    found = child
                else:
                    _drop(child)
            while len(waiting) < size:
                try:
                    child = subprocess.Popen(
                        list(argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                        errors="replace", env=_child_env(),
                    )
                except OSError:
                    break
                waiting.append((time.monotonic(), child))
        return found

    def close(self) -> None:
        with self._lock:
            for waiting in self._ready.values():
                for _born, child in waiting:
                    _drop(child)
            self._ready.clear()


def _drop(child: subprocess.Popen[str]) -> None:
    if child.poll() is None:
        child.kill()
    child.wait()
    for pipe in (child.stdin, child.stdout):
        if pipe is not None:
            try:
                pipe.close()
            except OSError:
                pass


WARM = WarmPool()
atexit.register(WARM.close)


def _run_warm(child: subprocess.Popen[str], prompt: str, timeout_s: float) -> str | None:
    """Send one request to a waiting process. None: it did not answer, run cold."""
    assert child.stdin is not None and child.stdout is not None
    clock = threading.Timer(timeout_s, child.kill)
    clock.daemon = True
    clock.start()
    try:
        message = {"type": "user", "message": {"role": "user", "content": prompt}}
        child.stdin.write(json.dumps(message) + "\n")
        child.stdin.close()
        for line in child.stdout:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and row.get("type") == "result":
                return None if row.get("is_error") else json.dumps(row)
        return None
    except OSError:
        return None
    finally:
        clock.cancel()
        _drop(child)


def run_cli(
    backend: str,
    prompt: str,
    config: ShimConfig,
    *,
    resume_id: str | None = None,
    binary: str | None = None,
    system: str | None = None,
    model: str = "",
) -> tuple[int, str]:
    chosen = binary or (config.claude_bin if backend == "claude" else config.cursor_bin)
    argv = [chosen, "-p"]
    if backend == "claude":
        argv.extend(["--output-format", "json"])
        if pick_model(model):
            argv.extend(["--model", pick_model(model)])
    if resume_id:
        argv.extend(["--resume", resume_id])
    elif backend == "claude" and system is None and os.environ.get(RESUME_ENV, "").strip() != "1":
        # Nothing will resume this request, so its text is not kept on disk either.
        argv.append("--no-session-persistence")
    rules_dir = None
    if system is not None and backend == "claude":
        # None of the CLI's own tools, settings, servers or saved sessions: the
        # caller's tools are the only ones, and no chat can read another.
        argv.extend(["--tools", "", "--strict-mcp-config", "--setting-sources", ""])
        argv.append("--no-session-persistence")
        rules_dir = tempfile.TemporaryDirectory(prefix="cli-shim-")
        rules = os.path.join(rules_dir.name, "system.txt")
        with open(rules, "w", encoding="utf-8") as out:
            out.write(system or "You are a helpful assistant.")
        argv.extend(["--system-prompt-file", rules])
        at = argv.index("--output-format")
        argv[at : at + 2] = [
            "--output-format", "stream-json", "--include-partial-messages", "--verbose",
        ]
    warm = _env_int(WARM_ENV, 0)
    if warm and backend == "claude" and system is None and not resume_id:
        line = [chosen, "-p", "--input-format", "stream-json", "--output-format",
                "stream-json", "--verbose", "--no-session-persistence"]
        if pick_model(model):
            line.extend(["--model", pick_model(model)])
        child = WARM.take(tuple(line), warm)
        if child is not None:
            answer = _run_warm(child, prompt, config.timeout_s)
            if answer is not None:
                return 200, answer
            LOG.warning("warm process gave no result, running cold")
    use_stdin = system is not None or len(prompt.encode("utf-8")) > MAX_ARGV_PROMPT_BYTES
    if not use_stdin:
        argv.append(prompt)
    try:
        if system is not None and backend == "claude":
            code, out, err = _run_agent(argv, prompt, config.timeout_s)
            completed = subprocess.CompletedProcess(argv, code, out, err)
        else:
            completed = subprocess.run(
                argv,
                input=prompt if use_stdin else None,
                capture_output=True,
                text=True,
                timeout=config.timeout_s,
                env=_child_env(),
                check=False,
            )
    except subprocess.TimeoutExpired:
        return 504, ""
    except OSError:
        return 502, ""
    finally:
        if rules_dir is not None:
            rules_dir.cleanup()
    raw = (completed.stdout or "") + (completed.stderr or "")
    if completed.returncode != 0:
        if _looks_rate_limited(raw):
            return 429, raw
        return 502, raw
    stdout = completed.stdout or ""
    envelope = _extract_json(stdout)
    if isinstance(envelope, dict) and envelope.get("is_error") is True:
        err_text = str(envelope.get("result") or envelope.get("error") or raw)
        if _looks_rate_limited(err_text):
            return 429, raw
        return 502, raw
    if envelope is None and _looks_rate_limited(raw):
        return 429, raw
    return 200, stdout


def _run_http_hop(
    slot: BackendSlot, job: Job, config: ShimConfig
) -> tuple[int, dict[str, Any] | None, str]:
    payload: dict[str, Any]
    if isinstance(job.raw_body, dict):
        payload = dict(job.raw_body)
        payload["stream"] = False
        payload["model"] = slot.model or job.model
    else:
        payload = {
            "model": slot.model or job.model,
            "messages": [{"role": "user", "content": job.prompt}],
        }
    req = urllib.request.Request(
        slot.target,
        data=json.dumps(payload, ensure_ascii=True).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=config.timeout_s) as resp:  # noqa: S310
            raw_bytes = resp.read()
            status = int(resp.status)
            retry_hdr = str(resp.headers.get("Retry-After") or "").strip()
    except urllib.error.HTTPError as exc:
        raw_bytes = exc.read()
        status = int(exc.code)
        retry_hdr = str(exc.headers.get("Retry-After") or "").strip() if exc.headers else ""
    except TimeoutError:
        return 504, None, ""
    except OSError as exc:
        if "timed out" in str(exc).lower():
            return 504, None, ""
        return 502, None, ""
    raw_text = raw_bytes.decode("utf-8", errors="replace")
    if retry_hdr:
        raw_text = f"{raw_text}\nRetry-After {retry_hdr}"
    if status != 200:
        return status, None, raw_text
    try:
        decoded = json.loads(raw_text)
    except json.JSONDecodeError:
        return 502, None, raw_text
    return (200, decoded, raw_text) if isinstance(decoded, dict) else (502, None, raw_text)


def _completion_empty(payload: dict[str, Any] | None) -> bool:
    if not isinstance(payload, dict):
        return True
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return True
    first = choices[0] if isinstance(choices[0], dict) else {}
    msg = first.get("message") if isinstance(first.get("message"), dict) else None
    return _message_empty(msg)


def _record_cli_call(job: Job, slot: Any, status: int, raw: str, *, retry: int) -> str:
    served = served_name(raw, slot.backend)
    provider = "claude-code" if slot.backend == "claude" else slot.backend
    if retry == 0:
        job.served_provider = provider
    if served:
        job.served_model = served
        job.served_provider = provider
    LOG.info(
        "cli_call backend=%s status=%s served_model=%s retry=%s",
        slot.label,
        status,
        served or "unknown",
        retry,
    )
    return served


def _cli_error_payload(job: Job) -> dict[str, Any]:
    body: dict[str, Any] = {"error": {"type": "cli_failed", "message": "cli"}}
    if job.served_model:
        body["served_model"] = job.served_model
    if job.served_provider:
        body["served_provider"] = job.served_provider
    return body


def _run_job(job: Job, config: ShimConfig, sessions: dict[str, str]) -> None:
    started = time.monotonic()
    deadline = started + config.timeout_s
    # Agent mode has rules the other CLI cannot be given, so it never falls over to it.
    chain = ["claude"] if job.agent_system is not None else backend_chain(job.model)
    last_status = 502
    last_raw = ""
    last_retry: float | None = None
    used = chain[0]
    tried_slots: set[int] = set()
    attempts = 0
    for backend in chain:
        while True:
            slot, cool_wait = config.acquire_slot(backend, tried_slots, deadline)
            if slot is None:
                if cool_wait is not None:
                    last_status = 429
                    last_retry = cool_wait if last_retry is None else min(last_retry, cool_wait)
                elif time.monotonic() >= deadline and attempts == 0:
                    last_status = 504
                break
            tried_slots.add(slot.index)
            job.progress = f"backend={slot.backend}"
            job.backend = slot.backend
            used = slot.backend
            status = 502
            raw = ""
            completed_payload: dict[str, Any] | None = None
            try:
                if slot.kind == "http":
                    status, http_payload, raw = _run_http_hop(slot, job, config)
                    if status == 200 and not _completion_empty(http_payload):
                        completed_payload = http_payload
                    elif status == 200:
                        LOG.info("empty_reply backend=%s", slot.label)
                        status = 502
                else:
                    session_key = (
                        f"{slot.backend}:{slot.target}:{job.session_scope}"
                        if job.session_scope and os.environ.get(RESUME_ENV, "").strip() == "1"
                        else ""
                    )
                    resume = sessions.get(session_key) if session_key else None
                    status, raw = run_cli(
                        slot.backend,
                        job.prompt,
                        config,
                        resume_id=resume,
                        binary=slot.target,
                        system=job.agent_system,
                        model=job.model,
                    )
                    if status != 200 and resume:
                        if session_key:
                            sessions.pop(session_key, None)
                        status, raw = run_cli(
                            slot.backend,
                            job.prompt,
                            config,
                            resume_id=None,
                            binary=slot.target,
                            model=job.model,
                        )
                    if status == 200 and job.agent_system is not None:
                        inner, _sid = unwrap_cli_envelope(raw)
                        message = parse_agent_output(inner, job.tools)
                        if message is None:
                            LOG.info("broken_tool_call retry backend=%s", slot.label)
                            status, raw = run_cli(
                                slot.backend,
                                job.prompt + "\n\nAssistant:\n" + inner + _AGENT_REPAIR,
                                config,
                                binary=slot.target,
                                system=job.agent_system,
                                model=job.model,
                            )
                            if status == 200:
                                inner, _sid = unwrap_cli_envelope(raw)
                                message = parse_agent_output(inner, job.tools)
                        if status == 200 and message is not None and _message_empty(message):
                            LOG.info("blank_turn retry backend=%s", slot.label)
                            status, raw = run_cli(
                                slot.backend,
                                job.prompt + _BLANK_REPAIR,
                                config,
                                binary=slot.target,
                                system=job.agent_system,
                                model=job.model,
                            )
                            if status == 200:
                                inner, _sid = unwrap_cli_envelope(raw)
                                message = parse_agent_output(inner, job.tools)
                        if status == 200 and (message is None or _message_empty(message)):
                            LOG.info("empty_reply backend=%s", slot.label)
                            status = 502
                        elif status == 200 and message is not None:
                            completed_payload = openai_completion(
                                message, model=served_name(raw, slot.backend), backend=slot.backend
                            )
                            completed_payload["usage"] = _usage(raw)
                    elif status == 200:
                        job.served_model = ""
                        job.served_provider = ""
                        served = _record_cli_call(job, slot, status, raw, retry=0)
                        inner, sid = unwrap_cli_envelope(raw)
                        if sid and session_key:
                            sessions[session_key] = sid
                        message = parse_cli_output(
                            inner, had_tools=job.had_tools, tools=job.tools
                        )
                        if message is None or _message_empty(message):
                            is_empty = message is not None or not str(inner or "").strip()
                            kind = "empty_reply" if is_empty else "unparseable_reply"
                            _capture_parse_failure(f"{kind}_retry", slot.label, served, inner)
                            repair_suffix = _BLANK_REPAIR if is_empty else _PARSE_REPAIR
                            status, raw = run_cli(
                                slot.backend,
                                job.prompt + repair_suffix,
                                config,
                                binary=slot.target,
                                system=job.agent_system,
                                model=job.model,
                            )
                            served = _record_cli_call(job, slot, status, raw, retry=1)
                            if status == 200:
                                inner, sid = unwrap_cli_envelope(raw)
                                if sid and session_key:
                                    sessions[session_key] = sid
                                message = parse_cli_output(
                                    inner, had_tools=job.had_tools, tools=job.tools
                                )
                        if status == 200 and (message is None or _message_empty(message)):
                            is_empty = message is not None or not str(inner or "").strip()
                            kind = "empty_reply" if is_empty else "unparseable_reply"
                            _capture_parse_failure(kind, slot.label, job.served_model, inner)
                            status = 502
                        elif status == 200 and message is not None:
                            completed_payload = openai_completion(
                                message,
                                model=job.served_model or served_name(raw, slot.backend),
                                backend=slot.backend,
                            )
                            completed_payload["usage"] = _usage(raw)
            finally:
                backoff_delay = config.release_slot(slot, status=status, raw=raw)
                if backoff_delay is not None:
                    last_retry = backoff_delay
            if completed_payload is not None:
                job.status = 200
                job.payload = completed_payload
                job.latency_ms = (time.monotonic() - started) * 1000.0
                job.failover = attempts
                job.progress = f"backend={slot.backend} done"
                return
            attempts += 1
            last_status, last_raw = status, raw
            walk = status in FAILOVER_STATUSES or _looks_rate_limited(raw)
            if not walk:
                job.status = last_status
                job.backend = used
                job.latency_ms = (time.monotonic() - started) * 1000.0
                job.payload = _cli_error_payload(job)
                job.progress = f"backend={used} failed"
                return
    job.status = last_status
    job.backend = used
    job.failover = max(0, attempts - 1)
    job.retry_after_s = last_retry
    job.latency_ms = (time.monotonic() - started) * 1000.0
    if last_status == 429:
        job.payload = {
            "error": {
                "type": "plan_limit",
                "limited_by": "cli_plan",
                "message": "rate_limited",
            }
        }
    else:
        job.payload = _cli_error_payload(job)
    job.progress = f"backend={used} failed"
    _ = last_raw


def handle_chat(
    body: dict[str, Any], config: ShimConfig
) -> tuple[int, dict[str, Any] | None, str]:
    messages = body.get("messages")
    if not isinstance(messages, list):
        return (
            400,
            {"error": {"type": "invalid_request", "message": "messages"}},
            "bad_request",
        )
    bad_model = unknown_model_error(str(body.get("model") or ""))
    if bad_model is not None:
        return 400, bad_model, "bad_request"
    tools = body.get("tools") if isinstance(body.get("tools"), list) else None
    job = Job(
        build_prompt(messages, tools, body.get("response_format")),
        str(body.get("model") or "claude"),
        bool(tools),
        raw_body=body,
        tools=tools,
        session_scope=_session_scope(messages, tools),
    )
    if not config.pool.submit(job):
        return 429, {"error": {"type": "busy", "message": "concurrency"}}, "busy"
    if not job.event.wait(config.timeout_s + 1.0):
        return 504, {"error": {"type": "timeout", "message": "queue"}}, job.backend
    return job.status, job.payload, job.backend


class ShimHandler(BaseHTTPRequestHandler):
    config: ShimConfig
    server_version = "cli_shim/1"

    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _read_json(self) -> dict[str, Any] | None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _write_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        retry_after_s: float | None = None,
    ) -> None:
        data = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if status == 429 and retry_after_s is not None and retry_after_s > 0:
            self.send_header("Retry-After", str(max(1, math.ceil(retry_after_s))))
        self.end_headers()
        self.wfile.write(data)

    def _write_sse(self, job: Job) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        deadline = time.monotonic() + self.config.timeout_s + 1.0
        self.wfile.write(f": progress {job.progress}\n\n".encode())
        self.wfile.flush()
        while not job.event.wait(0.4):
            if time.monotonic() > deadline:
                err = {"error": {"type": "timeout", "message": "queue"}}
                self.wfile.write(f"data: {json.dumps(err, ensure_ascii=True)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                return
            self.wfile.write(f": progress {job.progress}\n\n".encode())
            self.wfile.flush()
        if job.status != 200 or not isinstance(job.payload, dict):
            err = job.payload or {"error": {"type": "cli_failed"}}
            self.wfile.write(f"data: {json.dumps(err, ensure_ascii=True)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        choice = job.payload.get("choices")
        message: dict[str, Any] = {}
        if isinstance(choice, list) and choice and isinstance(choice[0], dict):
            maybe = choice[0].get("message")
            if isinstance(maybe, dict):
                message = maybe
        for chunk in openai_chunks(message):
            self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=True)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        path = self.path.split("?", 1)[0]
        if path != "/health":
            self._write_json(404, {"error": {"type": "not_found"}})
            LOG.info("GET %s status=404", path)
            return
        snap = self.config.health_snapshot()
        self._write_json(
            200,
            {
                "ok": True,
                "backend": "cli-shim",
                "concurrency": self.config.concurrency,
                "queue_size": self.config.queue_size,
                **snap,
            },
        )
        LOG.info("GET /health status=200")

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        path = self.path.split("?", 1)[0]
        if path != "/v1/chat/completions":
            self._write_json(404, {"error": {"type": "not_found"}})
            LOG.info("POST %s status=404", path)
            return
        body = self._read_json()
        if body is None:
            self._write_json(400, {"error": {"type": "invalid_request"}})
            LOG.info("POST /v1/chat/completions status=400 tools=0 stream=0")
            return
        messages = body.get("messages")
        if not isinstance(messages, list):
            self._write_json(400, {"error": {"type": "invalid_request", "message": "messages"}})
            LOG.info("POST /v1/chat/completions status=400 tools=0 stream=0")
            return
        bad_model = unknown_model_error(str(body.get("model") or ""))
        if bad_model is not None:
            self._write_json(400, bad_model)
            LOG.info("POST /v1/chat/completions status=400 tools=0 stream=0 unknown_model")
            return
        tools = body.get("tools") if isinstance(body.get("tools"), list) else []
        stream = bool(body.get("stream"))
        job = Job(
            build_prompt(messages, tools if tools else None, body.get("response_format")),
            str(body.get("model") or "claude"),
            bool(tools),
            raw_body=body,
            tools=tools if tools else None,
            session_scope=_session_scope(messages, tools if tools else None),
        )
        if not self.config.pool.submit(job):
            LOG.info(
                "POST /v1/chat/completions backend=busy status=429 tools=%s stream=%s latency_ms=0",
                len(tools),
                int(stream),
            )
            self._write_json(
                429,
                {"error": {"type": "busy", "message": "concurrency"}},
                retry_after_s=1.0,
            )
            return
        if stream:
            self._write_sse(job)
        elif not job.event.wait(self.config.timeout_s + 1.0):
            job.status = 504
            job.payload = {"error": {"type": "timeout", "message": "queue"}}
            self._write_json(504, job.payload)
        elif job.status != 200 or job.payload is None:
            self._write_json(
                job.status,
                job.payload or {"error": {"type": "cli_failed"}},
                retry_after_s=job.retry_after_s,
            )
        else:
            self._write_json(200, job.payload)
        served_logged = job.served_model or (
            str(job.payload.get("served_model") or "") if isinstance(job.payload, dict) else ""
        )
        LOG.info(
            "POST /v1/chat/completions backend=%s served_model=%s status=%s tools=%s stream=%s "
            "latency_ms=%.0f failover=%s",
            job.backend,
            served_logged or "unknown",
            job.status,
            len(tools),
            int(stream),
            job.latency_ms,
            job.failover,
        )


def serve(
    config: ShimConfig,
    *,
    port: int = DEFAULT_PORT,
    host: str = BIND_HOST,
) -> ThreadingHTTPServer:
    if host != BIND_HOST:
        raise SystemExit(f"cli_shim: bind is {BIND_HOST} only, not {host}")
    config.pool.start()
    handler = type("BoundHandler", (ShimHandler,), {"config": config})
    httpd = ThreadingHTTPServer((BIND_HOST, port), handler)
    LOG.info(
        "cli_shim listen=%s:%s timeout_s=%s concurrency=%s queue=%s",
        BIND_HOST,
        httpd.server_address[1],
        config.timeout_s,
        config.concurrency,
        config.queue_size,
    )
    return httpd


def main(argv: list[str] | None = None) -> int:
    refuse_anthropic_key()
    parser = argparse.ArgumentParser(description="DMS CLI chat shim (127.0.0.1 only)")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("CLI_SHIM_PORT", DEFAULT_PORT)),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(os.environ.get("CLI_SHIM_TIMEOUT_S", DEFAULT_TIMEOUT_S)),
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=_env_int(CONCURRENCY_ENVS, DEFAULT_CONCURRENCY),
    )
    parser.add_argument(
        "--queue",
        type=int,
        default=_env_opt_int(QUEUE_ENVS),
    )
    parser.add_argument(
        "--backoff",
        type=float,
        default=_env_float(BACKOFF_ENVS, DEFAULT_BACKOFF_S),
    )
    parser.add_argument(
        "--max-backoff",
        type=float,
        default=_env_float(MAX_BACKOFF_ENVS, DEFAULT_MAX_BACKOFF_S),
    )
    parser.add_argument(
        "--hops",
        type=str,
        default=_env_str(HOPS_ENVS, ""),
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    config = ShimConfig(
        timeout_s=args.timeout,
        concurrency=max(1, args.concurrency),
        queue_size=None if args.queue is None else max(0, args.queue),
        claude_bin=os.environ.get(CLAUDE_ENV, "claude"),
        cursor_bin=os.environ.get(CURSOR_ENV, "cursor-agent"),
        backoff_s=args.backoff,
        max_backoff_s=args.max_backoff,
        hops=args.hops or None,
    )
    httpd = serve(config, port=args.port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        LOG.info("cli_shim stop")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
