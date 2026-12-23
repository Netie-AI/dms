"""DMS-OV-WAIT-01 (dms#692), the Cortex leg: the main ask survives a busy model.

``tests/test_ov_wait_01.py`` covers every call DMS makes to OpenVault itself.
The main ask reaches the model through Cortex ``POST /v1/insights``. When that
answer is busy (429, or a parked 503 that names a wait), the ask must wait
only when ``Retry-After`` fits its own deadline, retry at most twice, and
otherwise abstain with "busy, retry in N s". It must not call the busy answer
an AI error, must not show an internal code, and must not send more model
calls (ontology GET, ranked retry, ladder retry, contract ask) while busy.

The wire is a fake ``httpx.Client`` behind the real ``compute_insights``.
Every answer-path assertion is on the envelope from ``POST /v1/chat/ask``.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from cortex_client import compute
from cortex_client.ask_clock import ensure_clock, note_deadline, release_clock
from cortex_client.compute import compute_insights, insights_fail_reason
from cortex_client.models import AskRequest, AskResponse, LedgerAppendRequest, LedgerAppendResponse
from cortex_contract.execution import QueryResult
from dms_core.ov_chat import busy_text
from dms_executor import Executor
from dms_executor.envelope import assert_envelope_valid
from test_served_attr_01 import minter  # noqa: F401 (fixture)

_BASE = "http://127.0.0.1:8010"
_KEY = "fake-steward-key-for-ov-wait-02"
_Q = "How many locations do we have?"
_SQL = "SELECT COUNT(*) AS location_count FROM locations"
_SQL_WIRE = {
    "phase": "generate",
    "generative": {"sql": _SQL, "ok": True, "stamp": {"impl": "stub-692"}},
}
_BUSY = {"error": {"type": "openvault_all_hops_busy", "message": "all hops busy"}}
#: Cortex's ModelRouteUnavailable body after OpenVault parked the call.
_PARKED = {
    "detail": {
        "refusal": "model_route_unavailable",
        "upstream_status": 429,
        "error_type": "openvault_all_hops_busy",
        "retry_after_s": 30,
    }
}
_INTERNAL = ("gap:", "insights_", "ov_busy", "GEN-01", "http_", "_error")


class _Http:
    """Fake ``httpx.Client`` for Cortex. Each POST answer is (status, body, headers)."""

    def __init__(self, answers: list[tuple[int, Any, dict[str, str]]]) -> None:
        self.answers = list(answers)
        self.calls: list[str] = []

    def __call__(self, *a: Any, **k: Any) -> _Http:
        return self

    def __enter__(self) -> _Http:
        return self

    def __exit__(self, *a: Any) -> None:
        return None

    def post(self, url: str, json: Any = None, headers: Any = None, timeout: Any = None) -> Any:
        self.calls.append("POST " + url)
        index = min(len([c for c in self.calls if c.startswith("POST")]), len(self.answers)) - 1
        status, body, hdr = self.answers[index]
        return httpx.Response(status, json=body, headers=hdr, request=httpx.Request("POST", url))

    def get(self, url: str, params: Any = None, headers: Any = None, timeout: Any = None) -> Any:
        self.calls.append("GET " + url)
        body = {"phase": "ontology", "ontology": {"metrics": []}}
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))


@dataclass
class _Cortex:
    """Contract fake. ``compute_insights`` runs the real client over ``_Http``."""

    fake: _Http
    asks: list[AskRequest] = field(default_factory=list)
    submits: list[Any] = field(default_factory=list)

    def compute_insights(self, question: str, **kwargs: Any) -> dict[str, Any] | None:
        with patch("cortex_client.compute.httpx.Client", self.fake):
            return compute_insights(
                _BASE,
                question=question,
                session_id=kwargs.get("session_id"),
                space_id=kwargs.get("space_id"),
                ontology=kwargs.get("ontology"),
                api_key=_KEY,
            )

    def submit(self, req: Any) -> QueryResult:
        self.submits.append(req)
        return QueryResult(
            ok=True, status="ok", run_id="run_wait_02", output={"rows": [{"location_count": 5}]}
        )

    def ledger_append(self, req: LedgerAppendRequest) -> LedgerAppendResponse:
        return LedgerAppendResponse(entry_id="led_wait_02", hash="hash_wait_02")

    def ask(self, req: AskRequest) -> AskResponse:
        self.asks.append(req)
        return AskResponse(
            answer="There are 5 locations.",
            badge="certified",
            sql_used="SELECT COUNT(*) AS location_count FROM locations",
            rows=[{"location_count": 5}],
            audit_id="aud_wait_02",
            route="sql",
        )


@pytest.fixture()
def naps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """A busy retry would really sleep. Record the wait instead."""
    slept: list[float] = []
    monkeypatch.setattr("cortex_client.compute.time.sleep", lambda s: slept.append(float(s)))
    return slept


def _chat_ask(cortex: _Cortex, mint: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from dms_api import settings as settings_mod
    from dms_api.app import create_app
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_ASK_MODE", "live")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.setenv("DMS_SERVING_DEADLINE_S", "24")
    monkeypatch.setenv("CORTEX_API_KEY", _KEY)
    settings_mod.get_settings.cache_clear()
    try:
        app = create_app()
        app.state.ask_service = Executor(cortex=cortex, minter=mint)  # type: ignore[arg-type]
        app.state.cortex = cortex
        res = TestClient(app).post("/v1/chat/ask", json={"question": _Q, "session_id": "ses_w2"})
    finally:
        settings_mod.get_settings.cache_clear()
    assert res.status_code == 200, res.text
    body = res.json()
    assert isinstance(body, dict)
    return body


def _assert_busy_abstain(body: dict[str, Any], seconds: int | None) -> None:
    assert_envelope_valid(body)
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["values"] == []
    assert body["rows"] == []
    assert body["sql_used"] is None
    assert body["text"] == busy_text(seconds)
    for code in _INTERNAL:
        assert code not in body["text"], body["text"]
    blob = json.dumps(body)
    assert "insights_ai_error" not in blob
    assert "ov_unreachable" not in blob
    want = "ov_busy" if seconds is None else f"ov_busy:{seconds}"
    assert any(want in str(item) for item in body.get("assumptions") or []), body.get("assumptions")


# ------------------------------------------------------------------ the ask
def test_ask_with_24s_left_and_retry_after_30_abstains_busy_with_no_retry(
    minter: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    naps: list[float],
) -> None:
    fake = _Http([(429, _BUSY, {"Retry-After": "30"})])
    cortex = _Cortex(fake=fake)
    started = time.monotonic()
    body = _chat_ask(cortex, minter, monkeypatch)
    assert time.monotonic() - started < 24.0
    _assert_busy_abstain(body, 30)
    # One model call. No wait, no ontology GET, no contract ask, no submit.
    assert fake.calls == [f"POST {_BASE}/v1/insights"]
    assert naps == []
    assert cortex.asks == []
    assert cortex.submits == []


def test_parked_503_with_retry_after_is_busy_not_an_ai_error(
    minter: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    naps: list[float],
) -> None:
    fake = _Http([(503, _PARKED, {"Retry-After": "30"})])
    cortex = _Cortex(fake=fake)
    body = _chat_ask(cortex, minter, monkeypatch)
    _assert_busy_abstain(body, 30)
    assert fake.calls == [f"POST {_BASE}/v1/insights"]
    assert naps == []
    assert cortex.asks == []


def test_busy_type_without_a_wait_says_busy_and_does_not_retry(
    minter: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    naps: list[float],
) -> None:
    fake = _Http([(429, _BUSY, {})])
    cortex = _Cortex(fake=fake)
    body = _chat_ask(cortex, minter, monkeypatch)
    _assert_busy_abstain(body, None)
    assert fake.calls == [f"POST {_BASE}/v1/insights"]
    assert naps == []


def test_ask_with_retry_after_2_retries_once_then_serves(
    minter: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    naps: list[float],
) -> None:
    fake = _Http([(429, _BUSY, {"Retry-After": "2"}), (200, _SQL_WIRE, {})])
    cortex = _Cortex(fake=fake)
    body = _chat_ask(cortex, minter, monkeypatch)
    assert_envelope_valid(body)
    posts = [c for c in fake.calls if c.startswith("POST")]
    assert len(posts) == 2
    assert len(naps) == 1 and 2.0 <= naps[0] <= 2.4
    assert body["abstained"] is False, body["text"]
    assert body["rows"] == [{"location_count": 5}]
    assert "5" in body["text"]
    assert "busy" not in body["text"]
    # Served from the retried generate, not from the contract ask.
    assert cortex.asks == []
    sent = [getattr(r, "body", None) or {} for r in cortex.submits]
    assert {"sql": _SQL} in sent
    assert body["sql_used"] == _SQL


def test_busy_retries_at_most_twice_then_abstains(
    minter: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    naps: list[float],
) -> None:
    fake = _Http([(429, _BUSY, {"Retry-After": "1"})])
    cortex = _Cortex(fake=fake)
    body = _chat_ask(cortex, minter, monkeypatch)
    _assert_busy_abstain(body, 1)
    assert [c for c in fake.calls if c.startswith("POST")] == [f"POST {_BASE}/v1/insights"] * 3
    assert len(naps) == 2
    assert cortex.asks == []


def test_busy_adds_no_ladder_retry_while_failing(
    minter: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    naps: list[float],
) -> None:
    # With the extract loop on, an AI error earns one more compute. Busy must not.
    monkeypatch.setenv("DMS_CLOOP_B", "1")
    fake = _Http([(429, _BUSY, {"Retry-After": "30"})])
    cortex = _Cortex(fake=fake)
    body = _chat_ask(cortex, minter, monkeypatch)
    _assert_busy_abstain(body, 30)
    assert fake.calls == [f"POST {_BASE}/v1/insights"]
    assert cortex.asks == []


# ------------------------------------------------------------------ the client
def test_compute_insights_types_busy_with_its_seconds(naps: list[float]) -> None:
    fake = _Http([(429, _BUSY, {"Retry-After": "30"})])
    token = ensure_clock()
    note_deadline(time.monotonic() + 24.0)
    try:
        with patch("cortex_client.compute.httpx.Client", fake):
            got = compute_insights(_BASE, question=_Q, api_key=_KEY)
    finally:
        release_clock(token)
    assert isinstance(got, dict)
    assert insights_fail_reason(got) == "ov_busy:30"
    assert got.get("values") == []
    assert compute.insights_query_sql(got) is None
    assert naps == []


def test_no_deadline_means_no_busy_retry(naps: list[float]) -> None:
    # Nothing says the wait fits, so the busy answer is not sent again.
    fake = _Http([(429, _BUSY, {"Retry-After": "2"}), (200, _SQL_WIRE, {})])
    with patch("cortex_client.compute.httpx.Client", fake):
        got = compute_insights(_BASE, question=_Q, api_key=_KEY)
    assert isinstance(got, dict)
    assert insights_fail_reason(got) == "ov_busy:2"
    assert [c for c in fake.calls if c.startswith("POST")] == [f"POST {_BASE}/v1/insights"]
    assert naps == []
