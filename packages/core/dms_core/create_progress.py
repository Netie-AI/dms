"""In-process Create progress for Studio.

The UI seeds a ladder as soon as Generate starts. This slot lets it follow
Cursor ``_poll_run`` while the generate POST is still open.

ponytail: one dict in this process, 64 slots. Move to a queue the generate
thread and the GET share before Create runs on more than one worker.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_MAX_SLOTS = 64
_STEPS = frozenset(
    {
        "schema",
        "generate",
        "check",
        "draft",
        "opening",
        "edit",
        "restore",
        "save",
        "app",
    }
)
_STATUS = frozenset({"started", "done", "failed", "stopped", "cancelled"})
_LABELS = {
    "schema": "Reading the schema",
    "generate": "Asking the generator",
    "check": "Checking",
    "draft": "Waiting for confirmation",
    "opening": "Opening",
    "edit": "Editing",
    "restore": "Restoring",
    "save": "Saving",
    "app": "Writing the app",
}

_current: ContextVar[str | None] = ContextVar("dms_create_progress_id", default=None)
_lock = threading.Lock()
_slots: dict[str, dict[str, Any]] = {}


def valid_token(value: object) -> bool:
    if not isinstance(value, str) or len(value) < 8 or len(value) > 64:
        return False
    return all(ch.isalnum() or ch == "-" for ch in value)


def read(token: str) -> dict[str, Any] | None:
    if not valid_token(token):
        return None
    with _lock:
        slot = _slots.get(token)
        return dict(slot) if slot else None


def clear() -> None:
    with _lock:
        _slots.clear()


def note(step: str, status: str = "started", label: str | None = None) -> None:
    token = _current.get()
    if token is None:
        return
    public = step if step in _STEPS else "generate"
    state = status if status in _STATUS else "started"
    text = label if label in _LABELS.values() else _LABELS[public]
    with _lock:
        slot = _slots.get(token)
        t0 = float(slot["t0"]) if slot else time.perf_counter()
        _slots[token] = {
            "step": public,
            "label": text,
            "status": state,
            "t_ms": max(0, int((time.perf_counter() - t0) * 1000)),
            "t0": t0,
        }


def note_poll(cursor_status: str) -> None:
    """Cursor is still working. The UI label stays the generate step."""
    del cursor_status
    note("generate", "started")


@contextmanager
def bound(token: str, step: str = "generate") -> Iterator[None]:
    if not valid_token(token):
        yield
        return
    with _lock:
        if token not in _slots and len(_slots) >= _MAX_SLOTS:
            oldest = next(iter(_slots))
            _slots.pop(oldest, None)
        _slots[token] = {
            "step": step if step in _STEPS else "generate",
            "label": _LABELS.get(step, _LABELS["generate"]),
            "status": "started",
            "t_ms": 0,
            "t0": time.perf_counter(),
        }
    tok = _current.set(token)
    try:
        yield
    finally:
        _current.reset(tok)
