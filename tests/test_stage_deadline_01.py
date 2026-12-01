"""STAGE-DEADLINE-01: the ask deadline, not a call count, stops model calls.

``DMS_STAGE_BUDGET=1`` with a live ask deadline (``DMS_SCALE_BUDGET=1``)
lifts ``insights_call_cap`` to its ceiling and stops a leg that has less
than ``STAGE_MIN_LEG_S`` left. Off, or with no deadline, nothing changes.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from cortex_client import compute
from cortex_client.ask_clock import ensure_clock, note_deadline, release_clock
from dms_executor.envelope import assert_envelope_valid
from dms_executor.reconfirm import complete_with_model
from test_served_attr_01 import (  # noqa: F401 (minter is a fixture)
    _SQL_WIRE,
    _STAMP,
    _chat_ask,
    _Cortex,
    _Http,
    minter,
)

_FLAGS = ("DMS_STAGE_BUDGET", "DMS_SCALE_BUDGET", "DMS_DEADLINE_ADAPTIVE", "DMS_DEADLINE_ASKBACK")


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*_FLAGS, "DMS_INSIGHTS_CALL_CAP"):
        monkeypatch.delenv(name, raising=False)


def _stage_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_STAGE_BUDGET", "1")
    monkeypatch.setenv("DMS_SCALE_BUDGET", "1")


@contextmanager
def _deadline(seconds: float) -> Iterator[None]:
    token = ensure_clock()
    note_deadline(time.monotonic() + seconds)
    try:
        yield
    finally:
        release_clock(token)


def test_flag_off_or_no_deadline_keeps_the_count_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    assert compute.insights_call_cap() == 2
    with _deadline(20):
        assert compute.insights_call_cap() == 2
    monkeypatch.setenv("DMS_STAGE_BUDGET", "1")
    with _deadline(20):  # no DMS_SCALE_BUDGET: no deadline to stop on
        assert compute.insights_call_cap() == 2
    monkeypatch.setenv("DMS_SCALE_BUDGET", "1")
    assert compute.insights_call_cap() == 2  # no clock
    monkeypatch.setenv("DMS_STAGE_BUDGET", "true")  # digit 1 only
    with _deadline(20):
        assert compute.insights_call_cap() == 2


def test_stage_budget_lifts_the_cap_to_its_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    _stage_on(monkeypatch)
    with _deadline(20):
        assert compute.stage_budget_active() is True
        assert compute.insights_call_cap() == compute.INSIGHTS_CALL_CAP_CEILING == 4
        # An explicit env mapping reads the count only.
        assert compute.insights_call_cap({}) == 2
    monkeypatch.setenv("DMS_DEADLINE_ADAPTIVE", "1")  # adaptive does not slice
    with _deadline(20):
        assert compute.insights_call_cap() == 2


def test_a_leg_never_starts_inside_the_minimum_slice(monkeypatch: pytest.MonkeyPatch) -> None:
    assert compute._leg_budget_spent(None) is False
    assert compute._leg_budget_spent(0.0) is True
    assert compute._leg_budget_spent(0.5) is False  # flag off: only zero stops
    _stage_on(monkeypatch)
    with _deadline(20):
        assert compute._leg_budget_spent(0.5) is True
        assert compute._leg_budget_spent(compute.STAGE_MIN_LEG_S) is False


@pytest.mark.parametrize("stage", [False, True])
def test_reconfirm_suggestion_is_not_starved_by_the_count(
    monkeypatch: pytest.MonkeyPatch, stage: bool
) -> None:
    # Two generate POSTs used the default cap. Off, the suggestion call is
    # skipped and the offer ships empty. On, the deadline still has room.
    if stage:
        _stage_on(monkeypatch)
    calls: list[str] = []

    class _Completer:
        def complete(self, prompt: str) -> dict[str, Any]:
            calls.append(prompt)
            return {"text": "Which locations hold cold-storage stock?"}

    compute.begin_answer_model_calls()
    with _deadline(20):
        compute.note_model_call()
        compute.note_model_call()
        got = complete_with_model(_Completer(), "suggest a question")
    if stage:
        assert got == "Which locations hold cold-storage stock?"
        assert calls == ["suggest a question"]
    else:
        assert got == ""
        assert calls == []


class _HttpT(_Http):
    """The served-attr fake, plus the per-request timeout DMS_SCALE_BUDGET sends."""

    def __init__(self, *a: Any, **k: Any) -> None:
        super().__init__(*a, **k)
        self.timeouts: list[float | None] = []

    def post(self, url: str, json: Any = None, headers: Any = None, timeout: Any = None) -> Any:
        self.timeouts.append(timeout)
        return super().post(url, json=json, headers=headers)

    def get(self, url: str, params: Any = None, headers: Any = None, timeout: Any = None) -> Any:
        return super().get(url, params=params, headers=headers)


@pytest.mark.parametrize("stage", [False, True])
def test_chat_ask_the_count_no_longer_stops_the_retry(
    minter: Any,  # noqa: F811 (the imported fixture)
    monkeypatch: pytest.MonkeyPatch,
    stage: bool,
) -> None:
    # One generate POST allowed by count. The first reading returns nothing
    # and the ranking names a metric, so the ask wants a ranked retry. Off,
    # the count stops it and the customer reads the call-cap gap. On, the
    # 24.55s ask deadline has room: the retry goes out, waiting for the time
    # left on the ask rather than a fixed 8s, and the cap is not the reason.
    monkeypatch.setenv("DMS_INSIGHTS_CALL_CAP", "1")
    monkeypatch.setenv("DMS_SCALE_BUDGET", "1")
    if stage:
        monkeypatch.setenv("DMS_STAGE_BUDGET", "1")
    first = {"phase": "generate", **_STAMP}
    fake = _HttpT([first, {**_SQL_WIRE}], ranking=["cq_cold_storage"])
    body = _chat_ask(_Cortex(fake=fake), minter, "List the cold storage locations", monkeypatch)
    assert_envelope_valid(body)
    posts = [c for c in fake.calls if c.startswith("POST")]
    # This fake's retry reply does not certify, so both arms abstain: the
    # assertion is which stop the customer is told about.
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["rows"] == []
    if stage:
        assert len(posts) == 2
        assert body["generate_legs"]["count"] == 2
        assert "insights_call_cap" not in body["text"]
        assert all(t is not None and t > 8.0 for t in fake.timeouts)
    else:
        assert len(posts) == 1
        assert body["generate_legs"]["count"] == 1
        assert "insights_call_cap:1" in body["text"]
