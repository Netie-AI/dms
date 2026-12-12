"""DMS-CALIB-01: calibration curve counts are exact and never rounded up."""

from __future__ import annotations

import sys
from pathlib import Path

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
    assert rec["threshold"] == 0.9
    assert rec["meets_floor"] is True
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
