"""BIRD-500 report: pinned release, per-db and per-difficulty EX, resume.

Tiny synthetic fixture. Not the BIRD corpus. EX is the official set
comparison; the runner and the report never see the real questions here.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from bench.bird import corpus, report  # noqa: E402
from bench.bird.__main__ import main  # noqa: E402
from bench.bird.run import load_jsonl, run_questions  # noqa: E402


def _db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE t (n INTEGER, name TEXT);"
        "INSERT INTO t VALUES (1,'a'),(2,'b'),(3,'c');"
    )
    con.commit()
    con.close()


def _questions() -> list[dict]:
    rows = []
    for i, (db, diff) in enumerate(
        [
            ("d1", "simple"),
            ("d1", "moderate"),
            ("d2", "challenging"),
            ("d2", "simple"),
        ]
    ):
        rows.append(
            {
                "question_id": i,
                "db_id": db,
                "question": f"q{i}",
                "evidence": "",
                "SQL": "SELECT COUNT(*) FROM t",
                "difficulty": diff,
            }
        )
    return rows


def _post_factory(wrong_ids: set[str], calls: list[str]):
    def post(url: str, body: dict, headers: dict) -> tuple[int, dict]:
        calls.append(body["question"])
        n = 4 if body["question"][1:] in wrong_ids else 3
        return 200, {
            "badge": "L0_CERTIFIED",
            "abstained": False,
            "sql_used": f"SELECT {n}",
            "rows": [{"n": n}],
            "plan_origin": "generate_sql",
            "ladder_rung": "plan",
        }

    return post


@pytest.fixture
def setup(tmp_path: Path):
    _db(tmp_path / "db" / "d1" / "d1.sqlite")
    _db(tmp_path / "db" / "d2" / "d2.sqlite")
    qs = _questions()
    qpath = tmp_path / "mini_dev_sqlite.json"
    qpath.write_text(json.dumps(qs), encoding="utf-8")
    return tmp_path, qs, qpath


def test_per_db_and_per_difficulty_breakdown_and_resume(setup) -> None:
    tmp, qs, qpath = setup
    out = tmp / "run.jsonl"
    calls: list[str] = []
    spaces = {"d1": "s1", "d2": "s2"}
    kw = dict(
        arm="dms",
        db_root=tmp / "db",
        spaces=spaces,
        evidence=False,
        simulate_yes=False,
        concurrency=1,
        out=out,
        post=_post_factory({"2"}, calls),
        api_base="http://stub",
    )
    # first pass: only the first two ids (a partial run)
    run_questions(qs[:2], **kw)
    assert len(calls) == 2
    partial = report.build_report(
        load_jsonl(out), qs, report.release_pin(qpath, qs), arm="dms"
    )
    assert partial["overall"]["n"] == 4
    assert partial["overall"]["ran"] == 2
    assert partial["overall"]["pending"] == 2
    assert partial["overall"]["status"] == "INCOMPLETE"
    assert partial["overall"]["ex_of_all"] == 0.5

    # resume: finished ids are skipped, only the other two are asked
    run_questions(qs, prior=load_jsonl(out), **kw)
    assert sorted(calls) == ["q0", "q1", "q2", "q3"]
    full = report.build_report(load_jsonl(out), qs, report.release_pin(qpath, qs))
    assert full["overall"]["status"] == "COMPLETE"
    assert full["overall"]["correct"] == 3  # q2 returned 4 rows-value vs gold 3
    assert full["overall"]["outcomes"]["WRONG"] == 1
    assert full["by_db_id"]["d1"]["correct"] == 2
    assert full["by_db_id"]["d2"]["correct"] == 1
    assert full["by_db_id"]["d2"]["outcomes"]["WRONG"] == 1
    assert full["by_difficulty"]["simple"]["n"] == 2
    assert full["by_difficulty"]["simple"]["correct"] == 2
    assert full["by_difficulty"]["challenging"]["correct"] == 0
    assert full["by_difficulty"]["moderate"]["correct"] == 1
    assert full["pass"] is False and full["target"] is None


def test_unresolved_infra_keeps_the_run_incomplete(setup) -> None:
    _tmp, qs, qpath = setup
    records = [
        {"id": "0", "db_id": "d1", "contaminated": False, "outcome": "CORRECT", "ex": 1},
        {"id": "1", "db_id": "d1", "contaminated": True, "outcome": None},
    ]
    rep = report.build_report(records, qs[:2], report.release_pin(qpath, qs[:2]))
    assert rep["overall"]["status"] == "INCOMPLETE"
    assert rep["overall"]["infra_unscored"] == 1
    assert rep["retry_ids"] == ["1"]
    assert rep["overall"]["ex_of_all"] == 0.5


def test_release_pin_hash_and_known_release(tmp_path: Path) -> None:
    qs = _questions()
    p = tmp_path / "x.json"
    p.write_text(json.dumps(qs), encoding="utf-8")
    pin = report.release_pin(p, qs)
    assert pin["sha256"] == hashlib.sha256(p.read_bytes()).hexdigest()
    assert pin["n_questions"] == 4 and pin["n_databases"] == 2
    assert pin["version"] == "unknown"
    known = next(iter(report.KNOWN_RELEASES))
    assert report.KNOWN_RELEASES[known]["date"].startswith("20")


def test_full_file_with_a_shared_question_id_is_refused() -> None:
    rows = [dict(question_id=(498 if i == 499 else i), db_id=f"d{i % 11}") for i in range(500)]
    assert corpus.validate_full(rows, limit=None) == "release_duplicate_ids:498"
    rows[499]["question_id"] = 499
    assert corpus.validate_full(rows, limit=None) is None
    assert corpus.validate_full(rows[:3], limit=3) is None


def test_duplicate_ids_in_the_file_are_made_unique_on_load(tmp_path: Path) -> None:
    rows = [dict(question_id=137, question="a"), dict(question_id=137, question="b")]
    p = tmp_path / "q.json"
    p.write_text(json.dumps(rows), encoding="utf-8")
    loaded = corpus.load_questions(p)
    assert [corpus.question_id(r) for r in loaded] == ["137", "137#2"]
    assert [r["question"] for r in loaded] == ["a", "b"]


def test_jsonl_questions_load(tmp_path: Path) -> None:
    qs = _questions()
    p = tmp_path / "mini_dev_sqlite.jsonl"
    p.write_text("\n".join(json.dumps(q) for q in qs) + "\n", encoding="utf-8")
    assert corpus.load_questions(p) == qs


def test_cli_report_writes_json_and_markdown_without_leaking_text(setup) -> None:
    tmp, qs, qpath = setup
    out = tmp / "run.jsonl"
    run_questions(
        qs,
        arm="dms",
        db_root=tmp / "db",
        spaces={"d1": "s1", "d2": "s2"},
        evidence=False,
        simulate_yes=False,
        concurrency=1,
        out=out,
        post=_post_factory(set(), []),
        api_base="http://stub",
    )
    rj, rm = tmp / "rep.json", tmp / "rep.md"
    code = main(
        [
            "report",
            "--jsonl", str(out),
            "--questions", str(qpath),
            "--report-json", str(rj),
            "--report-md", str(rm),
        ]
    )
    assert code == 0
    data = json.loads(rj.read_text())
    assert data["release"]["sha256"] == hashlib.sha256(qpath.read_bytes()).hexdigest()
    assert data["overall"]["correct"] == 4
    md = rm.read_text()
    assert "## By difficulty" in md and "## By database" in md
    assert "| d1 |" in md and "| challenging |" in md
    assert "SELECT COUNT" not in rj.read_text() + md
