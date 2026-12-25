"""OpenVault stand-in for the client rehearsal. Loopback only, no keys.

DMS asks OpenVault for a role (``sql``, ...). This forwards the call to the CLI
shim as the model ``claude`` (``haiku`` when the caller asks for haiku), and
answers the leave gate with allow. While ``/work/lane_down`` exists every model
call is refused with 503, which is how the rehearsal takes the AI lane away
without touching the shared shim.
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DOWN = Path("/work/lane_down")
LOG = Path("/work/lane.jsonl")


class Handler(BaseHTTPRequestHandler):
    upstream = ""

    def log_message(self, *args: object) -> None:
        return

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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
        if DOWN.exists():
            status, out = 503, b'{"error":{"type":"upstream_unavailable"}}'
        else:
            body["model"] = "haiku" if role == "haiku" else "claude"
            fmt = body.pop("response_format", None)
            if isinstance(fmt, dict) and "json_schema" in fmt:
                # A provider enforces the schema; the CLI shim can only be told it.
                body["messages"] = [
                    *body.get("messages", []),
                    {
                        "role": "user",
                        "content": "Reply with one JSON object and nothing else. It must "
                        "match this JSON Schema:\n" + json.dumps(fmt["json_schema"]["schema"]),
                    },
                ]
            req = urllib.request.Request(
                self.upstream + "/v1/chat/completions",
                data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(req, timeout=180) as res:
                    status, out = res.status, res.read()
            except urllib.error.HTTPError as exc:
                status, out = exc.code, exc.read()
            except OSError:
                status, out = 502, b'{"error":{"type":"upstream_unreachable"}}'
        with LOG.open("a") as fh:
            row = {"role": role, "status": status, "s": round(time.time() - started, 1)}
            row["at"] = round(started, 2)
            row["reply"] = _reply_head(out)
            fh.write(json.dumps(row) + "\n")
        self._send(status, out)


def _reply_head(out: bytes) -> str:
    """Start of the model's reply, to read why a turn ran no SQL. Synthetic data only."""
    try:
        message = json.loads(out)["choices"][0]["message"]
    except (ValueError, KeyError, IndexError, TypeError):
        return out[:200].decode("utf-8", "replace")
    return json.dumps(message)[:700]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8195)
    ap.add_argument("--upstream", required=True)
    args = ap.parse_args()
    Handler.upstream = args.upstream.rstrip("/")
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
