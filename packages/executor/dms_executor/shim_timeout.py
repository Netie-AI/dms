"""CLI-shim timeout and BrokenPipe resilience helpers (FM-12).

A CLI shim (a local process that wraps a model CLI) answers in 8-33 s. The
plain path's 3.0 s first-hop default closes the socket before the shim
replies, and the shim then logs ``BrokenPipeError`` on write.

Off unless ``DMS_SHIM_RESILIENT_TIMEOUT=1``. Off, :func:`first_call_s`
returns exactly what the caller passes as ``legacy`` and
:func:`call_with_pipe_retry` runs the call once. Swap: a loopback OpenVault
with no CLI shim keeps the flag off and the 3.0 s dead-hop guard.
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable
from typing import TypeVar

FLAG = "DMS_SHIM_RESILIENT_TIMEOUT"
FIRST_CALL_S_ENV = "DMS_PLAIN_FIRST_CALL_S"
#: Covers the slowest observed CLI-shim completion (33 s) with headroom.
RESILIENT_FIRST_CALL_S = 45.0
#: Ceiling so a typo cannot hold an ask for hours.
MAX_FIRST_CALL_S = 300.0

T = TypeVar("T")


def enabled() -> bool:
    """On only for the digit 1."""
    return os.environ.get(FLAG, "").strip() == "1"


def first_call_s(legacy: float) -> float:
    """First-hop seconds. ``legacy`` is the value the caller computed today.

    Off: ``legacy``. On: a valid ``DMS_PLAIN_FIRST_CALL_S`` wins (clamped to
    ``MAX_FIRST_CALL_S``); unset or invalid gives ``RESILIENT_FIRST_CALL_S``.
    """
    if not enabled():
        return legacy
    raw = os.environ.get(FIRST_CALL_S_ENV, "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            return RESILIENT_FIRST_CALL_S
        if math.isfinite(value) and value > 0.0:
            return min(value, MAX_FIRST_CALL_S)
    return RESILIENT_FIRST_CALL_S


def is_broken_pipe(exc: BaseException) -> bool:
    """True for a peer that closed the socket mid-write."""
    return isinstance(exc, (BrokenPipeError, ConnectionResetError))


def call_with_pipe_retry(fn: Callable[[], T], *, retries: int = 1) -> T:
    """Run ``fn``; on a broken pipe retry up to ``retries`` times when on.

    Off, ``fn`` runs once and every error propagates unchanged. Any other
    error propagates at once. The last broken pipe is re-raised.
    """
    if not enabled():
        return fn()
    attempts = max(0, int(retries)) + 1
    last: Exception | None = None
    for _ in range(attempts):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - narrowed just below
            if not is_broken_pipe(exc):
                raise
            last = exc
    assert last is not None
    raise last
