"""FORECAST-INTENT-01 (dms#639). A model intent verdict replaces the forecast word rules.

The verdict comes from a fake OpenVault transport. Every answer-path assertion
is on the rendered text and the rows of the envelope (CLAUDE.md rules 10, 10a).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cortex_client.models import AskRequest, AskResponse, LedgerAppendRequest, LedgerAppendResponse
from cortex_contract.execution import Manifest, QueryResult
from dms_executor import Executor
from dms_executor.ask_intent import (
    INTENT_ENV,
    cached_forward,
    intent_ai_enabled,
    intent_for,
    reset_intent_cache,
)
from dms_executor.ask_loop import FORECAST_OFF_CODE, INTENT_UNGRANTED_CODE
from dms_executor.envelope import assert_envelope_valid
from dms_executor.loop_call import bind_loop_transport, reset_loop_transport
from dms_executor.manifest import ManifestMinter, SessionAcl

ROOT = Path(__file__).resolve().parents[1]
ARRIVAL_Q = "Shipments per expected arrival month"
OUTBOUND_Q = "What will outbound be next quarter"
HISTORY_SQL = "SELECT status, COUNT(*) AS shipments FROM shipments GROUP BY status ORDER BY status"


def _verdict(kind: str, **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "kind": kind,
        "measure": "shipments",
        "grain": "month",
        "horizon": None,
        "tables": ["shipments"],
        "history_question": None,
        "why": "fixture",
    }
    base.update(extra)
    return base


class _OV:
    """Fake OpenVault. Records each body and answers by schema name."""

    def __init__(self, reply: Any) -> None:
        self.reply = reply
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, body: dict[str, Any]) -> Any:
        self.bodies.append(body)
        if isinstance(self.reply, Exception):
            raise self.reply
        content = self.reply if isinstance(self.reply, str) else json.dumps(self.reply)
        return {"choices": [{"message": {"content": content}}]}


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    reset_intent_cache()
    yield
    reset_intent_cache()


def _bind(ov: _OV) -> Any:
    return bind_loop_transport(ov)


class _Cortex:
    def __init__(self) -> None:
        self.insights: list[str] = []
        self.submits: list[str] = []

    def compute_insights(self, question: str, **_kwargs: Any) -> dict[str, Any]:
        self.insights.append(question)
        return {"query_sql": HISTORY_SQL, "served_provider": "stub", "served_model": "stub"}

    def submit(self, req: Any) -> QueryResult:
        body = getattr(req, "body", None)
        sql = str(body.get("sql") or "") if isinstance(body, dict) else ""
        self.submits.append(sql)
        return QueryResult(
            ok=True,
            status="ok",
            run_id="run_intent",
            output={"rows": [{"status": "delivered", "shipments": 7}]},
        )

    def ledger_append(self, req: LedgerAppendRequest) -> LedgerAppendResponse:
        _ = req
        return LedgerAppendResponse(entry_id="led_ok", hash="hash_ok")

    def ask(self, req: AskRequest) -> AskResponse:
        _ = req
        return AskResponse(
            answer="no", badge="abstain", sql_used=None, rows=[], audit_id="aud", route="abstain"
        )


def _minter() -> ManifestMinter:
    minter = ManifestMinter()

    def _mint(acl: SessionAcl) -> Manifest:
        return Manifest(
            session_id=acl.session_id,
            org_id=acl.org_id,
            space_id=acl.space_id,
            pool_id=acl.pool_id,
            issuer_key_id="test-kid",
            allowed_paths=list(acl.allowed_paths),
            row_predicates=dict(acl.row_predicates),
            issued_at="2026-07-30T00:00:00+00:00",
            expires_at="2026-07-30T01:00:00+00:00",
            signature="dGVzdA",
        )

    minter.mint_manifest = _mint  # type: ignore[method-assign]
    minter.fetch_intermediate = lambda: None  # type: ignore[method-assign]
    minter.close = lambda: None  # type: ignore[method-assign]
    minter.invalidate = lambda *_a, **_k: None  # type: ignore[method-assign]
    return minter


def _executor(tmp_path: Path, cortex: _Cortex) -> Executor:
    from dms_executor.demo_warehouse import ensure_demo_warehouse

    db = tmp_path / "intent.duckdb"
    ensure_demo_warehouse(db)
    return Executor(cortex=cortex, minter=_minter(), warehouse_path=db)  # type: ignore[arg-type]


def _live(tmp_path: Path, question: str, cortex: _Cortex | None = None) -> dict[str, Any]:
    exe = _executor(tmp_path, cortex or _Cortex())
    try:
        return exe.live_ask(question, session_id="ses_intent", ask_path="generative")
    finally:
        exe.close()


# --- flag -------------------------------------------------------------------


@pytest.mark.parametrize("raw", [None, "", "0", "true", "yes", "on", " 2"])
def test_flag_accepts_only_the_digit_one(monkeypatch: pytest.MonkeyPatch, raw: str | None) -> None:
    if raw is None:
        monkeypatch.delenv(INTENT_ENV, raising=False)
    else:
        monkeypatch.setenv(INTENT_ENV, raw)
    assert intent_ai_enabled() is False
    monkeypatch.setenv(INTENT_ENV, "1")
    assert intent_ai_enabled() is True


def test_flag_off_sends_nothing_and_keeps_the_word_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dms_executor.demo_ask import _is_predictive

    monkeypatch.delenv(INTENT_ENV, raising=False)
    monkeypatch.delenv("DMS_RULES_OFF", raising=False)
    ov = _OV(_verdict("history"))
    token = _bind(ov)
    try:
        assert intent_for(ARRIVAL_Q) is None
        # Today's regex still reads "expected" as a forecast with the flag off.
        assert _is_predictive(ARRIVAL_Q) is True
    finally:
        reset_loop_transport(token)
    assert ov.bodies == []


# --- the verdict decides, not the words --------------------------------------


def test_history_verdict_reads_expected_arrival_month_as_history(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor import demo_ask
    from dms_executor.demo_warehouse import ensure_demo_warehouse

    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(ensure_demo_warehouse(tmp_path / "demo.duckdb")))
    monkeypatch.setenv(INTENT_ENV, "1")
    monkeypatch.delenv("DMS_RULES_OFF", raising=False)

    class _Boom:
        def search(self, *_a: Any, **_k: Any) -> Any:
            raise AssertionError("the predictive regex ran with a verdict in hand")

    monkeypatch.setattr(demo_ask, "_PREDICTIVE", _Boom())
    ov = _OV(_verdict("history"))
    token = _bind(ov)
    try:
        assert demo_ask._is_predictive(ARRIVAL_Q) is False
    finally:
        reset_loop_transport(token)
    assert len(ov.bodies) == 1
    body = ov.bodies[0]
    assert body["role"] == "reason"
    assert body["schema"] == "AskIntentVerdict"
    sent = json.loads(body["messages"][1]["content"])
    assert sent["question"] == ARRIVAL_Q
    # The model sees the granted tables' column names, never a cell.
    assert any(item["table"] == "shipments" for item in sent["schema"])
    assert "model" not in json.dumps(body).replace("model_json", "")


def test_forecast_verdict_is_forward_and_cached_for_the_envelope_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dms_executor import envelope

    monkeypatch.setenv(INTENT_ENV, "1")
    ov = _OV(_verdict("forecast", measure="outbound", horizon="next quarter"))
    token = _bind(ov)
    try:
        verdict = intent_for(OUTBOUND_Q)
    finally:
        reset_loop_transport(token)
    assert verdict is not None and verdict["kind"] == "forecast"
    assert cached_forward(OUTBOUND_Q) is True
    assert cached_forward("some other question") is None

    class _Boom:
        def search(self, *_a: Any, **_k: Any) -> Any:
            raise AssertionError("the forecast regex ran with a verdict in hand")

    monkeypatch.setattr(envelope, "_FORECAST_ASK", _Boom())
    assert envelope._forecast_history_pad(OUTBOUND_Q, HISTORY_SQL) is True
    assert len(ov.bodies) == 1, "the envelope check must reuse the turn's verdict"


@pytest.mark.parametrize(
    "reply",
    [
        RuntimeError("network down"),
        "not json at all",
        json.dumps({"kind": "prophecy"}),
        json.dumps({"measure": "no kind"}),
    ],
)
def test_a_failed_verdict_falls_through_to_the_word_rule(
    monkeypatch: pytest.MonkeyPatch, reply: Any
) -> None:
    from dms_executor.demo_ask import _is_predictive

    monkeypatch.setenv(INTENT_ENV, "1")
    monkeypatch.delenv("DMS_RULES_OFF", raising=False)
    token = _bind(_OV(reply))
    try:
        assert intent_for(OUTBOUND_Q) is None
        assert _is_predictive(OUTBOUND_Q) is True
        assert _is_predictive("What was total revenue last month?") is False
    finally:
        reset_loop_transport(token)


# --- the ask path ------------------------------------------------------------


def test_forecast_verdict_gets_the_honest_reply_and_no_figure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INTENT_ENV, "1")
    closest = "What was outbound quantity per quarter over the last two years?"
    ov = _OV(
        _verdict(
            "forecast",
            measure="outbound",
            horizon="next quarter",
            tables=["transactions"],
            history_question=closest,
        )
    )
    cortex = _Cortex()
    token = _bind(ov)
    try:
        env = _live(tmp_path, OUTBOUND_Q, cortex)
    finally:
        reset_loop_transport(token)
    assert_envelope_valid(env)
    assert env["badge"] == "ABSTAIN"
    assert env["abstained"] is True
    assert env["reason_code"] == FORECAST_OFF_CODE
    assert env["text"].startswith("You asked for a forecast of outbound for next quarter.")
    assert "won't turn past figures into a future one" in env["text"]
    assert closest in env["text"]
    assert env["rows"] == []
    assert env["values"] == []
    assert env["reconfirm"]["suggested_question"] == closest
    assert env["intent_v1"]["kind"] == "forecast"
    # No SQL was planned or run for the forecast.
    assert cortex.insights == []
    assert cortex.submits == []


def test_verdict_naming_an_ungranted_table_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INTENT_ENV, "1")
    ov = _OV(_verdict("history", tables=["payroll"]))
    cortex = _Cortex()
    token = _bind(ov)
    try:
        env = _live(tmp_path, "Total payroll per month", cortex)
    finally:
        reset_loop_transport(token)
    assert_envelope_valid(env)
    assert env["abstained"] is True
    assert env["reason_code"] == INTENT_UNGRANTED_CODE
    assert env["text"] == (
        "I can't answer that here: it needs payroll, which this Space is not granted."
    )
    assert env["rows"] == []
    assert cortex.insights == []
    assert cortex.submits == []


def test_history_verdict_continues_to_the_ai_sql_path_and_serves_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INTENT_ENV, "1")
    ov = _OV(_verdict("history"))
    cortex = _Cortex()
    token = _bind(ov)
    try:
        env = _live(tmp_path, ARRIVAL_Q, cortex)
    finally:
        reset_loop_transport(token)
    assert_envelope_valid(env)
    assert env.get("reason_code") not in {FORECAST_OFF_CODE, INTENT_UNGRANTED_CODE}
    assert "predictive" not in " ".join(env.get("assumptions") or [])
    assert "forecast" not in str(env.get("text") or "").lower()
    assert cortex.insights, "a history verdict must reach the AI SQL path"
    assert env["rows"] == [{"status": "delivered", "shipments": 7}]
    assert "7" in str(env.get("text") or "")
    assert env["intent_v1"]["kind"] == "history"
    assert len(ov.bodies) == 1


def test_flag_off_live_ask_never_calls_the_gate_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(INTENT_ENV, raising=False)
    ov = _OV(_verdict("forecast"))
    token = _bind(ov)
    try:
        env = _live(tmp_path, OUTBOUND_Q)
    finally:
        reset_loop_transport(token)
    assert_envelope_valid(env)
    assert ov.bodies == []
    assert "intent_v1" not in env
    assert env.get("reason_code") != FORECAST_OFF_CODE


def test_chat_ask_route_renders_the_forecast_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_ASK_MODE", "live")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.setenv(INTENT_ENV, "1")
    get_settings.cache_clear()
    ov = _OV(_verdict("what_if", measure="revenue", horizon="if prices rise 5%"))
    token = _bind(ov)
    try:
        app = create_app()
        app.state.ask_service = _executor(tmp_path, _Cortex())
        app.state.cortex = app.state.ask_service._cortex
        client = TestClient(app)
        resp = client.post(
            "/v1/chat/ask",
            json={"question": "What happens to revenue if prices rise 5%?", "session_id": "ses_i"},
        )
    finally:
        reset_loop_transport(token)
        get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert_envelope_valid(body)
    assert body["abstained"] is True
    assert body["rows"] == []
    assert body["text"].startswith("You asked for a what-if of revenue for if prices rise 5%.")


def test_no_new_word_rule_site() -> None:
    import importlib
    import sys

    path = str(ROOT / "scripts" / "verify")
    if path not in sys.path:
        sys.path.insert(0, path)
    inv = importlib.import_module("rule_inventory")
    for name in ("ask_intent.py", "ask_loop.py", "loop_call.py"):
        sites = inv.scan_file(
            ROOT / "packages" / "executor" / "dms_executor" / name,
            rel=f"packages/executor/dms_executor/{name}",
        )
        assert sites == [], [site.display() for site in sites]
