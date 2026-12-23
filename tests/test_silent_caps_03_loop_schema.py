"""SILENT-CAPS-01 (dms#762), loop-schema slice.

``loop_call.granted_schema`` sends the intent and scenario-plan model calls the
first ``_MAX_TABLES`` granted tables by name order and the first
``_MAX_COLUMNS`` columns of each. The cut was silent: a table late in the
alphabet never reached the model, and the served envelope said nothing. Now
the ``POST /v1/chat/ask`` envelope carries ``loop_schema_capped`` with the cut
table names and, per table, the cut column count and first names. No cap value
changes. With every loop flag off nothing is read and nothing is stamped.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from dms_executor.ask_intent import reset_intent_cache
from dms_executor.envelope import assert_envelope_valid
from dms_executor.loop_call import bind_loop_transport, reset_loop_transport
from dms_executor.scenario_plan import PLAN_ENV, reset_plan
from test_forecast_intent_01 import _Cortex, _executor
from test_scenario_plan_01 import _OV, SERVED_ROWS, STATUS_Q, _plan


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("DMS_AI_INTENT", raising=False)
    monkeypatch.delenv("DMS_CHEAP_PATH", raising=False)
    reset_intent_cache()
    reset_plan()
    yield
    reset_intent_cache()
    reset_plan()


def _post(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ov: _OV) -> dict[str, Any]:
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_ASK_MODE", "live")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    get_settings.cache_clear()
    token = bind_loop_transport(ov)
    try:
        app = create_app()
        app.state.ask_service = _executor(tmp_path, _Cortex())
        app.state.cortex = app.state.ask_service._cortex
        res = TestClient(app).post(
            "/v1/chat/ask", json={"question": STATUS_Q, "session_id": "ses_caps"}
        )
        assert res.status_code == 200, res.text
        return dict(res.json())
    finally:
        reset_loop_transport(token)
        get_settings.cache_clear()


def _sent_tables(ov: _OV) -> set[str]:
    user = json.loads(ov.bodies[0]["messages"][1]["content"])
    return {str(item["table"]) for item in user["schema"]}


def test_flag_off_stamps_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import dms_executor.loop_call as lc

    monkeypatch.delenv(PLAN_ENV, raising=False)
    monkeypatch.setattr(lc, "_MAX_TABLES", 1)
    ov = _OV({"ScenarioPlanV1": _plan()})
    env = _post(tmp_path, monkeypatch, ov)
    assert_envelope_valid(env)
    assert ov.bodies == []
    assert "loop_schema_capped" not in env
    assert env["rows"] == SERVED_ROWS


def test_no_cut_means_no_capped_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PLAN_ENV, "1")
    ov = _OV({"ScenarioPlanV1": _plan()})
    env = _post(tmp_path, monkeypatch, ov)
    assert_envelope_valid(env)
    assert ov.bodies, "the plan call ran"
    assert "loop_schema_capped" not in env
    assert env["rows"] == SERVED_ROWS


def test_the_served_answer_names_what_the_plan_never_saw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dms_executor.loop_call as lc

    monkeypatch.setenv(PLAN_ENV, "1")
    monkeypatch.setattr(lc, "_MAX_TABLES", 2)
    monkeypatch.setattr(lc, "_MAX_COLUMNS", 1)
    ov = _OV({"ScenarioPlanV1": _plan()})
    env = _post(tmp_path, monkeypatch, ov)

    # The answer is the same served answer.
    assert_envelope_valid(env)
    assert env["rows"] == SERVED_ROWS
    assert "7" in str(env.get("text") or "")
    assert env["plan_v1"]["intent"] == "history"

    capped = env["loop_schema_capped"]
    sent = _sent_tables(ov)
    assert len(sent) == 2

    # Every granted table past the cap is named, and none of them was sent.
    tables = capped["tables"]
    assert tables["cap"] == 2
    assert tables["count"] == len(tables["names"]) >= 1
    assert not sent & set(tables["names"])
    assert tables["names"] == sorted(tables["names"])

    # The sent tables lost their columns past the first, and they are named.
    by_table = capped["columns"]["by_table"]
    assert capped["columns"]["cap"] == 1
    assert {entry["table"] for entry in by_table} <= sent
    user = json.loads(ov.bodies[0]["messages"][1]["content"])
    sent_cols = {(item["table"], col["name"]) for item in user["schema"] for col in item["columns"]}
    for entry in by_table:
        assert entry["count"] >= 1
        assert len(entry["first"]) == min(entry["count"], lc._CAPPED_SHOWN)
        for name in entry["first"]:
            assert (entry["table"], name) not in sent_cols
