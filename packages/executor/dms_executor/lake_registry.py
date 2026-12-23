"""One DuckDB parent per lake file, and never two configurations at once.

Serving, schema reads, and value reads take cursors from one parent opened
``read_only=True`` with ``enable_external_access`` false. DuckDB then rejects
INSERT, UPDATE, DELETE, CREATE, DROP, ALTER, and the other write statements
on that connection. Ingest uses a different parent, opened read-write, and
only after every read cursor has been returned and the read-only parent has
been closed. DuckDB refuses a read-only connect beside an open read-write
one (and the reverse), which is the HTTP 503 this registry exists to stop.

Callers get a cursor (``conn.cursor()``). Cursors from one parent run
concurrently while their leases overlap, then the parent closes, which is
what lets another process open the file. ``DMS_SCALE_LAKE`` (digit 1 only)
keeps that read parent up, pools idle cursors, and sets ``memory_limit``
and ``threads``. Off, those three stay as they were: no memory cap, no
thread cap, and the file is not held after the last lease. A writer still
closes an idle read parent before it opens the file read-write. An
external ``duckdb.connect`` in this process does that too, and only when
the flag is on. ``close_lakes`` drops both.

ponytail: readers share one read-only parent. Once a writer is waiting, new
reads wait behind it and in-flight reads finish, then that writer holds one
read-write parent. The wait for that handoff is bounded
(``DMS_LAKE_INGEST_WAIT_S``, default 5s). Reads that already queued for the
writer run before the next writer. Ceiling: the pause is one ingest's own
write. Upgrade: a second file snapshot if that pause is too long.
"""

from __future__ import annotations

import contextvars
import math
import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Any, TypeVar

import duckdb

#: Named reason when a queued serving lease waits out its budget.
SERVING_LEASE_CAP_REASON = "serving_lease_cap"
#: Named reason when the ask arrives with less time left than the reserve.
#: Not a capacity hit: no slot is taken.
SERVING_DEADLINE_RESERVE_REASON = "serving_deadline_reserve"
#: Named reason when an ask arrives and the waiter queue is already full.
SERVING_LEASE_QUEUE_FULL_REASON = "serving_lease_queue_full"
#: Named reason when the lease was granted and the ask deadline still passed.
SERVING_DEADLINE_EXCEEDED_REASON = "serving_deadline_exceeded"
#: How long ingest waits for in-flight reads to finish. ``DMS_LAKE_INGEST_WAIT_S``.
DEFAULT_INGEST_WAIT_S = 5.0
#: Concurrent serving cursors on one lake. ``DMS_LAKE_SERVING_LEASE_CAP``.
DEFAULT_SERVING_LEASE_CAP = 32
#: How long a serving lease waits for a free slot. ``DMS_LAKE_SERVING_LEASE_WAIT_S``.
DEFAULT_SERVING_LEASE_WAIT_S = 2.0
#: Queued asks that do not yet hold a cursor. ``DMS_LAKE_SERVING_LEASE_QUEUE_MAX``.
#: 32 holds Lead's short burst (cap plus 16 asks) twice over. A larger default
#: would track every thread the process can start, which is the unbound queue.
DEFAULT_SERVING_LEASE_QUEUE_MAX = 32
#: Seconds kept for work after the lease is granted (model, SQL, check).
#: Case 1 (cap 4, four leases held 0.3s, 16 asks): served work is the time
#: from the first serving grant on that ask to ``live_ask`` returning.
#: n=16, p50=0.498s, p95=0.547s. 0.55 is that p95 rounded up to 0.01s.
DEFAULT_SERVING_LEASE_RESERVE_S = 0.55
#: How long before the ask deadline a running query is interrupted.
#: ``DMS_LAKE_SERVING_DEADLINE_DELIVER_S``. The client timeout stays 8s.
#: Lead's bar is client p95 <= 7.5s. The watcher polls every 0.05s.
#: Under (c) load, 20 sequential deadline probes, this margin: client
#: p50=7.185s, p95=7.256s, max=7.262s, 0 bare timeouts. The interrupt is
#: scheduled at 8.0-0.90=7.10s, so receipt lags that schedule by p95=0.156s.
#: 0.90 = 0.50s (8.0 down to 7.5) + 0.16s overhead + 0.05s poll + 0.19s so
#: a slower runner still clears 7.5, rounded up to 0.01s. Threshold 7.10s,
#: so the interrupt fires by about 7.15s, before 7.3s. The same probes with
#: the margin put back to 0.2s: p50=7.867s p95=7.917s max=7.973s, over 7.5s.
DEFAULT_SERVING_DEADLINE_DELIVER_S = 0.90
#: Whole-ask clock. Not the per-leg HTTP timeout (that stays 8s).
#: ``DMS_SERVING_DEADLINE_S``. Default is call-cap generates plus one
#: ontology GET, each at the 8s leg, plus the 0.55s local reserve:
#: (2 + 1) * 8.0 + 0.55 = 24.55. Invalid values fall back. Ceiling 120s.
SERVING_DEADLINE_CEILING_S = 120.0

_INGEST_WAIT_ENV = "DMS_LAKE_INGEST_WAIT_S"
_LEASE_CAP_ENV = "DMS_LAKE_SERVING_LEASE_CAP"
_LEASE_WAIT_ENV = "DMS_LAKE_SERVING_LEASE_WAIT_S"
_LEASE_QUEUE_ENV = "DMS_LAKE_SERVING_LEASE_QUEUE_MAX"
_LEASE_RESERVE_ENV = "DMS_LAKE_SERVING_LEASE_RESERVE_S"
_DEADLINE_DELIVER_ENV = "DMS_LAKE_SERVING_DEADLINE_DELIVER_S"
_SERVING_DEADLINE_ENV = "DMS_SERVING_DEADLINE_S"
#: Serving parent memory cap. ``DMS_LAKE_MEMORY_LIMIT``. One parent, so every
#: serving cursor on that file shares it. Invalid text falls back to 1GB.
_MEMORY_ENV = "DMS_LAKE_MEMORY_LIMIT"
DEFAULT_LAKE_MEMORY_LIMIT = "1GB"
#: Serving parent thread cap. ``DMS_LAKE_THREADS``. Shared by cursors on that
#: parent. Outside 1..32, or not a whole number, falls back to 4.
_THREADS_ENV = "DMS_LAKE_THREADS"
DEFAULT_LAKE_THREADS = 4
_LAKE_THREADS_MAX = 32
_MEMORY_LIMIT_RE = re.compile(
    r"^[0-9]+(?:\.[0-9]+)?(?:[KMGT]I?B|B)$", re.IGNORECASE
)
#: Idle serving cursors kept on the read parent. A broken cursor is closed.
_IDLE_CURSORS = 32
_serving_block: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "dms_serving_lease_block",
    default=None,
)
_ask_deadline: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "dms_ask_deadline",
    default=None,
)
_leases_this_ask: contextvars.ContextVar[int] = contextvars.ContextVar(
    "dms_leases_this_ask",
    default=0,
)
# How often a queued waiter looks for a dropped client. Under the 0.5s bar.
# The deadline watcher uses the same slice, so an interrupt can lag the
# deliver threshold by this much.
_DISCONNECT_POLL_S = 0.05


class IngestWaitTimeout(Exception):
    """Ingest did not acquire the lake within ``DMS_LAKE_INGEST_WAIT_S``."""

    code = "ingest_wait_timeout"

    def __init__(self, waited_s: float) -> None:
        self.waited_s = waited_s
        super().__init__(f"ingest_wait_timeout after {waited_s:.3f}s")


class WarehouseBusy(IngestWaitTimeout):
    """Another process holds the lake file and did not let go within the wait.

    Cortex serves reads from its own read-only instance of the shared file,
    and DuckDB lets no process open the file read-write beside it. That hold
    is short (one ask). This is the named refusal when it was not. It is an
    ``IngestWaitTimeout``, so ``ingest_after_readers`` retries it with backoff
    and the API then answers 409 ``warehouse_busy`` with a plain message.
    Nothing was written by the open that failed.
    """

    code = "warehouse_busy"

    def __init__(self, waited_s: float) -> None:
        super().__init__(waited_s)
        self.args = (f"warehouse_busy after {waited_s:.3f}s",)


class ServingLeaseCap(Exception):
    """A queued serving lease waited out ``DMS_LAKE_SERVING_LEASE_WAIT_S``."""

    code = SERVING_LEASE_CAP_REASON

    def __init__(self, cap: int, waited_s: float) -> None:
        self.cap = cap
        self.waited_s = waited_s
        super().__init__(f"serving_lease_cap cap={cap} waited_s={waited_s:.3f}")


class ServingDeadlineReserve(Exception):
    """The ask arrived too late to start. The reserve was already gone.

    No slot is taken. This is not ``serving_lease_cap``.
    """

    code = SERVING_DEADLINE_RESERVE_REASON

    def __init__(self) -> None:
        super().__init__(SERVING_DEADLINE_RESERVE_REASON)


class ServingLeaseQueueFull(Exception):
    """The ask arrived when the waiter queue was already at its bound."""

    code = SERVING_LEASE_QUEUE_FULL_REASON

    def __init__(self, bound: int) -> None:
        self.bound = bound
        super().__init__(f"serving_lease_queue_full bound={bound}")


class ServingWaitCancelled(Exception):
    """The waiter was dropped before a slot was granted."""

    code = "serving_wait_cancelled"


class ServingDeadlineExceeded(Exception):
    """A serving lease was granted and the ask deadline still passed."""

    code = SERVING_DEADLINE_EXCEEDED_REASON


#: Every named serving error. Callers that catch ``Exception`` re-raise these
#: so the ask boundary names the abstain instead of a db error or a skip.
SERVING_ERRORS: tuple[type[Exception], ...] = (
    ServingLeaseCap,
    ServingDeadlineReserve,
    ServingLeaseQueueFull,
    ServingWaitCancelled,
    ServingDeadlineExceeded,
)


def ingest_wait_s() -> float:
    return _env_float(_INGEST_WAIT_ENV, DEFAULT_INGEST_WAIT_S)


_T = TypeVar("_T")
INGEST_BUSY_ATTEMPTS = 4


def ingest_after_readers(run: Callable[[], _T], *, attempts: int = INGEST_BUSY_ATTEMPTS) -> _T:
    """Run ingest after readers drain. Retries ``IngestWaitTimeout`` with backoff.

    One acquire already waits ``DMS_LAKE_INGEST_WAIT_S``. A leaked or in-flight
    serving read can still hold the file past that bound; backoff lets it go
    before the HTTP layer names the lake busy. Callers that still see
    ``IngestWaitTimeout`` must not turn it into HTTP 500.
    """
    delay = 0.5
    last: IngestWaitTimeout | None = None
    rounds = max(1, int(attempts))
    for i in range(rounds):
        try:
            return run()
        except IngestWaitTimeout as exc:
            last = exc
            if i + 1 >= rounds:
                break
            time.sleep(delay)
            delay = min(delay * 2, 8.0)
    assert last is not None
    raise last


def serving_lease_cap() -> int:
    return _env_int(_LEASE_CAP_ENV, DEFAULT_SERVING_LEASE_CAP)


def serving_lease_queue_max() -> int:
    return _env_int(_LEASE_QUEUE_ENV, DEFAULT_SERVING_LEASE_QUEUE_MAX)


def serving_lease_reserve_s() -> float:
    """Time left for model, SQL, and the check after a lease is granted."""
    return _env_float(_LEASE_RESERVE_ENV, DEFAULT_SERVING_LEASE_RESERVE_S)


def default_serving_deadline_s() -> float:
    """Ladder plus two readings: cap generates, one ontology GET, local reserve.

    The per-question call cap is not an input. A raised cap does not stretch
    this default, and this default does not raise the cap.
    """
    from cortex_client.compute import (
        INSIGHTS_ASK_TIMEOUT_SECONDS,
        INSIGHTS_CALL_CAP_DEFAULT,
    )

    return (
        (INSIGHTS_CALL_CAP_DEFAULT + 1) * INSIGHTS_ASK_TIMEOUT_SECONDS
        + DEFAULT_SERVING_LEASE_RESERVE_S
    )


def serving_deadline_s() -> float:
    """``DMS_SERVING_DEADLINE_S``. Unset, empty, or not a positive number uses the default.

    Above ``SERVING_DEADLINE_CEILING_S`` clamps to the ceiling. The per-leg
    Insights timeout and the call cap are separate.
    """
    default = default_serving_deadline_s()
    raw = os.environ.get(_SERVING_DEADLINE_ENV)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if not math.isfinite(value) or value <= 0:
        return default
    if value > SERVING_DEADLINE_CEILING_S:
        return SERVING_DEADLINE_CEILING_S
    return value


SCALE_LAKE_ENV = "DMS_SCALE_LAKE"


def scale_lake_enabled() -> bool:
    """True only when ``DMS_SCALE_LAKE`` is the digit 1. Unset is off.

    Off, a serving parent closes with its last cursor, and it does not set
    ``memory_limit`` or ``threads``. On, the parent stays open for the next
    ask, idle cursors are pooled, and those two settings apply.
    """
    return os.environ.get(SCALE_LAKE_ENV, "0").strip() == "1"


def lake_memory_limit() -> str:
    """``DMS_LAKE_MEMORY_LIMIT``. Unset or not a size uses ``1GB``."""
    raw = os.environ.get(_MEMORY_ENV, "").strip().replace(" ", "")
    if _MEMORY_LIMIT_RE.match(raw):
        return raw.upper()
    return DEFAULT_LAKE_MEMORY_LIMIT


def lake_threads() -> int:
    """``DMS_LAKE_THREADS``. Unset or out of range uses 4. Ceiling 32."""
    raw = os.environ.get(_THREADS_ENV, "").strip()
    if not raw:
        return DEFAULT_LAKE_THREADS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_LAKE_THREADS
    if value < 1:
        return DEFAULT_LAKE_THREADS
    if value > _LAKE_THREADS_MAX:
        return _LAKE_THREADS_MAX
    return value


def serving_deadline_deliver_s() -> float:
    """Interrupt a running query this long before the ask deadline.

    This is not the lease reserve. The reserve decides whether a slot may be
    taken. This margin is how early ``interrupt()`` runs so the named abstain
    reaches a client whose timeout is still 8s, with p95 at or under 7.5s.
    """
    return _env_float(_DEADLINE_DELIVER_ENV, DEFAULT_SERVING_DEADLINE_DELIVER_S)


def _adaptive_on() -> bool:
    """True when ``DMS_DEADLINE_ADAPTIVE`` is on. The fixed reserve does not stop."""
    from cortex_client.ask_clock import deadline_adaptive_enabled

    return deadline_adaptive_enabled()


def serving_lease_wait_s() -> float:
    """How long this acquire may block.

    With no ask clock, that is ``DMS_LAKE_SERVING_LEASE_WAIT_S`` (default 2s).
    There is no fixed ceiling. With an ask clock, the wait is the time left
    before that ask times out, minus ``DMS_LAKE_SERVING_LEASE_RESERVE_S``.
    If that budget is already gone, the wait is 0 and the acquire abstains
    with ``serving_deadline_reserve`` without taking a slot.
    ``DMS_DEADLINE_ADAPTIVE`` keeps the configured wait. The clock does not
    shrink it, and a late ask is not ``serving_deadline_reserve``.
    """
    configured = _env_float(_LEASE_WAIT_ENV, DEFAULT_SERVING_LEASE_WAIT_S)
    if _adaptive_on():
        return configured
    deadline = _ask_deadline.get()
    if deadline is None:
        return configured
    budget = deadline - time.monotonic() - serving_lease_reserve_s()
    if budget <= 0:
        return 0.0
    return min(configured, budget)


def bind_ask_deadline(deadline: float) -> tuple[
    contextvars.Token[float | None], contextvars.Token[int]
]:
    """This ask times out at ``deadline`` (``time.monotonic`` seconds)."""
    return _ask_deadline.set(deadline), _leases_this_ask.set(0)


def reset_ask_deadline(
    tokens: tuple[contextvars.Token[float | None], contextvars.Token[int]],
) -> None:
    _ask_deadline.reset(tokens[0])
    _leases_this_ask.reset(tokens[1])


def note_serving_lease_granted() -> None:
    if _ask_deadline.get() is None:
        return
    _leases_this_ask.set(_leases_this_ask.get() + 1)


def serving_time_left_s() -> float | None:
    """Seconds until this ask's deadline. None when no deadline is bound."""
    deadline = _ask_deadline.get()
    if deadline is None:
        return None
    return deadline - time.monotonic()


def serving_deadline_missed() -> bool:
    """True when this ask took a lease and is now past its deadline.

    ``DMS_DEADLINE_ADAPTIVE`` does not end the ask on that clock.
    """
    if _adaptive_on():
        return False
    deadline = _ask_deadline.get()
    if deadline is None or _leases_this_ask.get() < 1:
        return False
    return time.monotonic() > deadline


def ask_took_serving_lease() -> bool:
    return _leases_this_ask.get() >= 1


class AskControl:
    """One ask's cancel flag and the connection a running query can interrupt.

    The worker thread is never killed. A dropped client sets ``disconnected``.
    A query still inside ``execute`` is stopped with ``interrupt()`` then, or
    at the ask deadline at the latest. ``finally`` on the lease releases it.
    """

    def __init__(self) -> None:
        self.disconnected = threading.Event()
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.deadline: float | None = None
        self.con: Any = None
        self._watcher: threading.Thread | None = None

    def arm(self, con: Any) -> None:
        with self.lock:
            self.con = con

    def disarm(self, con: Any) -> None:
        with self.lock:
            if self.con is con:
                self.con = None

    def start(self) -> None:
        with self.lock:
            if self._watcher is not None:
                return
            self._watcher = threading.Thread(
                target=self._run, name="dms-ask-deadline", daemon=True
            )
            self._watcher.start()

    def _run(self) -> None:
        # The ask thread keeps running. This daemon only calls interrupt().
        while not self.stop.wait(_DISCONNECT_POLL_S):
            if not self._interrupt_due():
                continue
            with self.lock:
                con = self.con
            if con is None:
                continue
            try:
                con.interrupt()
            except Exception:  # noqa: BLE001 - interrupt is best-effort
                pass

    def _interrupt_due(self) -> bool:
        if self.disconnected.is_set():
            return True
        if _adaptive_on():
            return False
        deadline = self.deadline
        if deadline is None:
            return False
        return time.monotonic() >= deadline - serving_deadline_deliver_s()

    def close(self) -> None:
        self.stop.set()
        watcher = self._watcher
        if watcher is not None and watcher is not threading.current_thread():
            watcher.join(0.2)


_ask_control: contextvars.ContextVar[AskControl | None] = contextvars.ContextVar(
    "dms_ask_control",
    default=None,
)


def bind_ask_control(ctrl: AskControl) -> contextvars.Token[AskControl | None]:
    return _ask_control.set(ctrl)


def reset_ask_control(token: contextvars.Token[AskControl | None]) -> None:
    ctrl = _ask_control.get()
    _ask_control.reset(token)
    if ctrl is not None:
        ctrl.close()


def current_ask_control() -> AskControl | None:
    return _ask_control.get()


def ask_disconnected() -> bool:
    ctrl = _ask_control.get()
    return ctrl is not None and ctrl.disconnected.is_set()


def raise_if_ask_stopped() -> None:
    """Step boundary. A running query is not polled here; ``interrupt`` stops it."""
    if ask_disconnected():
        raise ServingWaitCancelled()
    if serving_deadline_missed():
        raise ServingDeadlineExceeded()


def block_serving_lease(reason: str) -> contextvars.Token[str | None]:
    """While an ask is already abstaining, further serving opens must not wait."""
    return _serving_block.set(reason)


def reset_serving_lease_block(token: contextvars.Token[str | None]) -> None:
    _serving_block.reset(token)


def serving_lease_blocked() -> str | None:
    return _serving_block.get()


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    value = float(raw)
    if value < 0:
        raise ValueError(f"{name} must be >= 0")
    return value


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    value = int(raw)
    if value < 1:
        raise ValueError(f"{name} must be >= 1")
    return value


class _RWLock:
    """Many readers, one writer. A waiting writer goes ahead of new readers.

    The writer thread may re-enter. Reads that were already queued when a
    writer releases run before the next writer, so a tight ingest loop does
    not pin serving for the whole loop.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._readers = 0
        self._writer: int | None = None
        self._write_depth = 0
        self._waiting_writers = 0
        self._next_ticket = 0
        self._queued: set[int] = set()
        self._handoff: set[int] = set()
        # Serving-queue tickets waiting on a writer. They are not ``_readers``.
        self._serving_blocked: set[int] = set()
        self.max_read_wait_s = 0.0
        self.max_readers_seen = 0

    def acquire_read(self) -> bool:
        """Take a shared hold. False when this thread already holds the write."""
        me = threading.get_ident()
        started = time.monotonic()
        with self._cond:
            if self._writer == me:
                return False
            ticket = self._next_ticket
            self._next_ticket += 1
            self._queued.add(ticket)
            acquired = False
            try:
                while self._writer is not None or (
                    self._waiting_writers > 0 and ticket not in self._handoff
                ):
                    self._cond.wait()
                self._handoff.discard(ticket)
                self._readers += 1
                if self._readers > self.max_readers_seen:
                    self.max_readers_seen = self._readers
                acquired = True
                if not self._handoff:
                    self._cond.notify_all()
            finally:
                self._queued.discard(ticket)
                if not acquired:
                    self._handoff.discard(ticket)
                    if not self._handoff:
                        self._cond.notify_all()
            waited = time.monotonic() - started
            if waited > self.max_read_wait_s:
                self.max_read_wait_s = waited
            return True

    def holds_write(self) -> bool:
        with self._cond:
            return self._writer == threading.get_ident()

    def note_serving_wait(self, ticket: int) -> bool:
        """True when a writer is ahead. The ticket joins the post-write handoff.

        The ticket is not a reader. Ingest is not pinned by someone still in
        the serving queue.
        """
        with self._cond:
            busy = self._writer is not None or self._waiting_writers > 0
            if busy:
                self._serving_blocked.add(ticket)
            else:
                self._serving_blocked.discard(ticket)
            return busy

    def try_acquire_read(self, ticket: int) -> bool:
        """Shared hold if it will not wait. False when a writer should go first."""
        me = threading.get_ident()
        with self._cond:
            if self._writer == me:
                return False
            writer_busy = self._writer is not None or self._waiting_writers > 0
            handed = ticket in self._handoff
            if writer_busy and not handed:
                self._serving_blocked.add(ticket)
                return False
            self._serving_blocked.discard(ticket)
            self._handoff.discard(ticket)
            self._readers += 1
            if self._readers > self.max_readers_seen:
                self.max_readers_seen = self._readers
            if not self._handoff:
                self._cond.notify_all()
            return True

    def unmark_serving(self, ticket: int) -> None:
        with self._cond:
            self._serving_blocked.discard(ticket)
            dropped = ticket in self._handoff
            self._handoff.discard(ticket)
            if dropped and not self._handoff:
                self._cond.notify_all()

    def note_pause(self, waited: float) -> None:
        with self._cond:
            if waited > self.max_read_wait_s:
                self.max_read_wait_s = waited

    def release_read(self, held: bool) -> None:
        if not held:
            return
        with self._cond:
            self._readers -= 1
            if self._readers == 0:
                self._cond.notify_all()

    def acquire_write(self, timeout: float) -> None:
        me = threading.get_ident()
        with self._cond:
            if self._writer == me:
                self._write_depth += 1
                return
            deadline = time.monotonic() + timeout
            self._waiting_writers += 1
            # Readers blocked in wait() must see the waiting writer and stay there.
            self._cond.notify_all()
            try:
                while self._writer is not None or self._readers or self._handoff:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise IngestWaitTimeout(timeout)
                    self._cond.wait(remaining)
                self._writer = me
                self._write_depth = 1
            except BaseException:
                self._waiting_writers -= 1
                self._cond.notify_all()
                raise
            else:
                self._waiting_writers -= 1

    def release_write(self) -> None:
        with self._cond:
            self._write_depth -= 1
            if self._write_depth == 0:
                self._writer = None
                # Reads already queued for this ingest go before the next writer.
                # Serving-queue tickets are included so a tight ingest loop does
                # not skip them, and they still are not ``_readers`` until granted.
                self._handoff = set(self._queued) | set(self._serving_blocked)
                self._cond.notify_all()


class _Lake:
    def __init__(self) -> None:
        self.mu = threading.Condition(threading.Lock())
        self.rw = _RWLock()
        self.conn: duckdb.DuckDBPyConnection | None = None
        self.mode: str | None = None
        self.refs = 0
        # FIFO of waiters that do not hold a cursor yet. Bounded.
        self.queue: deque[int] = deque()
        self.waiters = 0
        self.max_waiters = 0
        self._next_ticket = 0
        self.cancelled: set[int] = set()
        self.idle: deque[duckdb.DuckDBPyConnection] = deque()
        self.opens = 0
        # Leases kept by a page or an ask between its queries (``hold_lake_reads``),
        # and how many writers want the file. Both under ``mu``.
        self.kept: list[_Kept] = []
        self.writers_wanted = 0


class _Lease:
    """Cursor plus the shared-or-exclusive hold. ``close`` does not drop the parent
    while another lease is still out.

    Use it as a context manager. A ``with`` block releases the write on the
    way out, including when the body raises, so serving is not left blocked.
    """

    def __init__(
        self,
        lake: _Lake,
        cur: duckdb.DuckDBPyConnection,
        *,
        mode: str,
        key: str | None = None,
        kept: _Kept | None = None,
    ) -> None:
        self._kept = kept
        self._lake = lake
        self._key = key
        self._cur = cur
        self._mode = mode
        self._closed = False
        self._broken = False

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        return self._run(self._cur.execute, *args, **kwargs)

    def executemany(self, *args: Any, **kwargs: Any) -> Any:
        return self._run(self._cur.executemany, *args, **kwargs)

    def _run(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        """Step boundary, then the call. A query already inside DuckDB is stopped
        with ``interrupt()`` (disconnect now, ask deadline at the latest).
        ``close`` still releases the lease and the read lock.
        """
        raise_if_ask_stopped()
        ctrl = _ask_control.get()
        if ctrl is not None:
            ctrl.arm(self._cur)
        try:
            result = fn(*args, **kwargs)
        except ServingWaitCancelled:
            self._broken = True
            raise
        except ServingDeadlineExceeded:
            self._broken = True
            raise
        except Exception as exc:
            self._broken = True
            if ask_disconnected():
                raise ServingWaitCancelled() from exc
            interrupted = type(exc).__name__ == "InterruptException"
            if interrupted or serving_deadline_missed():
                raise ServingDeadlineExceeded() from exc
            raise
        finally:
            if ctrl is not None:
                ctrl.disarm(self._cur)
        raise_if_ask_stopped()
        if result is self._cur:
            return self
        return result

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._kept is not None:
            _return_to_keeper(self._lake, self._kept, self._cur)
            return
        try:
            _give_back(self._lake, self._cur, reuse=not self._broken)
        finally:
            if self._mode == "write":
                if self._key is not None:
                    _bump_write_generation(self._key)
                self._lake.rw.release_write()
            elif self._mode == "read":
                self._lake.rw.release_read(True)
            # "nested": this thread already holds the write lease.
            # Wake the serving queue after the writer flag and handoff are set.
            # give_back notifies while the writer may still be held.
            with self._lake.mu:
                self._lake.mu.notify_all()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cur, name)

    def __enter__(self) -> _Lease:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


_GUARD = threading.Lock()
_LAKES: dict[str, _Lake] = {}
#: ONTO-VERIFY-MEMO-01: bumped when an ``open_lake(write=True)`` lease is taken and
#: when it is given back. Part of the key a kept ontology verdict is replayed under.
#: A write through a bare ``duckdb.connect`` is caught by the file and WAL state.
_WRITE_GEN: dict[str, int] = {}


def _bump_write_generation(key: str) -> None:
    with _GUARD:
        _WRITE_GEN[key] = _WRITE_GEN.get(key, 0) + 1


def lake_write_generation(path: Path | str) -> int:
    """How many write leases on ``path`` this process has taken and given back."""
    try:
        key = _key(path)
    except ValueError:
        return 0
    with _GUARD:
        return _WRITE_GEN.get(key, 0)


def _key(path: Path | str) -> str:
    text = str(path)
    if text == ":memory:":
        raise ValueError("open_lake does not own :memory: databases")
    return str(Path(text).expanduser().resolve())


def _lake_for(key: str) -> _Lake:
    with _GUARD:
        lake = _LAKES.get(key)
        if lake is None:
            lake = _Lake()
            _LAKES[key] = lake
        return lake


_OPENING = threading.local()


def _open_parent(key: str, *, write: bool) -> duckdb.DuckDBPyConnection:
    # The connect wrapper below releases an idle read parent. Skip that
    # while this function is the one opening, or it deadlocks on lake.mu.
    _OPENING.on = True
    try:
        return _open_parent_raw(key, write=write)
    finally:
        _OPENING.on = False


#: Pause between tries while another process holds the file.
_FOREIGN_LOCK_STEP_S = 0.1


def _is_foreign_lock(exc: BaseException) -> bool:
    """DuckDB's refusal when another process holds the file's lock."""
    if not isinstance(exc, duckdb.IOException):
        return False
    text = str(exc).lower()
    return "could not set lock" in text or "conflicting lock" in text


def _connect_write_waiting(key: str) -> duckdb.DuckDBPyConnection:
    """Read-write open that waits out another process's hold, bounded.

    The shared serving file is also open read-only in the Cortex process while
    it answers. That hold ends with the ask, so a short bounded retry turns a
    temporary lock into a delay. Past ``DMS_LAKE_INGEST_WAIT_S`` it is
    ``WarehouseBusy``, never a bare driver error. Other errors pass through.
    """
    wait = ingest_wait_s()
    started = time.monotonic()
    while True:
        try:
            return duckdb.connect(key)
        except duckdb.IOException as exc:
            if not _is_foreign_lock(exc):
                raise
            waited = time.monotonic() - started
            if waited >= wait:
                raise WarehouseBusy(waited) from None
        time.sleep(min(_FOREIGN_LOCK_STEP_S, max(0.0, wait - (time.monotonic() - started))))


def _open_parent_raw(key: str, *, write: bool) -> duckdb.DuckDBPyConnection:
    if write:
        # Ingest path. Not the connection chat, schema, or value reads use.
        return _connect_write_waiting(key)
    # Serving instance. Memory and threads are set before the config lock so
    # a later SET cannot raise them. External access is off, then the config
    # is locked. Cursors inherit all of it. The lock is this connection only:
    # after it closes, ingest may open the file read-write and read a CSV.
    # The two opens are never at the same time.
    con = duckdb.connect(key, read_only=True)
    # Off: no memory or thread cap, same as the connection main opens.
    # On, both are set before the config lock so a later SET cannot raise them.
    if scale_lake_enabled():
        con.execute(f"SET memory_limit='{lake_memory_limit()}'")
        con.execute(f"SET threads={lake_threads()}")
    con.execute("SET enable_external_access=false")
    con.execute("SET lock_configuration=true")
    return con


def _shutdown_locked(lake: _Lake) -> None:
    """Close idle cursors and the parent. Caller holds ``lake.mu``."""
    while lake.idle:
        cur = lake.idle.popleft()
        try:
            cur.close()
        except Exception:  # noqa: BLE001
            pass
    if lake.conn is not None:
        try:
            lake.conn.close()
        except Exception:  # noqa: BLE001
            pass
        lake.conn = None
    lake.mode = None


def _ensure_locked(lake: _Lake, key: str, *, write: bool) -> duckdb.DuckDBPyConnection:
    """Cursor for ``key``. Caller holds ``lake.mu``.

    A read parent stays up while idle. A write closes that parent first.
    ponytail: one read-only parent per file, idle cursors capped at
    ``_IDLE_CURSORS``. Ceiling: a writer still waits out in-flight reads.
    Upgrade: a snapshot file if that wait is too long.
    """
    want = "write" if write else "read"
    if lake.conn is not None and lake.mode != want:
        if lake.refs != 0:
            raise RuntimeError(f"lake is open {lake.mode}, refused {want}")
        _shutdown_locked(lake)
    if lake.conn is None:
        lake.conn = _open_parent(key, write=write)
        lake.mode = want
        lake.opens += 1
    if want == "read" and lake.idle:
        cur = lake.idle.popleft()
    else:
        cur = lake.conn.cursor()
    lake.refs += 1
    return cur


def _borrow(lake: _Lake, key: str, *, write: bool) -> duckdb.DuckDBPyConnection:
    with lake.mu:
        return _ensure_locked(lake, key, write=write)


def _leave_queue(lake: _Lake, ticket: int) -> None:
    try:
        lake.queue.remove(ticket)
    except ValueError:
        pass
    else:
        lake.waiters -= 1
    lake.cancelled.discard(ticket)
    lake.mu.notify_all()


def _acquire_serving(lake: _Lake, key: str) -> duckdb.DuckDBPyConnection:
    """FIFO wait for a serving slot, then the read lock.

    The read lock is taken only after a slot is granted. A waiter that times
    out, is cancelled, or raises leaves the queue in ``finally``. An arrival
    that finds the queue full does not join it.
    """
    if lake.rw.holds_write():
        raise RuntimeError("serving read cannot share the ingest write connection")
    blocked = serving_lease_blocked()
    if blocked == SERVING_LEASE_QUEUE_FULL_REASON:
        raise ServingLeaseQueueFull(serving_lease_queue_max())
    if blocked == SERVING_DEADLINE_RESERVE_REASON:
        raise ServingDeadlineReserve()
    if blocked:
        raise ServingLeaseCap(serving_lease_cap(), 0.0)
    cap = serving_lease_cap()
    wait_s = serving_lease_wait_s()
    if _ask_deadline.get() is not None and wait_s <= 0:
        raise ServingDeadlineReserve()
    qmax = serving_lease_queue_max()
    in_queue = False
    ticket = -1
    started = time.monotonic()
    saw_writer = False
    try:
        with lake.mu:
            if lake.waiters >= qmax:
                raise ServingLeaseQueueFull(qmax)
            ticket = lake._next_ticket
            lake._next_ticket += 1
            lake.queue.append(ticket)
            lake.waiters += 1
            in_queue = True
            if lake.waiters > lake.max_waiters:
                lake.max_waiters = lake.waiters
            deadline = time.monotonic() + wait_s
            while True:
                if ticket in lake.cancelled or ask_disconnected():
                    raise ServingWaitCancelled()
                if _ask_deadline.get() is not None and serving_lease_wait_s() <= 0:
                    raise ServingDeadlineReserve()
                if lake.rw.note_serving_wait(ticket):
                    saw_writer = True
                head = bool(lake.queue) and lake.queue[0] == ticket
                if head and lake.refs >= cap:
                    _drop_idle_holds(lake)  # a page that is not reading gives up its place
                if head and lake.refs < cap and lake.rw.try_acquire_read(ticket):
                    try:
                        cur = _ensure_locked(lake, key, write=False)
                    except BaseException:
                        lake.rw.release_read(True)
                        raise
                    _leave_queue(lake, ticket)
                    in_queue = False
                    if saw_writer:
                        lake.rw.note_pause(time.monotonic() - started)
                    return cur
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ServingLeaseCap(cap, wait_s)
                lake.mu.wait(min(remaining, _DISCONNECT_POLL_S))
    finally:
        if in_queue:
            with lake.mu:
                _leave_queue(lake, ticket)
            lake.rw.unmark_serving(ticket)


def _give_back(
    lake: _Lake, cur: duckdb.DuckDBPyConnection, *, reuse: bool = True
) -> None:
    with lake.mu:
        _give_back_locked(lake, cur, reuse=reuse)


def _give_back_locked(
    lake: _Lake, cur: duckdb.DuckDBPyConnection, *, reuse: bool = True
) -> None:
    """Caller holds ``lake.mu``."""
    keep = (
        scale_lake_enabled()
        and reuse
        and lake.conn is not None
        and lake.mode == "read"
        and len(lake.idle) < _IDLE_CURSORS
    )
    if keep:
        lake.idle.append(cur)
    else:
        try:
            cur.close()
        except Exception:  # noqa: BLE001 - parent may already be shut down
            pass
    if lake.conn is None:
        lake.mu.notify_all()
        return
    if lake.refs > 0:
        lake.refs -= 1
    # A write parent always closes with its last cursor. A read parent
    # closes too, unless DMS_SCALE_LAKE is on: then it stays up so the
    # next ask does not open the file again. That hold blocks another
    # process from opening the file read-write until close_lakes.
    if lake.refs == 0 and (lake.mode == "write" or not scale_lake_enabled()):
        _shutdown_locked(lake)
    lake.mu.notify_all()


def connect_readonly_file(path: Path | str) -> duckdb.DuckDBPyConnection:
    """Open a DuckDB file read-only outside the warehouse serving pool.

    QUERY-IN-PLACE uses this for a customer-attached ``.duckdb`` source. It is
    not a lake parent: no serving memory limit, no config lock, no registry lease.
    """
    key = _key(path)
    return duckdb.connect(key, read_only=True)


def connect_job_file(
    path: Path | str,
    *,
    memory_limit: str,
    threads: int,
    temp_directory: Path | str,
) -> duckdb.DuckDBPyConnection:
    """Open the lake read-only inside a query-job child process (DMS-JOBS-01).

    The child is its own process, so it cannot borrow this process's serving
    parent; the API process holds a serving lease from ``open_lake`` for the
    job's whole run, which is what keeps ingest waiting. The child needs its
    own ``memory_limit``, ``threads`` and ``temp_directory`` (the job's spill
    directory) set at connect, before it turns progress on and locks the
    config. Read-only: DuckDB rejects every write statement on it.
    """
    key = _key(path)
    return duckdb.connect(
        key,
        read_only=True,
        config={
            "memory_limit": str(memory_limit),
            "threads": int(threads),
            "temp_directory": str(temp_directory),
        },
    )


#: How long a page or an ask keeps the file open with no query running. A model may
#: think for a minute between two queries, and another process may want the file.
HOLD_IDLE_S = 1.0


class _Kept:
    """The one reading lease of a hold. ``out`` counts cursors handed out from it."""

    def __init__(self, cur: duckdb.DuckDBPyConnection, conn: Any) -> None:
        self.cur = cur
        self.conn = conn
        self.out = 0
        self.live = True
        self.timer: threading.Timer | None = None


class _Hold:
    def __init__(self) -> None:
        self.kept: dict[str, tuple[_Lake, _Kept]] = {}


_hold: contextvars.ContextVar[_Hold | None] = contextvars.ContextVar(
    "dms_lake_hold", default=None
)


@contextmanager
def hold_lake_reads() -> Iterator[None]:
    """Keep one reading lease for a whole page or ask, so the file is opened once.

    Without it every query opened the file, ran, and closed it: 0.44 s each time on
    the live box, 16 times for one business page. Inside, the first read takes a
    lease as before and the later ones take a cursor from it.

    It is not a lock on writers. A lease with no query running is given up at once
    when a writer, or a reader that found no free slot, asks for the file, and after
    ``HOLD_IDLE_S`` in any case. The next read then takes a new one, behind the
    writer, exactly as it did before there was a hold. A hold inside a hold is the
    same hold.
    """
    if _hold.get() is not None:
        yield
        return
    mine = _Hold()
    token = _hold.set(mine)
    try:
        yield
    finally:
        _hold.reset(token)
        for lake, kept in list(mine.kept.values()):
            with lake.mu:
                _let_go(lake, kept)


#: An ask keeps its lease between queries. Off until the digit 1: the ask path is
#: ``tier:full``. The business page does it always.
ASK_HOLD_ENV = "DMS_ASK_LAKE_HOLD"


def ask_lake_hold() -> AbstractContextManager[None]:
    """``hold_lake_reads`` for a whole ask when ``DMS_ASK_LAKE_HOLD`` is 1."""
    on = os.environ.get(ASK_HOLD_ENV, "").strip() == "1"
    return hold_lake_reads() if on else nullcontext()


def _let_go(lake: _Lake, kept: _Kept) -> None:
    """Give up a kept lease. Caller holds ``lake.mu`` and no cursor is out, or the
    hold has ended and the last cursor to come back does this."""
    if not kept.live:
        return
    if kept.out:
        kept.conn = None  # ended with a cursor out: ``_return_to_keeper`` finishes it
        return
    kept.live = False
    if kept.timer is not None:
        kept.timer.cancel()
    if kept in lake.kept:
        lake.kept.remove(kept)
    _give_back_locked(lake, kept.cur)
    lake.rw.release_read(True)
    lake.mu.notify_all()


def _drop_idle_holds(lake: _Lake) -> None:
    """Caller holds ``lake.mu``."""
    for kept in list(lake.kept):
        if kept.out == 0:
            _let_go(lake, kept)


def _return_to_keeper(lake: _Lake, kept: _Kept, cur: duckdb.DuckDBPyConnection) -> None:
    try:
        cur.close()
    except Exception:  # noqa: BLE001 - parent may already be shut down
        pass
    with lake.mu:
        kept.out -= 1
        if kept.out:
            return
        if lake.writers_wanted or kept.conn is None or kept.conn is not lake.conn:
            _let_go(lake, kept)
            return

        def _tired() -> None:
            with lake.mu:
                if kept.out == 0 and kept.timer is timer:
                    _let_go(lake, kept)

        timer = threading.Timer(HOLD_IDLE_S, _tired)
        timer.daemon = True
        kept.timer = timer
        timer.start()


def _from_keeper(lake: _Lake, kept: _Kept) -> _Lease:
    """A cursor from a lease this hold already has. Caller holds ``lake.mu``.

    No slot and no queue: the reader that comes back already has its place, and
    making it wait behind a writer that waits for it would stop both.
    """
    if kept.timer is not None:
        kept.timer.cancel()
        kept.timer = None
    cur = lake.conn.cursor()  # type: ignore[union-attr]
    kept.out += 1
    return _Lease(lake, cur, mode="kept", kept=kept)


def _open_held(hold: _Hold, lake: _Lake, key: str) -> _Lease:
    raise_if_ask_stopped()
    with lake.mu:
        had = hold.kept.get(key)
        if had is not None and had[1].live and had[1].conn is lake.conn is not None:
            return _from_keeper(lake, had[1])
    cur = _acquire_serving(lake, key)
    with lake.mu:
        had = hold.kept.get(key)
        if had is not None and had[1].live and had[1].conn is lake.conn is not None:
            # Another thread of this page got here first. One lease is enough.
            _give_back_locked(lake, cur)
            lake.rw.release_read(True)
            lake.mu.notify_all()
            return _from_keeper(lake, had[1])
        kept = _Kept(cur, lake.conn)
        hold.kept[key] = (lake, kept)
        lake.kept.append(kept)
        return _from_keeper(lake, kept)


def open_lake(path: Path | str, *, write: bool = False) -> _Lease:
    """Cursor for ``path``.

    ``write=False`` is the serving connection: DuckDB opened it read-only.
    ``write=True`` is ingest. It waits, bounded by ``DMS_LAKE_INGEST_WAIT_S``,
    until in-flight serving cursors are back, then closes the idle read-only
    parent and opens a read-write connection. Once that wait has started,
    new serving reads wait behind it. The two parents are never open together.
    """
    key = _key(path)
    lake = _lake_for(key)
    if write:
        with lake.mu:
            # Said before the wait: a page between two queries lets go now, and one with
            # a query running lets go when it ends.
            lake.writers_wanted += 1
            _drop_idle_holds(lake)
        try:
            lake.rw.acquire_write(ingest_wait_s())
        finally:
            with lake.mu:
                lake.writers_wanted -= 1
        try:
            cur = _borrow(lake, key, write=True)
        except BaseException:
            lake.rw.release_write()
            with lake.mu:
                lake.mu.notify_all()
            raise
        _bump_write_generation(key)
        return _Lease(lake, cur, mode="write", key=key)
    hold = _hold.get()
    if hold is not None:
        lease = _open_held(hold, lake, key)
        note_serving_lease_granted()
        return lease
    cur = _acquire_serving(lake, key)
    note_serving_lease_granted()
    return _Lease(lake, cur, mode="read")


def reader_pause_s(path: Path | str) -> float:
    """Longest time a serving read on ``path`` has waited behind a writer."""
    key = _key(path)
    with _GUARD:
        lake = _LAKES.get(key)
    if lake is None:
        return 0.0
    return lake.rw.max_read_wait_s


def _lake_if(path: Path | str) -> _Lake | None:
    key = _key(path)
    with _GUARD:
        return _LAKES.get(key)


def serving_waiter_count(path: Path | str) -> int:
    """Waiters in the FIFO queue. They do not hold a cursor."""
    lake = _lake_if(path)
    if lake is None:
        return 0
    with lake.mu:
        return lake.waiters


def serving_max_waiters(path: Path | str) -> int:
    lake = _lake_if(path)
    if lake is None:
        return 0
    with lake.mu:
        return lake.max_waiters


def serving_max_readers(path: Path | str) -> int:
    """Peak shared holds. Queued waiters are not included."""
    lake = _lake_if(path)
    if lake is None:
        return 0
    return lake.rw.max_readers_seen


def cancel_serving_waiters(path: Path | str) -> None:
    """Drop every ask still waiting for a slot. In-flight leases stay out."""
    lake = _lake_if(path)
    if lake is None:
        return
    with lake.mu:
        lake.cancelled.update(lake.queue)
        lake.mu.notify_all()


def lease_refs(path: Path | str) -> int:
    """Leases currently out on ``path``. Zero when the lake has not been opened."""
    key = _key(path)
    with _GUARD:
        lake = _LAKES.get(key)
    if lake is None:
        return 0
    with lake.mu:
        return lake.refs


def serving_read_holds(path: Path | str) -> int:
    """Read locks currently held. A queued waiter does not count."""
    lake = _lake_if(path)
    if lake is None:
        return 0
    with lake.rw._cond:
        return lake.rw._readers


def parent_open_count(path: Path | str) -> int:
    """How many times this process has opened ``path``. Zero if never."""
    lake = _lake_if(path)
    if lake is None:
        return 0
    return lake.opens


def release_idle_parent(path: Path | str) -> None:
    """Close a read parent nobody is using, so a read-write connect can open the file.

    DuckDB refuses a read-write connect while this process still holds the
    read-only parent. A serving cursor that is still out is left alone.
    """
    text = str(path)
    if text in {":memory:", ""}:
        return
    lake = _lake_if(path)
    if lake is None:
        return
    with lake.mu:
        if lake.refs == 0 and lake.mode == "read":
            _shutdown_locked(lake)


def close_lakes() -> None:
    """Drop every parent connection. In-flight leases release their own holds.

    Process shutdown (``Executor.close``). The read parent is kept between
    asks, so this is what releases the file for a replaced lake.
    """
    with _GUARD:
        lakes = list(_LAKES.values())
    for lake in lakes:
        with lake.mu:
            _shutdown_locked(lake)
            lake.refs = 0
            lake.mu.notify_all()


def forget_lake(path: Path | str) -> None:
    """Close and evict a temporary staging lake from ``_LAKES``."""
    text = str(path)
    if text in {":memory:", ""}:
        return
    key = _key(path)
    with _GUARD:
        lake = _LAKES.pop(key, None)
    if lake is None:
        return
    with lake.mu:
        _shutdown_locked(lake)
        lake.refs = 0
        lake.mu.notify_all()


def _let_go_of(path: Path | str) -> None:
    """A direct connect to a file a page is keeping open. The page takes it again."""
    lake = _lake_if(path) if _LAKES else None
    if lake is None:
        return
    with lake.mu:
        _drop_idle_holds(lake)


_REAL_CONNECT = duckdb.connect


def _connect_releasing_idle_parent(*args: Any, **kwargs: Any) -> Any:
    """``duckdb.connect`` that drops an idle read parent on the same file first."""
    if not getattr(_OPENING, "on", False):
        database = args[0] if args else kwargs.get("database", ":memory:")
        if isinstance(database, (str, Path)) and str(database) not in {":memory:", ""}:
            try:
                _let_go_of(database)
                if scale_lake_enabled():
                    release_idle_parent(database)
            except Exception:  # noqa: BLE001 - a bad path still reaches DuckDB
                pass
    return _REAL_CONNECT(*args, **kwargs)


duckdb.connect = _connect_releasing_idle_parent  # type: ignore[method-assign]
