"""INTENT-SEES-DATA-01 (F-TBD-145): the intent verdict reads the lake, not the wall clock.

Found by the real-inference proof run 2026-12-04 (PROVIDER: claude-cli, DMS_AI_INTENT=1).
The live Executor is built without ``warehouse_path`` (wiring.py), so ``loop_answer``
bound no lake and the intent call read ``schema: []``. With no data in view the model
judged "has this period happened" by today's date: on 2026-12-04, "forecast our
shipment cost for August 2026" (U089) was ``history``, and the past-month average was
served as a forecast under a green badge.

Now the loop reads the lake the ask runs on (``ask_lake``, as the AI floor does), and
the intent call carries the granted schema plus ``latest_dates``: the newest value of
each date column. The prompt says a period is judged against those dates, never today,
and that a numeric date is read day first.

The model is SIMULATED (rung 2): it answers ``forecast`` only when the call shows it the
transactions ending before August 2026, and ``history`` when it is shown no dates, which
is what the real model did in the proof run. The rung-3 check of the real prompt is on
the PR. Asserted on the POST /v1/chat/ask envelope (rules 10, 10a) and on what the call
was sent.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from cortex_client.models import AskRequest, AskResponse, LedgerAppendRequest, LedgerAppendResponse
from cortex_contract.execution import QueryResult
from dms_executor import loop_call
from dms_executor.ask_intent import INTENT_ENV, SCHEMA_NAME, reset_intent_cache
from dms_executor.envelope import assert_envelope_valid

_SPACE = "cccccccc-cccc-cccc-cccc-cccccccccccc"  # Finance: transactions is granted
_QUESTION = "forecast our total transaction amount for August 2026"
_HISTORY_SQL = "SELECT ROUND(AVG(amount), 2) AS forecast_amount FROM transactions"


class _Model:
    """SIMULATED OpenVault for the loop calls. Records every body it is sent."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, body: dict[str, Any]) -> dict[str, Any]:
        self.bodies.append(body)
        if body.get("schema") != SCHEMA_NAME:
            raise RuntimeError("only the intent call is planted")
        user = json.loads(body["messages"][1]["content"])
        ends = [
            d["latest"] for d in user.get("latest_dates") or []
            if d.get("table") == "transactions"
        ]
        ahead = bool(ends) and max(ends) < "2026-08-01"
        verdict = {
            "kind": "forecast" if ahead else "history",
            "measure": "total transaction amount",
            "grain": "month",
            "horizon": "August 2026" if ahead else None,
            "tables": ["transactions"],
            "history_question": "total transaction amount for July 2026" if ahead else None,
            "why": "simulated",
        }
        return {"choices": [{"message": {"content": json.dumps(verdict)}}]}

    def intent_user(self) -> dict[str, Any]:
        sent = [b for b in self.bodies if b.get("schema") == SCHEMA_NAME]
        assert len(sent) == 1, self.bodies
        return dict(json.loads(sent[0]["messages"][1]["content"]))


class _Cortex:
    def __init__(self) -> None:
        self.submits: list[str] = []

    def compute_insights(self, question: str, **_kwargs: Any) -> dict[str, Any]:
        _ = question
        return {"query_sql": _HISTORY_SQL, "served_provider": "stub", "served_model": "stub"}

    def submit(self, req: Any) -> QueryResult:
        body = getattr(req, "body", None)
        sql = str(body.get("sql") or "") if isinstance(body, dict) else ""
        self.submits.append(sql)
        return QueryResult(
            ok=True,
            status="ok",
            run_id="run_intent_data",
            output={"rows": [{"forecast_amount": 1234.56}]},
        )

    def ledger_append(self, req: LedgerAppendRequest) -> LedgerAppendResponse:
        _ = req
        return LedgerAppendResponse(entry_id="led_ok", hash="hash_ok")

    def ask(self, req: AskRequest) -> AskResponse:
        _ = req
        return AskResponse(
            answer="no", badge="abstain", sql_used=None, rows=[], audit_id="aud", route="abstain"
        )


def _ask(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, Any], _Model]:
    import dms_api.app as app_mod
    from dms_api import settings as settings_mod
    from dms_executor import Executor
    from dms_executor.demo_warehouse import ensure_demo_warehouse
    from fastapi.testclient import TestClient
    from test_ai_floor_01 import _minter

    db = ensure_demo_warehouse(tmp_path / "intent_data.duckdb")
    monkeypatch.setenv(INTENT_ENV, "1")
    monkeypatch.setenv("DMS_ASK_MODE", "live")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(db))
    monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(db))
    for off in ("DMS_AI_FLOOR", "DMS_AI_FLOOR_DIRECT", "DATABASE_URL", "DMS_RULES_OFF"):
        monkeypatch.delenv(off, raising=False)
    model = _Model()
    monkeypatch.setattr(loop_call, "default_transport", model)
    reset_intent_cache()
    settings_mod.get_settings.cache_clear()

    @asynccontextmanager
    async def _quiet(_app: Any):
        yield

    monkeypatch.setattr(app_mod, "lifespan", _quiet)
    app = app_mod.create_app()
    cortex = _Cortex()
    app.state.cortex = cortex
    # The live wiring: no warehouse_path (dms_api/wiring.py).
    app.state.ask_service = Executor(cortex=cortex, minter=_minter())  # type: ignore[arg-type]
    try:
        resp = TestClient(app).post(
            "/v1/chat/ask",
            json={"question": _QUESTION, "space_id": _SPACE, "session_id": "ses_intent_data"},
        )
    finally:
        settings_mod.get_settings.cache_clear()
        reset_intent_cache()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, dict)
    assert_envelope_valid(body)
    return body, model


def test_a_month_after_the_data_ends_is_a_forecast_not_a_served_average(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red on main: the call saw no schema and no dates, so the verdict was history.

    In this harness main then abstains for another cause ("could not check the
    query"); on the proof-run lake the same verdict served the average (U089).
    """
    body, model = _ask(tmp_path, monkeypatch)
    assert body["abstained"] is True, body["text"]
    assert body["badge"] == "ABSTAIN"
    assert body["values"] == []
    assert body["rows"] == []
    assert body["sql_used"] is None
    assert "1234.56" not in body["text"]
    assert "Forecasting is not switched on here" in body["text"], body["text"]
    assert "August 2026" in body["text"], body["text"]

    # What the call was sent: the granted schema and where the data ends.
    sent = model.intent_user()
    assert {t["table"] for t in sent["schema"]} >= {"transactions"}, sent["schema"]
    assert {"table": "transactions", "column": "ts", "latest": "2026-07-25"} in sent[
        "latest_dates"
    ], sent.get("latest_dates")


def test_the_prompt_judges_periods_by_the_data_and_reads_dates_day_first() -> None:
    from dms_executor.ask_intent import _SYSTEM

    assert "latest_dates" in _SYSTEM
    assert "never against today's date" in _SYSTEM
    assert "12/6/2026 is 12 June 2026" in _SYSTEM


def test_latest_dates_names_only_date_columns_of_the_schema(tmp_path: Path) -> None:
    from dms_executor.ask_intent import latest_dates
    from dms_executor.demo_warehouse import DEMO_TABLES, ensure_demo_warehouse

    db = ensure_demo_warehouse(tmp_path / "dates.duckdb")
    schema = loop_call.granted_schema(db, ["transactions", "inventory"])
    got = latest_dates(db, schema)
    assert {(d["table"], d["column"]) for d in got} == {
        ("transactions", "ts"),
        ("inventory", "expiry_date"),
    }
    assert all(len(d["latest"]) == 10 for d in got)
    assert latest_dates(None, schema) == []
    assert latest_dates(db, []) == []
    assert "suppliers" in DEMO_TABLES  # not granted here, so not read
