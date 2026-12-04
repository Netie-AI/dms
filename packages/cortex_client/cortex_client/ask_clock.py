"""Per-ask monotonic timings and the DMS_ASK_LEAN switches.

The clock always records spans. The envelope gains a ``timings`` key
only when ``DMS_ASK_TIMINGS`` is on (default off), so a flag-off ask is
byte-identical. The same snapshot is published for the armed capture.

LATENCY-585 (dms#585, F-TBD-24): ``spans_ms`` is wall time, each instant
counted once. A span nested in another (a session bind inside
``submit_execute``, generate legs inside ``second_reading``) takes its own
time out of the outer one, and parallel spans are not added twice. Time no
span covers is ``unattributed``. The named steps plus ``unattributed`` add
up to ``total``.
The four cuts stay off unless ``DMS_ASK_LEAN`` is on, or that cut's own
variable is on. A cut variable set to 0 wins over the master, so each
cut can be measured alone. DEFER does not skip the second reading.

Cortex's vendored contract has no cancel route. When the cancel cut is
on, a give-up closes the HTTP client and POSTs ``/v1/insights/cancel``.
A 404 is ignored. The Cortex companion owns that route.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import defaultdict
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any

_TRUE = frozenset({"1", "true", "yes", "on"})
LEAN_ENV = "DMS_ASK_LEAN"
LEAN_CANCEL = "DMS_ASK_LEAN_CANCEL"
LEAN_DEFER = "DMS_ASK_LEAN_DEFER"
LEAN_TRIM = "DMS_ASK_LEAN_TRIM"
LEAN_SINGLE = "DMS_ASK_LEAN_SINGLE"
TIMINGS_ENV = "DMS_ASK_TIMINGS"
TRIM_TOKENS_ENV = "DMS_ASK_LEAN_TRIM_TOKENS"
DEFAULT_TRIM_TOKENS = 1200
CANCEL_PATH = "/v1/insights/cancel"

STAGE_NAMES = (
    "retrieve_context",
    "schema_context",
    "ground_defs",
    "tasks_choose",
    "insights_generate",
    "validate_explain",
    "submit_execute",
    "second_reading",
    "reconfirm_build",
    # LATENCY-585: steps that ran inside the ask with no span before.
    "ask_guard",
    "grant_read",
    "certified_lookup",
    "ontology_load",
    "session_bind",
    "contract_ask",
    "judge",
    "ledger_append",
    "answer_finalize",
    "total",
)
#: Wall time inside the ask that no span covers. Never a step.
UNATTRIBUTED = "unattributed"


def _on(name: str) -> bool:
    raw = os.environ.get(name)
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in _TRUE
    return os.environ.get(LEAN_ENV, "").strip().lower() in _TRUE


def ask_lean_cancel() -> bool:
    return _on(LEAN_CANCEL)


def ask_lean_defer() -> bool:
    return _on(LEAN_DEFER)


def ask_lean_trim() -> bool:
    return _on(LEAN_TRIM)


def ask_lean_single() -> bool:
    return _on(LEAN_SINGLE)


def ask_timings_enabled() -> bool:
    """Envelope key only. Does not follow ``DMS_ASK_LEAN``."""
    return os.environ.get(TIMINGS_ENV, "").strip().lower() in _TRUE


def trim_token_budget() -> int:
    raw = os.environ.get(TRIM_TOKENS_ENV, "").strip()
    if not raw:
        return DEFAULT_TRIM_TOKENS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_TRIM_TOKENS
    if value < 1:
        return DEFAULT_TRIM_TOKENS
    return value


def est_tokens(text: str) -> int:
    """Chars/4. A length estimate, not a tokenizer and not a word list."""
    return (len(text) + 3) // 4


def exclusive_ms(
    intervals: list[tuple[str, float, float]], total_ms: float
) -> tuple[dict[str, float], float]:
    """Milliseconds per stage with each instant counted once, and the covered time.

    Each slice of the ask goes to the span that started last among those open
    over it: the innermost of a nest, or the later of two parallel spans. Same
    start: the shorter one, which is the inner one. Spans are clipped to
    ``[0, total_ms]``. The covered time is never more than ``total_ms``.
    """
    clipped: list[tuple[str, float, float]] = []
    for name, start, end in intervals:
        lo = min(max(0.0, float(start)), total_ms)
        hi = min(max(lo, float(end)), total_ms)
        if hi > lo:
            clipped.append((name, lo, hi))
    own: dict[str, float] = {}
    covered = 0.0
    edges = sorted({edge for _, lo, hi in clipped for edge in (lo, hi)})
    for left, right in zip(edges, edges[1:], strict=False):
        best: tuple[str, float, float] | None = None
        for item in clipped:
            _, lo, hi = item
            if lo > left or hi < right:
                continue
            if best is None or (lo, -hi) > (best[1], -best[2]):
                best = item
        if best is None:
            continue
        width = right - left
        own[best[0]] = own.get(best[0], 0.0) + width
        covered += width
    return own, covered


@dataclass
class _Inflight:
    client: Any
    base_url: str
    headers: dict[str, str] | None


class AskClock:
    """One ask. Spans use ``time.perf_counter`` and never store prompt text."""

    def __init__(self) -> None:
        self.t0 = time.perf_counter()
        self._open: dict[str, list[float]] = defaultdict(list)
        self._intervals: list[tuple[str, float, float]] = []
        self.legs_ms: list[float] = []
        self.abandoned: list[dict[str, str]] = []
        self.prompts: list[dict[str, Any]] = []
        self.skipped: list[str] = []
        self.progress: list[str] = []
        self.rate_limit_retries = 0
        self.inflight: list[_Inflight] = []
        self._lock = threading.Lock()
        self._model_inflight = 0
        self._model_holder: int | None = None
        self.deadline: float | None = None

    def begin(self, name: str) -> None:
        self._open[name].append(time.perf_counter())

    def end(self, name: str) -> None:
        stack = self._open.get(name)
        if not stack:
            return
        start = stack.pop()
        end = time.perf_counter()
        origin = self.t0
        self._intervals.append((name, (start - origin) * 1000.0, (end - origin) * 1000.0))

    def note_leg(self, ms: float) -> None:
        self.legs_ms.append(max(0.0, ms))

    def note_abandoned(self, leg: str, reason: str) -> None:
        self.abandoned.append({"leg": leg, "reason": reason})

    def note_prompt(self, leg: str, chars: int) -> None:
        n = max(0, int(chars))
        self.prompts.append({"leg": leg, "chars": n, "est_tokens": (n + 3) // 4})

    def note_skipped(self, stage: str) -> None:
        self.skipped.append(stage)

    def acquire_model(self) -> None:
        me = threading.get_ident()
        while True:
            with self._lock:
                if self._model_inflight == 0 or self._model_holder == me:
                    self._model_inflight += 1
                    self._model_holder = me
                    return
            time.sleep(0.005)

    def release_model(self) -> None:
        with self._lock:
            self._model_inflight = max(0, self._model_inflight - 1)
            if self._model_inflight == 0:
                self._model_holder = None

    def snapshot(self) -> dict[str, Any]:
        from cortex_client.compute import recorded_model_calls

        now = time.perf_counter()
        total = max(0.0, (now - self.t0) * 1000.0)
        timed = list(self._intervals)
        # A span still open (the caller snapshots inside it) counts up to now.
        for name, starts in list(self._open.items()):
            for start in list(starts):
                timed.append((name, (start - self.t0) * 1000.0, total))
        own, covered = exclusive_ms(timed, total)
        spans = {name: 0.0 for name in STAGE_NAMES if name != "total"}
        for name, ms in own.items():
            spans[name] = round(ms, 3)
        spans[UNATTRIBUTED] = round(max(0.0, total - covered), 3)
        spans["total"] = round(total, 3)
        recorded = recorded_model_calls()
        calls = recorded if recorded else len(self.prompts)
        return {
            "spans_ms": spans,
            "intervals_ms": [
                {"stage": name, "start_ms": round(start, 3), "end_ms": round(end, 3)}
                for name, start, end in self._intervals
            ],
            "insights_generate_legs_ms": [round(ms, 3) for ms in self.legs_ms],
            "model_calls": calls,
            "abandoned": list(self.abandoned),
            "prompts": list(self.prompts),
            "skipped": list(self.skipped),
        }


_clock: ContextVar[AskClock | None] = ContextVar("dms_ask_clock", default=None)


def current_clock() -> AskClock | None:
    return _clock.get()


def note_deadline(deadline: float) -> None:
    """Remember the ask's monotonic deadline. Does not change a request by itself."""
    clock = _clock.get()
    if clock is not None:
        clock.deadline = deadline


def deadline_already_passed() -> bool:
    """True only when the cancel cut is on and this ask is past its deadline.

    ``DMS_DEADLINE_ADAPTIVE`` does not treat the clock as a stop.
    """
    if deadline_adaptive_enabled() or not ask_lean_cancel():
        return False
    clock = _clock.get()
    if clock is None or clock.deadline is None:
        return False
    return time.monotonic() >= clock.deadline


def http_timeout(timeout: float) -> float:
    """HTTP timeout. The cancel cut caps it at the time left on the ask.

    ``DMS_DEADLINE_ADAPTIVE`` leaves the caller timeout alone.
    """
    if deadline_adaptive_enabled() or not ask_lean_cancel():
        return timeout
    clock = _clock.get()
    if clock is None or clock.deadline is None:
        return timeout
    left = clock.deadline - time.monotonic()
    if left <= 0:
        return 0.05
    return min(timeout, left)


# STUDIO-FIX-C. Off unless the digit 1. The reserve is the existing suggestion
# call (CortexClient.complete uses min(2s, client timeout)), not a row cap.
ASKBACK_ENV = "DMS_DEADLINE_ASKBACK"
ASKBACK_RESERVE_S = 2.0


def deadline_askback_enabled() -> bool:
    """True only when ``DMS_DEADLINE_ASKBACK`` is the digit 1. Unset is off."""
    return os.environ.get(ASKBACK_ENV, "0").strip() == "1"


# BIRD-SERVING-DEADLINE-01. Off unless the digit 1. On, a fixed reserve does
# not end the ask. The client cancels. A progressing ladder keeps going.
ADAPTIVE_ENV = "DMS_DEADLINE_ADAPTIVE"
_PROGRESS_KINDS = frozenset({"sql", "gate"})


def deadline_adaptive_enabled() -> bool:
    """True only when ``DMS_DEADLINE_ADAPTIVE`` is the digit 1. Unset is off."""
    return os.environ.get(ADAPTIVE_ENV, "0").strip() == "1"


def generate_budget_left_s() -> float | None:
    """Seconds left for a generate or retry leg, or None when the flag is off.

    None means the caller keeps today's timeout. Zero means do not start a
    leg: the remaining time is the ask-back reserve. A lake query does not
    read this. It still interrupts at the full deadline minus the deliver margin.
    ``DMS_DEADLINE_ADAPTIVE`` also returns None: that flag does not keep a reserve.
    """
    if deadline_adaptive_enabled() or not deadline_askback_enabled():
        return None
    clock = _clock.get()
    if clock is None or clock.deadline is None:
        return None
    return max(0.0, clock.deadline - time.monotonic() - ASKBACK_RESERVE_S)


# SCALE-01. Off unless the digit 1. On, a model leg stops 2s plus the lease
# reserve before the deadline. A suggestion call does not start once the
# deadline itself is gone, so the ask-back can still use that tail.
SCALE_BUDGET_ENV = "DMS_SCALE_BUDGET"


def scale_budget_enabled() -> bool:
    """True only when ``DMS_SCALE_BUDGET`` is the digit 1. Unset is off."""
    return os.environ.get(SCALE_BUDGET_ENV, "0").strip() == "1"


def scale_budget_left_s() -> float | None:
    """Seconds left on the ask deadline, or None when the flag is off.

    Zero means the deadline itself is spent. No clock, or a clock with no
    deadline, is None. ``DMS_DEADLINE_ADAPTIVE`` also returns None: that
    flag does not cut a leg on a fixed reserve. This raw remainder is what
    a suggestion call may still use. The model leg uses
    ``model_leg_budget_s``, which keeps the ask-back reserve and the
    serving-lease reserve.
    """
    if deadline_adaptive_enabled() or not scale_budget_enabled():
        return None
    clock = _clock.get()
    if clock is None or clock.deadline is None:
        return None
    return max(0.0, clock.deadline - time.monotonic())


def _lease_reserve_s() -> float:
    """Seconds the serving lease keeps after a slot is granted. Default 0.55.

    Same env as ``lake_registry.serving_lease_reserve_s``. This package
    does not import the executor.
    """
    raw = os.environ.get("DMS_LAKE_SERVING_LEASE_RESERVE_S", "").strip()
    if not raw:
        return 0.55
    try:
        value = float(raw)
    except ValueError:
        return 0.55
    if value != value or value < 0:  # NaN, or a negative reserve
        return 0.55
    return value


def model_leg_budget_s() -> float | None:
    """Seconds a model leg may still run. None keeps the caller timeout.

    ``DMS_SCALE_BUDGET`` contributes the time left minus the ask-back
    reserve (2s) and the serving-lease reserve (0.55s). A leg that started
    inside that tail would return ``serving_deadline_reserve`` or eat the
    ask-back. ``DMS_DEADLINE_ASKBACK`` contributes that time minus its own
    2s reserve. Both on: the leg gets the smaller one. Neither on: None.
    """
    parts: list[float] = []
    scale = scale_budget_left_s()
    if scale is not None:
        parts.append(max(0.0, scale - ASKBACK_RESERVE_S - _lease_reserve_s()))
    askback = generate_budget_left_s()
    if askback is not None:
        parts.append(askback)
    if not parts:
        return None
    return min(parts)


def askback_window_open() -> bool:
    """True when the flag is on and only the reserved ask-back time remains.

    Past the full deadline this is false: the named deadline abstain stands.
    ``DMS_DEADLINE_ADAPTIVE`` does not open this window.
    """
    if deadline_adaptive_enabled() or not deadline_askback_enabled():
        return False
    clock = _clock.get()
    if clock is None or clock.deadline is None:
        return False
    now = time.monotonic()
    if now >= clock.deadline:
        return False
    return (clock.deadline - now) <= ASKBACK_RESERVE_S


def ensure_clock() -> Token[AskClock | None] | None:
    """Bind a clock when this turn does not already have one.

    The owner is the caller that receives a token. A nested ask keeps the
    outer clock and gets ``None``.
    """
    if _clock.get() is not None:
        return None
    return _clock.set(AskClock())


def release_clock(token: Token[AskClock | None] | None) -> None:
    if token is None:
        return
    give_up("ask_returned")
    _clock.reset(token)


_published_lock = threading.Lock()
_published: dict[str, Any] | None = None


def attach_timings(env: dict[str, Any] | None) -> dict[str, Any] | None:
    """Publish the snapshot. Write it on the envelope only when asked.

    Flag off leaves the envelope untouched. ``grade52 --armed`` reads
    ``take_published_timings`` from this process.
    """
    clock = _clock.get()
    if clock is None:
        return env
    snap = clock.snapshot()
    global _published
    with _published_lock:
        _published = snap
    if ask_timings_enabled() and isinstance(env, dict):
        env["timings"] = snap
    if deadline_adaptive_enabled() and isinstance(env, dict):
        env["stage_ms"] = _stage_ms(snap)
        if clock.rate_limit_retries:
            env["rate_limit_retries"] = clock.rate_limit_retries
    return env


def take_published_timings() -> dict[str, Any] | None:
    """The latest snapshot, then clear it. None when this ask published nothing."""
    global _published
    with _published_lock:
        snap = _published
        _published = None
        return snap


@contextmanager
def span(name: str) -> Iterator[None]:
    clock = _clock.get()
    if clock is None:
        yield
        return
    clock.begin(name)
    try:
        yield
    finally:
        clock.end(name)


def note_skipped(stage: str) -> None:
    clock = _clock.get()
    if clock is not None:
        clock.note_skipped(stage)


def note_progress(kind: str) -> None:
    """A ladder step produced a SQL candidate (``sql``) or a gate result (``gate``).

    Flag off returns before any stream call, so prompt bytes stay put.
    """
    if not deadline_adaptive_enabled() or kind not in _PROGRESS_KINDS:
        return
    clock = _clock.get()
    if clock is not None:
        clock.progress.append(kind)
    from dms_core.ask_stream import note_stage

    note_stage("generate" if kind == "sql" else "validate", "done")


def note_rate_limit_retry() -> None:
    """One HTTP 429 was backed off. The transport body is not stored."""
    if not deadline_adaptive_enabled():
        return
    clock = _clock.get()
    if clock is not None:
        clock.rate_limit_retries += 1


def _stage_ms(snap: Mapping[str, Any]) -> dict[str, float]:
    """Per-stage milliseconds from a clock snapshot. ``total`` is the ask."""
    spans = snap.get("spans_ms")
    if not isinstance(spans, Mapping):
        return {"total": 0.0}
    out: dict[str, float] = {}
    for name, ms in spans.items():
        if name == "total":
            continue
        try:
            value = float(ms)
        except (TypeError, ValueError):
            continue
        out[str(name)] = round(max(0.0, value), 3)
    try:
        total = float(spans.get("total", 0.0))
    except (TypeError, ValueError):
        total = 0.0
    out["total"] = round(max(0.0, total), 3)
    return out


def note_generate_leg(ms: float) -> None:
    clock = _clock.get()
    if clock is not None:
        clock.note_leg(ms)


def note_prompt_text(leg: str, text: str) -> None:
    clock = _clock.get()
    if clock is None:
        return
    clock.note_prompt(leg, len(text))


def note_prompt_body(leg: str, body: Mapping[str, Any]) -> None:
    if _clock.get() is None:
        return
    try:
        raw = json.dumps(body, default=str, sort_keys=True)
    except TypeError:
        raw = ""
    note_prompt_text(leg, raw)


def note_prompt_ctx(ctx: Mapping[str, Any] | None) -> None:
    """Prompt size for a compute callable that never reached HTTP.

    Counts the catalog text. Does not keep the text.
    """
    if not isinstance(ctx, Mapping):
        note_prompt_text("insights_generate", "")
        return
    parts: list[str] = []
    counted = (
        "schema_context",
        "governed_definitions",
        "vq_examples",
        "sql_vote_prompt",
        "space_knowledge",
        "skill_context",
    )
    hidden = counted + ("sql_vote_system", "sql_vote_messages", "floor_cache")
    for key in counted:
        raw = ctx.get(key)
        if isinstance(raw, str):
            parts.append(raw)
    rest = {key: value for key, value in ctx.items() if key not in hidden}
    try:
        parts.append(json.dumps(rest, default=str, sort_keys=True))
    except TypeError:
        pass
    note_prompt_text("insights_generate", "\n".join(parts))


def register_inflight(
    client: Any, base_url: str, headers: Mapping[str, str] | None
) -> None:
    clock = _clock.get()
    if clock is None:
        return
    copied = dict(headers) if headers else None
    clock.inflight.append(_Inflight(client=client, base_url=base_url, headers=copied))


def unregister_inflight(client: Any) -> None:
    clock = _clock.get()
    if clock is None:
        return
    clock.inflight = [item for item in clock.inflight if item.client is not client]


def give_up(reason: str) -> None:
    """Close clients still open for this ask.

    The cancel POST runs when the cancel cut is on, or when
    ``DMS_SCALE_BUDGET`` is the digit 1. An empty in-flight list on
    ``ask_returned`` records nothing: the ask ended cleanly. A timeout
    always records an abandoned call.
    """
    clock = _clock.get()
    items = list(clock.inflight) if clock is not None else []
    if clock is not None:
        clock.inflight = []
    if not items and reason == "ask_returned":
        return
    if clock is not None:
        clock.note_abandoned("insights_generate", reason)
    if not ask_lean_cancel() and not scale_budget_enabled():
        return
    for item in items:
        try:
            item.client.close()
        except Exception:  # noqa: BLE001 - close is best-effort
            pass
        _post_cancel(item.base_url, item.headers, reason)


def _post_cancel(base_url: str, headers: dict[str, str] | None, reason: str) -> None:
    """Best-effort. The contract has no cancel route; 404 is success-shaped."""
    import httpx

    root = str(base_url or "").rstrip("/")
    if not root:
        return
    body = {"reason": reason}
    for _ in range(3):
        try:
            with httpx.Client(timeout=1.0) as http:
                http.post(f"{root}{CANCEL_PATH}", json=body, headers=headers)
            return
        except Exception:  # noqa: BLE001 - companion route may be absent
            time.sleep(0.05)


@contextmanager
def model_slot(*, voting: bool = False) -> Iterator[None]:
    """One model POST at a time for this ask, unless voting is on.

    Flag off yields immediately, including when no clock is bound.
    """
    if voting or not ask_lean_single():
        yield
        return
    clock = _clock.get()
    if clock is None:
        yield
        return
    clock.acquire_model()
    try:
        yield
    finally:
        clock.release_model()
