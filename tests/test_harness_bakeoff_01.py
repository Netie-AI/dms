"""Harness bake-off. Synthetic shop only. No live model and no pack text."""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from evals.heldout.__main__ import main  # noqa: E402
from evals.heldout.arms import HARNESS_ARMS  # noqa: E402
from evals.heldout.bakeoff import (  # noqa: E402
    build_shop,
    missing_bakeoff_secrets,
    score_live_bakeoff,
    stub_replies,
)
from evals.heldout.dsh_arm import rewrite_chat_body  # noqa: E402
from evals.heldout.dsh_sql import (  # noqa: E402
    SqlToolError,
    describe_table,
    list_tables,
    run_sql,
)
from evals.heldout.engine import post_json  # noqa: E402
from evals.heldout.frozen import file_sha256, load_frozen  # noqa: E402
from evals.heldout.rca import STAGES  # noqa: E402
from evals.heldout.report import format_count_ci  # noqa: E402


def _sha(path: Path) -> str:
    return file_sha256(path)


def _disarm(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("paid call")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    monkeypatch.setattr("evals.heldout.dsh_arm.launch_dsh", _boom)


def test_stub_bakeoff_writes_rca_and_keeps_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _disarm(monkeypatch)
    paths = build_shop(tmp_path, 5)
    items = load_frozen(
        paths["questions"],
        _sha(paths["questions"]),
        paths["reference"],
        _sha(paths["reference"]),
        paths["db_root"],
    )
    stub = tmp_path / "stub.json"
    stub.write_text(
        json.dumps(stub_replies(items, plant_wrong="q01"), ensure_ascii=True),
        encoding="utf-8",
    )
    dest = tmp_path / "out"
    code = main(
        [
            "bakeoff",
            "--questions",
            str(paths["questions"]),
            "--questions-sha256",
            _sha(paths["questions"]),
            "--reference",
            str(paths["reference"]),
            "--reference-sha256",
            _sha(paths["reference"]),
            "--db-root",
            str(paths["db_root"]),
            "--dest",
            str(dest),
            "--stub",
            str(stub),
            "--one-by-one",
        ]
    )
    assert code == 0
    report = json.loads((dest / "bakeoff.json").read_text(encoding="utf-8"))
    for arm in HARNESS_ARMS:
        stats = report["arms"][arm]
        assert stats["wrong"] == 1
        assert stats["counted_correct"] == 4
        assert stats["counted_correct"] + stats["wrong"] + stats["abstain"] == stats["n"]
    text = (dest / "bakeoff.txt").read_text(encoding="utf-8")
    assert "q01" in text
    assert f"correct {format_count_ci(4, 5)}" in text
    assert f"wrong {format_count_ci(1, 5)}" in text
    assert "rca_by_stage" in text
    for name in STAGES:
        assert f"{name} n=" in text
    assert (dest / "rca" / "plain" / "q01.md").is_file()
    assert (dest / "rca" / "dsh" / "q01.md").is_file()
    jsonl = (dest / "rca.jsonl").read_text(encoding="utf-8")
    assert '"label": "wrong"' in jsonl
    assert "self-check" in jsonl
    assert "judge" not in jsonl


def test_stop_on_fail_halts_that_arm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _disarm(monkeypatch)
    paths = build_shop(tmp_path, 5)
    items = load_frozen(
        paths["questions"],
        _sha(paths["questions"]),
        paths["reference"],
        _sha(paths["reference"]),
        paths["db_root"],
    )
    stub = tmp_path / "stub.json"
    stub.write_text(
        json.dumps(stub_replies(items, plant_wrong="q01"), ensure_ascii=True),
        encoding="utf-8",
    )
    dest = tmp_path / "out"
    code = main(
        [
            "bakeoff",
            "--questions",
            str(paths["questions"]),
            "--questions-sha256",
            _sha(paths["questions"]),
            "--reference",
            str(paths["reference"]),
            "--reference-sha256",
            _sha(paths["reference"]),
            "--db-root",
            str(paths["db_root"]),
            "--dest",
            str(dest),
            "--stub",
            str(stub),
            "--stop-on-fail",
        ]
    )
    assert code == 0
    report = json.loads((dest / "bakeoff.json").read_text(encoding="utf-8"))
    for arm in HARNESS_ARMS:
        assert report["arms"][arm]["n"] == 1
        assert report["arms"][arm]["wrong"] == 1


def test_frozen_one_by_one_writes_rca(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _disarm(monkeypatch)
    paths = build_shop(tmp_path, 2)
    items = load_frozen(
        paths["questions"],
        _sha(paths["questions"]),
        paths["reference"],
        _sha(paths["reference"]),
        paths["db_root"],
    )
    canned = {
        "claude": {},
        "deepseek": {},
        "qwen": {},
    }
    for item in items:
        qid = str(item["id"])
        row = {
            "sql": "SELECT 0" if qid == "q01" else item["reference_sql"],
            "decision": "answer",
            "est_cost_usd": 0.001,
        }
        for arm in canned:
            canned[arm][qid] = row
    stub = tmp_path / "stub.json"
    stub.write_text(json.dumps(canned), encoding="utf-8")
    dest = tmp_path / "out"
    code = main(
        [
            "frozen",
            "--questions",
            str(paths["questions"]),
            "--questions-sha256",
            _sha(paths["questions"]),
            "--reference",
            str(paths["reference"]),
            "--reference-sha256",
            _sha(paths["reference"]),
            "--db-root",
            str(paths["db_root"]),
            "--dest",
            str(dest),
            "--stub",
            str(stub),
            "--one-by-one",
        ]
    )
    assert code == 0
    assert (dest / "rca" / "claude" / "q01.md").is_file()


def test_live_bakeoff_names_missing_secrets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _disarm(monkeypatch)
    planted = "ov_should_not_appear"
    paths = build_shop(tmp_path, 2)
    code = score_live_bakeoff(
        paths["questions"],
        _sha(paths["questions"]),
        paths["reference"],
        _sha(paths["reference"]),
        paths["db_root"],
        tmp_path / "out",
        {"OPENVAULT_API_KEY": planted},
        post_json,
    )
    assert code == 1
    text = capsys.readouterr().out
    assert "OPENVAULT_URL" in text
    assert planted not in text
    names = missing_bakeoff_secrets({"OPENVAULT_API_KEY": planted})
    assert names == ["OPENVAULT_URL"]


def test_shop60_stub_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _disarm(monkeypatch)
    # Canned 60/60 is not accuracy. dsh n=60, wrong=0 only because replies are canned.
    paths = build_shop(tmp_path, 60)
    items = load_frozen(
        paths["questions"],
        _sha(paths["questions"]),
        paths["reference"],
        _sha(paths["reference"]),
        paths["db_root"],
    )
    assert len(items) == 60
    stub = tmp_path / "stub.json"
    stub.write_text(json.dumps(stub_replies(items)), encoding="utf-8")
    dest = tmp_path / "out"
    code = main(
        [
            "bakeoff",
            "--shop",
            "60",
            "--dest",
            str(dest),
            "--stub",
            str(stub),
        ]
    )
    assert code == 0
    report = json.loads((dest / "bakeoff.json").read_text(encoding="utf-8"))
    text = (dest / "bakeoff.txt").read_text(encoding="utf-8")
    for arm in HARNESS_ARMS:
        stats = report["arms"][arm]
        assert stats["n"] == 60
        assert stats["wrong"] == 0
        assert stats["counted_correct"] == 60
        assert stats["correct_range"] == format_count_ci(60, 60)
        assert stats["wrong_range"] == format_count_ci(0, 60)
    assert "correct 60/60, 95% CI 93.9-99.9" in text
    assert "wrong 0/60, 95% CI 0.0-6.0" in text


def test_wilson_known_values_never_round_up() -> None:
    known = {
        (43, 60): "43/60, 95% CI 59.2-81.4",
        (0, 60): "0/60, 95% CI 0.0-6.0",
        (60, 60): "60/60, 95% CI 93.9-99.9",
        (1, 5): "1/5, 95% CI 3.6-62.4",
        (4, 5): "4/5, 95% CI 37.5-96.3",
    }
    for (k, n), want in known.items():
        got = format_count_ci(k, n)
        assert got == want
        lo = float(got.split("CI ")[1].split("-")[0])
        hi = float(got.split("-")[1])
        from evals.heldout.report import wilson

        bounds = wilson(k, n)
        assert bounds is not None
        assert lo <= bounds[0] * 100 + 1e-9
        assert hi <= bounds[1] * 100 + 1e-9


def test_max_wrong_aborts_and_keeps_rca(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _disarm(monkeypatch)
    paths = build_shop(tmp_path, 5)
    items = load_frozen(
        paths["questions"],
        _sha(paths["questions"]),
        paths["reference"],
        _sha(paths["reference"]),
        paths["db_root"],
    )
    stub = tmp_path / "stub.json"
    stub.write_text(
        json.dumps(
            stub_replies(items, plant_wrong=("q01", "q02", "q03")),
            ensure_ascii=True,
        ),
        encoding="utf-8",
    )
    dest = tmp_path / "out"
    code = main(
        [
            "bakeoff",
            "--questions",
            str(paths["questions"]),
            "--questions-sha256",
            _sha(paths["questions"]),
            "--reference",
            str(paths["reference"]),
            "--reference-sha256",
            _sha(paths["reference"]),
            "--db-root",
            str(paths["db_root"]),
            "--dest",
            str(dest),
            "--stub",
            str(stub),
            "--max-wrong",
            "1",
        ]
    )
    assert code == 1
    report = json.loads((dest / "bakeoff.json").read_text(encoding="utf-8"))
    assert report["aborted_max_wrong"] is True
    text = (dest / "bakeoff.txt").read_text(encoding="utf-8")
    assert "aborted max-wrong=1" in text
    assert "rca_by_stage" in text
    for name in STAGES:
        assert f"{name} n=" in text
    for arm in HARNESS_ARMS:
        stats = report["arms"][arm]
        assert stats["n"] == 1
        assert stats["wrong"] == 1
        assert stats["aborted_max_wrong"] is True
        assert (dest / "rca" / arm / "q01.md").is_file()
        assert not (dest / "rca" / arm / "q02.md").is_file()
    jsonl = (dest / "rca.jsonl").read_text(encoding="utf-8")
    assert "q01" in jsonl
    assert "q02" not in jsonl
    assert "self-check" in jsonl


def test_repeats_report_pass_at_k(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _disarm(monkeypatch)
    paths = build_shop(tmp_path, 5)
    items = load_frozen(
        paths["questions"],
        _sha(paths["questions"]),
        paths["reference"],
        _sha(paths["reference"]),
        paths["db_root"],
    )
    stub = tmp_path / "stub.json"
    stub.write_text(
        json.dumps(stub_replies(items, plant_wrong="q01"), ensure_ascii=True),
        encoding="utf-8",
    )
    dest = tmp_path / "out"
    code = main(
        [
            "bakeoff",
            "--questions",
            str(paths["questions"]),
            "--questions-sha256",
            _sha(paths["questions"]),
            "--reference",
            str(paths["reference"]),
            "--reference-sha256",
            _sha(paths["reference"]),
            "--db-root",
            str(paths["db_root"]),
            "--dest",
            str(dest),
            "--stub",
            str(stub),
            "--repeats",
            "2",
            "--max-wrong",
            "0",
        ]
    )
    assert code == 0
    report = json.loads((dest / "bakeoff.json").read_text(encoding="utf-8"))
    text = (dest / "bakeoff.txt").read_text(encoding="utf-8")
    for arm in HARNESS_ARMS:
        stats = report["arms"][arm]
        assert stats["n"] == 5
        assert stats["wrong"] == 1
        assert stats["pass_at_k"] == 4
        assert stats["k"] == 2
        assert stats["pass_at_k_range"] == format_count_ci(4, 5)
    assert "pass@2 4/5, 95% CI 37.5-96.3" in text


def test_runtime_does_not_import_langgraph_or_dsh() -> None:
    banned = ("langgraph", "langchain", "deepseek_harness")
    for base in (ROOT / "apps", ROOT / "packages"):
        for path in base.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped.startswith(("import ", "from ")):
                    continue
                lower = stripped.lower()
                for token in banned:
                    assert token not in lower, path


def test_live_bakeoff_names_missing_dsh_driver(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _disarm(monkeypatch)
    monkeypatch.setattr("evals.heldout.dsh_arm.dsh_driver_status", lambda: "")
    planted = "ov_should_not_appear"
    paths = build_shop(tmp_path, 2)
    code = score_live_bakeoff(
        paths["questions"],
        _sha(paths["questions"]),
        paths["reference"],
        _sha(paths["reference"]),
        paths["db_root"],
        tmp_path / "out",
        {"OPENVAULT_URL": "http://127.0.0.1:9", "OPENVAULT_API_KEY": planted},
        post_json,
    )
    assert code == 1
    text = capsys.readouterr().out
    assert "deepseek-harness-sdk" in text
    assert planted not in text


def test_dsh_translator_drops_model_and_injects_role() -> None:
    body = rewrite_chat_body(
        {
            "model": "claude",
            "messages": [{"role": "user", "content": "hi"}],
            "temperature": 0.2,
        },
        "claude",
    )
    assert body["role"] == "claude"
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert "model" not in body
    assert "temperature" not in body


def test_dsh_sql_refuses_payroll(tmp_path: Path) -> None:
    from evals.heldout.bakeoff import build_shop

    paths = build_shop(tmp_path, 1)
    db = paths["db_root"] / "shop" / "shop.sqlite"
    state = {
        "db": str(db),
        "granted": ["items", "customers", "orders"],
        "ungranted": ["payroll"],
        "row_cap": 8,
    }
    assert "payroll" not in list_tables(state)
    with pytest.raises(SqlToolError) as refused:
        describe_table(state, "payroll")
    assert refused.value.code == "ungranted"
    with pytest.raises(SqlToolError) as leaked:
        run_sql(state, "SELECT secret FROM payroll")
    assert leaked.value.code == "ungranted"
    rows = run_sql(state, "SELECT COUNT(*) FROM items")
    assert rows["rows"] == [(3,)]
