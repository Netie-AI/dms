"""DMS-CALIB-01: verified / checked / unsure labels and the answer bar."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import dms_executor.confidence as confidence_mod
import pytest
from dms_executor.confidence import (
    apply_answer_bar,
    classify,
    load_calibration,
    numbers_close,
    parse_calibration,
    reset_calibration_cache,
    rows_close,
    stamp_confidence,
)
from dms_executor.envelope import assert_envelope_valid, build_answer_envelope

# Measured counts, as scripts/score_calib.py writes them. Not a product value.
MEASURED = {
    "kind": "dms.calibration",
    "ticket": "DMS-CALIB-01",
    "dataset": "unit_fixture",
    "n": 98,
    "labels": {
        "verified": {"correct": 38, "answered": 40},
        "checked": {"correct": 24, "answered": 30},
        "unsure": {"correct": 10, "answered": 28},
    },
}


def _write_cal(path: Path, doc: dict) -> Path:
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _calibrated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    reset_calibration_cache()
    cal = _write_cal(tmp_path / "calibration.json", MEASURED)
    monkeypatch.setenv("DMS_CALIBRATION_FILE", str(cal))
    yield cal
    reset_calibration_cache()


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
    assert env["confidence"]["score"] == 10 / 28
    assert env["confidence"]["measured"] == "10/28"


def test_verified_query_rerun() -> None:
    env = _served(route="verified_query", badge="L0_CERTIFIED")
    stamp_confidence(env)
    assert env["confidence"] == {
        "label": "verified",
        "score": 38 / 40,
        "measured": "38/40",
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
    assert out["score"] == 24 / 30
    assert out["measured"] == "24/30"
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


# --- The score is measured, never a hard-coded constant. ---


def test_no_hard_coded_score_constants() -> None:
    names = [name for name in dir(confidence_mod) if name.startswith("SCORE_")]
    assert names == []


def test_score_follows_the_measured_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _served(self_consistency={"agreed": True, "n": 2, "ran": 2})
    assert classify(env)["score"] == 24 / 30
    other = json.loads(json.dumps(MEASURED))
    other["labels"]["checked"] = {"correct": 49, "answered": 50}
    swapped = _write_cal(tmp_path / "swapped.json", other)
    monkeypatch.setenv("DMS_CALIBRATION_FILE", str(swapped))
    out = classify(env)
    assert out["label"] == "checked"
    assert out["score"] == 49 / 50
    assert out["measured"] == "49/50"


def test_uncalibrated_has_no_score(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_CALIBRATION_FILE", raising=False)
    env = _served(route="verified_query", badge="L0_CERTIFIED")
    out = classify(env)
    assert out["label"] == "verified"
    assert out["score"] is None
    assert out["measured"] is None
    assert "uncalibrated" in out["reasons"]


def test_bar_withholds_uncalibrated_number(monkeypatch: pytest.MonkeyPatch) -> None:
    """No measurement means the bar cannot be met: ask back, ship no number."""
    monkeypatch.delenv("DMS_CALIBRATION_FILE", raising=False)
    monkeypatch.setenv("DMS_ANSWER_BAR", "0.5")
    env = _served(route="verified_query", badge="L0_CERTIFIED")
    apply_answer_bar(env)
    assert env["abstained"] is True
    assert env["badge"] == "ABSTAIN"
    assert env["values"] == []
    assert env["rows"] == []
    assert "10" not in env["text"]
    assert "I am not sure enough to give a number" in env["text"]
    assert_envelope_valid(env)


def test_bar_off_uncalibrated_serves_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_CALIBRATION_FILE", raising=False)
    monkeypatch.delenv("DMS_ANSWER_BAR", raising=False)
    env = _served()
    apply_answer_bar(env)
    assert env["abstained"] is False
    assert env["text"] == "The total is 10."
    assert env["rows"] == [{"n": 10}]
    assert [v["value"] for v in env["values"]] == [10]
    assert_envelope_valid(env)


def test_bar_withholds_checked_below_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    """checked measured 24/30 = 0.8 is under a 0.85 bar; verified 38/40 is over."""
    monkeypatch.setenv("DMS_ANSWER_BAR", "0.85")
    checked = _served(self_consistency={"agreed": True, "n": 2, "ran": 2})
    apply_answer_bar(checked)
    assert checked["abstained"] is True
    assert checked["values"] == []
    assert checked["rows"] == []
    assert_envelope_valid(checked)
    verified = _served(route="verified_query", badge="L0_CERTIFIED")
    apply_answer_bar(verified)
    assert verified["abstained"] is False
    assert verified["text"] == "The total is 10."
    assert verified["rows"] == [{"n": 10}]
    assert_envelope_valid(verified)


@pytest.mark.parametrize(
    "doc",
    [
        {"kind": "other", "labels": MEASURED["labels"]},
        {"kind": "dms.calibration", "labels": {"verified": {"correct": 41, "answered": 40}}},
        {"kind": "dms.calibration", "labels": {"verified": {"correct": True, "answered": 1}}},
        {"kind": "dms.calibration", "labels": {"verified": {"correct": 0.9, "answered": 1}}},
        {"kind": "dms.calibration", "labels": {"verified": {"correct": 0, "answered": 0}}},
        {"kind": "dms.calibration", "labels": []},
    ],
)
def test_invalid_calibration_is_uncalibrated(doc: dict) -> None:
    assert parse_calibration(doc) is None


def test_unreadable_calibration_is_uncalibrated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("DMS_CALIBRATION_FILE", str(bad))
    assert load_calibration() is None
    monkeypatch.setenv("DMS_CALIBRATION_FILE", str(tmp_path / "missing.json"))
    assert load_calibration() is None


def test_calibration_reads_counts_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Extra keys (a question, an id) are never surfaced to the answer path."""
    doc = json.loads(json.dumps(MEASURED))
    doc["questions"] = ["planted question text"]
    doc["labels"]["verified"]["ids"] = ["planted-id"]
    path = _write_cal(tmp_path / "extra.json", doc)
    monkeypatch.setenv("DMS_CALIBRATION_FILE", str(path))
    loaded = load_calibration()
    assert loaded == {"verified": (38, 40), "checked": (24, 30), "unsure": (10, 28)}
    env = _served(route="verified_query", badge="L0_CERTIFIED")
    stamp_confidence(env)
    blob = json.dumps(env)
    assert "planted" not in blob
