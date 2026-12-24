"""BUSY-LINE-02: a bound on asks in flight, and notice when the browser has gone.

Both only while the waiting line is on (``DMS_BUSY_WAIT_S``). An ask holds a worker
thread for as long as it waits, so asks over the bound are answered "too busy" on
the event loop, before they take one.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from typing import Any

import dms_core.ov_line as ov_line

MAX_ENV = "DMS_ASK_MAX_IN_FLIGHT"
MAX_ASKS = 60
#: Worker threads kept for everything that is not an ask.
SPARE_THREADS = 40
ASK_PATHS = ("/v1/chat/ask", "/v1/chat/clarify/pick", "/v1/studio/chat")
TOO_BUSY = "Too many questions are waiting right now. Please try again in a minute."


def max_asks() -> int:
    raw = os.environ.get(MAX_ENV, "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else MAX_ASKS


def make_room() -> None:
    """Give the thread pool space for the asks and for everything else."""
    if ov_line.wait_budget_s() > 0:
        from anyio import to_thread

        to_thread.current_default_thread_limiter().total_tokens = max_asks() + SPARE_THREADS


class AskGate:
    def __init__(self, app: Any) -> None:
        self.app = app
        self._asks = 0

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or not scope["path"].startswith(ASK_PATHS)
            or ov_line.wait_budget_s() <= 0
        ):
            await self.app(scope, receive, send)
            return
        if self._asks >= max_asks():
            await _too_busy(send)
            return
        self._asks += 1
        try:
            await self._watched(scope, receive, send)
        finally:
            self._asks -= 1

    async def _watched(self, scope: Any, receive: Any, send: Any) -> None:
        body: list[Any] = []
        while not body or body[-1].get("more_body"):
            body.append(await receive())
            if body[-1]["type"] == "http.disconnect":
                return
        gone = threading.Event()
        left = asyncio.Event()

        async def watch() -> None:
            while (await receive())["type"] != "http.disconnect":
                pass
            gone.set()
            left.set()

        async def replay() -> Any:
            if body:
                return body.pop(0)
            await left.wait()
            return {"type": "http.disconnect"}

        watcher = asyncio.create_task(watch())
        token = ov_line.bind_client(gone)
        try:
            await self.app(scope, replay, send)
        finally:
            ov_line.reset_client(token)
            watcher.cancel()


async def _too_busy(send: Any) -> None:
    body = json.dumps({"detail": {"code": "too_busy", "message": TOO_BUSY}}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 429,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"retry-after", b"30"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
