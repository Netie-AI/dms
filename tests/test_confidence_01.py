"""DMS-CALIB-01: verified / checked / unsure labels and the answer bar."""

from __future__ import annotations

import pytest
from dms_executor.confidence import (
    SCORE_CHECKED,
    SCORE_UNSURE,
    SCORE_VERIFIED,
    apply_answer_bar,
    classify,
    numbers_close,
    rows_close,
    stamp_confidence,
)
from dms_executor.envelope import assert_envelope_valid, build_answer_envelope


def _served(**over: object) -> dict:
    env = build_answer_envelope(
        answer_id="ans_c",
        text="The total is 10.",
        badge="L2_VALIDATED",
        abstained=False,
        values=[{"id": "v0", "value": 10, "label": "n"}],
        sql_used="SELECT 10 AS n",
        rows=[{"n": 10}],
        assumptions=[],
        ask_mode="live",
        route="ai",
    )
    env.update(over)
    return env


def test_envelope_always_has_confidence() -> None:
    env = build_answer_envelope(
        answer_id="a1",
        text="Cannot answer.",
        badge="ABSTAIN",
        abstained=True,
        ask_mode="demo",
    )
    assert_envelope_valid(env)
    assert env["confidence"]["label"] == "unsure"
    assert env["confidence"]["score"] == SCORE_UNSURE


def test_verified_query_rerun() -> None:
    env = _served(route="verified_query", badge="L0_CERTIFIED")
    stamp_confidence(env)
    assert env["confidence"] == {
        "label": "verified",
        "score": SCORE_VERIFIED,
        "reasons": ["verified_query_rerun"],
    }


def test_learned_memory_rerun_is_verified() -> None:
    env = _served(learned_memory_rerun=True)
    assert classify(env)["label"] == "verified"


def test_source_total_is_verified() -> None:
    env = _served(
        values=[{"id": "v0", "value": 30, "label": "total"}],
        rows=[{"part": 10}, {"part": 20}],
        text="The total is 30.",
    )
    assert classify(env)["label"] == "verified"
    assert "source_total" in classify(env)["reasons"]


def test_checked_needs_vote_and_checker() -> None:
    env = _served(self_consistency={"agreed": True, "n": 2, "ran": 2})
    out = classify(env)
    assert out["label"] == "checked"
    assert out["score"] == SCORE_CHECKED
    assert "self_consistency" in out["reasons"]
    assert "checker" in out["reasons"]


def test_ai_sql_ran_without_vote_is_unsure() -> None:
    env = _served(badge="AI_SQL_RAN")
    assert classify(env)["label"] == "unsure"


def test_rows_close_uses_value_tolerance() -> None:
    assert rows_close([{"n": 100.0}], [{"x": 100.005}])
    assert not rows_close([{"n": 100.0}], [{"x": 101.0}])
    assert numbers_close(1_000_000.00014, 1_000_000.00015)


def test_cut_off_is_unsure_not_verified() -> None:
    env = _served(
        route="verified_query",
        contributing_sources=[{"container": "orders", "truncated": True, "kind": "sql"}],
    )
    assert classify(env)["label"] == "unsure"
    assert "cut_off_source" in classify(env)["reasons"]


def test_bar_converts_unsure_to_ask_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_ANSWER_BAR", "0.95")
    env = _served()
    apply_answer_bar(env)
    assert env["abstained"] is True
    assert env["badge"] == "ABSTAIN"
    assert env["values"] == []
    assert env["rows"] == []
    assert env["sql_used"] is None
    assert "I am not sure enough to give a number" in env["text"]
    assert "—" not in env["text"]
    clarify = env.get("clarify")
    assert isinstance(clarify, dict)
    assert len(clarify.get("readings") or []) >= 2
    assert_envelope_valid(env)


def test_bar_keeps_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_ANSWER_BAR", "0.95")
    env = _served(route="verified_query", badge="L0_CERTIFIED")
    apply_answer_bar(env)
    assert env["abstained"] is False
    assert env["confidence"]["label"] == "verified"
    assert env["values"]


def test_bar_off_still_serves_unsure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_ANSWER_BAR", raising=False)
    env = _served()
    apply_answer_bar(env)
    assert env["abstained"] is False
    assert env["confidence"]["label"] == "unsure"


def test_hard_refuse_stays_refuse(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_ANSWER_BAR", "0.95")
    env = build_answer_envelope(
        answer_id="a1",
        text="I can't answer this: the query read a table this Space does not grant.",
        badge="ABSTAIN",
        abstained=True,
        ask_mode="live",
    )
    env["abstain_reason"] = "ungranted"
    apply_answer_bar(env)
    assert env["abstained"] is True
    assert env["confidence"]["label"] == "unsure"
    assert "hard_refuse" in env["confidence"]["reasons"]
    assert env.get("clarify") is None or env.get("abstain_reason") == "ungranted"
