"""Anthropic Messages stand-in answered by ``claude -p`` on the plan login (rung 3).

PROVIDER: claude-cli. Test-only: never shipped, never serves other users (startup
refuses any non-loopback bind), never ``--bare`` (it would ignore the plan login).
Real inference through a CLI is slow and serial, so one request runs at a time.

Wire: ``POST /v1/messages`` and ``GET /v1/models`` as the Messages API documents them,
``x-api-key`` (or ``Authorization: Bearer``, which SDK 2.x sends) is checked
against env ``CLAUDE_CLI_SHIM_KEY`` (any local random string).
Every response carries ``x-netie-provider: claude-cli``; replies add
``x-netie-served-model: claude-cli/<alias>`` so nobody mistakes them for the API.

Streaming is synthesized: ``claude`` runs once to completion, then the finished
message is replayed as an SSE stream (``common.sse_events_from_message``). There is
no token-by-token latency.

Tools: the model gets no tools in the CLI (``--tools ""``). ``tools`` in the request
become a JSON reply protocol (``--json-schema``): the model lists calls as data and
the shim turns them into ``tool_use`` blocks.

Env: CLAUDE_CLI_SHIM_KEY (required), SHIM_CLAUDE (claude executable), SHIM_TIMEOUT_S
(240), SHIM_DEFAULT_MODEL (sonnet).

    python claude_cli_messages.py --port 8791 [--host 127.0.0.1] [--log calls.jsonl]
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

HERE = Path(__file__).resolve().parent
NEUTRAL = HERE / ".neutral"
MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]

_RUN_LOCK = threading.Lock()  # one claude -p at a time
_LOG_LOCK = threading.Lock()
_COUNTER_LOCK = threading.Lock()
_COUNTER = [0]
_LOG_PATH: list[Path | None] = [None]

TOOL_PROTOCOL = (
    "\n\n---\nHow functions work here. You have no tools in this session and must not "
    "try to use any. The caller can run the functions listed below for you. Your whole "
    "reply is one JSON object with two fields. To ask the caller to run functions, list "
    "them in its tool_calls array (name plus an arguments object; this is plain data in "
    "your answer, not a tool use) and set content to null. Their results come back as "
    "'tool result' turns in the next message. When you have what you need, set content "
    "to your final answer and tool_calls to []. Follow the instructions above for what "
    "the final content must say.\nFunctions the caller can run:\n"
)
TOOL_REPLY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "content": {"type": ["string", "null"]},
        "tool_calls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "arguments": {"type": "object"}},
                "required": ["name", "arguments"],
            },
        },
    },
    "required": ["content", "tool_calls"],
}


class ClaudeFailure(Exception):
    """claude -p failed; message is already short and scrubbed."""


def _timeout_s() -> float:
    return float(os.environ.get("SHIM_TIMEOUT_S", "240"))


def claude_exe() -> str:
    return os.environ.get("SHIM_CLAUDE") or shutil.which("claude") or "claude"


def model_alias(model: str) -> str:
    low = (model or "").lower()
    for alias in ("opus", "sonnet", "haiku"):
        if alias in low:
            return alias
    return os.environ.get("SHIM_DEFAULT_MODEL", "sonnet")


def claude_command(model_alias: str, system_file: str, schema: dict[str, Any] | None) -> list[str]:
    """The argv for one call. No --bare, no shell, no built-in tools, no MCP."""
    cmd = [
        claude_exe(), "-p", "--output-format", "json", "--model", model_alias,
        "--tools", "", "--setting-sources", "", "--strict-mcp-config",
        "--no-session-persistence", "--system-prompt-file", system_file,
    ]
    if schema is not None:
        cmd += ["--json-schema", json.dumps(schema, separators=(",", ":"))]
    return cmd


def _scrub(text: str) -> str:
    out = (text or "")[-300:]
    key = os.environ.get("CLAUDE_CLI_SHIM_KEY")
    if key:
        out = out.replace(key, "<SHIM_KEY>")
    return out.strip()


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(b.get("text") or "") if isinstance(b, dict) else str(b) for b in content
        )
    return "" if content is None else json.dumps(content, ensure_ascii=False)


def system_text(system: Any) -> str:
    return _text(system) if system else ""


def _block_text(msg: dict[str, Any]) -> str:
    content = msg.get("content")
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for b in content or []:
        kind = b.get("type")
        if kind == "text":
            parts.append(str(b.get("text") or ""))
        elif kind == "tool_use":
            parts.append(f"tool_use {b.get('id')} {b.get('name')} "
                         + json.dumps(b.get("input") or {}, ensure_ascii=False))
        elif kind == "tool_result":
            parts.append(f"### tool result ({b.get('tool_use_id')})\n{_text(b.get('content'))}")
    return "\n".join(parts)


def transcript(messages: list[dict[str, Any]]) -> str:
    if len(messages) == 1 and messages[0].get("role") == "user":
        content = messages[0].get("content")
        if isinstance(content, str) or all(
            isinstance(b, dict) and b.get("type") == "text" for b in content or []
        ):
            return _block_text(messages[0])
    turns = []
    for m in messages:
        body = _block_text(m)
        if body.startswith("### tool result"):
            turns.append(body)
        else:
            turns.append(f"### {m.get('role')}\n{body}")
    return "\n\n".join(turns) + "\n\n### assistant (your turn)\n"


def validate(body: Any) -> str | None:
    if not isinstance(body, dict):
        return "request body must be a JSON object"
    if not isinstance(body.get("model"), str) or not body["model"]:
        return "model: Field required"
    mt = body.get("max_tokens")
    if not isinstance(mt, int) or isinstance(mt, bool) or mt <= 0:
        return "max_tokens: Input should be a positive integer"
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return "messages: at least one message is required"
    if any(not isinstance(m, dict) or m.get("role") not in ("user", "assistant") for m in msgs):
        return "messages: each message needs role 'user' or 'assistant'"
    if msgs[0]["role"] != "user":
        return "messages: first message must use the 'user' role"
    return None


def run_claude(
    system: str, prompt: str, alias: str, schema: dict[str, Any] | None
) -> dict[str, Any]:
    NEUTRAL.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", suffix=".txt", delete=False, encoding="utf-8", dir=str(NEUTRAL)
    ) as fh:
        fh.write(system or "You are a helpful assistant.")
        sys_path = fh.name
    try:
        with _RUN_LOCK:
            try:
                proc = subprocess.run(
                    claude_command(alias, sys_path, schema), input=prompt, check=False,
                    timeout=_timeout_s(), capture_output=True, text=True, encoding="utf-8",
                    cwd=str(NEUTRAL),
                )
            except subprocess.TimeoutExpired as exc:
                raise ClaudeFailure(f"claude -p timed out after {_timeout_s():g}s") from exc
            except OSError as exc:
                raise ClaudeFailure(f"cannot run claude: {_scrub(str(exc))}") from exc
    finally:
        try:
            os.unlink(sys_path)
        except OSError:
            pass
    if proc.returncode != 0 and not (proc.stdout or "").strip():
        raise ClaudeFailure(f"claude exit {proc.returncode}: {_scrub(proc.stderr)}")
    try:
        out = json.loads(proc.stdout)
    except ValueError as exc:
        raise ClaudeFailure("claude output was not JSON") from exc
    if not isinstance(out, dict):
        raise ClaudeFailure("claude output was not a JSON object")
    if out.get("is_error"):
        raise ClaudeFailure("claude error: " + _scrub(str(out.get("result") or out.get("subtype"))))
    return out


def _loads(text: str) -> Any:
    text = (text or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except ValueError:
                return None
    return None


def build_message(body: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Run claude for a validated request; return (Message dict, alias)."""
    alias = model_alias(body["model"])
    system = system_text(body.get("system"))
    prompt = transcript(body["messages"])
    tools = body.get("tools") or []
    schema = None
    if tools:
        listed = [{"name": t.get("name"), "description": t.get("description"),
                   "parameters": t.get("input_schema")} for t in tools]
        system += TOOL_PROTOCOL + json.dumps(listed, ensure_ascii=False, indent=1)
        schema = TOOL_REPLY_SCHEMA
    out = run_claude(system, prompt, alias, schema)
    text = out.get("result") or ""
    content: list[dict[str, Any]] = []
    stop = "end_turn"
    if tools:
        obj = out.get("structured_output")
        if not isinstance(obj, dict):
            obj = _loads(text)
        obj = obj or {}
        said = obj.get("content") if "content" in obj else (None if obj else text)
        if said:
            shown = said if isinstance(said, str) else json.dumps(said)
            content.append({"type": "text", "text": shown})
        for call in obj.get("tool_calls") or []:
            content.append({"type": "tool_use", "id": "toolu_" + uuid.uuid4().hex[:24],
                            "name": call.get("name"), "input": call.get("arguments") or {}})
            stop = "tool_use"
    else:
        content.append({"type": "text", "text": text})
    usage = out.get("usage") or {}
    pin = sum(int(usage.get(k) or 0) for k in
              ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    msg = {
        "id": "msg_cli_" + uuid.uuid4().hex[:16], "type": "message", "role": "assistant",
        "model": body["model"], "content": content, "stop_reason": stop, "stop_sequence": None,
        "usage": {"input_tokens": pin, "output_tokens": int(usage.get("output_tokens") or 0)},
    }
    return msg, alias


def _log(entry: dict[str, Any]) -> None:
    path = _LOG_PATH[0]
    if path is None:
        return
    with _LOG_LOCK, path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _rid(self) -> str:
        with _COUNTER_LOCK:
            _COUNTER[0] += 1
            return f"req_cli_{_COUNTER[0]}"

    def _send(self, status: int, obj: dict[str, Any], rid: str,
              extra: dict[str, str] | None = None) -> None:
        data = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header(common.PROVIDER_HEADER, "claude-cli")
        self.send_header("request-id", rid)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _fail(self, status: int, message: str, rid: str) -> None:
        self._send(status, common.error_body(status, message, rid), rid)

    def _auth(self, rid: str) -> str | None:
        """Return None if allowed, else the redacted key label after sending 401/400."""
        got = self.headers.get("x-api-key") or ""
        bearer = self.headers.get("Authorization") or ""
        if not got and bearer.startswith("Bearer "):  # anthropic SDK 2.x sends the key as a bearer
            got = bearer[len("Bearer "):]
        want = os.environ.get("CLAUDE_CLI_SHIM_KEY", "")
        ok = bool(want) and hmac.compare_digest(got.encode(), want.encode())
        label = "<SHIM_KEY>" if ok else "<WRONG_KEY>"
        if not ok:
            self._fail(401, "invalid x-api-key", rid)
            return label
        if not self.headers.get("anthropic-version"):
            self._fail(400, "anthropic-version header is required", rid)
            return label
        return None

    def do_GET(self) -> None:
        rid = self._rid()
        path = self.path.split("?")[0].rstrip("/")
        if path in ("/health", "/healthz", ""):
            self._send(200, {"ok": True, "provider": "claude-cli"}, rid)
            return
        if path == common.MODELS_PATH:
            if self._auth(rid) is not None:
                return
            data = [{"type": "model", "id": m, "display_name": m,
                     "created_at": "2026-01-01T00:00:00Z"} for m in MODELS]
            self._send(200, {"data": data, "has_more": False,
                             "first_id": MODELS[0], "last_id": MODELS[-1]}, rid)
            return
        self._fail(404, f"no route {path}", rid)

    def do_POST(self) -> None:
        rid = self._rid()
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        path = self.path.split("?")[0].rstrip("/")
        if path != common.MESSAGES_PATH:
            self._fail(404, f"no route {path}", rid)
            return
        label = self._auth(rid)
        if label is not None:
            _log({"ts": time.time(), "path": path, "key": label, "status": 401})
            return
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            self._fail(400, "request body is not valid JSON", rid)
            return
        problem = validate(body)
        if problem:
            self._fail(400, problem, rid)
            return
        t0 = time.monotonic()
        try:
            msg, alias = build_message(body)
        except ClaudeFailure as exc:
            _log({"ts": time.time(), "path": path, "key": "<SHIM_KEY>", "status": 500,
                  "error": str(exc), "request": body})
            self._fail(500, str(exc), rid)
            return
        except Exception as exc:  # noqa: BLE001
            _log({"ts": time.time(), "path": path, "key": "<SHIM_KEY>", "status": 500,
                  "error": _scrub(str(exc))})
            self._fail(500, "shim error: " + _scrub(str(exc)), rid)
            return
        _log({"ts": time.time(), "path": path, "key": "<SHIM_KEY>", "status": 200,
              "secs": round(time.monotonic() - t0, 2), "request": body, "reply": msg})
        served = {"x-netie-served-model": f"claude-cli/{alias}"}
        if not body.get("stream"):
            self._send(200, msg, rid, served)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header(common.PROVIDER_HEADER, "claude-cli")
        self.send_header("request-id", rid)
        for k, v in served.items():
            self.send_header(k, v)
        self.end_headers()
        self.close_connection = True
        for frame in common.encode_sse(common.sse_events_from_message(msg)):
            self.wfile.write(frame)
        self.wfile.flush()


def make_server(host: str, port: int, log: str | Path | None = None) -> ThreadingHTTPServer:
    common.require_loopback(host)
    if not os.environ.get("CLAUDE_CLI_SHIM_KEY"):
        raise SystemExit(_no_key())
    if log:
        _LOG_PATH[0] = Path(log)
        _LOG_PATH[0].parent.mkdir(parents=True, exist_ok=True)
    NEUTRAL.mkdir(parents=True, exist_ok=True)
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    return srv


def _no_key() -> int:
    print("CLAUDE_CLI_SHIM_KEY is required (any local random string; not a real key)",
          file=sys.stderr)
    return 2


def serve_in_thread(host: str = "127.0.0.1", port: int = 0,
                    log: str | Path | None = None) -> tuple[ThreadingHTTPServer, str]:
    srv = make_server(host, port, log)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://{host}:{srv.server_address[1]}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--log", default=None)
    args = ap.parse_args(argv)
    try:
        srv = make_server(args.host, args.port, args.log)
    except common.NonLoopbackBind as exc:
        print(exc, file=sys.stderr)
        return 2
    print(f"claude-cli messages shim on {args.host}:{args.port} (loopback only)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
