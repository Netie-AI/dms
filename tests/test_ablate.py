"""MEASURE-ABLATION-01 driver: isolation, digit-1 only, budget stop. Fake runner, no network."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "verify"))

import ablate  # noqa: E402

BASE = {
    "PATH": "x",
    "DMS_QUALIFIER_AI": "1",
    "DMS_ASKBACK_SPECIFIC": "1",
    "DMS_RULES_LEGACY": "0",
    "DMS_OV_SERVICE_TOKEN_FILE": "C:/secret/path",
    "DMS_SERVING_DEADLINE_S": "226",
}


def _fake_runner(seen: list[tuple[list[str], dict[str, str]]]):
    def runner(argv: Sequence[str], env: Mapping[str, str], cwd: Path) -> int:
        seen.append((list(argv), dict(env)))
        art = Path(env["TMPDIR"]) / "grade52"
        art.mkdir(parents=True, exist_ok=True)
        report = {
            "dms_sha": "a" * 40,
            "n": 52,
            "correct": 40,
            "wrong": 0,
            "refusal_wrong": 0,
            "reconfirm": 6,
            "split": {"ai": 3, "rule": 37, "unattributed": 0, "abstain": 12},
            "cases": [
                {"id": "q1", "bucket": "CORRECT_AFTER_YES", "abstain_code": None},
                {"id": "q2", "bucket": "ABSTAIN", "abstain_code": "serving_deadline"},
                {"id": "q3", "bucket": "RECONFIRM", "abstain_code": "unverified_join"},
            ],
        }
        (art / "grade52.json").write_text(json.dumps(report))
        (art / "grade52.armed.jsonl").write_text(
            "{}\n"
            + json.dumps({"id": "q1", "timings": {"total_s": 10}})
            + "\n"
            + json.dumps({"id": "q2", "timings": {"total_s": 30}})
            + "\n"
        )
        return 0

    return runner


def test_each_arm_runs_with_every_other_flag_unset(tmp_path: Path) -> None:
    seen: list[tuple[list[str], dict[str, str]]] = []
    body = ablate.run(
        ["off", "DMS_QUALIFIER_AI", "DMS_REPLY_HYGIENE", "ai-first"],
        ["c52"],
        tmp_path,
        budget_usd=100,
        checkout=ROOT,
        python="py",
        usage=lambda since: {"usd": 0.0},
        runner=_fake_runner(seen),
        base_env=BASE,
    )
    envs = [env for _argv, env in seen]
    flags = [{k: v for k, v in env.items() if k.startswith("DMS_") and v in "01"} for env in envs]
    assert flags == [{}, {"DMS_QUALIFIER_AI": "1"}, {"DMS_REPLY_HYGIENE": "1"}, {}]
    for env in envs:
        # Config stays; flags are only ever the digit 1.
        assert env["DMS_OV_SERVICE_TOKEN_FILE"] == "C:/secret/path"
        assert env["DMS_SERVING_DEADLINE_S"] == "226"
        assert all(v == "1" for k, v in env.items() if k.startswith("DMS_") and v in "01")
    assert "--ai-first" in seen[3][0] and "--ai-first" not in seen[0][0]
    assert body["rows"][3]["kind"] == "profile"
    row = body["rows"][1]
    assert row["correct"] == 40 and row["correct_after_yes"] == 1
    assert row["timeouts"] == 1 and row["p50_s"] == 20.0
    assert row["by_code"] == {"serving_deadline": 1, "unverified_join": 1}
    md = (tmp_path / "ablation.md").read_text()
    assert "ai-first (profile)" in md and "3/37/0/12" in md
    # Config names are recorded; values are not.
    text = (tmp_path / "ablation.json").read_text()
    assert "DMS_OV_SERVICE_TOKEN_FILE" in text and "C:/secret/path" not in text


def test_budget_stop_fires_at_configured_usd(tmp_path: Path) -> None:
    seen: list[tuple[list[str], dict[str, str]]] = []
    spend = iter([0.0, 3.4, 3.4, 6.8, 6.8, 10.2])
    body = ablate.run(
        ["off", "DMS_A", "DMS_B", "DMS_C"],
        ["c52"],
        tmp_path,
        budget_usd=10.0,
        checkout=ROOT,
        python="py",
        usage=lambda since: {"usd": next(spend, 10.2)},
        runner=_fake_runner(seen),
        base_env={},
    )
    # off (0+3.38<=10), DMS_A (3.4+3.38<=10), then DMS_B would reach 10.18 > 10.
    assert [row["arm"] for row in body["rows"]] == ["off", "DMS_A"]
    assert body["stopped"] and "before c52/DMS_B" in body["stopped"]


def test_an_arm_that_grades_nothing_stops_the_run(tmp_path: Path) -> None:
    calls: list[str] = []

    def refused(argv: Sequence[str], env: Mapping[str, str], cwd: Path) -> int:
        calls.append(env.get("TMPDIR", ""))
        return 2

    body = ablate.run(
        ["off", "DMS_A", "DMS_B"],
        ["c52"],
        tmp_path,
        budget_usd=100,
        checkout=ROOT,
        python="py",
        usage=lambda since: {"usd": 0.0},
        runner=refused,
        base_env={},
    )
    assert len(calls) == 1
    assert body["stopped"].startswith("not graded: c52/off")
    assert "NOT GRADED exit=2" in (tmp_path / "ablation.md").read_text()


def test_a_refused_preflight_is_retried(tmp_path: Path) -> None:
    calls: list[int] = []
    seen: list[tuple[list[str], dict[str, str]]] = []
    graded = _fake_runner(seen)

    def flaky(argv: Sequence[str], env: Mapping[str, str], cwd: Path) -> int:
        calls.append(1)
        log = Path(env["TMPDIR"]) / "grade52.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        if len(calls) < 3:
            log.write_text("grade52 armed: REFUSED freeroute_unarmed: x")
            return 1
        log.write_text("ok")
        return graded(argv, env, cwd)

    waits: list[float] = []
    body = ablate.run(
        ["off"],
        ["c52"],
        tmp_path,
        budget_usd=100,
        checkout=ROOT,
        python="py",
        usage=lambda since: {"usd": 0.0},
        runner=flaky,
        base_env={},
        sleep=waits.append,
    )
    assert len(calls) == 3 and waits == [60.0, 60.0]
    assert body["rows"][0]["graded"] and body["stopped"] is None


def test_non_flag_name_refused() -> None:
    with pytest.raises(SystemExit):
        ablate.arm_env({}, "DMS_DEMO_FALLBACK=0")
    with pytest.raises(SystemExit):
        ablate.arm_env({}, "rm -rf")


def test_price_events_marks_estimates() -> None:
    events = [
        {"created_at": 5, "status": 200, "total_tokens": 10},
        {"created_at": 5, "status": 200, "cost_usd": 0.5, "total_tokens": 10},
        {"created_at": 5, "status": 400},
        {"created_at": 1, "status": 200, "cost_usd": 9.0},
    ]
    got = ablate.price_events(events, since=2, usd_per_call=0.1)
    assert got["usd"] == 0.6 and got["estimated_calls"] == 1 and got["calls"] == 3


def test_ai_refusal_is_graded_from_the_capture_and_resume_skips_it(tmp_path: Path) -> None:
    """grade52 refuses a run with ai=0. That capture is graded by the checkout's grader."""
    calls: list[str] = []
    art = tmp_path / "c52" / "off" / "grade52"

    def refused_ai(argv: Sequence[str], env: Mapping[str, str], cwd: Path) -> int:
        calls.append("run")
        art.mkdir(parents=True, exist_ok=True)
        head = {"mode": "failed", "n_captured": 1, "reason": "FAIL ai_lane_not_reached: x"}
        (art / ablate.FAILED_CAPTURE).write_text(json.dumps(head) + "\n{}\n")
        return 1

    def fake_regrade(a: Path, checkout: Path, python: str, expected_n: int) -> bool:
        assert expected_n == 1
        report = {
            "dms_sha": "b" * 40,
            "correct": 1,
            "wrong": 0,
            "split": {"ai": 0, "rule": 1, "unattributed": 0, "abstain": 0},
            "refused_by_grade52": "FAIL ai_lane_not_reached: x",
            "cases": [{"id": "q", "bucket": "CORRECT", "abstain_code": None}],
        }
        (a / ablate.REGRADED).write_text(json.dumps(report))
        return True

    real = ablate.regrade_ai_refusal
    ablate.regrade_ai_refusal = fake_regrade
    try:
        kwargs = dict(
            budget_usd=100,
            checkout=ROOT,
            python="py",
            usage=lambda since: {"usd": 0.0},
            runner=refused_ai,
            asks_per_arm=1,
            base_env={},
        )
        body = ablate.run(["off"], ["c52"], tmp_path, **kwargs)
        again = ablate.run(["off"], ["c52"], tmp_path, **kwargs)
    finally:
        ablate.regrade_ai_refusal = real
    assert calls == ["run"]  # the second run reused the artifact
    for result in (body, again):
        row = result["rows"][0]
        assert row["graded"] and row["correct"] == 1
        assert row["refused_by_grade52"] == "ai_lane_not_reached"
        assert result["stopped"] is None
    assert "grade52 refused; graded from capture" in (tmp_path / "ablation.md").read_text()


def test_other_refusals_are_not_regraded(tmp_path: Path) -> None:
    art = tmp_path / "grade52"
    art.mkdir()
    head = {"mode": "failed", "n_captured": 52, "reason": "cortex_unreachable"}
    (art / ablate.FAILED_CAPTURE).write_text(json.dumps(head) + "\n")
    assert ablate.regrade_ai_refusal(art, ROOT, "py", 52) is False
    head["reason"] = "FAIL ai_lane_not_reached"
    head["n_captured"] = 30
    (art / ablate.FAILED_CAPTURE).write_text(json.dumps(head) + "\n")
    assert ablate.regrade_ai_refusal(art, ROOT, "py", 52) is False
