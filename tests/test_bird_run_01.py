"""The BIRD runner: a fixed split, saved answers, a scored ask-back dialog."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "verify"))

import bird_run  # noqa: E402
import pytest  # noqa: E402

ITEM = {"question_id": 7, "db_id": "shop", "question": "how many?", "evidence": "e", "SQL": "x"}


def _asks(text: str) -> dict[str, Any]:
    return {
        "abstained": True,
        "text": "which one?",
        "assumptions": ["unverified_join:x"],
        "clarify": {"clarify_id": "clr1", "readings": [{"id": "k1", "text": text}]},
    }


def test_split_is_fixed_and_sized() -> None:
    ids = [str(n) for n in range(500)]
    dev = bird_run.split_ids(ids)
    assert len(dev) == 200
    assert dev == bird_run.split_ids(list(reversed(ids)))
    assert dev != set(ids[:200])


def test_pick_runs_the_option_and_scores_both_answers(tmp_path: Path) -> None:
    sent: list[tuple[str, dict[str, Any]]] = []
    prompts: list[str] = []

    def post(path: str, body: dict[str, Any]) -> tuple[int, Any]:
        sent.append((path, body))
        if path == "/v1/chat/ask":
            return 200, _asks("count by order id")
        return 200, {"abstained": False, "rows": [{"n": 3}], "served_model": "m"}

    def client(prompt: str) -> str:
        prompts.append(prompt)
        return 'sure {"action": "pick", "option": 1}'

    record = bird_run.run_one(
        ITEM,
        qid="7",
        split="heldout",
        post=post,
        client=client,
        space_id="sp",
        gold_rows=[(3,)],
        out=tmp_path,
    )
    assert record is not None
    assert (record["first"], record["final"]) == ("asked_back", "correct")
    assert sent[1] == (
        "/v1/chat/ask/clarify",
        {"clarify_id": "clr1", "space_id": "sp", "session_id": "ses_bird_7", "reading_id": "k1"},
    )
    assert "count by order id" in prompts[0]
    saved = (tmp_path / "answers" / "7.json").read_text(encoding="utf-8")
    assert "how many" not in saved and "count by order id" not in saved
    assert not (tmp_path / "debug").exists(), "held-out detail is never written"
    assert bird_run.tally([json.loads(saved)])["options_ran"] == 1


def test_no_answer_is_not_saved_so_a_rerun_asks_again(tmp_path: Path) -> None:
    for status, body in ((502, "down"), (200, {"abstained": True, "assumptions": ["OvCallError"]})):
        record = bird_run.run_one(
            ITEM,
            qid="7",
            split="dev",
            post=lambda p, b, s=status, x=body: (s, x),
            client=None,
            space_id="sp",
            gold_rows=[(3,)],
            out=tmp_path,
        )
        assert record is None
    assert not (tmp_path / "answers").exists()


def test_stop_file_and_usage_limit(tmp_path: Path) -> None:
    usage = tmp_path / "usage.txt"
    usage.write_text("0.90\n", encoding="utf-8")
    stop = tmp_path / "STOP"
    assert not bird_run.stopped(stop, usage, 0.91)
    usage.write_text("0.91\n", encoding="utf-8")
    assert bird_run.stopped(stop, usage, 0.91)
    stop.write_text("", encoding="utf-8")
    assert bird_run.stopped(stop, None, 0.91)


def test_gold_copy_indexes_declared_keys_and_leaves_the_source(tmp_path: Path) -> None:
    source = tmp_path / "shop.sqlite"
    con = sqlite3.connect(source)
    con.executescript(
        "create table p(id integer primary key);"
        "create table c(p_id integer references p(id));"
        "insert into p values (1); insert into c values (1);"
    )
    con.close()
    copy = bird_run.gold_copy(source, tmp_path / "cache" / "shop.sqlite")
    indexes = "select count(*) from sqlite_master where type='index'"
    for path, expected in ((copy, 1), (source, 0)):
        con = sqlite3.connect(path)
        assert con.execute(indexes).fetchone()[0] == expected
        con.close()


def test_a_timeout_in_the_dialog_is_not_saved(tmp_path: Path) -> None:
    def post(path: str, body: dict[str, Any]) -> tuple[int, Any]:
        if path == "/v1/chat/ask":
            return 200, _asks("count by order id")
        return 200, {"abstained": True, "assumptions": ["ReadTimeout"]}

    for client in (lambda _p: '{"action": "pick", "option": 1}', lambda _p: ""):
        record = bird_run.run_one(
            ITEM,
            qid="7",
            split="dev",
            post=post,
            client=client,
            space_id="sp",
            gold_rows=[(3,)],
            out=tmp_path,
        )
        assert record is None
    assert not (tmp_path / "answers").exists()


def test_gold_that_never_ends_is_cut_and_good_gold_is_computed_once(tmp_path: Path) -> None:
    db = tmp_path / "g.sqlite"
    sqlite3.connect(db).close()
    slow = (
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 30000000) "
        "SELECT count(*) FROM n"
    )
    assert bird_run.gold_rows_of(db, slow, tmp_path / "s.pickle", 0.2) == (None, "timeout")
    assert not (tmp_path / "s.pickle").exists()

    saved = tmp_path / "ok.pickle"
    assert bird_run.gold_rows_of(db, "SELECT 7", saved, 5) == ([(7,)], None)
    db.unlink()
    assert bird_run.gold_rows_of(db, "SELECT 7", saved, 5) == ([(7,)], None)


def test_databases_stay_connected_for_the_next_run(tmp_path: Path) -> None:
    """A second run, or a run on a copy of the warehouse folder, connects nothing again."""
    there: list[str] = []
    asked: list[str] = []

    def post(path: str, body: dict[str, Any]) -> tuple[int, Any]:
        asked.append(path)
        if path == "/v1/spaces":
            there.append(f"s{len(there) + 1}")
            return 201, {"space": {"id": there[-1]}}
        return 201, {}

    def get(path: str, _body: dict[str, Any]) -> tuple[int, Any]:
        assert path == "/v1/spaces"
        return 200, {"spaces": [{"id": s} for s in there]}

    keep = tmp_path / "bird_spaces.json"
    wanted = {db: tmp_path / f"{db}.sqlite" for db in ("a", "b")}
    first = bird_run.connected(post, wanted, keep, "t1", get=get)
    assert first == {"a": "s1", "b": "s2"} and len(asked) == 4
    assert bird_run.connected(post, wanted, keep, "t2", get=get) == first and len(asked) == 4
    there.remove("s2")  # DMS lost one: only that one is connected again
    assert bird_run.connected(post, wanted, keep, "t3", get=get) == {"a": "s1", "b": "s2"}
    assert len(asked) == 6
    moved = {**wanted, "a": tmp_path / "other" / "a.sqlite"}  # another file is another source
    bird_run.connected(post, moved, keep, "t4", get=get)
    assert len(asked) == 8


def test_an_unreadable_space_list_stops_the_run(tmp_path: Path) -> None:
    keep = tmp_path / "k.json"
    keep.write_text(json.dumps({"a": {"file": "x", "space": "s1"}}))
    with pytest.raises(RuntimeError, match="which spaces"):
        bird_run.connected(
            lambda *_: (201, {}), {"a": tmp_path / "a"}, keep, "t", get=lambda *_: (503, {})
        )
