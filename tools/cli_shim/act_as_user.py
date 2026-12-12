#!/usr/bin/env python3
"""Drive DMS Studio's API like a user: upload, ask, follow-up, visual.

No new keys. Default API is loopback. ``--self-check`` talks to a fake
API. ``--shim`` times the three demo-warehouse questions against the CLI
shim. Live NAS is opt-in via DMS_API_BASE.

Does not write answers. Records HTTP issues for a follow-up commit.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

# Northwind smoke. Live expected: orders in 1997 = 408, discontinued = 8.
DEMO_QUESTIONS = (
    "Who are the top 5 customers by revenue?",
    "How many orders were placed in 1997?",
    "How many products are discontinued?",
)
VISUAL_QUESTION = "Chart the top 5 customers by revenue"
SAMPLE_CSV = (
    "warehouse,sku,qty\n"
    "WH-A,SKU-1,10\n"
    "WH-B,SKU-2,4\n"
)
DEFAULT_SPACE_NAMES = ("Warehouse Ops", "Northwind")
_INGEST_BUSY_MARKERS = ("ingestwaittimeout", "timeout", "busy")


def _headers(bearer: str) -> dict[str, str]:
    out = {"Accept": "application/json"}
    if bearer:
        out["Authorization"] = f"Bearer {bearer}"
    return out


def _request(
    method: str,
    url: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 180.0,
) -> tuple[int, dict[str, Any] | str]:
    req = Request(url, data=body, method=method, headers=headers or {})
    try:
        with urlopen(req, timeout=timeout) as resp:  # noqa: S310 - caller sets the base
            raw = resp.read()
            status = int(resp.status)
    except HTTPError as exc:
        raw = exc.read()
        status = int(exc.code)
    except URLError as exc:
        return 0, {"error": str(exc.reason)}
    if not raw:
        return status, {}
    text = raw.decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return status, text
    return status, data


def _multipart(space_id: str, filename: str, content: bytes) -> tuple[bytes, str]:
    boundary = "----actasuser" + uuid.uuid4().hex
    chunks: list[bytes] = []
    if space_id:
        chunks.append(
            (
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="space_id"\r\n\r\n'
                f"{space_id}\r\n"
            ).encode()
        )
    chunks.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="files"; filename="{filename}"\r\n'
            "Content-Type: text/csv\r\n\r\n"
        ).encode()
        + content
        + b"\r\n"
    )
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _ingest_busy(status: int, payload: dict[str, Any] | str) -> bool:
    if status in {429, 503}:
        return True
    blob = payload if isinstance(payload, str) else json.dumps(payload, default=str)
    low = blob.lower()
    if status == 409:
        return "busy" in low or "ingest_wait" in low
    if status != 500:
        return False
    return any(marker in low for marker in _INGEST_BUSY_MARKERS)


def _pick_space(
    spaces: list[Any],
    *,
    space_id: str = "",
    space_name: str = "",
) -> str:
    """Prefer the named Space, then Warehouse Ops / Northwind, never a random first row."""
    return _chosen_space(spaces, space_id=space_id, space_name=space_name)[0]


def _chosen_space(
    spaces: list[Any],
    *,
    space_id: str = "",
    space_name: str = "",
) -> tuple[str, str]:
    rows = [row for row in spaces if isinstance(row, dict)]
    if space_id:
        for row in rows:
            if str(row.get("id") or "") == space_id:
                return space_id, str(row.get("name") or "")
        return space_id, space_name
    wanted = (space_name or "").strip().casefold()
    if wanted:
        for row in rows:
            if str(row.get("name") or "").strip().casefold() == wanted:
                return str(row.get("id") or ""), str(row.get("name") or "")
    for label in DEFAULT_SPACE_NAMES:
        needle = label.casefold()
        for row in rows:
            name = str(row.get("name") or "")
            folded = name.casefold()
            if needle in folded or folded in needle:
                return str(row.get("id") or ""), name
    if rows:
        return str(rows[0].get("id") or ""), str(rows[0].get("name") or "")
    return "", space_name


def _public_table(name: str) -> str:
    """The table the person uploaded, never a bronze. prefix."""
    text = (name or "").strip()
    low = text.casefold()
    for prefix in ("bronze.", "bronze:"):
        if low.startswith(prefix):
            text = text[len(prefix) :]
            break
    stem = text.rsplit(".", 1)[-1] if text else ""
    return stem.strip() or "stock"


def _uploaded_table(payload: dict[str, Any] | str) -> str:
    if not isinstance(payload, dict):
        return "stock"
    table = payload.get("table")
    if isinstance(table, str) and table.strip():
        return _public_table(table)
    files = payload.get("files")
    if isinstance(files, list) and files and isinstance(files[0], dict):
        name = files[0].get("table") or files[0].get("file")
        if isinstance(name, str) and name.strip():
            return _public_table(name.strip().rsplit(".", 1)[0])
    return "stock"


def _space_kind(name: str) -> str:
    folded = (name or "").casefold()
    if "northwind" in folded:
        return "northwind"
    return "ops"


def _ask_pack(space_name: str, table: str) -> tuple[tuple[str, ...], str]:
    """Questions that fit the chosen Space. Table is the uploaded name, not bronze."""
    table = _public_table(table)
    if _space_kind(space_name) == "northwind":
        return DEMO_QUESTIONS, VISUAL_QUESTION
    return (
        f"What is the qty by warehouse in {table}?",
        f"How much stock is in each warehouse in {table}?",
        f"What warehouses appear in {table}?",
    ), f"Chart the qty by warehouse in {table}"


def _issue(issues: list[dict[str, Any]], step: str, detail: str) -> None:
    issues.append({"step": step, "detail": detail})


def _text_of(payload: dict[str, Any] | str) -> str:
    if isinstance(payload, str):
        return payload
    for key in ("text", "answer", "content"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    choices = payload.get("choices") if isinstance(payload, dict) else None
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            return message["content"]
    return ""


def ask_shim(
    base: str,
    questions: tuple[str, ...] = DEMO_QUESTIONS,
    *,
    timeout: float = 180.0,
    model: str = "claude",
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    for question in questions:
        started = time.monotonic()
        status, payload = _request(
            "POST",
            urljoin(base.rstrip("/") + "/", "v1/chat/completions"),
            body=json.dumps(
                {"model": model, "messages": [{"role": "user", "content": question}]}
            ).encode(),
            headers={"Content-Type": "application/json"},
            timeout=timeout,
        )
        latency_ms = (time.monotonic() - started) * 1000.0
        text = _text_of(payload)
        row = {
            "question": question,
            "status": status,
            "latency_ms": round(latency_ms, 1),
            "chars": len(text),
            "cut_off": bool(text) and not text.rstrip().endswith((".", "?", "!", '"')),
        }
        if status != 200:
            _issue(issues, "shim", f"{question!r} status={status}")
        if not text:
            _issue(issues, "shim", f"{question!r} empty body")
        if row["cut_off"]:
            _issue(issues, "shim", f"{question!r} looks cut off")
        rows.append(row)
    return {"ok": not issues, "questions": rows, "issues": issues}


def act_as_user(
    api_base: str,
    *,
    space_id: str = "",
    space_name: str = "",
    bearer: str = "",
    timeout: float = 180.0,
    questions: tuple[str, ...] = DEMO_QUESTIONS,
) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    steps: list[dict[str, Any]] = []
    headers = _headers(bearer)
    base = api_base.rstrip("/") + "/"

    started = time.monotonic()
    status, payload = _request(
        "GET", urljoin(base, "health"), headers=headers, timeout=15.0
    )
    health_ms = round((time.monotonic() - started) * 1000, 1)
    steps.append({"step": "health", "status": status, "ms": health_ms})
    if status != 200:
        _issue(issues, "health", f"status={status}")

    spaces_list: list[Any] = []
    if not space_id or not space_name:
        started = time.monotonic()
        status, payload = _request(
            "GET", urljoin(base, "v1/spaces"), headers=headers, timeout=15.0
        )
        spaces_ms = round((time.monotonic() - started) * 1000, 1)
        steps.append({"step": "spaces", "status": status, "ms": spaces_ms})
        raw_spaces = payload.get("spaces") if isinstance(payload, dict) else None
        spaces_list = raw_spaces if isinstance(raw_spaces, list) else []
        space_id, space_name = _chosen_space(
            spaces_list, space_id=space_id, space_name=space_name
        )
        if not space_id:
            _issue(issues, "spaces", "no space_id")

    body, content_type = _multipart(space_id, "stock.csv", SAMPLE_CSV.encode())
    started = time.monotonic()
    status, payload = 0, {}
    retries = 0
    for attempt in range(5):
        status, payload = _request(
            "POST",
            urljoin(base, "v1/studio/ingest-batch"),
            body=body,
            headers={**headers, "Content-Type": content_type},
            timeout=timeout,
        )
        if status in {200, 201}:
            break
        if not _ingest_busy(status, payload):
            break
        retries += 1
        print("busy, retrying", flush=True)
        time.sleep(min(8.0, 0.5 * (2**attempt)))
    steps.append(
        {
            "step": "upload",
            "status": status,
            "ms": round((time.monotonic() - started) * 1000, 1),
            "retries": retries,
        }
    )
    if status not in {200, 201}:
        _issue(issues, "upload", f"status={status}")

    table = _uploaded_table(payload)
    if questions is not DEMO_QUESTIONS:
        asked = tuple(questions)
        visual_q = (
            VISUAL_QUESTION
            if _space_kind(space_name) == "northwind"
            else f"Chart the qty by warehouse in {table}"
        )
    else:
        asked, visual_q = _ask_pack(space_name, table)

    session_id: str | None = None
    for index, question in enumerate(asked):
        name = "ask" if index == 0 else f"follow_up_{index}"
        payload_body: dict[str, Any] = {"question": question}
        if space_id:
            payload_body["space_id"] = space_id
        if session_id:
            payload_body["session_id"] = session_id
        started = time.monotonic()
        status, payload = _request(
            "POST",
            urljoin(base, "v1/chat/ask"),
            body=json.dumps(payload_body).encode(),
            headers={**headers, "Content-Type": "application/json"},
            timeout=timeout,
        )
        text = _text_of(payload)
        latency_ms = round((time.monotonic() - started) * 1000, 1)
        env = payload if isinstance(payload, dict) else {}
        session_id = str(env.get("session_id") or session_id or "")
        row = {
            "step": name,
            "question": question,
            "status": status,
            "ms": latency_ms,
            "chars": len(text),
            "badge": env.get("badge"),
            "abstained": env.get("abstained"),
            "rows": len(env.get("rows") or []) if isinstance(env.get("rows"), list) else 0,
        }
        steps.append(row)
        if status != 200:
            _issue(issues, name, f"status={status}")
        if not text:
            _issue(issues, name, "empty answer text")
        if env.get("abstained") is True:
            _issue(issues, name, f"abstained badge={env.get('badge')}")
        if text and not text.rstrip().endswith((".", "?", "!", '"')):
            _issue(issues, name, "answer looks cut off")

    visual_body: dict[str, Any] = {"question": visual_q}
    if space_id:
        visual_body["space_id"] = space_id
    if session_id:
        visual_body["session_id"] = session_id
    started = time.monotonic()
    status, payload = _request(
        "POST",
        urljoin(base, "v1/chat/ask"),
        body=json.dumps(visual_body).encode(),
        headers={**headers, "Content-Type": "application/json"},
        timeout=timeout,
    )
    env = payload if isinstance(payload, dict) else {}
    steps.append(
        {
            "step": "visual",
            "status": status,
            "ms": round((time.monotonic() - started) * 1000, 1),
            "question": visual_q,
            "chart": bool(env.get("chart")),
            "chars": len(_text_of(payload)),
        }
    )
    if status != 200:
        _issue(issues, "visual", f"status={status}")
    if not env.get("chart"):
        _issue(issues, "visual", "envelope has no chart")

    return {
        "ok": not issues,
        "api_base": api_base,
        "space_id": space_id,
        "space_name": space_name,
        "table": table,
        "steps": steps,
        "issues": issues,
    }


class _FakeApi(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/health":
            self._json(200, {"ok": True})
            return
        if path == "/v1/spaces":
            self._json(
                200,
                {
                    "spaces": [
                        {"id": "space-finance", "name": "Finance"},
                        {"id": "space-ops", "name": "Warehouse Ops"},
                    ]
                },
            )
            return
        self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if path == "/v1/studio/ingest-batch":
            self._json(
                200,
                {
                    "ingested": 1,
                    "ingest_id": "ing-demo",
                    "files_seen": 1,
                    "table": "bronze.stock",
                },
            )
            return
        if path == "/v1/chat/ask":
            try:
                body = json.loads(raw.decode() or "{}")
            except json.JSONDecodeError:
                body = {}
            question = str(body.get("question") or "")
            chart = {"kind": "bar", "title": "stock"} if "chart" in question.casefold() else None
            self._json(
                200,
                {
                    "text": f"Recorded answer for {question}.",
                    "badge": "AI_SQL_RAN",
                    "abstained": False,
                    "session_id": "ses-demo",
                    "rows": [{"warehouse": "WH-A", "qty": 10}],
                    "chart": chart,
                    "values": [{"id": "v0", "value": 10, "label": "qty"}],
                },
            )
            return
        self._json(404, {"error": "not_found"})


def _start_fake() -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FakeApi)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Drive DMS Studio like a user")
    parser.add_argument("--api", default=os.environ.get("DMS_API_BASE", "http://127.0.0.1:8090"))
    parser.add_argument("--shim", default=os.environ.get("CLI_SHIM_URL", ""))
    parser.add_argument("--space-id", default=os.environ.get("DMS_SPACE_ID", ""))
    parser.add_argument("--space-name", default=os.environ.get("DMS_SPACE_NAME", ""))
    parser.add_argument("--bearer", default=os.environ.get("DMS_API_BEARER", ""))
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--self-check", action="store_true")
    args = parser.parse_args(argv)
    report: dict[str, Any] = {}
    if args.self_check:
        httpd = _start_fake()
        try:
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            report["api"] = act_as_user(base, timeout=5.0)
        finally:
            httpd.shutdown()
            httpd.server_close()
    else:
        report["api"] = act_as_user(
            args.api,
            space_id=args.space_id,
            space_name=args.space_name,
            bearer=args.bearer,
            timeout=args.timeout,
        )
    if args.shim:
        report["shim"] = ask_shim(args.shim, timeout=args.timeout)
    json.dump(report, sys.stdout, indent=2, ensure_ascii=True)
    sys.stdout.write("\n")
    api_ok = bool(report.get("api", {}).get("ok"))
    shim_ok = True if "shim" not in report else bool(report["shim"].get("ok"))
    return 0 if api_ok and shim_ok else 1


if __name__ == "__main__":
    sys.exit(main())
