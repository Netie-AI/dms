"""EX-SUITE-01. Fake model. Tiny sqlite fixture. Not a BIRD or Spider score."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from bench.ex_suite import (  # noqa: E402
    BIRD98_IDS,
    BIRD98_N,
    EMPTY_SURFACE,
    EXIT_PASS,
    FLAG,
    SPIDER_SQLITE_N,
)
from bench.ex_suite.__main__ import main  # noqa: E402
from bench.ex_suite.model import (  # noqa: E402
    ModelConfigError,
    load_endpoint,
    redact,
    sql_from_reply,
    usage_of,
)
from bench.ex_suite.stats import (  # noqa: E402
    ci95_across_runs,
    ex_text,
    floor_count,
    mean_ex_floor,
    t_crit_975,
)
from bench.ex_suite.suite import (  # noqa: E402
    completeness,
    dry_run,
    filter_bird98,
    markdown_report,
    summarise_arm,
    tiny_fixture,
    write_outputs,
)

SECRET = "sk-test-leak-value-do-not-print"


def test_bird98_ids_are_fixed_and_count_98() -> None:
    assert BIRD98_N == 98
    assert SPIDER_SQLITE_N == 135
    assert BIRD98_IDS == tuple(range(98))
    assert len(set(BIRD98_IDS)) == 98


def test_ex_is_x_over_n_and_never_rounded_up() -> None:
    assert floor_count(2.9) == 2
    assert floor_count(72.999) == 72
    assert ex_text(72, 98) == "72/98"
    assert mean_ex_floor([72, 73, 72], 98) == (72, 98)
    assert mean_ex_floor([2, 2, 1], 2) == (1, 2)
    assert ex_text(*mean_ex_floor([2, 2, 1], 2)) == "1/2"


def test_ci95_across_three_runs_is_finite_and_n1_is_none() -> None:
    assert ci95_across_runs([0.5]) is None
    point = ci95_across_runs([0.7, 0.7, 0.7])
    assert point is not None
    assert point[0] == pytest.approx(0.7)
    assert point[1] == pytest.approx(0.7)
    interval = ci95_across_runs([0.5, 1.0, 0.5])
    assert interval is not None
    lo, hi = interval
    assert 0.0 <= lo <= 0.5 <= hi <= 1.0
    assert t_crit_975(2) == pytest.approx(4.30265272991)


def test_completeness_false_when_envelope_clips_rows() -> None:
    assert completeness(gold_n=2, pred_n=2, envelope_n=2, truncated=False) is True
    assert completeness(gold_n=2, pred_n=2, envelope_n=1, truncated=False) is False
    assert completeness(gold_n=2, pred_n=1, envelope_n=None, truncated=False) is False
    assert completeness(gold_n=2, pred_n=2, envelope_n=2, truncated=True) is False


def test_sql_and_usage_from_openai_and_anthropic() -> None:
    openai = {
        "choices": [{"message": {"content": "```sql\nSELECT 1\n```"}}],
        "usage": {"prompt_tokens": 9, "completion_tokens": 4, "cost": 0.02},
    }
    anthropic = {
        "content": [{"type": "text", "text": "SELECT 2"}],
        "usage": {"input_tokens": 6, "output_tokens": 3, "cost_usd": 0.03},
    }
    assert sql_from_reply(openai) == "SELECT 1"
    assert sql_from_reply(anthropic) == "SELECT 2"
    assert usage_of(openai) == {
        "prompt_tokens": 9,
        "completion_tokens": 4,
        "cost_usd": 0.02,
    }
    assert usage_of(anthropic) == {
        "prompt_tokens": 6,
        "completion_tokens": 3,
        "cost_usd": 0.03,
    }


def test_load_endpoint_reads_key_name_and_does_not_store_the_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_BENCH_MODEL_URL", "https://example.test/v1")
    monkeypatch.setenv("DMS_BENCH_MODEL_KIND", "openai")
    monkeypatch.setenv("DMS_BENCH_MODEL_KEY_ENV", "FAKE_BENCH_KEY")
    monkeypatch.setenv("DMS_BENCH_MODEL_NAME_SKIP", "no")
    monkeypatch.setenv("DMS_BENCH_MODEL", "unit-model")
    monkeypatch.setenv("FAKE_BENCH_KEY", SECRET)
    endpoint = load_endpoint()
    assert endpoint.key_env == "FAKE_BENCH_KEY"
    assert SECRET not in repr(endpoint)
    assert endpoint.model == "unit-model"
    monkeypatch.delenv("DMS_BENCH_MODEL_KIND")
    with pytest.raises(ModelConfigError, match="model_kind"):
        load_endpoint()


def test_redact_strips_key_values_not_names() -> None:
    env = {"FAKE_BENCH_KEY": SECRET, "DMS_BENCH_MODEL_KEY_ENV": "FAKE_BENCH_KEY"}
    text = redact(f"header Bearer {SECRET} env FAKE_BENCH_KEY", env)
    assert SECRET not in text
    assert "FAKE_BENCH_KEY" in text
    assert "[redacted]" in text


def test_filter_bird98_requires_every_id() -> None:
    rows = [
        {"question_id": i, "db_id": "shop", "question": "q", "SQL": "SELECT 1"}
        for i in range(98)
    ]
    got = filter_bird98(rows)
    assert [row["question_id"] for row in got] == list(range(98))
    with pytest.raises(ValueError, match="bird98_ids"):
        filter_bird98(rows[:97])


def test_summarise_arm_floors_mean_and_records_per_question_x_of_n() -> None:
    cases = []
    for run in range(3):
        cases.append(
            {
                "id": "q1",
                "arm": "baseline",
                "run": run,
                "outcome": "CORRECT",
                "complete": True,
                "seconds": 0.2,
            }
        )
        cases.append(
            {
                "id": "q2",
                "arm": "baseline",
                "run": run,
                "outcome": "CORRECT" if run < 2 else "WRONG",
                "complete": run < 2,
                "seconds": 0.4,
            }
        )
    summary = summarise_arm(
        cases, arm="baseline", n_questions=2, n_runs=3, dataset="dry-run", smoke=True
    )
    assert summary["ex_text"] == "1/2"
    assert summary["ex_runs"] == ["2/2", "2/2", "1/2"]
    assert summary["pass"] is False
    assert summary["target"] is None
    by_id = {row["id"]: row for row in summary["questions"]}
    assert by_id["q1"]["ex_text"] == "3/3"
    assert by_id["q2"]["ex_text"] == "2/3"


def test_dry_run_fake_model_writes_json_and_markdown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--dry-run", "--out", str(tmp_path), "--runs", "3"]) == EXIT_PASS
    out = capsys.readouterr().out
    assert "ex-suite dry-run ok" in out
    assert "Not PASS" in out
    assert "pass=false" in out
    assert SECRET not in out
    assert "sk-dry-run-not-a-real-key" not in out
    doc = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert doc["pass"] is False
    assert doc["n_runs"] == 3
    assert doc["n_questions"] == 2
    assert doc["smoke"] is True
    assert doc["surface"] == EMPTY_SURFACE
    arms = {row["arm"]: row for row in doc["arms"]}
    assert set(arms) == {"dms", "baseline"}
    for arm in arms.values():
        assert arm["ex_text"] == "2/2"
        assert arm["complete_text"] == "2/2"
        assert arm["ex_runs"] == ["2/2", "2/2", "2/2"]
        assert arm["ci95"] == [1.0, 1.0]
        assert arm["prompt_tokens"] == 24
        assert arm["completion_tokens"] == 18
        assert arm["cost_usd"] == pytest.approx(0.06)
        assert arm["latency_p50"] is not None
        assert arm["latency_p95"] is not None
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "EX: 2/2" in md
    assert "never rounded up" in md
    assert "sk-dry-run-not-a-real-key" not in md
    assert "sk-dry-run-not-a-real-key" not in (tmp_path / "report.json").read_text(
        encoding="utf-8"
    )


def test_dry_run_marks_incomplete_when_dms_clips_rows() -> None:
    doc = dry_run(n_runs=1, clip_q2=True)
    dms = next(row for row in doc["arms"] if row["arm"] == "dms")
    baseline = next(row for row in doc["arms"] if row["arm"] == "baseline")
    assert dms["ex_text"] == "2/2"
    assert dms["complete_text"] == "1/2"
    assert baseline["complete_text"] == "2/2"
    q2 = next(row for row in doc["cases"] if row["id"] == "q2" and row["arm"] == "dms")
    assert q2["complete"] is False
    assert q2["envelope_n"] == 1
    assert q2["pred_n"] == 2


def test_write_outputs_redacts_a_planted_key(tmp_path: Path) -> None:
    env = {"PLANTED_BENCH_KEY": SECRET, "DMS_BENCH_MODEL_KEY_ENV": "PLANTED_BENCH_KEY"}
    doc = {
        "kind": "dms.ex_suite",
        "ticket": "EX-SUITE-01",
        "git_sha": "abc",
        "dataset": "dry-run",
        "n_runs": 1,
        "n_questions": 1,
        "smoke": True,
        "pass": False,
        "target": None,
        "arms": [
            {
                "arm": "baseline",
                "ex_text": "1/1",
                "ex_mean": 1.0,
                "ex_runs": ["1/1"],
                "ci95": None,
                "complete_text": "1/1",
                "latency_p50": 0.1,
                "latency_p95": 0.1,
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "cost_usd": 0.0,
                "note": SECRET,
            }
        ],
        "cases": [],
        "surface": EMPTY_SURFACE,
    }
    write_outputs(tmp_path, doc, env)
    json_text = (tmp_path / "report.json").read_text(encoding="utf-8")
    md_text = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert SECRET not in json_text
    assert SECRET not in md_text
    assert "[redacted]" in json_text


def test_live_without_flag_sends_no_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    code = main(["--dataset", "bird98", "--questions", "missing.json", "--db-root", "x"])
    assert code == 2


def test_tiny_fixture_is_sqlite_not_corpus(tmp_path: Path) -> None:
    questions, db_root, spaces = tiny_fixture(tmp_path)
    assert len(questions) == 2
    assert (db_root / "shop" / "shop.sqlite").is_file()
    assert spaces["shop"] == "space-shop"
    report = markdown_report(
        {
            "git_sha": "abc",
            "dataset": "dry-run",
            "n_runs": 3,
            "smoke": True,
            "arms": [],
        }
    )
    assert "Not PASS" in report
    assert "never rounded up" in report
