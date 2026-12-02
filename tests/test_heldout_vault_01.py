"""Held-out vault. Synthetic questions only. No live model and no pack text."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts" / "verify"))

from evals.heldout.arms import DMS_FLAGS_ON  # noqa: E402
from evals.heldout.check import self_check  # noqa: E402
from evals.heldout.engine import nightly  # noqa: E402
from evals.heldout.gold import load_sector, load_spider  # noqa: E402
from evals.heldout.report import path_of  # noqa: E402


def test_frozen_cli_stays_disarmed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.request

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("paid call")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    db = tmp_path / "shop" / "shop.sqlite"
    db.parent.mkdir()
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE items (n INTEGER)")
    con.execute("INSERT INTO items VALUES (1)")
    con.commit()
    con.close()
    questions = tmp_path / "questions.json"
    reference = tmp_path / "reference.json"
    questions.write_text(
        json.dumps([{"id": "a", "db_id": "shop", "question": "count", "granted": ["items"]}]),
        encoding="utf-8",
    )
    reference.write_text(
        json.dumps([{"id": "a", "sql": "SELECT n FROM items", "rows": [[1]], "expect": "answer"}]),
        encoding="utf-8",
    )

    def _sha(path: Path) -> str:
        return __import__("hashlib").sha256(path.read_bytes()).hexdigest()

    from evals.heldout.__main__ import main

    code = main(
        [
            "frozen",
            "--questions",
            str(questions),
            "--questions-sha256",
            _sha(questions),
            "--reference",
            str(reference),
            "--reference-sha256",
            _sha(reference),
            "--db-root",
            str(tmp_path),
            "--dest",
            str(tmp_path / "out"),
        ]
    )
    assert code == 0
    assert "live eval disarmed (founder cost freeze)" in capsys.readouterr().out
    assert not (tmp_path / "out" / "frozen.json").exists()


def test_self_check_passes() -> None:
    assert self_check() == 0


def test_nightly_names_missing_secrets_and_hides_values(capsys: pytest.CaptureFixture[str]) -> None:
    planted = "ov_should_not_appear"
    code = nightly(
        Path("/tmp/heldout-not-used"),
        {"DMS_HELDOUT_VAULT": "1", "OPENVAULT_API_KEY": planted},
    )
    assert code == 1
    text = capsys.readouterr().out
    assert "OPENVAULT_URL" in text
    assert "DBGPT_API_BASE" in text
    assert "DMS_API_BASE_FLAGS_ON" in text
    assert planted not in text


def test_nightly_stays_off_unless_the_flag_is_exactly_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert nightly(Path("/tmp/heldout-not-used"), {"DMS_HELDOUT_VAULT": "true"}) == 2
    assert "No ask was sent" in capsys.readouterr().out


def test_sector_slot_and_spider_subset(tmp_path: Path) -> None:
    db = tmp_path / "sector" / "sqlite" / "mill" / "mill.sqlite"
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE lots (n INTEGER)")
    con.execute("INSERT INTO lots VALUES (2)")
    con.commit()
    con.close()
    (tmp_path / "sector" / "questions.jsonl").write_text(
        json.dumps({"id": "s1", "db_id": "mill", "question": "n", "SQL": "SELECT n FROM lots"})
        + "\n",
        encoding="utf-8",
    )
    questions, root = load_sector(tmp_path / "sector")
    assert root.name == "sqlite"
    assert questions[0]["gold_sql"].startswith("SELECT")
    assert questions[0]["split"] in {"open", "sealed"}

    lite = tmp_path / "spider"
    local = lite / "spider2-lite" / "resource" / "databases" / "spider2-localdb"
    local.mkdir(parents=True)
    sqlite = local / "shop.sqlite"
    con = sqlite3.connect(sqlite)
    con.execute("CREATE TABLE t (n INTEGER)")
    con.commit()
    con.close()
    gold = lite / "spider2-lite" / "evaluation_suite" / "gold" / "sql"
    gold.mkdir(parents=True)
    (gold / "local001.sql").write_text("SELECT n FROM t\n", encoding="utf-8")
    (lite / "spider2-lite" / "spider2-lite.jsonl").write_text(
        json.dumps(
            {"instance_id": "local001", "db": "shop", "question": "n"}
        )
        + "\n"
        + json.dumps(
            {"instance_id": "cloud001", "db": "snow.public.data", "question": "x"}
        )
        + "\n",
        encoding="utf-8",
    )
    loaded, db_root, counts = load_spider(lite)
    assert db_root == local
    assert len(loaded) == 1
    assert loaded[0]["gold_sql"].startswith("SELECT")
    assert counts["excluded"] == 1


def test_path_matches_grade52_on_stamps() -> None:
    import grade52

    ai = {
        "plan_origin": "generate_sql",
        "ladder_rung": "plan",
        "served_model": "routed",
        "sql_used": "SELECT 1",
        "abstained": False,
    }
    rule = {
        "plan_origin": "compile",
        "badge": "compile",
        "sql_used": "SELECT 1",
        "abstained": False,
    }
    abstain = {"abstained": True, "badge": "ABSTAIN"}
    assert path_of(ai) == grade52.served_route(ai, "SELECT 1") == "ai"
    assert path_of(rule) == grade52.served_route(rule, "SELECT 1") == "rule"
    assert path_of(abstain) == grade52.served_route(abstain, None) == "abstain"
    flags = tuple(sorted(name for name, value in grade52.AI_FIRST_FLAGS.items() if value == "1"))
    assert tuple(sorted(DMS_FLAGS_ON)) == flags


def test_runtime_sources_do_not_name_the_vault() -> None:
    banned = ("evals.heldout", "evals/heldout")
    for base in (ROOT / "apps", ROOT / "packages"):
        for path in base.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            for token in banned:
                assert token not in text, path


def test_workflows_fail_loud_and_are_scheduled() -> None:
    bird = (ROOT / ".github" / "workflows" / "bird-nightly.yml").read_text(encoding="utf-8")
    live = (ROOT / ".github" / "workflows" / "generality-live.yml").read_text(encoding="utf-8")
    assert "schedule:" in bird and "schedule:" in live
    assert "vars.DMS_BIRD_HARNESS == '1'" not in bird
    assert "exit 1" in bird and "exit 1" in live
    message = "live eval disarmed (founder cost freeze)"
    assert message in bird and message in live
    gate = '[ "${DMS_LIVE_EVAL_ARMED}" != "1" ]'
    assert gate in bird and gate in live
    assert 'GITHUB_EVENT_NAME' in bird and "schedule" in bird
    for name in (
        "OPENVAULT_URL",
        "OPENVAULT_API_KEY",
        "DMS_API_BASE",
        "DMS_API_BASE_FLAGS_ON",
        "DBGPT_API_BASE",
        "DMS_SQLITE_SOURCE_ROOT",
    ):
        assert name in bird
    assert "claude" not in bird
