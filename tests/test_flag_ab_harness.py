"""FLAG-AB-HARNESS: scripts/eval/flag_ab.py with a mocked model.

No live model, no Cortex, no real DMS API. The end-to-end case drives the
harness over real HTTP against a fake API whose "model" is scripted per arm,
and grades against gold rows the harness computes from real SQLite files.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
_PATH = ROOT / "scripts" / "eval" / "flag_ab.py"
_spec = importlib.util.spec_from_file_location("flag_ab_under_test", _PATH)
assert _spec is not None and _spec.loader is not None
fab = importlib.util.module_from_spec(_spec)
sys.modules["flag_ab_under_test"] = fab
_spec.loader.exec_module(fab)

DBS = fab.BIRD_SAMPLE_DBS


# ------------------------------------------------------------------ fixtures
def _make_bird(root: Path, per_db: int = 3) -> list[dict[str, Any]]:
    """Four tiny SQLite databases and questions in BIRD's JSON shape."""
    questions: list[dict[str, Any]] = []
    for d, db in enumerate(DBS):
        folder = root / "dev_databases" / db
        folder.mkdir(parents=True)
        con = sqlite3.connect(folder / f"{db}.sqlite")
        con.execute("CREATE TABLE t (k INTEGER, v INTEGER)")
        con.executemany("INSERT INTO t VALUES (?, ?)", [(i, i * 10 + d) for i in range(5)])
        con.commit()
        con.close()
        for i in range(per_db):
            questions.append(
                {
                    "question_id": len(questions),
                    "db_id": db,
                    "question": f"synthetic {db} {i}",
                    "evidence": "",
                    "SQL": f"SELECT v FROM t WHERE k = {i}",
                    "difficulty": "simple",
                }
            )
    (root / "mini_dev_sqlite.json").write_text(json.dumps(questions))
    return questions


class _FakeApi:
    """A DMS-shaped API. ``script(arm, question)`` is the mocked model."""

    def __init__(self, env: dict[str, str], flag: str, script: Any, questions: list[dict]):
        self.env = env
        self.on = env.get(flag) == "1"
        self.script = script
        self.questions = {q["question"]: q for q in questions}
        self.sources: dict[str, str] = {}
        self.asks = 0
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a: Any) -> None:
                return

            def _send(self, code: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                self._send(200 if self.path == "/health" else 404, {"status": "ok"})

            def do_POST(self) -> None:  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if self.path == "/v1/spaces":
                    sid = f"sp_{len(api.sources)}_{body['name']}"
                    api.sources[sid] = ""
                    self._send(201, {"space": {"id": sid}})
                elif self.path.endswith("/inplace-sources"):
                    sid = self.path.split("/")[3]
                    api.sources[sid] = body["database"]
                    self._send(201, {"source": {"id": body["source_id"]}})
                elif self.path == "/v1/chat/ask":
                    api.asks += 1
                    self._send(*api.answer(body))
                else:
                    self._send(404, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def answer(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        text = body["question"].split("\n", 1)[0]
        q = self.questions[text]
        move = self.script("on" if self.on else "off", q)
        if move == "error":
            return 500, {"detail": "boom"}
        if move == "abstain":
            return 200, {"abstained": True, "badge": "ABSTAIN", "assumptions": ["no_sql"]}
        sql = q["SQL"] if move == "correct" else "SELECT v + 1 FROM t WHERE k = 0"
        con = sqlite3.connect(self.sources[body["space_id"]])
        rows = [{"v": r[0]} for r in con.execute(sql).fetchall()]
        con.close()
        return 200, {"abstained": False, "badge": "AI_SQL_RAN", "provenance": "ai", "rows": rows}

    def __enter__(self) -> _FakeApi:
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_a: Any) -> None:
        self.server.shutdown()
        self.server.server_close()


# --------------------------------------------------------------- flag names
def test_aliases_resolve_to_env_names() -> None:
    assert fab.resolve_flag("vq-rag") == "DMS_VQ_RAG"
    assert fab.resolve_flag("value-link") == "DMS_VALUE_LINK"
    assert fab.resolve_flag("ai-clarify") == "DMS_AI_CLARIFY"
    assert fab.resolve_flag("voting") == "DMS_SELF_CONSISTENCY"
    assert fab.resolve_flag("explain-repair") == "DMS_EXPLAIN_REPAIR_TRACE"
    assert fab.resolve_flag("dms_cloop_b") == "DMS_CLOOP_B"


@pytest.mark.parametrize(
    "name", ["DMS_LEARNED_MEMORY", "DMS_EVAL_MODE", "DMS_HELDOUT_MEMORY", "DMS_PLAIN_PATH"]
)
def test_cold_run_flags_cannot_be_the_flag_under_test(name: str) -> None:
    with pytest.raises(fab.HarnessConfigError, match="flag_locked"):
        fab.resolve_flag(name)


@pytest.mark.parametrize("name", ["", "VQ_RAG", "DMS-VQ", "DMS_VQ RAG"])
def test_bad_flag_names_refuse(name: str) -> None:
    with pytest.raises(fab.HarnessConfigError, match="flag_name_invalid"):
        fab.resolve_flag(name)


def test_overrides_refuse_learned_memory_and_parse_pairs() -> None:
    assert fab.parse_overrides(["DMS_LLM_DIRECT=1", "DMS_X=a|b=c"]) == {
        "DMS_LLM_DIRECT": "1",
        "DMS_X": "a|b=c",
    }
    with pytest.raises(fab.HarnessConfigError, match="override_locked"):
        fab.parse_overrides(["DMS_LEARNED_MEMORY=1"])
    with pytest.raises(fab.HarnessConfigError, match="override_invalid"):
        fab.parse_overrides(["PATH=/x"])


# ------------------------------------------------------------------- arm env
def test_arms_differ_only_in_the_flag_and_stay_cold(tmp_path: Path) -> None:
    base = {
        "PATH": "/usr/bin",
        "DMS_VQ_RAG": "1",  # ambient, must be scrubbed
        "DMS_VALUE_LINK": "1",
        "DMS_LEARNED_MEMORY": "1",
        "ANTHROPIC_API_KEY": "placeholder-not-a-key",
    }
    off = fab.arm_env(base, flag="DMS_VALUE_LINK", on=False, work=tmp_path / "a")
    on = fab.arm_env(base, flag="DMS_VALUE_LINK", on=True, work=tmp_path / "a")
    assert "DMS_VALUE_LINK" not in off
    assert on["DMS_VALUE_LINK"] == "1"
    assert {k: v for k, v in on.items() if k != "DMS_VALUE_LINK"} == off
    for env in (off, on):
        assert env["DMS_LEARNED_MEMORY"] == "0"
        assert env["DMS_EVAL_MODE"] == "1"
        assert env["DMS_PLAIN_PATH"] == "1"
        assert env["DMS_DEMO_FALLBACK"] == "0"
        assert "DMS_VQ_RAG" not in env
        assert "ANTHROPIC_API_KEY" not in env
        assert env["DMS_WAREHOUSE_DB"].startswith(str(tmp_path / "a"))
        assert env["DMS_PEOPLE_MAP_DB"].startswith(str(tmp_path / "a"))


def test_overrides_cannot_reopen_learned_memory(tmp_path: Path) -> None:
    env = fab.arm_env(
        {},
        flag="DMS_AI_CLARIFY",
        on=True,
        work=tmp_path,
        overrides={"DMS_LEARNED_MEMORY": "1", "DMS_PLAIN_FIRST_CALL_S": "30"},
    )
    assert env["DMS_LEARNED_MEMORY"] == "0"
    assert env["DMS_PLAIN_FIRST_CALL_S"] == "30"
    assert fab.env_fingerprint(env)["DMS_AI_CLARIFY"] == "1"
    assert "DMS_WAREHOUSE_DB" not in fab.env_fingerprint(env)


def test_work_dir_must_be_fresh(tmp_path: Path) -> None:
    work = fab.make_work_dir(tmp_path, "bird", "X_off")
    (work / "api.log").write_text("x")
    with pytest.raises(fab.HarnessConfigError, match="work_dir_not_empty"):
        fab.make_work_dir(tmp_path, "bird", "X_off")


# --------------------------------------------------------------------- BIRD
def test_bird_sample_takes_an_equal_share_in_file_order(tmp_path: Path) -> None:
    qs = _make_bird(tmp_path, per_db=3)
    got = fab.bird_sample(qs, limit=8)
    assert [(q["db_id"], q["question"]) for q in got] == [
        (db, f"synthetic {db} {i}") for db in DBS for i in range(2)
    ]
    # One database missing: the rest of the file tops the sample up.
    present = set(DBS) - {DBS[0]}
    got = fab.bird_sample(qs, limit=8, available=present)
    assert len(got) == 8
    assert DBS[0] not in {q["db_id"] for q in got}
    with pytest.raises(fab.HarnessConfigError, match="bird_no_database"):
        fab.bird_sample(qs, limit=4, available=set())


def test_available_dbs_reads_the_folder(tmp_path: Path) -> None:
    _make_bird(tmp_path, per_db=1)
    assert fab.available_dbs(tmp_path / "dev_databases") == set(DBS)
    assert fab.available_dbs(tmp_path / "nope") == set()


def test_grade_rows_decide_correct() -> None:
    gold = [(10,), (20,)]
    assert fab.grade_bird(200, {"rows": [{"v": 20}, {"v": 10}]}, gold) == ("correct", None)
    assert fab.grade_bird(200, {"rows": [{"v": 10}]}, gold) == ("wrong", "row_count_mismatch")
    assert fab.grade_bird(200, {"rows": [{"v": 1}, {"v": 2}]}, gold) == ("wrong", "value_mismatch")
    assert fab.grade_bird(200, {"rows": gold, "truncated": True}, gold)[0] == "wrong"
    # Rows alone never make an abstention correct.
    abst = {
        "abstained": True,
        "rows": [{"v": 10}, {"v": 20}],
        "assumptions": ["source:x", "no_sql"],
    }
    assert fab.grade_bird(200, abst, gold) == ("abstain", "no_sql")
    assert fab.grade_bird(500, {"detail": "x"}, gold) == ("error", "http_500")
    down = {"error": "transport:URLError"}
    assert fab.grade_bird(0, down, gold) == ("error", "transport:URLError")


def test_invalid_envelope_is_wrong_even_with_gold_rows() -> None:
    def bad(_env: Any) -> None:
        raise AssertionError("E9")

    got = fab.grade_bird(200, {"rows": [{"v": 1}]}, [(1,)], validate=bad)
    assert got == ("wrong", "envelope_invalid:AssertionError")


def test_abstain_cause_is_a_token_never_prose() -> None:
    assert fab.abstain_cause({"assumptions": ["the answer is 42 because"]}) == "abstained"
    reason = "unverified_join:fanout"
    assert fab.abstain_cause({"abstain_reason": reason}) == reason


# ------------------------------------------------------------------- report
def test_diff_counts_and_verdict() -> None:
    off = [
        {"qid": "a", "outcome": "abstain"},
        {"qid": "b", "outcome": "correct"},
        {"qid": "c", "outcome": "wrong"},
    ]
    on = [
        {"qid": "a", "outcome": "correct"},
        {"qid": "b", "outcome": "correct"},
        {"qid": "c", "outcome": "abstain"},
    ]
    d = fab.diff_arms(off, on)
    assert d["transitions"] == {"abstain->correct": 1, "wrong->abstain": 1}
    assert [r["qid"] for r in d["changed"]] == ["a", "c"]
    c_off, c_on = fab.counts(off), fab.counts(on)
    assert c_off == {"correct": 1, "wrong": 1, "abstain": 1, "error": 0, "total": 3}
    assert fab.verdict(c_off, c_on) == "keep-on"
    # Correct rises but wrong rises too: keep off.
    worse = dict(c_on, wrong=2)
    assert fab.verdict(c_off, worse) == "keep-off"
    # Equal correct: keep off.
    assert fab.verdict(c_off, c_off) == "keep-off"


def test_missing_question_in_one_arm_is_a_named_change() -> None:
    d = fab.diff_arms([{"qid": "a", "outcome": "correct"}], [])
    assert d["transitions"] == {"correct->missing": 1}


# -------------------------------------------------------- end to end, mocked
def test_run_ab_end_to_end_with_mocked_model(tmp_path: Path) -> None:
    bird = tmp_path / "bird"
    qs = _make_bird(bird, per_db=3)
    chosen = fab.bird_sample(qs, limit=8, available=fab.available_dbs(bird / "dev_databases"))
    items = fab.bird_items(chosen, bird / "dev_databases")
    assert [it.qid for it in items][:2] == [f"bird_001_{DBS[0]}", f"bird_002_{DBS[0]}"]

    # Mocked model. Off: the first question of each db abstains, the second is
    # right. On: the flag rescues the first, and breaks one second question.
    def script(arm: str, q: dict[str, Any]) -> str:
        idx = int(q["question"].rsplit(" ", 1)[1])
        if arm == "off":
            return "abstain" if idx == 0 else "correct"
        if q["db_id"] == DBS[1] and idx == 1:
            return "wrong"
        if q["db_id"] == DBS[2] and idx == 1:
            return "error"
        return "correct"

    servers: list[_FakeApi] = []
    seen_env: list[dict[str, str]] = []

    @contextmanager
    def factory(env: dict[str, str], work: Path) -> Iterator[_FakeApi]:
        seen_env.append(env)
        assert work.is_dir() and not (work / "records.json").exists()
        with _FakeApi(env, "DMS_VALUE_LINK", script, qs) as api:
            servers.append(api)
            yield api

    def pack_runner(pack: str, _work: Path, base_url: str) -> list[dict[str, Any]]:
        assert pack == "bird"
        return fab.run_bird(fab.Http(base_url, timeout=10), items, bird / "dev_databases")

    logs: list[str] = []
    report = fab.run_ab(
        flag="DMS_VALUE_LINK",
        packs=["bird", "straits"],
        out=tmp_path / "out",
        pack_runner=pack_runner,
        server_factory=factory,
        base_env={"DMS_VALUE_LINK": "1", "DMS_LEARNED_MEMORY": "1"},
        skipped={"straits": "needs --e2e-runner"},
        sha="deadbeef",
        log=logs.append,
    )

    # Two cold servers, one per arm, each asked every question once.
    assert len(servers) == 2 and [s.asks for s in servers] == [8, 8]
    assert [s.on for s in servers] == [False, True]
    assert all(e["DMS_LEARNED_MEMORY"] == "0" for e in seen_env)
    assert seen_env[0]["DMS_WAREHOUSE_DB"] != seen_env[1]["DMS_WAREHOUSE_DB"]

    bird_rep, straits_rep = report["packs"]
    assert straits_rep == {"pack": "straits", "skipped": "needs --e2e-runner"}
    assert bird_rep["off"] == {"correct": 4, "wrong": 0, "abstain": 4, "error": 0, "total": 8}
    assert bird_rep["on"] == {"correct": 6, "wrong": 1, "abstain": 0, "error": 1, "total": 8}
    assert bird_rep["diff"]["transitions"] == {
        "abstain->correct": 4,
        "correct->error": 1,
        "correct->wrong": 1,
    }
    # Correct rose but wrong rose: the rule says keep off.
    assert bird_rep["verdict"] == "keep-off"
    assert bird_rep["routes"]["off"] == {"ABSTAIN": 4, "ai/AI_SQL_RAN": 4}

    text = fab.render_text(report)
    md = fab.render_markdown(report)
    assert "off: correct 4/8  wrong 0  abstain 4  error 0" in text
    assert " on: correct 6/8  wrong 1  abstain 0  error 1" in text
    assert f"bird_004_{DBS[1]}: correct -> wrong" in text
    assert "| bird | on | 6 | 1 | 0 | 1 | 8 |" in md
    assert "| straits | not run |" in md
    # Pack content never reaches the report or the per-arm records.
    records = sorted((tmp_path / "out" / "bird").glob("*/records.json"))
    assert len(records) == 2
    for blob in (text, md, json.dumps(report), *(p.read_text() for p in records)):
        assert "synthetic" not in blob
        assert "SELECT" not in blob
