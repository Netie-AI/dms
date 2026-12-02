"""Live Create ticks. Off the ask serving path.

A Cursor poll or stream calls ``tick``. The Studio Create surface reads
``snapshot``. The bound key is a session id. Nothing here stores a secret.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from typing import Any

_MAX_TICKS = 24
_LABEL = 80
_key: ContextVar[str | None] = ContextVar("create_progress_key", default=None)
_local = threading.local()
_lock = Lock()
_store: dict[str, dict[str, Any]] = {}

_CURSOR_LABEL = {
    "CREATING": "Starting the Cursor agent",
    "RUNNING": "The Cursor agent is writing",
    "WAITING_FOR_BACKGROUND_WORK": "Waiting on background work",
    "FINISHED": "Collecting the files",
}
_TOOL_LABEL = {
    "read_file": "Reading a file",
    "write": "Writing a file",
    "edit": "Editing a file",
    "apply_patch": "Editing a file",
    "run_terminal_cmd": "Running a command",
    "grep": "Searching the repo",
    "glob_file_search": "Searching the repo",
    "codebase_search": "Searching the repo",
    "list_dir": "Listing files",
    "delete_file": "Removing a file",
}


def _safe_label(raw: str) -> str:
    text = " ".join(raw.split())
    if not text:
        return "Working"
    low = text.lower()
    if (
        "{" in text
        or "cursor_api_key" in low
        or "authorization" in low
        or "bearer " in low
        or "sk-" in low
        or "crsr_" in low
        or "ov_" in low
    ):
        return "Working"
    return text[:_LABEL]


def cursor_label(status: str) -> str:
    key = status.strip().upper()
    return _CURSOR_LABEL.get(key, "The Cursor agent is working")


def tool_label(name: str) -> str:
    raw = name.strip()
    if not raw or len(raw) > 64:
        return "Working"
    return _TOOL_LABEL.get(raw, "Working")


def assistant_label(text: str) -> str | None:
    """One short sentence. JSON and key-shaped text are dropped."""
    line = " ".join(text.split())
    if not line:
        return None
    cut = line.split(". ", 1)[0]
    safe = _safe_label(cut)
    if safe == "Working":
        return None
    return safe


def _current() -> str | None:
    sid = _key.get()
    if sid:
        return sid
    found = getattr(_local, "sid", None)
    if isinstance(found, str) and found:
        return found
    with _lock:
        live = [key for key, row in _store.items() if row.get("inflight")]
        if len(live) == 1:
            return live[0]
    return None


@contextmanager
def bind(session_id: str) -> Iterator[str]:
    sid = session_id.strip()
    if not sid:
        yield ""
        return
    token = _key.set(sid)
    prev = getattr(_local, "sid", None)
    _local.sid = sid
    with _lock:
        _store[sid] = {
            "session_id": sid,
            "step": "open",
            "label": "Opening",
            "status": "started",
            "inflight": True,
            "ticks": [],
            "started": time.monotonic(),
        }
    try:
        yield sid
    finally:
        try:
            _key.reset(token)
        except ValueError:
            pass
        if getattr(_local, "sid", None) == sid:
            _local.sid = prev
        with _lock:
            row = _store.get(sid)
            if row is not None:
                row["inflight"] = False


def tick(step: str, label: str, status: str = "started") -> None:
    sid = _current()
    if not sid:
        return
    safe_step = step.strip()[:32] or "generate"
    safe_status = status.strip()[:24] or "started"
    item = {
        "step": safe_step,
        "label": _safe_label(label),
        "status": safe_status,
        "t_ms": 0,
    }
    with _lock:
        row = _store.get(sid)
        if row is None:
            return
        started = float(row.get("started") or time.monotonic())
        item["t_ms"] = max(0, int((time.monotonic() - started) * 1000))
        ticks = list(row.get("ticks") or [])
        if ticks and ticks[-1]["step"] == item["step"] and ticks[-1]["label"] == item["label"]:
            ticks[-1] = item
        else:
            ticks.append(item)
            ticks = ticks[-_MAX_TICKS:]
        row["step"] = item["step"]
        row["label"] = item["label"]
        row["status"] = item["status"]
        row["ticks"] = ticks
        _store[sid] = row


def snapshot(session_id: str) -> dict[str, Any]:
    sid = session_id.strip()
    with _lock:
        row = _store.get(sid)
        if row is None:
            return {
                "session_id": sid,
                "step": "idle",
                "label": "Waiting",
                "status": "done",
                "ticks": [],
            }
        return {
            "session_id": sid,
            "step": row["step"],
            "label": row["label"],
            "status": row["status"],
            "ticks": list(row.get("ticks") or []),
        }


def clear(session_id: str) -> None:
    with _lock:
        _store.pop(session_id.strip(), None)
