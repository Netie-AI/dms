"""FORECAST-TOOL-01 (dms#640). A backtested forecast from governed history.

OpenVault and Cortex are fakes; the sandbox runs for real as its own process.
Answer-path assertions are on the envelope's rendered text and rows (CLAUDE.md
rules 10, 10a).
"""

from __future__ import annotations

import json
import math
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cortex_contract.execution import QueryResult
from dms_executor.ask_intent import reset_intent_cache
from dms_executor.ask_loop import FORECAST_OFF_CODE
from dms_executor.envelope import ALLOWED_BADGES, assert_envelope_valid
from dms_executor.forecast_tool import (
    SHORT_CODE,
    TOOL_ENV,
    _sandbox_call,
    forecast_tool_enabled,
    run_sandbox,
    series_from_rows,
)
from dms_executor.loop_call import bind_loop_transport, reset_loop_transport
from test_forecast_intent_01 import _Cortex, _executor

ROOT = Path(__file__).resolve().parents[1]
FORECAST_Q = "What will monthly transaction quantity be over the next three months?"
HISTORY_Q = "Total transaction quantity in kg per month"
MONTHLY_SQL = (
    "SELECT date_trunc('month', ts) AS month, SUM(quantity_kg) AS quantity_kg "
    "FROM transactions GROUP BY 1 ORDER BY 1"
)


def _months(n: int, start: int = 2022) -> list[str]:
    return [f"{start + k // 12}-{k % 12 + 1:02d}" for k in range(n)]


def _seasonal(n: int, *, noise: float = 3.0, seed: int = 7) -> list[float]:
    rng = random.Random(seed)
    return [
        200.0 + 1.5 * t + 40.0 * math.sin(2 * math.pi * t / 12) + rng.gauss(0, noise)
        for t in range(n)
    ]


class _SeriesCortex(_Cortex):
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        super().__init__()
        self.rows = rows

    def compute_insights(self, question: str, **_kwargs: Any) -> dict[str, Any]:
        self.insights.append(question)
        return {"query_sql": MONTHLY_SQL, "served_provider": "stub", "served_model": "stub"}

    def submit(self, req: Any) -> QueryResult:
        body = getattr(req, "body", None)
        self.submits.append(str(body.get("sql") or "") if isinstance(body, dict) else "")
        return QueryResult(ok=True, status="ok", run_id="run_fc", output={"rows": self.rows})


class _OV:
    def __init__(self, verdict: dict[str, Any]) -> None:
        self.verdict = verdict

    def __call__(self, body: dict[str, Any]) -> Any:
        return {"choices": [{"message": {"content": json.dumps(self.verdict)}}]}


def _verdict(kind: str = "forecast", **extra: Any) -> dict[str, Any]:
    base = {
        "kind": kind,
        "measure": "transaction quantity",
        "grain": "month",
        "horizon": "next three months",
        "horizon_steps": 3,
        "tables": ["transactions"],
        "history_question": HISTORY_Q,
        "why": "fixture",
    }
    base.update(extra)
    return base


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in ("DMS_SCENARIO_PLAN", "DMS_CHEAP_PATH", "DMS_AI_FIRST"):
        monkeypatch.delenv(name, raising=False)
    reset_intent_cache()
    yield
    reset_intent_cache()


def _ask(
    tmp_path: Path, rows: list[dict[str, Any]], verdict: dict[str, Any]
) -> tuple[dict[str, Any], _SeriesCortex]:
    cortex = _SeriesCortex(rows)
    exe = _executor(tmp_path, cortex)
    token = bind_loop_transport(_OV(verdict))
    try:
        env = exe.live_ask(FORECAST_Q, session_id="ses_fc")
    finally:
        reset_loop_transport(token)
        exe.close()
    return env, cortex


@pytest.mark.parametrize("raw", [None, "", "0", "true", "yes"])
def test_flag_accepts_only_the_digit_one(monkeypatch: pytest.MonkeyPatch, raw: str | None) -> None:
    if raw is None:
        monkeypatch.delenv(TOOL_ENV, raising=False)
    else:
        monkeypatch.setenv(TOOL_ENV, raw)
    assert forecast_tool_enabled() is False
    monkeypatch.setenv(TOOL_ENV, "1")
    assert forecast_tool_enabled() is True


def test_the_sandbox_has_no_network() -> None:
    assert _sandbox_call({"selftest": "network"}) == {"ok": True, "network_blocked": True}


def test_a_seasonal_series_is_recovered_inside_the_95_interval() -> None:
    full = _seasonal(51)
    history, future = full[:48], full[48:]
    result = run_sandbox(history, 12, 3)
    assert result["ok"] is True
    assert result["beats_naive"] is True
    assert result["served_model"] != "seasonal_naive"
    assert result["models"][result["served_model"]]["mase"] < result["naive_mase"]
    for actual, band in zip(future, result["forecast"], strict=True):
        assert band["lo95"] <= actual <= band["hi95"], (actual, band)
        assert band["lo95"] <= band["lo80"] <= band["point"] <= band["hi80"] <= band["hi95"]


def test_a_series_seasonal_naive_already_predicts_is_not_beaten() -> None:
    season = [10.0, 14.0, 9.0, 20.0, 31.0, 25.0, 18.0, 12.0, 16.0, 22.0, 27.0, 13.0]
    result = run_sandbox(season * 4, 12, 3)
    assert result["ok"] is True
    assert result["beats_naive"] is False
    assert result["served_model"] == "seasonal_naive"


def test_the_series_is_read_from_period_and_value_columns() -> None:
    rows = [
        {"month": m, "quantity_kg": v} for m, v in zip(_months(3)[::-1], [3, 2, 1], strict=True)
    ]
    series = series_from_rows(rows)
    assert series is not None
    assert (series["period_key"], series["value_key"]) == ("month", "quantity_kg")
    assert series["values"] == [1.0, 2.0, 3.0]
    assert series_from_rows([{"status": "delivered", "shipments": 7}]) is None


def test_a_forecast_is_served_on_history_rows_with_intervals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AI_INTENT", "1")
    monkeypatch.setenv(TOOL_ENV, "1")
    rows = [
        {"month": m, "quantity_kg": round(v, 2)}
        for m, v in zip(_months(48), _seasonal(48), strict=True)
    ]
    env, cortex = _ask(tmp_path, rows, _verdict())
    assert_envelope_valid(env)
    assert env["badge"] == "FORECAST"
    assert env["abstained"] is False
    assert env["rows"] == rows, "rows stay the executed history"
    assert env["sql_used"] == MONTHLY_SQL
    assert cortex.insights == [HISTORY_Q], "history comes from the governed AI SQL lane"
    block = env["forecast_v1"]
    assert block["beats_naive"] is True
    assert block["backtest"]["mase"] < block["backtest"]["naive_mase"]
    assert [row["period"] for row in block["table"]] == ["2026-01", "2026-02", "2026-03"]
    text = env["text"]
    for row in block["table"]:
        assert row["period"] in text
        assert f"{row['point']:,.2f}" in text
        assert f"{row['lo80']:,.2f}" in text and f"{row['hi80']:,.2f}" in text
    assert "seasonal-naive baseline" in text
    assert "not a recorded figure" in text
    derived = [v for v in env["values"] if v.get("derived") == "forecast"]
    assert len(derived) == 9
    assert env["intent_v1"]["kind"] == "forecast"


def test_when_naive_is_not_beaten_it_says_so_and_serves_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AI_INTENT", "1")
    monkeypatch.setenv(TOOL_ENV, "1")
    season = [10, 14, 9, 20, 31, 25, 18, 12, 16, 22, 27, 13]
    rows = [{"month": m, "quantity_kg": v} for m, v in zip(_months(48), season * 4, strict=True)]
    env, _cortex = _ask(tmp_path, rows, _verdict())
    assert_envelope_valid(env)
    assert env["badge"] != "FORECAST"
    assert env["rows"] == rows
    assert env["text"].startswith("No forecasting model beat the seasonal-naive baseline")
    assert env["forecast_v1"]["beats_naive"] is False
    assert env["forecast_v1"]["table"] == []
    assert not [v for v in env["values"] if v.get("derived") == "forecast"]


def test_too_little_history_asks_back_and_states_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AI_INTENT", "1")
    monkeypatch.setenv(TOOL_ENV, "1")
    rows = [{"month": m, "quantity_kg": v} for m, v in zip(_months(10), range(10, 20), strict=True)]
    env, _cortex = _ask(tmp_path, rows, _verdict())
    assert_envelope_valid(env)
    assert env["abstained"] is True
    assert env["reason_code"] == SHORT_CODE
    assert env["rows"] == [] and env["values"] == []
    assert env["text"].startswith(
        "There are 10 month periods of transaction quantity history (2022-01 to 2022-10)."
    )
    assert "needs at least 24" in env["text"]
    assert env["reconfirm"]["suggested_question"] == HISTORY_Q


def test_a_what_if_still_gets_the_no_forecast_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AI_INTENT", "1")
    monkeypatch.setenv(TOOL_ENV, "1")
    env, cortex = _ask(tmp_path, [], _verdict("what_if"))
    assert_envelope_valid(env)
    assert env["reason_code"] == FORECAST_OFF_CODE
    assert env["rows"] == []
    assert cortex.insights == []


def test_tool_off_keeps_the_no_forecast_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AI_INTENT", "1")
    monkeypatch.delenv(TOOL_ENV, raising=False)
    env, cortex = _ask(tmp_path, [], _verdict())
    assert_envelope_valid(env)
    assert env["reason_code"] == FORECAST_OFF_CODE
    assert env["text"].startswith("You asked for a forecast of transaction quantity")
    assert cortex.insights == []


def test_e13_admits_a_forecast_figure_only_from_the_forecast_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AI_INTENT", "1")
    monkeypatch.setenv(TOOL_ENV, "1")
    rows = [
        {"month": m, "quantity_kg": round(v, 2)}
        for m, v in zip(_months(48), _seasonal(48), strict=True)
    ]
    env, _cortex = _ask(tmp_path, rows, _verdict())
    assert "FORECAST" in ALLOWED_BADGES
    stray = dict(
        env, values=[*env["values"], {"label": "x", "value": 123456.0, "derived": "forecast"}]
    )
    with pytest.raises(AssertionError, match="E13: forecast figure"):
        assert_envelope_valid(stray)
    green = dict(env, badge="L2_VALIDATED")
    with pytest.raises(AssertionError, match="E13: forecast figures need the FORECAST badge"):
        assert_envelope_valid(green)
    untagged = dict(
        env,
        values=[{k: v for k, v in item.items() if k != "derived"} for item in env["values"]],
    )
    with pytest.raises(AssertionError, match="E13: invented totals"):
        assert_envelope_valid(untagged)


def test_no_new_word_rule_site() -> None:
    import importlib
    import sys

    path = str(ROOT / "scripts" / "verify")
    if path not in sys.path:
        sys.path.insert(0, path)
    inv = importlib.import_module("rule_inventory")
    for name in ("forecast_tool.py", "forecast_sandbox.py", "ask_loop.py"):
        sites = inv.scan_file(
            ROOT / "packages" / "executor" / "dms_executor" / name,
            rel=f"packages/executor/dms_executor/{name}",
        )
        assert sites == [], [site.display() for site in sites]


@pytest.mark.parametrize(
    ("raw", "workers"), [(None, 1), ("", 1), ("0", 1), ("x", 1), ("2", 2), ("99", 4)]
)
def test_sandbox_workers_default_to_one(
    monkeypatch: pytest.MonkeyPatch, raw: str | None, workers: int
) -> None:
    from dms_executor.forecast_tool import WORKERS_ENV, sandbox_workers

    if raw is None:
        monkeypatch.delenv(WORKERS_ENV, raising=False)
    else:
        monkeypatch.setenv(WORKERS_ENV, raw)
    assert sandbox_workers() == workers


def test_a_second_sandbox_waits_for_the_one_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.forecast_tool import WORKERS_ENV, _slots

    monkeypatch.delenv(WORKERS_ENV, raising=False)
    slot = _slots()
    assert slot.acquire(timeout=1)
    try:
        assert _sandbox_call({"selftest": "network"}, timeout=0.2) == {
            "ok": False,
            "error": "sandbox_busy",
        }
    finally:
        slot.release()
