#!/usr/bin/env python3
"""OpenAI-compatible chat shim for DMS demo/test hops.

POST /v1/chat/completions (stream and non-stream) runs ``claude -p`` then
fails over to ``cursor-agent -p``. It never calls the Anthropic API and
refuses to start when ANTHROPIC_API_KEY is set. Bind is 127.0.0.1 only.

A bounded worker pool (DMS_SHIM_CONCURRENCY) plus a request queue keep
CLI processes off the HTTP threads. Workers reuse a CLI session when the
binary returns a session_id. Logs name backend and latency_ms, never
prompt bodies.

Swap: a customer install leaves this process off and uses OpenVault.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

LOG = logging.getLogger("cli_shim")
BIND_HOST = "127.0.0.1"
DEFAULT_PORT = 8091
DEFAULT_TIMEOUT_S = 120.0
DEFAULT_CONCURRENCY = 2
ANTHROPIC_ENV = "ANTHROPIC_API_KEY"
CLAUDE_ENV = "CLI_SHIM_CLAUDE"
CURSOR_ENV = "CLI_SHIM_CURSOR_AGENT"
CONCURRENCY_ENVS = ("DMS_SHIM_CONCURRENCY", "CLI_SHIM_CONCURRENCY")
QUEUE_ENV = "DMS_SHIM_QUEUE"
JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)
FAILOVER_STATUSES = frozenset({429, 502, 504})
RATE_MARKERS = ("rate limit", "rate_limit", "overloaded", "too many requests")

_TOOLS_INSTRUCTION = (
    "Reply with one JSON object and nothing else. "
    'To call tools: {"tool_calls":[{"id":"call_1","name":"NAME","arguments":{}}]}. '
    'To answer: {"content":"..."}.'
)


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


class ShimConfig:
    def __init__(
        self,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        concurrency: int = DEFAULT_CONCURRENCY,
        queue_size: int | None = None,
        claude_bin: str = "claude",
        cursor_bin: str = "cursor-agent",
    ) -> None:
        self.timeout_s = max(0.2, float(timeout_s))
        self.concurrency = max(1, int(concurrency))
        extra = self.concurrency * 4 if queue_size is None else max(0, int(queue_size))
        self.queue_size = extra
        self.claude_bin = claude_bin
        self.cursor_bin = cursor_bin
        self.slots = threading.BoundedSemaphore(self.concurrency + self.queue_size)
        self.pool = WorkerPool(self)


class Job:
    def __init__(
        self, prompt: str, model: str, had_tools: bool, *, session_scope: str = ""
    ) -> None:
        self.prompt = prompt
        self.model = model
        self.had_tools = had_tools
        self.session_scope = session_scope
        self.event = threading.Event()
        self.status = 502
        self.payload: dict[str, Any] | None = None
        self.backend = "none"
        self.latency_ms = 0.0
        self.failover = 0
        self.progress = "queued"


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
        sessions: dict[str, str] = {}
        while True:
            job = self.queue.get()
            if job is None:
                return
            try:
                _run_job(job, self.config, sessions)
            except Exception:
                job.status = 502
                job.payload = {"error": {"type": "cli_failed", "message": "cli"}}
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


def backend_chain(model: str) -> list[str]:
    first = choose_backend(model)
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


def _system_scope(messages: list[Any]) -> str:
    sys_parts = [
        _text(item.get("content"))
        for item in messages
        if isinstance(item, dict) and str(item.get("role") or "") == "system"
    ]
    joined = "\n".join(p for p in sys_parts if p).strip()
    if not joined:
        return ""
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def build_prompt(messages: list[Any], tools: list[Any] | None) -> str:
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
            if calls:
                parts.append("Assistant tool_calls:\n" + json.dumps(calls, ensure_ascii=True))
            content = _text(item.get("content"))
            if content:
                parts.append("Assistant:\n" + content)
        elif role == "tool":
            call_id = str(item.get("tool_call_id") or "")
            parts.append(f"Tool result id={call_id}:\n" + _text(item.get("content")))
        else:
            parts.append(f"{role}:\n" + _text(item.get("content")))
    return "\n\n".join(parts)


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


def parse_cli_output(raw: str, *, had_tools: bool) -> dict[str, Any] | None:
    """OpenAI message dict, or None when tools were required and output is not JSON."""
    data = _extract_json(raw)
    if data is None:
        if had_tools:
            return None
        return {"role": "assistant", "content": raw.strip()}
    calls = data.get("tool_calls")
    if isinstance(calls, list) and calls:
        shaped: list[dict[str, Any]] = []
        for index, call in enumerate(calls):
            if not isinstance(call, dict):
                continue
            name = str(call.get("name") or "")
            if not name and isinstance(call.get("function"), dict):
                name = str(call["function"].get("name") or "")
            args = call.get("arguments")
            if args is None and isinstance(call.get("function"), dict):
                args = call["function"].get("arguments")
            call_id = str(call.get("id") or f"call_{index + 1}")
            shaped.append(
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": _arguments_string(args)},
                }
            )
        if shaped:
            return {"role": "assistant", "content": None, "tool_calls": shaped}
    content = data.get("content")
    if isinstance(content, str):
        return {"role": "assistant", "content": content}
    if had_tools:
        return None
    return {"role": "assistant", "content": raw.strip()}


def openai_completion(
    message: dict[str, Any], *, model: str = "", backend: str = ""
) -> dict[str, Any]:
    reason = "tool_calls" if message.get("tool_calls") else "stop"
    if backend == "cursor-agent":
        provider = "cursor-agent"
    elif backend == "claude":
        provider = "claude-code"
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
        delta["tool_calls"] = message["tool_calls"]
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


def run_cli(
    backend: str,
    prompt: str,
    config: ShimConfig,
    *,
    resume_id: str | None = None,
) -> tuple[int, str]:
    binary = config.claude_bin if backend == "claude" else config.cursor_bin
    argv = [binary, "-p"]
    if backend == "claude":
        argv.extend(["--output-format", "json"])
    if resume_id:
        argv.extend(["--resume", resume_id])
    argv.append(prompt)
    try:
        completed = subprocess.run(
            argv,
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
    raw = (completed.stdout or "") + (completed.stderr or "")
    if completed.returncode != 0:
        if _looks_rate_limited(raw):
            return 429, raw
        return 502, raw
    if _looks_rate_limited(raw):
        return 429, raw
    return 200, completed.stdout or ""


def _run_job(job: Job, config: ShimConfig, sessions: dict[str, str]) -> None:
    started = time.monotonic()
    chain = backend_chain(job.model)
    last_status = 502
    last_raw = ""
    used = chain[0]
    for index, backend in enumerate(chain):
        job.progress = f"backend={backend}"
        job.backend = backend
        used = backend
        skey = f"{backend}:{job.session_scope}" if job.session_scope else backend
        resume = sessions.get(skey)
        status, raw = run_cli(backend, job.prompt, config, resume_id=resume)
        if status != 200 and resume:
            status, raw = run_cli(backend, job.prompt, config, resume_id=None)
        if status == 200:
            last_status, last_raw = status, raw
            inner, sid = unwrap_cli_envelope(raw)
            if sid:
                sessions[skey] = sid
            message = parse_cli_output(inner, had_tools=job.had_tools)
            if message is None or _message_empty(message):
                LOG.info("empty_reply backend=%s", backend)
                last_status, last_raw = 502, raw
                if index + 1 < len(chain):
                    job.failover = index + 1
                    continue
            else:
                job.status = 200
                job.payload = openai_completion(
                    message, model=job.model, backend=backend
                )
                job.latency_ms = (time.monotonic() - started) * 1000.0
                job.failover = index
                job.progress = f"backend={backend} done"
                return
        last_status, last_raw = status, raw
        walk = status in FAILOVER_STATUSES or _looks_rate_limited(raw)
        if walk and index + 1 < len(chain):
            job.failover = index + 1
            continue
        break
    job.status = last_status
    job.backend = used
    job.latency_ms = (time.monotonic() - started) * 1000.0
    job.payload = {"error": {"type": "cli_failed", "message": "cli"}}
    job.progress = f"backend={used} failed"
    _ = last_raw


def handle_chat(body: dict[str, Any], config: ShimConfig) -> tuple[int, dict[str, Any] | None, str]:
    messages = body.get("messages")
    if not isinstance(messages, list):
        return 400, {"error": {"type": "invalid_request", "message": "messages"}}, "bad_request"
    tools = body.get("tools") if isinstance(body.get("tools"), list) else None
    job = Job(
        build_prompt(messages, tools),
        str(body.get("model") or "claude"),
        bool(tools),
        session_scope=_system_scope(messages),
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

    def _write_json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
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
        self._write_json(
            200,
            {
                "ok": True,
                "backend": "cli-shim",
                "concurrency": self.config.concurrency,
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
        tools = body.get("tools") if isinstance(body.get("tools"), list) else []
        stream = bool(body.get("stream"))
        job = Job(
            build_prompt(messages, tools if tools else None),
            str(body.get("model") or "claude"),
            bool(tools),
            session_scope=_system_scope(messages),
        )
        if not self.config.pool.submit(job):
            LOG.info(
                "POST /v1/chat/completions backend=busy status=429 tools=%s stream=%s latency_ms=0",
                len(tools),
                int(stream),
            )
            self._write_json(429, {"error": {"type": "busy", "message": "concurrency"}})
            return
        if stream:
            self._write_sse(job)
        elif not job.event.wait(self.config.timeout_s + 1.0):
            job.status = 504
            job.payload = {"error": {"type": "timeout", "message": "queue"}}
            self._write_json(504, job.payload)
        elif job.status != 200 or job.payload is None:
            self._write_json(job.status, job.payload or {"error": {"type": "cli_failed"}})
        else:
            self._write_json(200, job.payload)
        LOG.info(
            "POST /v1/chat/completions backend=%s status=%s tools=%s stream=%s "
            "latency_ms=%.0f failover=%s",
            job.backend,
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
        default=_env_int(QUEUE_ENV, DEFAULT_CONCURRENCY * 4),
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    config = ShimConfig(
        timeout_s=args.timeout,
        concurrency=max(1, args.concurrency),
        queue_size=max(0, args.queue),
        claude_bin=os.environ.get(CLAUDE_ENV, "claude"),
        cursor_bin=os.environ.get(CURSOR_ENV, "cursor-agent"),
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
