"""SCENARIO-PLAN-01 (dms#648). A typed plan of readings, scenarios and alternatives.

The plan comes from a fake OpenVault transport. Answer-path assertions are on
the rendered text and the rows of the envelope (CLAUDE.md rules 10, 10a).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from dms_executor.ask_intent import reset_intent_cache
from dms_executor.ask_loop import PLAN_UNGRANTED_CODE
from dms_executor.envelope import assert_envelope_valid
from dms_executor.loop_call import bind_loop_transport, reset_loop_transport
from dms_executor.scenario_plan import (
    PLAN_ASKBACK_CODE,
    PLAN_ENV,
    reset_plan,
    scenario_plan_enabled,
)
from test_forecast_intent_01 import _Cortex, _executor

ROOT = Path(__file__).resolve().parents[1]
STATUS_Q = "How many shipments are there by status?"
LATE_Q = "How many late shipments did we have?"
SERVED_ROWS = [{"status": "delivered", "shipments": 7}]


def _plan(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "readings": [
            {
                "text": "Count of shipments grouped by status",
                "measure": "shipment count",
                "filters": [],
                "grain": None,
                "why": "one clear reading",
            }
        ],
        "readings_differ": False,
        "intent": "history",
        "scenarios": [],
        "alternatives": [
            {
                "path": "ai_sql",
                "tools": ["sql"],
                "est_tokens": 1800,
                "est_usd": 0.01,
                "expected_confidence": 0.8,
            }
        ],
        "chosen": "ai_sql",
        "ask_back_if": None,
        "tables": ["shipments"],
    }
    base.update(extra)
    return base


TWO_READINGS = [
    {
        "text": "Shipments whose status is delayed",
        "measure": "shipment count",
        "filters": ["status = delayed"],
        "grain": None,
        "why": "late as a status",
    },
    {
        "text": "Shipments delivered after their planned date",
        "measure": "shipment count",
        "filters": ["delivered after planned date"],
        "grain": None,
        "why": "late as a date comparison",
    },
]


class _OV:
    """Fake OpenVault: one reply per schema name, every body recorded."""

    def __init__(self, replies: dict[str, Any]) -> None:
        self.replies = replies
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, body: dict[str, Any]) -> Any:
        self.bodies.append(body)
        reply = self.replies[body["schema"]]
        if isinstance(reply, Exception):
            raise reply
        content = reply if isinstance(reply, str) else json.dumps(reply)
        return {"choices": [{"message": {"content": content}}]}

    def schemas(self) -> list[str]:
        return [body["schema"] for body in self.bodies]


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("DMS_AI_INTENT", raising=False)
    reset_intent_cache()
    reset_plan()
    yield
    reset_intent_cache()
    reset_plan()


def _ask(tmp_path: Path, question: str, ov: _OV, cortex: _Cortex | None = None) -> dict[str, Any]:
    exe = _executor(tmp_path, cortex or _Cortex())
    token = bind_loop_transport(ov)
    try:
        return exe.live_ask(question, session_id="ses_plan", ask_path="generative")
    finally:
        reset_loop_transport(token)
        exe.close()


@pytest.mark.parametrize("raw", [None, "", "0", "true", "on", "11"])
def test_flag_accepts_only_the_digit_one(monkeypatch: pytest.MonkeyPatch, raw: str | None) -> None:
    if raw is None:
        monkeypatch.delenv(PLAN_ENV, raising=False)
    else:
        monkeypatch.setenv(PLAN_ENV, raw)
    assert scenario_plan_enabled() is False
    monkeypatch.setenv(PLAN_ENV, "1")
    assert scenario_plan_enabled() is True


def test_flag_off_sends_nothing_and_carries_no_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(PLAN_ENV, raising=False)
    ov = _OV({"ScenarioPlanV1": _plan()})
    env = _ask(tmp_path, STATUS_Q, ov)
    assert_envelope_valid(env)
    assert ov.bodies == []
    assert "plan_v1" not in env
    assert env["rows"] == SERVED_ROWS


def test_a_valid_plan_rides_on_the_served_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PLAN_ENV, "1")
    ov = _OV({"ScenarioPlanV1": _plan()})
    cortex = _Cortex()
    env = _ask(tmp_path, STATUS_Q, ov, cortex)
    assert_envelope_valid(env)
    assert env["rows"] == SERVED_ROWS
    assert "7" in str(env.get("text") or "")
    plan = env["plan_v1"]
    assert plan["intent"] == "history"
    assert plan["readings"][0]["text"] == "Count of shipments grouped by status"
    assert plan["alternatives"][0] == {
        "path": "ai_sql",
        "tools": ["sql"],
        "est_tokens": 1800,
        "est_usd": 0.01,
        "expected_confidence": 0.8,
    }
    assert plan["chosen"] == "ai_sql"
    assert cortex.insights, "the plan does not replace the AI SQL path"
    body = ov.bodies[0]
    assert body["role"] == "reason"
    assert "json_schema" in body["response_format"]


@pytest.mark.parametrize(
    "reply",
    [
        RuntimeError("openvault down"),
        "a plan in prose, not JSON",
        json.dumps({"intent": "history"}),  # no readings
        json.dumps(_plan(readings=[])),  # empty readings
        json.dumps(_plan(intent="prophecy")),
        json.dumps(_plan(chosen="ask_a_friend")),
        json.dumps(
            _plan(alternatives=[{"path": "ai_sql", "expected_confidence": 1.5}])
        ),
    ],
)
def test_a_malformed_plan_never_blocks_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: Any
) -> None:
    monkeypatch.setenv(PLAN_ENV, "1")
    ov = _OV({"ScenarioPlanV1": reply})
    env = _ask(tmp_path, STATUS_Q, ov)
    assert_envelope_valid(env)
    assert env["rows"] == SERVED_ROWS
    assert "7" in str(env.get("text") or "")
    assert "plan_v1" not in env
    assert env.get("reason_code") not in {PLAN_ASKBACK_CODE, PLAN_UNGRANTED_CODE}


def test_a_plan_naming_an_ungranted_table_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PLAN_ENV, "1")
    ov = _OV({"ScenarioPlanV1": _plan(tables=["shipments", "payroll"])})
    cortex = _Cortex()
    env = _ask(tmp_path, "Shipments and payroll per month", ov, cortex)
    assert_envelope_valid(env)
    assert env["abstained"] is True
    assert env["reason_code"] == PLAN_UNGRANTED_CODE
    assert env["text"] == (
        "I can't answer that here: it needs payroll, which this Space is not granted."
    )
    assert env["rows"] == []
    assert cortex.insights == [] and cortex.submits == []


class _PickCortex(_Cortex):
    """The clarify pick re-asks on the contract ask. It serves the rows."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[str] = []

    def ask(self, req: Any) -> Any:
        from cortex_client.models import AskResponse

        self.asked.append(req.question)
        return AskResponse(
            answer="7 shipments are delivered.",
            badge="certified",
            sql_used="SELECT status, COUNT(*) AS shipments FROM shipments GROUP BY status",
            rows=list(SERVED_ROWS),
            audit_id="aud_pick",
            route="certified_metric",
        )


def test_differing_readings_ask_back_once_and_a_pick_is_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_ASK_MODE", "live")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.setenv(PLAN_ENV, "1")
    get_settings.cache_clear()
    # The fake keeps saying the readings differ, even for the picked reading.
    ov = _OV({"ScenarioPlanV1": _plan(readings=TWO_READINGS, readings_differ=True)})
    cortex = _PickCortex()
    token = bind_loop_transport(ov)
    try:
        app = create_app()
        app.state.ask_service = _executor(tmp_path, cortex)
        app.state.cortex = app.state.ask_service._cortex
        client = TestClient(app)
        asked = client.post("/v1/chat/ask", json={"question": LATE_Q, "session_id": "ses_p"})
        assert asked.status_code == 200, asked.text
        card = asked.json()
        assert_envelope_valid(card)
        assert card["reason_code"] == PLAN_ASKBACK_CODE
        assert card["text"] == (
            "Your question can be read 2 ways, and they give different results. "
            "Which one do you mean?\n"
            "1. Shipments whose status is delayed\n"
            "2. Shipments delivered after their planned date"
        )
        assert card["rows"] == [] and card["values"] == []
        assert card["route"] == "needs_clarification"
        assert [r["text"] for r in card["clarify"]["readings"]] == [
            "Shipments whose status is delayed",
            "Shipments delivered after their planned date",
        ]
        assert card["plan_v1"]["readings_differ"] is True
        assert cortex.insights == [], "no SQL runs before the user picks"

        picked = client.post(
            "/v1/chat/clarify/pick",
            json={"clarify_id": card["clarify"]["clarify_id"], "reading_id": "r2"},
        )
        assert picked.status_code == 200, picked.text
        served = picked.json()
        assert_envelope_valid(served)
        # The pick is asked once more, as the reading, and is not asked back.
        assert served.get("reason_code") != PLAN_ASKBACK_CODE
        assert "clarify" not in served
        assert served["rows"] == SERVED_ROWS
        assert "7" in str(served.get("text") or "")
        assert cortex.asked[-1].endswith(": Shipments delivered after their planned date")
        assert ov.schemas() == ["ScenarioPlanV1", "ScenarioPlanV1"]
    finally:
        reset_loop_transport(token)
        get_settings.cache_clear()


def test_readings_without_a_measure_are_not_an_ask_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PLAN_ENV, "1")
    generic = [
        {"text": "Everything in this Space", "measure": None},
        {"text": "Shipments whose status is delayed", "measure": "shipment count"},
    ]
    ov = _OV({"ScenarioPlanV1": _plan(readings=generic, readings_differ=True)})
    env = _ask(tmp_path, LATE_Q, ov)
    assert_envelope_valid(env)
    assert env.get("reason_code") != PLAN_ASKBACK_CODE
    assert env["rows"] == SERVED_ROWS
    assert "Everything in this Space" not in str(env.get("text") or "")


def test_forecast_scenarios_name_drivers_and_carry_no_figures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PLAN_ENV, "1")
    monkeypatch.setenv("DMS_AI_INTENT", "1")
    verdict = {
        "kind": "forecast",
        "measure": "outbound",
        "grain": "month",
        "horizon": "next quarter",
        "tables": ["transactions"],
        "history_question": "Outbound quantity per month",
        "why": "future period",
    }
    scenarios = [
        {"name": "base", "driver": "seasonal pattern holds", "change": None},
        {"name": "upside", "driver": "peak season demand", "change": "higher volume"},
        {"name": "downside", "driver": "supplier delays", "change": "lower volume"},
    ]
    ov = _OV(
        {
            "AskIntentVerdict": verdict,
            "ScenarioPlanV1": _plan(
                intent="forecast",
                scenarios=scenarios,
                tables=["transactions"],
                chosen="forecast_tool",
            ),
        }
    )
    env = _ask(tmp_path, "What will outbound be next quarter?", ov)
    assert_envelope_valid(env)
    assert ov.schemas() == ["AskIntentVerdict", "ScenarioPlanV1"]
    assert env["rows"] == [] and env["values"] == []
    assert env["plan_v1"]["scenarios"] == scenarios
    assert env["plan_v1"]["chosen"] == "forecast_tool"
    assert env["intent_v1"]["kind"] == "forecast"


def test_no_new_word_rule_site() -> None:
    import importlib
    import sys

    path = str(ROOT / "scripts" / "verify")
    if path not in sys.path:
        sys.path.insert(0, path)
    inv = importlib.import_module("rule_inventory")
    for name in ("scenario_plan.py", "ask_loop.py"):
        sites = inv.scan_file(
            ROOT / "packages" / "executor" / "dms_executor" / name,
            rel=f"packages/executor/dms_executor/{name}",
        )
        assert sites == [], [site.display() for site in sites]
