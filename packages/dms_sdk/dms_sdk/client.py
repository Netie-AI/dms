"""Typed DMS client. No model id and no provider id.

Routing stays in OpenVault, inside DMS. This client only calls DMS HTTP.
POST is one shot, so a retried ask cannot append the ledger twice. GET
retries transport errors and 502/503/504 with backoff.

The bench and the semantic import are main's own routes
(``/v1/spaces/{id}/benchmarks`` behind ``DMS_SPACE_BENCH``, and
``/v1/spaces/{id}/semantic-import`` behind ``DMS_SEMANTIC_IMPORT``). The
client does not answer for the server: a dry run is still a POST, and the
server decides what the document would change.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import httpx

from dms_sdk.outcome import route_stamp, typed_outcome

_RETRY_STATUS = frozenset({502, 503, 504})
_FORBIDDEN = frozenset({"model", "provider", "model_id", "provider_id", "strict"})
# Bench run states that end the poll. Anything else is still running.
_BENCH_FINAL = frozenset({"done", "cancelled", "failed"})


class DmsClient:
    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        client: httpx.Client | None = None,
        timeout: float = 30.0,
        sleeper: Callable[[float], None] = time.sleep,
        attempts: int = 3,
    ) -> None:
        self._owns = client is None
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = client or httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=timeout,
            headers=headers,
        )
        self._sleeper = sleeper
        self._attempts = max(1, attempts)

    def close(self) -> None:
        if self._owns:
            self._client.close()

    def ask(
        self,
        *,
        space_id: str,
        question: str,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"question": question, "space_id": space_id}
        if session_id:
            payload["session_id"] = session_id
        return self._stamp(self._json("POST", "/v1/chat/ask", payload, retry=False))

    def answer_clarify(
        self,
        *,
        clarify_id: str,
        reading_id: str | None = None,
        text: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"clarify_id": clarify_id}
        if reading_id is not None:
            payload["reading_id"] = reading_id
        if text is not None:
            payload["text"] = text
        return self._stamp(self._json("POST", "/v1/chat/clarify/pick", payload, retry=False))

    def benchmark_run(
        self,
        *,
        space_id: str,
        poll_s: float = 2.0,
        wait_s: float | None = None,
    ) -> dict[str, Any]:
        """Start the Space's saved benchmark and wait for its tally.

        ``wrong`` is the server's WRONG count, or None when nothing was graded
        or the run did not finish. None is not a pass. ``wait_s`` is the
        caller's own deadline; unset waits for the run, which can be cancelled
        on the server.
        """
        base = f"/v1/spaces/{quote(space_id, safe='')}/benchmarks/runs"
        started = self._json("POST", base, None, retry=False)
        run_id = started.get("run_id")
        if started.get("outcome") == "error" or not isinstance(run_id, str) or not run_id:
            return self._bench_report(space_id, started, None)
        waited = 0.0
        run: dict[str, Any] = started
        while True:
            run = self._json("GET", f"{base}/{quote(run_id, safe='')}", None, retry=True)
            if run.get("outcome") == "error" or str(run.get("status")) in _BENCH_FINAL:
                break
            if wait_s is not None and waited >= wait_s:
                run = {**run, "status": "waiting", "code": "benchmark_still_running"}
                break
            self._sleeper(poll_s)
            waited += poll_s
        return self._bench_report(space_id, run, run_id)

    def _bench_report(
        self, space_id: str, run: dict[str, Any], run_id: str | None
    ) -> dict[str, Any]:
        raw_tally = run.get("tally")
        tally: dict[str, Any] = raw_tally if isinstance(raw_tally, dict) else {}
        status = str(run.get("status") or "")
        graded = tally.get("graded")
        done = status == "done" and isinstance(graded, int) and graded > 0
        wrong = tally.get("WRONG") if done else None
        report: dict[str, Any] = {
            "space_id": space_id,
            "run_id": run_id,
            "route": "space_bench",
            "status": status or None,
            "outcome": "served" if done else "error",
            "wrong": wrong if isinstance(wrong, int) and not isinstance(wrong, bool) else None,
            "correct": tally.get("correct") if done else None,
            "cases": tally.get("n"),
            "tally": tally,
        }
        if not done:
            if run.get("code"):
                report["code"] = run["code"]
            elif status == "done":
                report["code"] = "benchmark_not_configured"
            else:
                report["code"] = "benchmark_" + (status or "unavailable")
        return report

    def semantic_import(
        self,
        *,
        space_id: str,
        document: dict[str, Any] | bytes,
        filename: str = "semantic_model.json",
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Send one model file to the Space. ``dry_run`` defaults true and writes nothing.

        A dry run still reaches the server, which parses the file and says what
        it would change. The client does not report a plan it did not get.
        """
        raw = document if isinstance(document, bytes) else json.dumps(document).encode("utf-8")
        path = f"/v1/spaces/{quote(space_id, safe='')}/semantic-import"
        try:
            response = self._client.request(
                "POST",
                path,
                files={"file": (filename, raw, "application/octet-stream")},
                data={"dry_run": "true" if dry_run else "false"},
            )
        except httpx.HTTPError:
            return {"outcome": "error", "route": None, "code": "transport"}
        body = _read(response)
        if body.get("outcome") != "error":
            body.setdefault("outcome", "served")
            body.setdefault("route", "semantic_import")
            body.setdefault("dry_run", dry_run)
        return self._stamp(body)

    def proof_fetch(self, *, space_id: str) -> dict[str, Any]:
        return self._stamp(
            self._json(
                "GET",
                "/v1/pipeline/proof",
                None,
                retry=True,
                params={"space_id": space_id},
            )
        )

    def _stamp(self, body: dict[str, Any]) -> dict[str, Any]:
        out = dict(body)
        out["outcome"] = typed_outcome(out)
        if not out.get("route"):
            stamped = route_stamp(out)
            out["route"] = stamped
        return out

    def _guard(self, payload: dict[str, Any] | None) -> None:
        if not payload:
            return
        if _FORBIDDEN.intersection(payload):
            raise ValueError("route_field_refused")

    def _json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        *,
        retry: bool,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        self._guard(payload)
        tries = self._attempts if retry else 1
        delay = 0.05
        for attempt in range(tries):
            try:
                response = self._client.request(method, path, json=payload, params=params)
            except httpx.HTTPError:
                if attempt + 1 >= tries:
                    return {"outcome": "error", "route": None, "code": "transport"}
                self._sleeper(delay)
                delay *= 2
                continue
            if response.status_code in _RETRY_STATUS and attempt + 1 < tries:
                self._sleeper(delay)
                delay *= 2
                continue
            return _read(response)
        return {"outcome": "error", "route": None, "code": "transport"}


def _read(response: httpx.Response) -> dict[str, Any]:
    if response.status_code >= 400:
        return {
            "outcome": "error",
            "route": None,
            "status": response.status_code,
            "code": _error_code(response),
        }
    try:
        body = response.json()
    except ValueError:
        return {"outcome": "error", "route": None, "code": "bad_body"}
    if not isinstance(body, dict):
        return {"outcome": "error", "route": None, "code": "bad_body"}
    return body


def _error_code(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return "http_error"
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict):
        code = detail.get("code")
        if isinstance(code, str) and code:
            return code[:80]
    if isinstance(detail, str) and detail:
        return detail[:80]
    return "http_error"
