#!/usr/bin/env python3
"""Standalone loopback Cortex contract HTTP stub for NAS-offline VM API proofs.

Serves only the HTTP endpoints DMS calls for compliance gating and append-only
audit pointers when the founder's NAS Cortex service (:8010) is offline:
  - GET  /health
  - POST /dms/tasks/choose          (F5 compliance gate call-through)
  - POST /v1/contract/ledger/append (append-only JSONL audit log on disk)
  - GET  /v1/contract/ledger/verify
  - POST /v1/contract/submit        (session bind ack)
  - POST /v1/contract/ask           (returns ABSTAIN so rule lanes never answer)

Never imported by `apps/` or `packages/`. Loopback 127.0.0.1 only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


class _State:
    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.entries = 0
        self.last_hash = "0" * 64

    def append(self, record: dict[str, Any]) -> tuple[str, str]:
        with self.lock:
            self.entries += 1
            entry_id = f"led_{self.entries:06d}_{uuid.uuid4().hex[:8]}"
            raw = json.dumps(
                {"prev": self.last_hash, "id": entry_id, "record": record},
                sort_keys=True,
                default=str,
            )
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            self.last_hash = digest
            line = json.dumps(
                {
                    "entry_id": entry_id,
                    "hash": digest,
                    "ts": time.time(),
                    "record": record,
                },
                default=str,
            )
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            return entry_id, digest


def make_handler(state: _State) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8", errors="replace"))
                return data if isinstance(data, dict) else {}
            except json.JSONDecodeError:
                return {}

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in {"/health", "/v1/health"}:
                self._send(
                    200,
                    {
                        "status": "ok",
                        "service": "local-cortex-contract-stub",
                        "ledger_entries": state.entries,
                    },
                )
                return
            if path == "/v1/contract/ledger/verify":
                self._send(
                    200,
                    {
                        "ok": True,
                        "verified": True,
                        "entries": state.entries,
                        "head_hash": state.last_hash,
                    },
                )
                return
            self._send(404, {"detail": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            body = self._body()
            if path == "/dms/tasks/choose":
                eid, _ = state.append({"kind": "f5_choose", "body": body})
                self._send(
                    200,
                    {
                        "event_id": eid,
                        "verdict": {
                            "status": "allowed",
                            "executable": True,
                            "event_id": eid,
                        },
                    },
                )
                return
            if path == "/v1/contract/ledger/append":
                eid, digest = state.append({"kind": "ledger_append", "body": body})
                self._send(200, {"entry_id": eid, "hash": digest})
                return
            if path == "/v1/contract/submit":
                eid, _ = state.append({"kind": "submit", "body": body})
                self._send(
                    200,
                    {
                        "ok": True,
                        "status": "bound",
                        "run_id": f"run_{eid}",
                        "output": {"rows": []},
                    },
                )
                return
            if path == "/v1/contract/ask":
                self._send(
                    200,
                    {
                        "answer": "Rule path disabled in AI harness proof.",
                        "badge": "ABSTAIN",
                        "sql_used": "",
                        "rows": [],
                        "assumptions": ["cortex_stub_abstain"],
                        "audit_id": f"aud_{uuid.uuid4().hex[:8]}",
                        "route": "abstain",
                    },
                )
                return
            self._send(404, {"detail": "not_found"})

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--log", type=str, default="/tmp/dms-proof-cortex-ledger.jsonl")
    args = parser.parse_args()
    state = _State(Path(args.log))
    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(state))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
