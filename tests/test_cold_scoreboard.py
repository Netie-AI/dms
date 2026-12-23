"""DMS-COLD-SCOREBOARD-01. Synthetic sqlite only. No BIRD zip and no provider call."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "fde"))

from bench.scoreboard import FLAG, OFFLINE_LABEL, enabled, surface  # noqa: E402
from bench.scoreboard import adapters as ad  # noqa: E402
from bench.scoreboard.__main__ import EXIT_CONFIG, EXIT_OK, main  # noqa: E402
from bench.scoreboard.report import (  # noqa: E402
    build_scoreboard,
    drop_exceeds,
    ex_pair,
    format_ex,
    render_md,
    summarize_records,
)
from bench.scoreboard.run import (  # noqa: E402
    grade_db_missing,
    grade_live_dms,
    grade_offline,
    optional_ts_ex,
)

FIXTURE = ROOT / "tests" / "fixtures" / "cold_scoreboard" / "fixture.json"
BASELINE = ROOT / "tests" / "fixtures" / "cold_scoreboard" / "baseline.json"
_EMPTY = {"prompt": None, "envelope": None, "route": None}
_GOLD_MARK = "goldpin_NL107"


def _pack(tmp_path: Path) -> dict:
    return ad.load_fixture(FIXTURE, tmp_path / "dbs")


def test_flag_is_only_the_digit_1() -> None:
    assert enabled({}) is False
    assert enabled({FLAG: ""}) is False
    assert enabled({FLAG: "0"}) is False
    assert enabled({FLAG: "true"}) is False
    assert enabled({FLAG: "yes"}) is False
    assert enabled({FLAG: " 1 "}) is True


def test_flag_off_is_byte_identical(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    frozen = dict(_EMPTY)
    out = tmp_path / "live"
    code = main(["live", "--out", str(out), "--dms-api", "http://127.0.0.1:9"])
    captured = capsys.readouterr().out
    assert code == EXIT_CONFIG
    assert FLAG in captured
    assert "No ask was sent" in captured
    board = json.loads((out / "scoreboard.json").read_text(encoding="utf-8"))
    assert board["status"] == "not_run"
    assert board["n_total"] == 0
    assert board["datasets"] == []
    assert surface() == frozen == _EMPTY


def test_aggregation_ex_is_correct_over_total_never_rounded(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    records, expected = grade_offline(pack["questions"])
    assert expected == 6
    summary = summarize_records(records, expected=expected)
    assert summary["status"] == "COMPLETE"
    assert summary["n_total"] == 6
    synth = summary["datasets"][0]
    assert synth["id"] == "synthetic"
    assert synth["arm"] == "stub"
    assert synth["ex"] == {"correct": 3, "total": 6}
    assert format_ex(synth["ex"]) == "3/6"
    assert synth["correct"] == 2
    assert synth["rule_served"] == 1
    assert synth["wrong"] == 1
    assert synth["abstain"] == 1
    assert synth["error"] == 1
    by_db = {row["db_id"]: row for row in synth["databases"]}
    assert by_db["shop"]["ex"] == {"correct": 2, "total": 4}
    assert by_db["yard"]["ex"] == {"correct": 1, "total": 2}
    assert summary["p50_ms"] == 30
    assert summary["p95_ms"] == 100


def test_live_arms_are_not_mixed_into_one_ex(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    stub, expected = grade_offline(pack["questions"])
    assert expected == 6
    mixed: list[dict] = []
    for arm in ("dms", "plain"):
        for row in stub:
            copy = dict(row)
            copy["arm"] = arm
            mixed.append(copy)
    summary = summarize_records(mixed, expected=12)
    assert summary["status"] == "COMPLETE"
    assert summary["n_total"] == 12
    by_arm = {(row["id"], row["arm"]): row for row in summary["datasets"]}
    assert set(by_arm) == {("synthetic", "dms"), ("synthetic", "plain")}
    for row in by_arm.values():
        assert row["ex"] == {"correct": 3, "total": 6}
        by_db = {db["db_id"]: db for db in row["databases"]}
        assert by_db["shop"]["ex"] == {"correct": 2, "total": 4}
        assert by_db["yard"]["ex"] == {"correct": 1, "total": 2}
    md = render_md(
        {
            "mode": "live",
            "label": "live",
            "commit": "abc",
            "timestamp": "2026-12-18T00:00:00Z",
            "dms_version": "0.1.0",
            "pin": "0.1.0",
            "status": "COMPLETE",
            "reason": "",
            "n_total": 12,
            "infra_unscored": 0,
            "p50_ms": 30,
            "p95_ms": 100,
            "regressed": False,
            "datasets": summary["datasets"],
            "delta": [],
            "not_run": [],
        }
    )
    assert "6/12" not in md
    assert md.count("3/6") == 2


def test_delta_and_regression_detection(tmp_path: Path) -> None:
    assert drop_exceeds({"correct": 3, "total": 6}, {"correct": 3, "total": 6}, 0.0) is False
    assert drop_exceeds({"correct": 3, "total": 6}, {"correct": 2, "total": 6}, 0.0) is True
    assert drop_exceeds({"correct": 3, "total": 6}, {"correct": 2, "total": 6}, 0.2) is False
    assert drop_exceeds({"correct": 3, "total": 6}, {"correct": 2, "total": 6}, 0.16) is True
    pack = _pack(tmp_path)
    records, expected = grade_offline(pack["questions"])
    worse = [dict(row) for row in records]
    for row in worse:
        if row["id"] == "q_correct":
            row["ex"] = 0
            row["outcome"] = "WRONG"
            row["path"] = "ai"
    board = build_scoreboard(
        mode="offline",
        label=OFFLINE_LABEL,
        records=worse,
        expected=expected,
        baseline=json.loads(BASELINE.read_text(encoding="utf-8")),
        tolerance=0.0,
        pin="0.1.0",
    )
    assert board["regressed"] is True
    assert any(row["drop"] for row in board["delta"])


def test_partial_run_is_incomplete(tmp_path: Path) -> None:
    pack = _pack(tmp_path)
    questions = [dict(row) for row in pack["questions"]]
    questions[-1]["stub"] = {}
    records, expected = grade_offline(questions)
    assert expected == 6
    assert len(records) == 5
    summary = summarize_records(records, expected=expected)
    assert summary["status"] == "INCOMPLETE"
    assert summary["n_total"] == 5


def test_release_pin_is_recorded(tmp_path: Path) -> None:
    code = main(
        [
            "offline",
            "--out",
            str(tmp_path / "out"),
            "--fixture",
            str(FIXTURE),
            "--baseline",
            str(BASELINE),
            "--pin",
            "0.1.0-nl107",
            "--work",
            str(tmp_path / "work"),
        ]
    )
    assert code == EXIT_OK
    board = json.loads((tmp_path / "out" / "scoreboard.json").read_text(encoding="utf-8"))
    assert board["pin"] == "0.1.0-nl107"
    assert board["dms_version"]
    assert board["commit"]
    assert board["timestamp"].endswith("Z")


def test_no_gold_sql_or_rows_in_public_markdown(tmp_path: Path) -> None:
    code = main(
        [
            "offline",
            "--out",
            str(tmp_path / "out"),
            "--fixture",
            str(FIXTURE),
            "--baseline",
            str(BASELINE),
            "--work",
            str(tmp_path / "work"),
        ]
    )
    assert code == EXIT_OK
    md = (tmp_path / "out" / "scoreboard.md").read_text(encoding="utf-8")
    blob = (tmp_path / "out" / "scoreboard.json").read_text(encoding="utf-8")
    board = json.loads(blob)
    assert _GOLD_MARK not in md
    assert _GOLD_MARK not in blob
    assert "gold_sql" not in md
    assert "gold_sql" not in blob
    assert "SELECT COUNT(DISTINCT n)" not in md
    assert "SELECT nope FROM missing_table" not in md
    assert "(4,)" not in md
    assert board["label"] == OFFLINE_LABEL
    assert "offline stub, not an accuracy score" in md
    assert "\u2014" not in md and "\u2013" not in md
    for case in board["cases"]:
        assert "gold_sql" not in case
        assert "question" not in case
        assert "sql" not in case
        assert "rows" not in case


def test_end_to_end_offline_stub(tmp_path: Path) -> None:
    code = main(
        [
            "offline",
            "--out",
            str(tmp_path / "out"),
            "--fixture",
            str(FIXTURE),
            "--baseline",
            str(BASELINE),
            "--work",
            str(tmp_path / "work"),
        ]
    )
    assert code == EXIT_OK
    board = json.loads((tmp_path / "out" / "scoreboard.json").read_text(encoding="utf-8"))
    assert board["mode"] == "offline"
    assert board["status"] == "COMPLETE"
    assert board["pass"] is False
    assert board["not_pass"] is True
    assert board["regressed"] is False
    synth = board["datasets"][0]
    assert synth["ex"] == {"correct": 3, "total": 6}
    assert format_ex(synth["ex"]) == "3/6"
    md = (tmp_path / "out" / "scoreboard.md").read_text(encoding="utf-8")
    assert "3/6" in md
    shop = tmp_path / "work" / "synthetic" / "shop.sqlite"
    yard = tmp_path / "work" / "synthetic" / "yard.sqlite"
    assert shop.is_file() and yard.is_file()
    con = sqlite3.connect(f"file:{shop}?mode=ro", uri=True)
    try:
        n = con.execute("SELECT COUNT(*) FROM items").fetchone()
    finally:
        con.close()
    assert n == (5,)


def test_live_without_model_records_not_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.delenv("DMS_API_BASE", raising=False)
    monkeypatch.delenv("OPENVAULT_URL", raising=False)
    code = main(["live", "--out", str(tmp_path / "out")])
    assert code == EXIT_CONFIG
    board = json.loads((tmp_path / "out" / "scoreboard.json").read_text(encoding="utf-8"))
    assert board["status"] == "not_run"
    assert board["n_total"] == 0
    assert any("no model reachable" in str(row.get("reason")) for row in board["not_run"])
    assert board["datasets"] == []


def test_bird_and_spider_adapters(tmp_path: Path) -> None:
    bird = tmp_path / "minidev" / "MINIDEV"
    db = bird / "dev_databases" / "shop"
    db.mkdir(parents=True)
    con = sqlite3.connect(db / "shop.sqlite")
    con.executescript("CREATE TABLE items (n INTEGER); INSERT INTO items VALUES (1), (2);")
    con.commit()
    con.close()
    (bird / "mini_dev_sqlite.json").write_text(
        json.dumps(
            [
                {
                    "question_id": 1,
                    "db_id": "shop",
                    "question": "How many items?",
                    "SQL": "SELECT COUNT(*) FROM items",
                }
            ]
        ),
        encoding="utf-8",
    )
    loaded = ad.load_bird(tmp_path / "minidev")
    assert loaded["id"] == "bird"
    assert loaded["questions"][0]["id"] == "1"
    assert loaded["questions"][0]["gold_sql"].startswith("SELECT")

    spider = tmp_path / "spider"
    sdb = spider / "database" / "pets"
    sdb.mkdir(parents=True)
    con = sqlite3.connect(sdb / "pets.sqlite")
    con.executescript("CREATE TABLE pet (id INTEGER); INSERT INTO pet VALUES (1);")
    con.commit()
    con.close()
    (spider / "dev.json").write_text(
        json.dumps(
            [
                {
                    "db_id": "pets",
                    "question": "How many pets?",
                    "query": "SELECT COUNT(*) FROM pet",
                }
            ]
        ),
        encoding="utf-8",
    )
    loaded_s = ad.load_spider(spider)
    assert loaded_s["id"] == "spider"
    assert loaded_s["questions"][0]["db_id"] == "pets"

    _packs, absent = ad.datasets_from_paths(
        work=tmp_path / "w", bird=tmp_path / "missing-bird", spider=tmp_path / "missing-spider"
    )
    assert {row["dataset"] for row in absent} == {"bird", "spider"}


def test_missing_sqlite_stays_in_denominator(tmp_path: Path) -> None:
    bird = tmp_path / "minidev" / "MINIDEV"
    db = bird / "dev_databases" / "shop"
    db.mkdir(parents=True)
    con = sqlite3.connect(db / "shop.sqlite")
    con.executescript("CREATE TABLE items (n INTEGER); INSERT INTO items VALUES (1), (2);")
    con.commit()
    con.close()
    (bird / "mini_dev_sqlite.json").write_text(
        json.dumps(
            [
                {
                    "question_id": 1,
                    "db_id": "shop",
                    "question": "How many items?",
                    "SQL": "SELECT COUNT(*) FROM items",
                },
                {
                    "question_id": 2,
                    "db_id": "shop",
                    "question": "How many items again?",
                    "SQL": "SELECT COUNT(*) FROM items",
                },
                {
                    "question_id": 3,
                    "db_id": "gone",
                    "question": "How many missing?",
                    "SQL": "SELECT 1",
                },
            ]
        ),
        encoding="utf-8",
    )
    loaded = ad.load_bird(tmp_path / "minidev")
    assert [q["id"] for q in loaded["questions"]] == ["1", "2", "3"]
    assert loaded["questions"][2]["load_error"] == "db_missing"
    assert loaded["questions"][2]["db_path"] is None

    posts: list[str] = []

    def boom(url: str, body: dict, headers: dict) -> tuple[int, dict]:
        posts.append(url)
        raise AssertionError("missing db must not post")

    mixed: list[dict] = []
    for arm in ("dms", "plain"):
        for question in loaded["questions"]:
            if question.get("load_error") == "db_missing":
                if arm == "dms":
                    mixed.append(
                        grade_live_dms(
                            question,
                            post=boom,
                            api_base="http://127.0.0.1:9",
                            space_id="space-shop",
                        )
                    )
                else:
                    mixed.append(grade_db_missing(question, arm=arm))
                continue
            mixed.append(
                {
                    "id": question["id"],
                    "dataset": "bird",
                    "db_id": question["db_id"],
                    "arm": arm,
                    "outcome": "CORRECT",
                    "ex": 1,
                    "path": "ai",
                    "t_ms": 1,
                    "contaminated": False,
                }
            )
    assert posts == []
    summary = summarize_records(mixed, expected=6)
    assert summary["status"] == "INCOMPLETE"
    assert summary["n_total"] == 6
    by_arm = {(row["id"], row["arm"]): row for row in summary["datasets"]}
    for arm in ("dms", "plain"):
        row = by_arm[("bird", arm)]
        assert row["ex"] == {"correct": 2, "total": 3}
        assert row["error"] == 1
    ids = {(case["arm"], case["id"]) for case in summary["cases"]}
    assert ids == {
        ("dms", "1"),
        ("dms", "2"),
        ("dms", "3"),
        ("plain", "1"),
        ("plain", "2"),
        ("plain", "3"),
    }


def test_optional_ts_eval_column_when_supplied(tmp_path: Path) -> None:
    (tmp_path / "evaluation.py").write_text(
        "def eval_exec_match(db, p_str, g_str, *args, **kwargs):\n    return True\n",
        encoding="utf-8",
    )
    db = tmp_path / "shop.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE items (n INTEGER)")
    con.commit()
    con.close()
    scored = optional_ts_ex(tmp_path, db, "SELECT 1", "SELECT 1")
    assert scored["ts_ex"] == 1
    assert scored["ts_ex_status"] == "scored"
    skipped = optional_ts_ex(None, db, "SELECT 1", "SELECT 1")
    assert skipped["ts_ex"] is None
    assert skipped["ts_ex_status"] == "not_run"


def test_ex_pair_never_rounds() -> None:
    assert ex_pair(1, 3) == {"correct": 1, "total": 3}
    assert format_ex({"correct": 1, "total": 3}) == "1/3"
    assert format_ex({"correct": 0, "total": 0}) == "n/a"
    md = render_md(
        {
            "mode": "offline",
            "label": OFFLINE_LABEL,
            "commit": "abc",
            "timestamp": "2026-12-18T00:00:00Z",
            "dms_version": "0.1.0",
            "pin": "0.1.0",
            "status": "COMPLETE",
            "reason": "",
            "n_total": 3,
            "infra_unscored": 0,
            "p50_ms": 1,
            "p95_ms": 2,
            "regressed": False,
            "datasets": [
                {
                    "id": "synthetic",
                    "arm": "stub",
                    "ex": {"correct": 1, "total": 3},
                    "correct": 1,
                    "wrong": 1,
                    "abstain": 1,
                    "rule_served": 0,
                    "error": 0,
                    "p50_ms": 1,
                    "p95_ms": 2,
                    "databases": [
                        {
                            "db_id": "shop",
                            "ex": {"correct": 1, "total": 3},
                            "correct": 1,
                            "wrong": 1,
                            "abstain": 1,
                            "rule_served": 0,
                            "error": 0,
                        }
                    ],
                }
            ],
            "delta": [],
            "not_run": [],
        }
    )
    assert "1/3" in md
    assert "0.33" not in md
    assert "33%" not in md
