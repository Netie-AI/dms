"""NL62 judge loop. Collected by ``pytest tests/`` (``scripts/ci_pytest_shard.sh``).

The product ask path is unchanged. These tests run the offline stub. They do
not call OpenVault.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "verify"))

import judge_loop  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "judge_loop" / "pack.json"
GOLD_SQL = "SELECT SUM(amount) AS total FROM orders"
PLAN = ROOT / "packages" / "executor" / "dms_executor" / "scenario_plan.py"
ASK = ROOT / "packages" / "executor" / "dms_executor" / "clarify.py"


def test_flag_is_the_exact_digit_1() -> None:
    assert judge_loop.exact_digit_1("1")
    for raw in ("", "0", "true", "True", "01", " 1 ", "1\n", "1 "):
        assert not judge_loop.exact_digit_1(raw)


def test_flag_off_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(judge_loop.FLAG, raising=False)
    lessons = tmp_path / "lessons.jsonl"
    report = judge_loop.run(
        [],
        stub=True,
        explore_all=False,
        iterations=1,
        max_turns=2,
        label="before",
        lessons=lessons,
        diff_path=tmp_path / "prompt.diff",
        judge_model="",
        role="judge",
        api_url="",
        enabled=judge_loop.flag_on(),
    )
    assert report["ran"] is False
    assert report["reason"] == "flag_off"
    assert not lessons.exists()


def test_cli_off_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(judge_loop.FLAG, raising=False)
    assert judge_loop.main(["--stub", "--pack", str(FIXTURE)]) == 2


def test_stub_loop_grades_rows_not_text(tmp_path: Path) -> None:
    pack = judge_loop.load_pack(str(FIXTURE))
    before = {path: path.read_bytes() for path in (PLAN, ASK)}
    report = judge_loop.run(
        pack,
        stub=True,
        explore_all=True,
        iterations=1,
        max_turns=4,
        label="before",
        lessons=tmp_path / "lessons.jsonl",
        diff_path=tmp_path / "prompt.diff",
        judge_model="anthropic/claude-sonnet-5-5",
        role="judge",
        api_url="",
        enabled=True,
    )
    by_id = {case["id"]: case for case in report["cases"]}
    assert by_id["q_ok"]["verdict"] == "correct"
    assert by_id["q_wrong"]["verdict"] == "WRONG"
    assert by_id["q_abstain"]["verdict"] == "abstain"
    assert report["last"]["WRONG"] == 1
    assert report["last"]["accuracy"] == "1/3"
    assert by_id["q_wrong"]["picked_option"] == "r_count"
    assert by_id["q_wrong"]["right_option"] == ["r_sum"]
    assert by_id["q_ok"]["askback_turns"] == 1
    assert by_id["q_ok"]["serving_model"] == "anthropic/claude-haiku-5-5"
    assert by_id["q_ok"]["judge_served_model"] == "anthropic/claude-sonnet-5-5"
    assert report["last"]["prompt_tokens"] == 32
    assert report["last"]["completion_tokens"] == 20
    assert report["last"]["cost_usd"] == pytest.approx(0.06)
    assert report["after"] is None
    assert report["applied"] is False
    lessons = (tmp_path / "lessons.jsonl").read_text(encoding="utf-8")
    assert "q_ok" not in lessons
    assert "q_wrong" in lessons
    assert "Ask whether you want the sum of order amounts or the number of orders." in lessons
    assert GOLD_SQL not in lessons
    diff = (tmp_path / "prompt.diff").read_text(encoding="utf-8")
    assert diff.startswith("# NOT APPLIED")
    assert "b/packages/executor/dms_executor/clarify.py" in diff
    assert before == {path: path.read_bytes() for path in (PLAN, ASK)}


def test_judge_view_drops_gold_and_sql_preview() -> None:
    pack = judge_loop.load_pack(str(FIXTURE))
    item = pack[0]
    view = judge_loop.judge_view(
        item["question"],
        item["script"]["first"],
        schema=item["schema"],
        ontology=item["ontology"],
    )
    blob = json.dumps(view)
    assert GOLD_SQL not in blob
    assert "gold" not in view
    assert view["options"] == [
        {"id": "r_sum", "text": "The sum of order amounts"},
        {"id": "r_count", "text": "The number of orders"},
    ]
    body = judge_loop.judge_request(view, model="anthropic/claude-sonnet-5-5", role="judge")
    assert GOLD_SQL not in json.dumps(body)
    assert body["model"] == "anthropic/claude-sonnet-5-5"
    assert body["role"] == "judge"


def test_unknown_option_is_not_guessed() -> None:
    pack = judge_loop.load_pack(str(FIXTURE))
    item = pack[0]
    item["judge"] = [
        {
            "action": "pick",
            "option_id": "nope",
            "rationale": "no such option",
            "model": "anthropic/claude-sonnet-5-5",
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost_usd": 0},
        }
    ]
    ask = judge_loop.ScriptAsk(item["script"])
    case = judge_loop.run_one(
        item,
        ask,
        judge_loop.ScriptJudge(item["judge"]),
        explore_all=False,
        max_turns=4,
        judge_model="anthropic/claude-sonnet-5-5",
    )
    assert case["verdict"] == "abstain"
    assert case["reason"] == "judge_unusable"
    assert ("pick", "nope") not in ask.calls
    assert all(call[0] != "pick" for call in ask.calls)


def test_same_model_does_not_call_the_judge() -> None:
    pack = judge_loop.load_pack(str(FIXTURE))
    item = pack[0]

    def boom(_view: dict) -> dict:
        raise AssertionError("judge called")

    case = judge_loop.run_one(
        item,
        judge_loop.ScriptAsk(item["script"]),
        boom,
        explore_all=True,
        max_turns=4,
        judge_model="anthropic/claude-haiku-5-5",
    )
    assert case["verdict"] == "abstain"
    assert case["reason"] == "same_model"
    assert case["right_option"] == ["r_sum"]


def test_missing_serving_model_does_not_call_the_judge() -> None:
    pack = judge_loop.load_pack(str(FIXTURE))
    item = pack[0]
    item["script"]["first"]["served_model"] = ""

    def boom(_view: dict) -> dict:
        raise AssertionError("judge called")

    case = judge_loop.run_one(
        item,
        judge_loop.ScriptAsk(item["script"]),
        boom,
        explore_all=False,
        max_turns=4,
        judge_model="anthropic/claude-sonnet-5-5",
    )
    assert case["reason"] == "serving_model_unknown"


def test_sql_strings_can_differ_and_still_match(tmp_path: Path) -> None:
    db = tmp_path / "orders.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table orders (amount integer)")
    con.execute("insert into orders values (1), (3)")
    con.commit()
    con.close()
    assert judge_loop.executed_match(
        str(db),
        "select sum(amount) from orders",
        "select 1 + 3",
        ordered=False,
    )
    assert not judge_loop.executed_match(
        str(db),
        "select sum(amount) from orders",
        "select count(*) from orders",
        ordered=False,
    )


def test_answer_text_is_not_the_grade() -> None:
    item = {"id": "t", "expect": "answer", "gold_rows": [[4]], "ordered": False}
    env = {
        "badge": "L2_VALIDATED",
        "abstained": False,
        "rows": [{"n": 9}],
        "text": "4",
    }
    assert judge_loop.grade_final(item, env) == "WRONG"
    env["rows"] = [{"total": 4}]
    env["text"] = "nine"
    assert judge_loop.grade_final(item, env) == "correct"


def test_fde_is_37_and_pack_52_is_52() -> None:
    fde = judge_loop.load_fde()
    pack = judge_loop.load_52()
    assert len(fde) == 37
    assert {item["company"] for item in fde} == {"hr", "retail"}
    assert len(pack) == 52
    assert pack[0]["space_id"]
    view = judge_loop.judge_view(fde[0]["question"], {}, schema="", ontology=fde[0]["ontology"])
    assert fde[0]["gold_sql"] not in json.dumps(view)


def test_bird_jsonl_shape(tmp_path: Path) -> None:
    path = tmp_path / "heldout.jsonl"
    path.write_text(
        json.dumps(
            {
                "question_id": 7,
                "db_id": "orders",
                "question": "How many orders?",
                "SQL": "select count(*) from orders",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    items = judge_loop.load_bird(path)
    assert items[0]["id"] == "7"
    assert items[0]["db"] == "orders"
    assert items[0]["gold_sql"].startswith("select count")
    view = judge_loop.judge_view(items[0]["question"], {}, schema="orders(id)", ontology="")
    assert "select count" not in json.dumps(view)


def test_live_ask_posts_the_product_routes() -> None:
    calls: list[tuple[str, dict]] = []

    def post(url: str, payload: dict, headers: dict) -> dict:
        calls.append((url, payload))
        assert "secret-token" not in json.dumps(payload)
        assert headers["Authorization"] == "Bearer secret-token"
        if url.endswith("/v1/chat/ask"):
            return {
                "route": "needs_clarification",
                "served_model": "anthropic/claude-haiku-5-5",
                "clarify": {
                    "blocks": True,
                    "clarify_id": "clr_1",
                    "readings": [{"id": "r1", "text": "The sum"}],
                },
            }
        return {"badge": "L2_VALIDATED", "abstained": False, "rows": [{"n": 1}]}

    ask = judge_loop.HttpAsk("http://127.0.0.1:9", "secret-token", post)
    env = ask.start({"id": "a", "question": "What did we bill?", "space_id": "sp1"})
    picked = ask.pick(env, "r1")
    assert calls[0][0] == "http://127.0.0.1:9/v1/chat/ask"
    assert calls[0][1]["question"] == "What did we bill?"
    assert calls[0][1]["space_id"] == "sp1"
    assert calls[1][0].endswith("/v1/chat/clarify/pick")
    assert calls[1][1] == {"clarify_id": "clr_1", "reading_id": "r1"}
    assert picked["rows"] == [{"n": 1}]
    ask.pick(
        {"reconfirm": {"suggested_question": "Use that reading?", "token": "tok"}},
        "yes",
    )
    assert calls[2][0].endswith("/v1/chat/ask/confirm")
    assert calls[2][1] == {"token": "tok", "yes": True}


def test_live_judge_request_has_no_gold() -> None:
    seen: list[dict] = []

    def transport(body: dict) -> dict:
        seen.append(body)
        return {
            "model": "anthropic/claude-sonnet-5-5",
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "cost_usd": 0.1},
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "action": "pick",
                                "option_id": "r_sum",
                                "rationale": "the sum",
                                "better_question": None,
                                "prompt_edits": [],
                            }
                        )
                    }
                }
            ],
        }

    view = {
        "question": "What did we bill?",
        "ask_back": "Which total?",
        "options": [{"id": "r_sum", "text": "The sum of order amounts"}],
        "schema": "orders(id, amount)",
        "ontology": "",
    }
    reply = judge_loop.live_judge("anthropic/claude-sonnet-5-5", "judge", transport)(view)
    assert reply["action"] == "pick"
    assert reply["option_id"] == "r_sum"
    assert GOLD_SQL not in json.dumps(seen)
    assert seen[0]["model"] == "anthropic/claude-sonnet-5-5"


def test_unreadable_judge_reply_is_not_parsed_by_a_phrase() -> None:
    raw = {"choices": [{"message": {"content": "I pick the sum because it sounds right"}}]}
    assert judge_loop.parse_reply(raw)["action"] == "unreadable"


def test_secret_is_not_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENVAULT_API_KEY", "ov_supersecretvalue")
    pack = judge_loop.load_pack(str(FIXTURE))
    pack[1]["judge"][0]["rationale"] = "note ov_supersecretvalue"
    report = judge_loop.run(
        pack,
        stub=True,
        explore_all=False,
        iterations=1,
        max_turns=4,
        label="before",
        lessons=tmp_path / "lessons.jsonl",
        diff_path=tmp_path / "prompt.diff",
        judge_model="anthropic/claude-sonnet-5-5",
        role="judge",
        api_url="",
        enabled=True,
    )
    blob = (tmp_path / "lessons.jsonl").read_text(encoding="utf-8")
    blob += json.dumps(report)
    assert "ov_supersecretvalue" not in blob
    assert "[redacted]" in blob


def test_prompt_quotes_match_the_source() -> None:
    ask = ASK.read_text(encoding="utf-8")
    plan = PLAN.read_text(encoding="utf-8")
    for sentence in (
        "Classify this question against the schema and ontology.",
        "Do not write SQL.",
    ):
        assert sentence in ask
    assert "Plan how to answer a business question before any query runs." in plan


def test_self_check_exits_0() -> None:
    assert judge_loop.self_check() == 0
