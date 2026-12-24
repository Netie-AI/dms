# ruff: noqa: E501
"""OpenVault stand-in of the team simulation: loopback in, the CLI shim out.

``/work/ctl/lane`` makes the AI lane misbehave: ``down`` (503), ``full`` (429),
``slow <seconds>``. Each call is logged with the ask in flight whose words it
carries, so calls per answer can be counted. No keys are held.
"""

from __future__ import annotations

import http.client
import json
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CTL = Path("/work/ctl/lane")
FLIGHT = Path("/work/inflight")
LOG = Path("/work/lane.jsonl")
SOCK = "/sock/shim.sock"


class Unix(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCK)


def tags(text: str) -> list[str]:
    found = []
    for f in list(FLIGHT.glob("*")):
        try:
            if json.dumps(f.read_text(), ensure_ascii=False)[1:-1] in text:
                found.append(f.name)
        except OSError:
            continue
    return found


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        return

    def _send(self, status: int, body: bytes) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def do_GET(self) -> None:  # noqa: N802
        # No tenant budget route, as the real OpenVault today: DMS counts its own limit.
        self._send(404, b'{"error":{"type":"not_found"}}')

    def do_POST(self) -> None:  # noqa: N802
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.startswith("/api/gate/check"):
            self._send(200, b'{"decision":"allow","allowed":true}')
            return
        if not self.path.startswith("/v1/chat/completions"):
            self._send(404, b'{"error":{"type":"not_found"}}')
            return
        body = json.loads(raw or b"{}")
        role = str(body.get("model") or "")
        started = time.time()
        mode = CTL.read_text().split() if CTL.exists() else []
        carried = tags(json.dumps(body.get("messages"), ensure_ascii=False))
        sent = body.get("messages") or [{}]
        # The first words of the prompt name the DMS step. Never the data.
        step = str(sent[0].get("content") or "")[:40] if sent[0].get("role") == "system" else ""
        tool = [t.get("function", {}).get("name") for t in body.get("tools") or []]
        step = f"{','.join(map(str, tool))} {step}".strip()
        if mode[:1] == ["down"]:
            status, out = 503, b'{"error":{"type":"upstream_unavailable"}}'
        elif mode[:1] == ["full"]:
            status, out = 429, b'{"error":{"type":"queue_full"}}'
        else:
            if mode[:1] == ["slow"]:
                time.sleep(float(mode[1]))
            body["model"] = "haiku" if role == "haiku" else "claude"
            fmt = body.pop("response_format", None)
            if isinstance(fmt, dict) and "json_schema" in fmt:
                body["messages"] = [
                    *body.get("messages", []),
                    {
                        "role": "user",
                        "content": "Reply with one JSON object and nothing else. It must "
                        "match this JSON Schema:\n" + json.dumps(fmt["json_schema"]["schema"]),
                    },
                ]
            try:
                con = Unix("shim", timeout=180)
                con.request("POST", "/v1/chat/completions", json.dumps(body).encode(),
                            {"Content-Type": "application/json"})
                res = con.getresponse()
                status, out = res.status, res.read()
                con.close()
            except OSError:
                status, out = 502, b'{"error":{"type":"upstream_unreachable"}}'
        with LOG.open("a") as fh:
            row = {"role": role, "step": step, "turns": len(sent), "status": status, "s": round(time.time() - started, 1),
                   "at": round(started, 2), "asks": carried}
            fh.write(json.dumps(row) + "\n")
        self._send(status, out)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8195), Handler).serve_forever()
