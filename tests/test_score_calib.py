"""DMS-CALIB-01: calibration curve counts are exact and never rounded up."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import score_calib  # noqa: E402


def test_self_check_exact_counts() -> None:
    assert score_calib.self_check() == 0
    bird = score_calib.report_for("bird_98_synthetic", score_calib._synthetic_bird())
    assert bird["n"] == 98
    rec = bird["recommend"]
    assert rec["selective_accuracy"] == "38/40"
    assert rec["coverage"] == "40/98"
    # Scores are measured: verified 38/40, checked 24/30. The lowest grid
    # threshold that drops checked and keeps verified is 0.85.
    assert rec["threshold"] == 0.85
    assert rec["meets_floor"] is True
    assert bird["in_sample"] is True
    text = score_calib.format_report(bird)
    assert "38/40" in text
    assert "40/98" in text
    assert "95%" not in text
    assert "—" not in text


def test_cut_off_counts_as_failure() -> None:
    cases = [
        {
            "id": "ok",
            "label": "verified",
            "score": 1.0,
            "correct": True,
            "served": True,
            "cut_off": False,
        },
        {
            "id": "cut",
            "label": "verified",
            "score": 1.0,
            "correct": True,
            "served": True,
            "cut_off": True,
        },
    ]
    shaped = score_calib.curve(cases)
    point = next(p for p in shaped["points"] if p["threshold"] == 1.0)
    assert point["answered"] == 2
    assert point["correct"] == 1
    assert point["cut_off_fail"] == 1
    assert point["selective_accuracy"] == "1/2"


def test_cli_self_check() -> None:
    assert score_calib.main(["--self-check"]) == 0


def test_live_is_config_without_spend() -> None:
    assert score_calib.main(["--live"]) == score_calib.EXIT_CONFIG


def test_measure_counts_cut_off_as_wrong() -> None:
    cases = [
        {"label": "verified", "correct": True, "cut_off": False},
        {"label": "verified", "correct": True, "cut_off": True},
        {"label": "checked", "correct": False, "cut_off": False},
    ]
    assert score_calib.measure(cases) == {
        "verified": {"correct": 1, "answered": 2},
        "checked": {"correct": 0, "answered": 1},
        "unsure": {"correct": 0, "answered": 0},
    }


def test_unsure_never_served_on_the_curve() -> None:
    """The curve mirrors the product bar: unsure ships no number."""
    cases = [{"label": "unsure", "correct": True, "cut_off": False} for _ in range(5)]
    report = score_calib.report_for("u", cases)
    assert all(point["answered"] == 0 for point in report["curve"])


def test_written_calibration_drives_the_ask_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--cases, then --write-calibration, then DMS_CALIBRATION_FILE scores an envelope."""
    from dms_executor.confidence import classify, reset_calibration_cache
    from dms_executor.envelope import assert_envelope_valid, build_answer_envelope

    graded = [
        {
            "id": f"q{i}",
            "question": f"held out {i}",
            "label": "verified",
            "correct": i < 9,
            "cut_off": False,
        }
        for i in range(10)
    ]
    cases_path = tmp_path / "graded.json"
    cases_path.write_text(json.dumps(graded), encoding="utf-8")
    cal_path = tmp_path / "cal.json"
    monkeypatch.delenv("DMS_EVAL_MODE", raising=False)
    rc = score_calib.main(["--cases", str(cases_path), "--write-calibration", str(cal_path)])
    assert rc == score_calib.EXIT_PASS
    # The scorer restores the eval flag on the way out.
    assert os.environ.get("DMS_EVAL_MODE") is None
    text = cal_path.read_text(encoding="utf-8")
    # Counts only: no question text and no id reach the file.
    assert "held out" not in text
    assert "q0" not in text
    doc = json.loads(text)
    assert doc["labels"]["verified"] == {"correct": 9, "answered": 10}

    reset_calibration_cache()
    monkeypatch.setenv("DMS_CALIBRATION_FILE", str(cal_path))
    env = build_answer_envelope(
        answer_id="a",
        text="The total is 10.",
        badge="L0_CERTIFIED",
        abstained=False,
        values=[{"id": "v0", "value": 10, "label": "n"}],
        sql_used="SELECT 10 AS n",
        rows=[{"n": 10}],
        assumptions=[],
        ask_mode="live",
        route="verified_query",
    )
    reset_calibration_cache()
    assert_envelope_valid(env)
    assert env["confidence"]["label"] == "verified"
    assert env["confidence"]["score"] == 9 / 10
    assert env["confidence"]["measured"] == "9/10"
    assert classify(env)["measured"] == "9/10"


def test_cases_missing_is_config(tmp_path: Path) -> None:
    rc = score_calib.main(["--cases", str(tmp_path / "nope.json")])
    assert rc == score_calib.EXIT_CONFIG
