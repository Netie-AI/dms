"""Local mock of the Anthropic Messages API (NETIE_PROVIDER=mock, rung 2). Test-only.

Run:  python mock_anthropic.py --port 8790 [--host 127.0.0.1] [--fixtures DIR]
                               [--scenario NAME] [--log FILE.jsonl]

Without a scenario it echoes deterministically. With a scenario it replays
``<fixtures>/<scenario>/NN.resp.json`` for the Nth ``/v1/messages`` call. Auth is a
real gate: ``x-api-key`` (or ``Authorization: Bearer``, which anthropic SDK 2.x sends)
must equal ``common.MOCK_TEST_KEY`` on every ``/v1/*`` route.
Control endpoints (loopback clients only, no auth): ``POST /_mock/scenario``,
``GET /_mock/log``, ``POST /_mock/reset``.
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

try:  # imported as part of a package
    from . import common
except ImportError:  # run as a script, or tests put this directory on sys.path
    import common  # type: ignore[no-redef]

MODELS = (
    ("claude-opus-5-5", "Claude Opus 5.5"),
    ("claude-sonnet-5-5", "Claude Sonnet 5.5"),
    ("claude-haiku-5-5", "Claude Haiku 5.5"),
)
DEFAULT_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "provider"
_OWN_HEADERS = {common.PROVIDER_HEADER, "request-id"}
_SKIP_FIXTURE_HEADERS = {"content-length", "connection", "transfer-encoding", "date", "server"}


def key_ok(provided: str | None) -> bool:
    """The auth gate. Looked up at call time so a test can break it on purpose."""
    return provided == common.MOCK_TEST_KEY


def _canonical(body: Any) -> str:
    return json.dumps(body, sort_keys=True, separators=(",", ":"))


def _shape(body: dict[str, Any]) -> dict[str, Any]:
    msgs = body.get("messages") if isinstance(body.get("messages"), list) else []
    tools = body.get("tools") if isinstance(body.get("tools"), list) else []
    return {
        "model": body.get("model"),
        "n_messages": len(msgs),
        "roles": [m.get("role") for m in msgs if isinstance(m, dict)],
        "has_system": "system" in body,
        "tool_names": sorted(str(t.get("name")) for t in tools if isinstance(t, dict)),
        "stream": bool(body.get("stream")),
    }


def divergences(actual: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    a, e = _shape(actual), _shape(expected)
    return [f"{k}: expected {e[k]!r}, got {a[k]!r}" for k in a if a[k] != e[k]]


def validate_messages_body(body: Any) -> str | None:
    """None when valid, else the 400 message."""
    if not isinstance(body, dict):
        return "Request body must be a JSON object"
    if not isinstance(body.get("model"), str) or not body["model"]:
        return "model: Field required"
    mt = body.get("max_tokens")
    if isinstance(mt, bool) or not isinstance(mt, int) or mt <= 0:
        return "max_tokens: Input should be a valid integer greater than 0"
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return "messages: at least one message is required"
    for i, m in enumerate(msgs):
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            return f"messages.{i}.role: Input should be 'user' or 'assistant'"
        if "content" not in m:
            return f"messages.{i}.content: Field required"
    if msgs[0]["role"] != "user":
        return "messages: first message must use the 'user' role"
    return None


class MockServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], fixtures_dir: Path, log_path: str | None = None):
        host = addr[0]
        self.address_family = socket.AF_INET6 if ":" in host else socket.AF_INET
        super().__init__(addr, _Handler)
        self.fixtures_dir = Path(fixtures_dir)
        self.log_path = log_path
        self.lock = threading.Lock()
        self.counter = 0
        self.scenario: str | None = None
        self.calls = 0
        self.log: list[dict[str, Any]] = []

    def next_counter(self) -> int:
        with self.lock:
            self.counter += 1
            return self.counter

    def set_scenario(self, name: str | None) -> None:
        if name is not None and not (self.fixtures_dir / name).is_dir():
            raise KeyError(name)
        with self.lock:
            self.scenario = name
            self.calls = 0

    def reset(self) -> None:
        with self.lock:
            self.scenario = None
            self.calls = 0
            self.log.clear()

    def record(self, entry: dict[str, Any]) -> None:
        with self.lock:
            self.log.append(entry)
            if self.log_path:
                with open(self.log_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry) + "\n")


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: MockServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        pass

    # ---- plumbing -----------------------------------------------------------------
    def _headers_common(self) -> None:
        self.send_header(common.PROVIDER_HEADER, "mock")
        self.send_header("request-id", self._rid)

    def _json(self, status: int, body: Any, extra: dict[str, str] | None = None) -> None:
        self._status = status
        raw = json.dumps(body).encode()
        self.send_response(status)
        sent = {"content-type": "application/json"}
        for k, v in (extra or {}).items():
            if k.lower() not in _SKIP_FIXTURE_HEADERS | _OWN_HEADERS:
                sent[k.lower()] = v
        for k, v in sent.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self._headers_common()
        self.end_headers()
        self.wfile.write(raw)

    def _error(self, status: int, message: str) -> None:
        self._json(status, common.error_body(status, message, self._rid))

    def _sse(self, events: list[dict[str, Any]], status: int = 200,
             extra: dict[str, str] | None = None, cut_after: int | None = None) -> None:
        self._status = status
        self.send_response(status)
        sent = {"content-type": "text/event-stream", "cache-control": "no-cache"}
        for k, v in (extra or {}).items():
            if k.lower() not in _SKIP_FIXTURE_HEADERS | _OWN_HEADERS:
                sent[k.lower()] = v
        for k, v in sent.items():
            self.send_header(k, v)
        self.send_header("Connection", "close")
        self._headers_common()
        self.end_headers()
        self.close_connection = True
        if cut_after is not None:
            events = events[:cut_after]
        for frame in common.encode_sse(events):
            self.wfile.write(frame)
        self.wfile.flush()
        if cut_after is not None:  # abrupt close, no message_stop
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.connection.close()

    # ---- dispatch -----------------------------------------------------------------
    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def _dispatch(self, method: str) -> None:
        self._rid = f"req_mock_{self.server.next_counter():06d}"
        self._status = 0
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        path = urlsplit(self.path).path
        if path.startswith("/_mock/"):
            self._control(method, path, raw)
        elif path.startswith("/v1/"):
            self._api(method, path, raw)
        else:
            self._error(404, f"Not found: {path}")

    # ---- control ------------------------------------------------------------------
    def _control(self, method: str, path: str, raw: bytes) -> None:
        try:
            loop = ipaddress.ip_address(self.client_address[0].split("%")[0]).is_loopback
        except ValueError:
            loop = False
        if not loop:
            self._error(403, "control endpoints are loopback only")
            return
        if method == "POST" and path == "/_mock/scenario":
            try:
                name = json.loads(raw or b"{}").get("name")
            except (ValueError, AttributeError):
                self._error(400, "body must be JSON {\"name\": <scenario>|null}")
                return
            try:
                self.server.set_scenario(name)
            except KeyError:
                self._error(404, f"unknown scenario {name!r}")
                return
            self._json(200, {"scenario": name})
        elif method == "GET" and path == "/_mock/log":
            with self.server.lock:
                self._json(200, list(self.server.log))
        elif method == "POST" and path == "/_mock/reset":
            self.server.reset()
            self._json(200, {"reset": True})
        else:
            self._error(404, f"Not found: {path}")

    # ---- /v1 ----------------------------------------------------------------------
    def _api(self, method: str, path: str, raw: bytes) -> None:
        entry: dict[str, Any] = {
            "ts": time.time(), "method": method, "path": path, "scenario": self.server.scenario,
            "call": 0, "headers": common.redact_headers(self.headers), "body": None,
            "status": 0, "divergence": [],
        }
        try:
            self._api_inner(method, path, raw, entry)
        finally:
            entry["status"] = self._status
            self.server.record(entry)

    def _api_inner(self, method: str, path: str, raw: bytes, entry: dict[str, Any]) -> None:
        cred = self.headers.get("x-api-key")
        if cred is None:  # anthropic SDK >= 2.x sends the key as "Authorization: Bearer <key>"
            auth = self.headers.get("Authorization") or ""
            cred = auth[7:] if auth.lower().startswith("bearer ") else None
        if not key_ok(cred):  # the gate, before anything else
            self._error(401, "invalid x-api-key")
            return
        if not self.headers.get("anthropic-version"):
            self._error(400, "anthropic-version: header is required")
            return
        if method == "GET" and path == common.MODELS_PATH:
            data = [{"type": "model", "id": i, "display_name": d,
                     "created_at": "2026-01-01T00:00:00Z"}
                    for i, d in MODELS]
            self._json(200, {"data": data, "has_more": False,
                             "first_id": data[0]["id"], "last_id": data[-1]["id"]})
            return
        if method == "POST" and path == common.MESSAGES_PATH:
            self._messages(raw, entry)
            return
        self._error(404, f"Not found: {path}")

    def _messages(self, raw: bytes, entry: dict[str, Any]) -> None:
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            self._error(400, "Request body must be valid JSON")
            return
        entry["body"] = body
        problem = validate_messages_body(body)
        if problem:
            self._error(400, problem)
            return
        srv = self.server
        with srv.lock:
            scenario = srv.scenario
            srv.calls += 1
            call = srv.calls
        entry["scenario"], entry["call"] = scenario, call
        stream = bool(body.get("stream"))
        if scenario is None:
            msg = self._echo_message(body, raw)
            if stream:
                self._sse(common.sse_events_from_message(msg))
            else:
                self._json(200, msg)
            return
        sdir = srv.fixtures_dir / scenario
        total = len(list(sdir.glob("[0-9][0-9].resp.json")))
        resp_path = sdir / f"{call:02d}.resp.json"
        if not resp_path.is_file():
            self._error(500, f"mock: scenario {scenario} exhausted after {total} calls")
            return
        req_path = sdir / f"{call:02d}.req.json"
        if req_path.is_file():
            exp = json.loads(req_path.read_text(encoding="utf-8")).get("body") or {}
            entry["divergence"] = divergences(body, exp)
        fx = json.loads(resp_path.read_text(encoding="utf-8"))
        status = int(fx.get("status", 200))
        headers = {str(k): str(v) for k, v in (fx.get("headers") or {}).items()}
        if "sse" in fx:
            if not stream:
                self._error(500, f"mock: fixture {call:02d} is a stream, request was not")
                return
            cut = fx.get("cut_after")
            self._sse(fx["sse"], status, headers, cut if isinstance(cut, int) else None)
            return
        out = fx.get("body")
        if isinstance(out, dict) and out.get("type") == "error":
            out = {**out}
            out.setdefault("request_id", self._rid)
        if stream and status == 200 and isinstance(out, dict) and out.get("type") == "message":
            self._sse(common.sse_events_from_message(out), 200, headers)
            return
        self._json(status, out, headers)

    def _echo_message(self, body: dict[str, Any], raw: bytes) -> dict[str, Any]:
        digest = hashlib.sha256(_canonical(body).encode()).hexdigest()[:12]
        text = "MOCK reply " + digest
        return {
            "id": f"msg_mock_{self.server.next_counter():06d}", "type": "message",
            "role": "assistant",
            "model": body["model"], "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": max(1, len(_canonical(body)) // 4),
                      "output_tokens": max(1, len(text) // 4)},
        }


def make_server(host: str, port: int, fixtures_dir: Path | str | None = None,
                scenario: str | None = None, log_path: str | None = None) -> MockServer:
    common.require_loopback(host)
    srv = MockServer((host, port), Path(fixtures_dir or DEFAULT_FIXTURES), log_path)
    try:
        srv.set_scenario(scenario)
    except KeyError:
        srv.server_close()
        raise
    return srv


def serve_in_thread(host: str = "127.0.0.1", port: int = 0, fixtures_dir: Path | str | None = None,
                    scenario: str | None = None,
                    log_path: str | None = None) -> tuple[MockServer, str]:
    srv = make_server(host, port, fixtures_dir, scenario, log_path)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    bound = srv.server_address[1]
    shown = f"[{host}]" if ":" in host else host
    return srv, f"http://{shown}:{bound}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--fixtures", default=str(DEFAULT_FIXTURES))
    ap.add_argument("--scenario", default=None)
    ap.add_argument("--log", default=None)
    args = ap.parse_args(argv)
    try:
        srv = make_server(args.host, args.port, args.fixtures, args.scenario, args.log)
    except common.NonLoopbackBind as exc:
        print(exc, file=sys.stderr)
        return 2
    except KeyError as exc:
        print(f"unknown scenario {exc}", file=sys.stderr)
        return 2
    port = srv.server_address[1]
    print(f"mock anthropic on http://{args.host}:{port} scenario={args.scenario}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
