"""CHEAP-PATH-01 (dms#649). The cheapest rung that is sufficient and proven.

Cortex OSR bands and OpenVault replies are fakes. Answer-path assertions are on
the envelope's rows and text (CLAUDE.md rules 10, 10a).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from dms_executor.ask_intent import reset_intent_cache
from dms_executor.cheap_path import CHEAP_ENV, cheap_path_enabled, choose_start
from dms_executor.demo_pack import TOTAL_SPEND_Q
from dms_executor.envelope import assert_envelope_valid
from dms_executor.loop_call import bind_loop_transport, reset_loop_transport
from dms_executor.scenario_plan import reset_plan
from test_forecast_intent_01 import _Cortex, _executor

ROOT = Path(__file__).resolve().parents[1]
FINANCE = "cccccccc-cccc-cccc-cccc-cccccccccccc"
# An in-code pack metric (demo_pack.PACK_METRICS). Graded ids are not served
# from the scoring fixture since GOLD-LEAK-01 (#710).
PACK_Q = TOTAL_SPEND_Q
STATUS_Q = "How many shipments are there by status?"
AI_ROWS = [{"status": "delivered", "shipments": 7}]


class _OsrCortex(_Cortex):
    """Serves rows on submit; answers the OSR band it was given."""

    def __init__(self, band: dict[str, Any] | Exception | None) -> None:
        super().__init__()
        self.band = band
        self.osr_asked: list[str] = []

    def engine_osr(self, text: str) -> dict[str, Any]:
        self.osr_asked.append(text)
        if isinstance(self.band, Exception):
            raise self.band
        return dict(self.band or {})


class _OV:
    def __init__(self, replies: dict[str, Any], stamps: dict[str, Any] | None = None) -> None:
        self.replies = replies
        self.stamps = stamps or {}
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, body: dict[str, Any]) -> Any:
        self.bodies.append(body)
        reply = self.replies[body["schema"]]
        return {
            "choices": [{"message": {"content": json.dumps(reply)}}],
            **self.stamps,
        }


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in ("DMS_AI_INTENT", "DMS_SCENARIO_PLAN", "DMS_AI_FIRST"):
        monkeypatch.delenv(name, raising=False)
    reset_intent_cache()
    reset_plan()
    yield
    reset_intent_cache()
    reset_plan()


def _ask(
    tmp_path: Path,
    question: str,
    cortex: _OsrCortex,
    *,
    space_id: str | None = None,
    ask_path: str | None = None,
    ov: _OV | None = None,
) -> dict[str, Any]:
    exe = _executor(tmp_path, cortex)
    token = bind_loop_transport(ov) if ov is not None else None
    try:
        return exe.live_ask(question, space_id=space_id, session_id="ses_cheap", ask_path=ask_path)
    finally:
        if token is not None:
            reset_loop_transport(token)
        exe.close()


@pytest.mark.parametrize("raw", [None, "", "0", "true", "yes"])
def test_flag_accepts_only_the_digit_one(monkeypatch: pytest.MonkeyPatch, raw: str | None) -> None:
    if raw is None:
        monkeypatch.delenv(CHEAP_ENV, raising=False)
    else:
        monkeypatch.setenv(CHEAP_ENV, raw)
    assert cheap_path_enabled() is False
    monkeypatch.setenv(CHEAP_ENV, "1")
    assert cheap_path_enabled() is True


def test_flag_off_reads_no_band_and_carries_no_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(CHEAP_ENV, raising=False)
    cortex = _OsrCortex({"band": "known", "winner": "preset_a"})
    env = _ask(tmp_path, PACK_Q, cortex, space_id=FINANCE)
    assert_envelope_valid(env)
    assert cortex.osr_asked == []
    assert "cost_v1" not in env


def test_a_family_with_a_proven_winner_takes_a_governed_rung_and_no_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CHEAP_ENV, "1")
    cortex = _OsrCortex({"band": "known", "winner": "preset_a", "similarity": 0.97})
    env = _ask(tmp_path, PACK_Q, cortex, space_id=FINANCE)
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert env["rows"] == [{"status": "delivered", "shipments": 7}]
    assert "7" in str(env.get("text") or "")
    cost = env["cost_v1"]
    assert cost["start"] == "cheap"
    assert cost["why"] == "osr_known_proven_winner"
    assert cost["osr_band"] == "known"
    assert cost["rung"] in (1, 2)
    assert cost["counts_as"] == "rule"
    assert cost["climbed"] == []
    assert cortex.insights == [], "a governed rung runs no model"
    assert cost["answer_model_calls"] == 0
    assert cortex.submits, "the governed SQL is executed live"


def test_an_open_set_shape_goes_to_live_ai_sql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CHEAP_ENV, "1")
    cortex = _OsrCortex({"band": "open", "winner": None})
    env = _ask(tmp_path, STATUS_Q, cortex)
    assert_envelope_valid(env)
    assert env["rows"] == AI_ROWS
    assert "7" in str(env.get("text") or "")
    cost = env["cost_v1"]
    assert (cost["start"], cost["rung"], cost["counts_as"]) == ("ai_sql", 3, "ai")
    assert cost["why"] == "osr_open_set"
    assert cortex.insights == [STATUS_Q]


def test_a_failed_governed_rung_climbs_one_rung_and_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CHEAP_ENV, "1")
    # Known band, but no verified query or governed metric answers this one.
    cortex = _OsrCortex({"band": "known", "winner": "preset_a"})
    env = _ask(tmp_path, STATUS_Q, cortex)
    assert_envelope_valid(env)
    assert env["rows"] == AI_ROWS
    assert "7" in str(env.get("text") or "")
    cost = env["cost_v1"]
    assert cost["start"] == "cheap"
    assert cost["rung"] == 3
    assert len(cost["climbed"]) == 1
    climb = cost["climbed"][0]
    assert (climb["from"], climb["to"]) == ("semantic_metric", "ai_sql")
    assert climb["why"] in {"abstained", "no_rows", "no_executed_query", "asked_back"}
    assert cortex.insights == [STATUS_Q]


def test_without_a_band_the_plan_choice_decides_and_cost_matches_openvault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CHEAP_ENV, "1")
    monkeypatch.setenv("DMS_SCENARIO_PLAN", "1")
    plan = {
        "readings": [{"text": "SKU count in inventory", "measure": "sku count"}],
        "readings_differ": False,
        "intent": "history",
        "alternatives": [
            {
                "path": "semantic_metric",
                "est_tokens": 0,
                "est_usd": 0.0,
                "expected_confidence": 0.9,
            },
            {"path": "ai_sql", "est_tokens": 2400, "est_usd": 0.012, "expected_confidence": 0.7},
        ],
        "chosen": "semantic_metric",
        "tables": ["inventory"],
    }
    stamps = {
        "tokens_in": 812,
        "tokens_out": 164,
        "est_cost_usd": 0.00731,
        "model": "m",
        "provider": "p",
    }
    ov = _OV({"ScenarioPlanV1": plan}, stamps)
    cortex = _OsrCortex(RuntimeError("agentic profile not installed"))
    env = _ask(tmp_path, PACK_Q, cortex, space_id=FINANCE, ov=ov)
    assert_envelope_valid(env)
    assert env["rows"] == [{"status": "delivered", "shipments": 7}]
    cost = env["cost_v1"]
    assert cost["osr_band"] is None
    assert (cost["start"], cost["why"]) == ("cheap", "plan_chosen_semantic_metric")
    assert cost["counts_as"] == "rule"
    assert cost["steps"] == [
        {
            "step": "ScenarioPlanV1",
            "role": "reason",
            "tokens_in": 812,
            "tokens_out": 164,
            "est_usd": 0.00731,
        }
    ]
    # The record is OpenVault's own stamps, so a ledger replay matches exactly.
    assert (cost["tokens_in"], cost["tokens_out"], cost["est_usd"]) == (812, 164, 0.00731)
    assert cost["plan_estimate"] == {"path": "semantic_metric", "est_tokens": 0, "est_usd": 0.0}
    assert '"model"' not in json.dumps(cost) and '"provider"' not in json.dumps(cost)
    assert cortex.insights == []


def test_a_lane_the_caller_named_is_not_overridden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CHEAP_ENV, "1")
    cortex = _OsrCortex({"band": "known", "winner": "preset_a"})
    env = _ask(tmp_path, STATUS_Q, cortex, ask_path="generative")
    assert_envelope_valid(env)
    assert env["rows"] == AI_ROWS
    assert "cost_v1" not in env
    assert cortex.osr_asked == []


@pytest.mark.parametrize(
    ("osr", "plan", "start"),
    [
        ({"band": "known", "winner": "p"}, None, "cheap"),
        ({"band": "known", "winner": None}, None, "product"),
        ({"band": "near", "winner": None}, None, "product"),
        ({"band": "open", "winner": None}, None, "ai_sql"),
        (
            None,
            {"chosen": "ai_sql", "alternatives": [{"path": "ai_sql", "expected_confidence": 0.8}]},
            "ai_sql",
        ),
        (
            None,
            {
                "chosen": "verified_example",
                "alternatives": [{"path": "verified_example", "expected_confidence": 0.3}],
            },
            "product",
        ),
        (None, None, "product"),
    ],
)
def test_choose_start(osr: Any, plan: Any, start: str) -> None:
    assert choose_start(osr=osr, plan=plan)["start"] == start


def test_no_new_word_rule_site() -> None:
    import importlib
    import sys

    path = str(ROOT / "scripts" / "verify")
    if path not in sys.path:
        sys.path.insert(0, path)
    inv = importlib.import_module("rule_inventory")
    for name in ("cheap_path.py", "ask_loop.py", "loop_call.py"):
        sites = inv.scan_file(
            ROOT / "packages" / "executor" / "dms_executor" / name,
            rel=f"packages/executor/dms_executor/{name}",
        )
        assert sites == [], [site.display() for site in sites]
