"""BUSY-LINE-01: the waiting line for a busy OpenVault.

Off unless ``DMS_BUSY_WAIT_S`` is a number above 0. On, a 429 (nothing was sent
to a provider) puts the call in a line instead of failing the ask. People take
turns: the one served longest ago goes next, so one person's many asks cannot
starve the others. An ask waits at most ``DMS_BUSY_WAIT_S`` seconds in total,
and never past its own bound deadline.

One process only, which is how DMS runs.
"""

from __future__ import annotations

import math
import os
import random
import threading
import time
from collections import OrderedDict, deque
from contextvars import ContextVar

WAIT_ENV = "DMS_BUSY_WAIT_S"
#: Least time between two sends taken from the line.
START_GAP_S = 0.2
JITTER_MAX = 0.20

#: When this ask stops waiting. Set at its first wait, so all its calls share it.
_ASK_END: ContextVar[float | None] = ContextVar("dms_busy_wait_end", default=None)


def wait_budget_s() -> float:
    try:
        value = float(os.environ.get(WAIT_ENV, "").strip() or 0)
    except ValueError:
        return 0.0
    return value if math.isfinite(value) and value > 0 else 0.0


def ask_end(bound: float | None) -> float:
    """This ask's last moment in the line. ``bound`` is the ask deadline, if any."""
    end = _ASK_END.get()
    if end is None:
        end = time.monotonic() + wait_budget_s()
        _ASK_END.set(end)
    return end if bound is None else min(end, bound)


class Line:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self.reset()

    def reset(self) -> None:
        with self._cond:
            #: person to their waiting tickets, oldest first.
            self._waiting: OrderedDict[str, deque[object]] = OrderedDict()
            self._served: dict[str, int] = {}
            self._turns = 0
            self._cool_until = 0.0
            self._next_start = 0.0

    def crowded(self) -> bool:
        """True while someone waits or OpenVault asked us to hold: do not jump the line."""
        with self._cond:
            return bool(self._waiting) or time.monotonic() < self._cool_until

    def hold(self, retry_after_s: float | None) -> None:
        pause = max(START_GAP_S, retry_after_s or 1.0) * (1.0 + random.uniform(0, JITTER_MAX))
        with self._cond:
            self._cool_until = max(self._cool_until, time.monotonic() + pause)
            self._cond.notify_all()

    def _first(self) -> object:
        # Never served sorts before any turn; ties keep arrival order.
        person = min(self._waiting, key=lambda p: self._served.get(p, -1))
        return self._waiting[person][0]

    def take_turn(self, person: str, end: float) -> bool:
        """Wait to send. False when ``end`` passes first."""
        ticket = object()
        with self._cond:
            self._waiting.setdefault(person, deque()).append(ticket)
            try:
                while True:
                    now = time.monotonic()
                    ready = max(self._cool_until, self._next_start)
                    if self._first() is ticket and now >= ready:
                        self._turns += 1
                        self._served[person] = self._turns
                        self._next_start = now + START_GAP_S
                        return True
                    if now >= end:
                        return False
                    until = ready if ready > now else now + START_GAP_S
                    self._cond.wait(max(0.001, min(until, end) - now))
            finally:
                mine = self._waiting[person]
                mine.remove(ticket)
                if not mine:
                    del self._waiting[person]
                self._cond.notify_all()


LINE = Line()
