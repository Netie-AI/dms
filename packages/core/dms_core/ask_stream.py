"""Live ask stages for Studio. Flag ``DMS_ASK_STREAM``, default off.

Off, every call returns immediately and nothing is stored. On, one in-process
slot per ask id holds ``{stage, t_ms, status}``. A fetch event may also name
one catalog identifier the ask read. The publisher accepts ladder stage names
and a ``rung1``..``rung9`` token. SQL and row values are not fields. A
relation passed as the stage name is dropped.

ponytail: the slots live in this process. A second API worker would not see
them. Move the slot to a queue the ask process and the SSE process share
before DMS runs more than one worker.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any

FLAG = "DMS_ASK_STREAM"
_TRUE = frozenset({"1", "true", "yes", "on"})
_MAX_EVENTS = 64
_MAX_SLOTS = 64
_MAX_WAIT_S = 300.0

#: Ladder names already recorded by the ask, and the public token we emit.
#: Keys are those names, not question text.
_LADDER = {
    "retrieve_context": "retrieve",
    "retrieve": "retrieve",
    "schema_context": "plan",
    "ground_defs": "plan",
    "plan": "plan",
    "insights_generate": "generate",
    "generate": "generate",
    "validate_explain": "validate",
    "validate": "validate",
    "sql_vote": "vote",
    "second_reading": "vote",
    "vote": "vote",
    "reconfirm_build": "reconfirm",
    "reconfirm": "reconfirm",
    "understand": "understand",
    "find": "find",
    "fetch": "fetch",
    "write": "write",
    "run": "run",
    "check": "check",
    "answer": "answer",
    "escalate": "escalate",
}
_PUBLIC = frozenset(_LADDER.values()) | {"retry"}
_STATUS = frozenset({"started", "done", "failed", "cancelled"})
# One catalog identifier. Not question text, and not a qualified path.
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

_current: ContextVar[str | None] = ContextVar("dms_ask_stream_id", default=None)
_picked_phrase: ContextVar[str] = ContextVar("dms_big_picked_phrase", default="")
_lock = threading.Lock()
_slots: dict[str, _Slot] = {}
_STEP_DETAIL = frozenset({"writing SQL", "running on database", "checking result"})
_PICKED_LINE = re.compile(
    r"^finding tables \(picked: [A-Za-z_][A-Za-z0-9_]{0,63}"
    r"(?:, [A-Za-z_][A-Za-z0-9_]{0,63}){0,7}\)$"
)


def stream_enabled() -> bool:
    """``DMS_ASK_STREAM``, the plain path, adaptive deadline, the AI floor, or sell.

    The plain path is on unless the digit ``0`` (same rule as
    ``plain_path.enabled``; this module does not import the executor). Adaptive,
    the floor, and the profile accept only the digit 1. ``dms_core`` does not
    import ``cortex_client``.
    """
    if os.environ.get(FLAG, "").strip().lower() in _TRUE:
        return True
    if str(os.environ.get("DMS_PLAIN_PATH", "1")).strip() != "0":
        return True
    if os.environ.get("DMS_DEADLINE_ADAPTIVE", "0").strip() == "1":
        return True
    if os.environ.get("DMS_AI_FLOOR", "").strip() == "1":
        return True
    return os.environ.get("DMS_SELL_PROFILE", "").strip() == "1"


def valid_ask_id(value: object) -> bool:
    if not isinstance(value, str) or len(value) < 8 or len(value) > 64:
        return False
    return all(ch.isalnum() or ch == "-" for ch in value)


def _rung_token(value: object) -> str | None:
    if not isinstance(value, str) or len(value) != 5 or not value.startswith("rung"):
        return None
    digit = value[4]
    if digit < "1" or digit > "9":
        return None
    return value


class _Slot:
    def __init__(self, t0: float) -> None:
        self.t0 = t0
        self.events: list[dict[str, str | int]] = []
        self.cond = threading.Condition()
        self.done = False

    def add(
        self,
        stage: str,
        status: str,
        table: str | None = None,
        detail: str | None = None,
    ) -> None:
        event: dict[str, str | int] = {
            "stage": stage,
            "t_ms": max(0, int((time.perf_counter() - self.t0) * 1000)),
            "status": status,
        }
        if table is not None:
            event["table"] = table
        if detail is not None:
            event["detail"] = detail
        with self.cond:
            if self.done or len(self.events) >= _MAX_EVENTS:
                return
            self.events.append(event)
            self.cond.notify_all()

    def finish(self) -> None:
        with self.cond:
            self.done = True
            self.cond.notify_all()

    def cancel(self) -> None:
        with self.cond:
            if self.done or not self.events:
                return
            if self.events[-1]["status"] == "cancelled":
                return
            stage = self.events[-1]["stage"]
        if isinstance(stage, str) and stage in _PUBLIC:
            self.add(stage, "cancelled")


def _prune(now: float) -> None:
    dead = [key for key, slot in _slots.items() if slot.done and now - slot.t0 > 30]
    for key in dead:
        _slots.pop(key, None)
    if len(_slots) <= _MAX_SLOTS:
        return
    oldest = sorted(_slots.items(), key=lambda item: item[1].t0)
    for key, _slot in oldest[: len(_slots) - _MAX_SLOTS]:
        _slots.pop(key, None)


def _open(ask_id: str) -> _Slot:
    with _lock:
        _prune(time.perf_counter())
        slot = _slots.get(ask_id)
        if slot is None:
            slot = _Slot(time.perf_counter())
            _slots[ask_id] = slot
        return slot


def bind_ask(ask_id: object) -> Token[str | None] | None:
    """Bind the ask id on this thread. None when the flag is off or the id is not a token."""
    if not stream_enabled() or not valid_ask_id(ask_id):
        return None
    assert isinstance(ask_id, str)
    _open(ask_id)
    return _current.set(ask_id)


def finish_ask(token: Token[str | None] | None) -> None:
    ask_id = _current.get()
    if isinstance(ask_id, str):
        slot = _slots.get(ask_id)
        if slot is not None:
            slot.finish()
    if token is not None:
        _current.reset(token)


def mark_cancelled() -> None:
    """Status ``cancelled`` on the last public stage. No-op when nothing was emitted."""
    try:
        if not stream_enabled():
            return
        ask_id = _current.get()
        if not isinstance(ask_id, str):
            return
        slot = _slots.get(ask_id)
        if slot is not None:
            slot.cancel()
    except Exception:
        return


def safe_detail(value: object) -> str | None:
    """A live step phrase. Anything else is dropped."""
    if not isinstance(value, str):
        return None
    if value in _STEP_DETAIL or _PICKED_LINE.fullmatch(value):
        return value
    return None


def _big_steps() -> bool:
    return os.environ.get("DMS_BIG_SCHEMA", "").strip() == "1"


def note_picked(names: object) -> None:
    """Tables the big-schema slice kept. The find step quotes them. No SQL."""
    try:
        if not _big_steps() or not isinstance(names, list):
            _picked_phrase.set("")
            return
        clean: list[str] = []
        for name in names:
            if isinstance(name, str) and _IDENT.fullmatch(name) and name not in clean:
                clean.append(name)
            if len(clean) >= 8:
                break
        if not clean:
            _picked_phrase.set("")
            return
        _picked_phrase.set("finding tables (picked: " + ", ".join(clean) + ")")
    except Exception:
        return


def _step_detail(stage: str, status: str) -> str | None:
    if not _big_steps():
        return None
    if stage == "find" and status == "done":
        return _picked_phrase.get() or None
    if status != "started":
        return None
    return {
        "write": "writing SQL",
        "run": "running on database",
        "check": "checking result",
    }.get(stage)


def _emit(
    stage: str,
    status: str,
    table: str | None = None,
    detail: str | None = None,
) -> None:
    if stage not in _PUBLIC:
        return
    if status not in _STATUS and _rung_token(status) is None:
        return
    ask_id = _current.get()
    if not isinstance(ask_id, str):
        return
    slot = _slots.get(ask_id)
    if slot is None:
        return
    slot.add(stage, status, table, safe_detail(detail))


def note_fetch(table: str) -> None:
    """One granted catalog table the ask actually read. Anything else is dropped."""
    try:
        if not stream_enabled() or not isinstance(table, str) or _IDENT.fullmatch(table) is None:
            return
        _emit("fetch", "done", table)
    except Exception:
        return


def public_event(event: dict[str, Any]) -> dict[str, Any]:
    """SSE body. ``table`` is included only for one catalog identifier."""
    out: dict[str, Any] = {
        "stage": event.get("stage"),
        "t_ms": event.get("t_ms"),
        "status": event.get("status"),
    }
    table = event.get("table")
    if isinstance(table, str) and _IDENT.fullmatch(table) is not None:
        out["table"] = table
    detail = safe_detail(event.get("detail"))
    if detail is not None:
        out["detail"] = detail
    return out


def note_stage(stage: str, status: str = "done") -> None:
    """Record one ladder stage. Unknown names are dropped. A bad status becomes ``done``."""
    try:
        if not stream_enabled():
            return
        public = _LADDER.get(stage)
        if public is None:
            return
        if status not in _STATUS:
            status = "done"
        _emit(public, status, detail=_step_detail(public, status))
    except Exception:
        return


@contextmanager
def stage_span(stage: str, *, stopped: Callable[[], bool]) -> Iterator[dict[str, bool]]:
    """``started`` now, then one close when the work ends: done, failed, or cancelled.

    The caller sets ``mark["ok"] = False`` when the work ran but did not succeed.
    An exception closes the stage ``failed`` and is raised again. ``stopped()``
    true at the close (the person pressed Stop) makes it ``cancelled``.
    """
    mark = {"ok": True}

    def close(status: str) -> None:
        try:
            if status != "done" and stopped():
                status = "cancelled"
        except Exception:
            pass
        note_stage(stage, status)

    note_stage(stage, "started")
    try:
        yield mark
    except BaseException:
        close("failed")
        raise
    close("done" if mark["ok"] else "failed")


def note_rungs(attempts: object) -> None:
    """Emit ``retry`` / ``rungN`` from attempt records. Reads the rung token only."""
    try:
        if not stream_enabled() or not isinstance(attempts, list):
            return
        for item in attempts:
            if not isinstance(item, dict):
                continue
            token = _rung_token(item.get("rung"))
            if token is None:
                continue
            _emit("retry", token)
    except Exception:
        return


def wait_events(ask_id: str, index: int, timeout: float) -> tuple[list[dict[str, Any]], bool]:
    """Events after ``index``, and whether the ask has finished."""
    if not valid_ask_id(ask_id):
        return [], True
    slot = _open(ask_id)
    if time.perf_counter() - slot.t0 > _MAX_WAIT_S:
        slot.finish()
    with slot.cond:
        if index >= len(slot.events) and not slot.done:
            slot.cond.wait(timeout=timeout)
        batch = [dict(event) for event in slot.events[index:]]
        return batch, slot.done


def clear_asks() -> None:
    """Test helper. Drops every slot."""
    with _lock:
        _slots.clear()
    _current.set(None)
