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
    # Only =0 is a value: =1 is the bare name, anything else is not a flag arm.
    for bad in ("rm -rf", "DMS_DEMO_FALLBACK=1", "DMS_X=2", "DMS_X=", "DMS_X=0=0", "dms_x=0"):
        with pytest.raises(SystemExit):
            ablate.arm_env({}, bad)


def test_zero_arm_turns_off_a_flag_that_is_on_unless_zero() -> None:
    """DMS_RULES_LEGACY is on unless it is the digit 0: the scrub alone leaves it on,
    so the arm has to set 0. The rest of the profile is set to 1 as before."""
    base = {**BASE, "DMS_RULES_LEGACY": "1"}
    env = ablate.arm_env(base, "DMS_AI_FIRST+DMS_QUALIFIER_AI+DMS_RULES_LEGACY=0")
    flags = {k: v for k, v in env.items() if k.startswith("DMS_") and v in ("0", "1")}
    assert flags == {"DMS_AI_FIRST": "1", "DMS_QUALIFIER_AI": "1", "DMS_RULES_LEGACY": "0"}
    assert ablate.arm_env(BASE, "DMS_RULES_LEGACY=0")["DMS_RULES_LEGACY"] == "0"
    assert ablate.arm_flags("DMS_A+DMS_B=0") == ["DMS_A", "DMS_B"]
    with pytest.raises(SystemExit, match="twice"):
        ablate.arm_settings("DMS_A+DMS_A=0")
    # DMS_AI_FIRST=0 is not "names DMS_AI_FIRST": grade52 must not keep it on.
    keep = ablate.grade_argv("py", ROOT, "DMS_AI_FIRST+DMS_RULES_LEGACY=0", ablate.PACK_C52)
    assert "--keep-ai-first" in keep
    assert "--keep-ai-first" not in ablate.grade_argv("py", ROOT, "DMS_AI_FIRST=0", "c52")
    # Its artifacts land apart from the =1 arm's.
    assert ablate._slug("DMS_RULES_LEGACY=0") != ablate._slug("DMS_RULES_LEGACY")


def test_fde_companies_narrow_the_pack_and_reach_foreign_armed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    qs = ablate.pack_questions(ROOT, ablate.PACK_FDE, ["hr", "retail"])
    assert len(qs) == 37
    assert "rt01_active_skus_by_category" in qs and all(qid.startswith(("hr", "rt")) for qid in qs)
    with pytest.raises(SystemExit, match="unknown FDE company"):
        ablate.pack_questions(ROOT, ablate.PACK_FDE, ["pharmacy"])
    argv = ablate.grade_argv("py", ROOT, "DMS_AI_FIRST", ablate.PACK_FDE, ["hr", "retail"])
    assert argv[2:] == ["--pack", "fde", "--companies", "hr,retail", "--keep-ai-first"]
    monkeypatch.setenv("OPENVAULT_URL", "http://127.0.0.1:1")
    with pytest.raises(SystemExit, match="needs the fde pack"):
        ablate.main(
            [
                "--flags",
                "off",
                "--packs",
                "c52",
                "--companies",
                "hr",
                "--budget-usd",
                "1",
                "--out",
                "unused",
            ]
        )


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


# MEASURE-ARMED-01: profile arms, the dms#716 exclusion (fail closed), repeats.

HEX = "a" * 64


def test_profile_arm_sets_every_named_flag_and_nothing_else() -> None:
    env = ablate.arm_env(BASE, "DMS_AI_FIRST+DMS_ASK_ENGINE_LAKE+DMS_QUALIFIER_AI")
    flags = {k: v for k, v in env.items() if k.startswith("DMS_") and v in ("0", "1")}
    assert flags == {"DMS_AI_FIRST": "1", "DMS_ASK_ENGINE_LAKE": "1", "DMS_QUALIFIER_AI": "1"}
    assert ablate.arm_kind("DMS_A+DMS_B") == "profile" and ablate.arm_kind("DMS_A") == "flag"
    for bad in ("DMS_A+rm", "DMS_A+DMS_A", "DMS_A+"):
        with pytest.raises(SystemExit):
            ablate.arm_flags(bad)


def _hasher(reads: bool = True, hashes: dict[str, str] | None = None):
    def run(questions):
        if not reads:
            return {"reads_exclusion": False, "error": "No module named feedback_learn"}
        return {"reads_exclusion": True, "hashes": hashes or {q: HEX for q in questions}}

    return run


def test_exclusion_refuses_unset_unreadable_or_malformed(tmp_path: Path) -> None:
    qs = {"q1": "How many SKUs?"}
    with pytest.raises(SystemExit, match="not set"):
        ablate.exclusion_check({}, qs, checkout=ROOT, python="py", hasher=_hasher())
    missing = {ablate.EXCLUSION_ENV: str(tmp_path / "nope.txt")}
    with pytest.raises(SystemExit, match="unreadable"):
        ablate.exclusion_check(missing, qs, checkout=ROOT, python="py", hasher=_hasher())
    for body in ("", "not-a-hash\n"):
        f = tmp_path / "h.txt"
        f.write_text(body)
        with pytest.raises(SystemExit, match="sha256 lines"):
            ablate.exclusion_check(
                {ablate.EXCLUSION_ENV: str(f)}, qs, checkout=ROOT, python="py", hasher=_hasher()
            )


def test_exclusion_refuses_a_checkout_that_does_not_read_it(tmp_path: Path) -> None:
    f = tmp_path / "h.txt"
    f.write_text(HEX + "\n")
    with pytest.raises(SystemExit, match="does not read"):
        ablate.exclusion_check(
            {ablate.EXCLUSION_ENV: str(f)},
            {"q1": "x"},
            checkout=ROOT,
            python="py",
            hasher=_hasher(reads=False),
        )


def test_exclusion_refuses_an_uncovered_question_and_stamps_a_covered_run(tmp_path: Path) -> None:
    f = tmp_path / "h.txt"
    f.write_text(HEX + "\n")
    env = {ablate.EXCLUSION_ENV: str(f)}
    with pytest.raises(SystemExit, match="1 pack questions are not in"):
        ablate.exclusion_check(
            env,
            {"q1": "x", "q2": "y"},
            checkout=ROOT,
            python="py",
            hasher=_hasher(hashes={"q1": HEX, "q2": "b" * 64}),
        )
    stamp = ablate.exclusion_check(env, {"q1": "x"}, checkout=ROOT, python="py", hasher=_hasher())
    assert stamp["n_hashes"] == 1 and stamp["covered"] == 1 and len(stamp["file_sha256"]) == 64


def test_the_real_checkout_hasher_reports_whether_main_reads_the_exclusion() -> None:
    got = ablate._checkout_hasher(ROOT, sys.executable)({"q1": "How many SKUs?"})
    # Before dms#716 lands this is False and the run refuses; after, every id is hashed.
    assert got["reads_exclusion"] in (True, False)
    if got["reads_exclusion"]:
        assert len(got["hashes"]["q1"]) == 64


def test_repeats_write_a_noise_band_and_a_dry_run_is_unquotable(tmp_path: Path) -> None:
    seen: list[tuple[list[str], dict[str, str]]] = []
    body = ablate.run(
        ["off"],
        ["c52"],
        tmp_path,
        budget_usd=100,
        checkout=ROOT,
        python="py",
        usage=lambda since: {"usd": 0.0},
        runner=_fake_runner(seen),
        base_env={},
        runs=3,
        exclusion=None,
    )
    assert len(seen) == 3
    assert [Path(env["TMPDIR"]).name for _a, env in seen] == ["r1", "r2", "r3"]
    assert body["noise"] == [
        {
            "pack": "c52",
            "arm": "off",
            "repeats": 3,
            "correct": [40, 40, 40],
            "min": 40,
            "max": 40,
            "band": 0,
        }
    ]
    assert all(row["quotable"] is False for row in body["rows"])
    md = (tmp_path / "ablation.md").read_text()
    assert "unquotable" in md and "Eval exclusion: NONE" in md and "| c52 | off | 3 |" in md


def test_budget_uses_the_pack_size(tmp_path: Path) -> None:
    body = ablate.run(
        ["off"],
        ["big"],
        tmp_path,
        budget_usd=5.0,
        checkout=ROOT,
        python="py",
        usage=lambda since: {"usd": 0.0},
        runner=_fake_runner([]),
        base_env={},
        asks_by_pack={"big": 172},
        usd_per_ask=0.05,
        exclusion={"file_sha256": HEX, "n_hashes": 172, "covered": 172},
    )
    assert body["rows"] == [] and "est 8.60" in body["stopped"]


def test_a_pack_path_slugs_to_its_folder_name_with_either_separator() -> None:
    assert ablate._slug("C:/tmp/scratch/probe5") == "probe5"
    assert ablate._slug(r"C:\tmp\scratch\probe5" + "\\") == "probe5"
    assert ablate._slug("DMS_A+DMS_B") == "DMS_A_DMS_B" and ablate._slug("c52") == "c52"


def test_price_events_reads_openvault_est_cost_usd() -> None:
    events = [
        {"created_at": 5, "status": 200, "est_cost_usd": 0.0125},
        {"created_at": 5, "status": 200},
    ]
    got = ablate.price_events(events, since=2, usd_per_call=0.1)
    assert got["usd"] == 0.1125 and got["estimated_calls"] == 1


def test_fde_pack_questions_cover_every_company_once() -> None:
    qs = ablate.pack_questions(ROOT, ablate.PACK_FDE)
    companies = sorted(p.parent.name for p in (ROOT / ablate.FDE_DIR).glob("*/questions.yaml"))
    assert len(companies) == 5
    assert len(qs) == 90
    assert all(text.strip() for text in qs.values())
    assert "rt01_active_skus_by_category" in qs


def test_fde_pack_refuses_a_repeated_id(tmp_path: Path) -> None:
    for company in ("a", "b"):
        d = tmp_path / ablate.FDE_DIR / company
        d.mkdir(parents=True)
        (d / "questions.yaml").write_text(
            "questions:\n  - id: same\n    question: How many?\n", encoding="utf-8"
        )
    with pytest.raises(SystemExit, match="repeats: same"):
        ablate.pack_questions(tmp_path, ablate.PACK_FDE)


def test_fde_pack_runs_foreign_armed_not_grade52() -> None:
    argv = ablate.grade_argv("py", ROOT, "DMS_QUALIFIER_AI", ablate.PACK_FDE)
    assert argv[1].endswith("foreign_armed.py")
    assert argv[2:] == ["--pack", "fde"]
    assert ablate.grade_argv("py", ROOT, "off", ablate.PACK_C52)[1].endswith("grade52.py")


def test_ai_first_on_fde_is_refused_before_any_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENVAULT_URL", "http://127.0.0.1:1")
    with pytest.raises(SystemExit, match="ai-first"):
        ablate.grade_argv("py", ROOT, ablate.ARM_AI_FIRST, ablate.PACK_FDE)
    with pytest.raises(SystemExit, match="ai-first"):
        ablate.main(
            [
                "--flags",
                "off,ai-first",
                "--packs",
                "fde",
                "--budget-usd",
                "1",
                "--out",
                str(tmp_path),
            ]
        )


def test_an_arm_naming_ai_first_keeps_it_through_the_armed_scrub() -> None:
    """grade52's armed scrub pops DMS_AI_FIRST; an arm that names it passes --keep-ai-first."""
    arm = "DMS_AI_FIRST+DMS_ASK_ENGINE_LAKE+DMS_QUALIFIER_AI+DMS_SCALE_BUDGET"
    c52 = ablate.grade_argv("py", ROOT, arm, ablate.PACK_C52)
    fde = ablate.grade_argv("py", ROOT, arm, ablate.PACK_FDE)
    assert c52[-1] == "--keep-ai-first" and "--ai-first" not in c52
    assert fde[2:] == ["--pack", "fde", "--keep-ai-first"]
    for other in ("off", "DMS_SCALE_BUDGET", "DMS_AI_FIRSTISH"):
        assert "--keep-ai-first" not in ablate.grade_argv("py", ROOT, other, ablate.PACK_C52)
        assert "--keep-ai-first" not in ablate.grade_argv("py", ROOT, other, ablate.PACK_FDE)
    assert ablate.grade_argv("py", ROOT, ablate.ARM_AI_FIRST, ablate.PACK_C52)[-1] == "--ai-first"
