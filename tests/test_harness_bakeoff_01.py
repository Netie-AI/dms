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
from evals.heldout.engine import post_json  # noqa: E402
from evals.heldout.frozen import file_sha256, load_frozen  # noqa: E402


def _sha(path: Path) -> str:
    return file_sha256(path)


def test_stub_bakeoff_writes_rca_and_keeps_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("paid call")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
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
    assert (dest / "rca" / "plain" / "q01.md").is_file()
    jsonl = (dest / "rca.jsonl").read_text(encoding="utf-8")
    assert '"label": "wrong"' in jsonl
    assert "judge" in jsonl


def test_stop_on_fail_halts_that_arm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("paid call")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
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
    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("paid call")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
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
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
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
    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("paid call")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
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
    for arm in HARNESS_ARMS:
        stats = report["arms"][arm]
        assert stats["n"] == 60
        assert stats["wrong"] == 0
        assert stats["counted_correct"] == 60


def test_runtime_does_not_import_langgraph() -> None:
    banned = ("langgraph", "langchain")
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
