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


def test_usage_reads_est_cost_usd_and_splits_serving_from_judge() -> None:
    raw = {
        "est_cost_usd": 0.4,
        "tokens_in": 10,
        "tokens_out": 3,
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost_usd": 0.01},
    }
    usage = judge_loop.usage_of(raw)
    assert usage["cost_usd"] == pytest.approx(0.4)
    assert usage["prompt_tokens"] == 10
    assert usage["completion_tokens"] == 3
    envelope = {
        "est_cost_usd": 0.25,
        "tokens_in": 8,
        "tokens_out": 2,
        "usage": {"cost_usd": 0.01, "prompt_tokens": 1, "completion_tokens": 1},
    }
    assert judge_loop.usage_of(envelope)["cost_usd"] == pytest.approx(0.25)
    assert judge_loop.usage_of({"cost_v1": {"tokens_in": 4, "tokens_out": 1, "est_usd": 0.05}}) == {
        "prompt_tokens": 4,
        "completion_tokens": 1,
        "cost_usd": pytest.approx(0.05),
    }
    pack = judge_loop.load_pack(str(FIXTURE))
    item = pack[0]
    item["script"]["first"]["est_cost_usd"] = 0.2
    item["script"]["first"]["tokens_in"] = 5
    item["script"]["first"]["tokens_out"] = 2
    item["script"]["picks"]["r_sum"]["est_cost_usd"] = 0.3
    item["script"]["picks"]["r_sum"]["tokens_in"] = 7
    item["script"]["picks"]["r_sum"]["tokens_out"] = 4
    item["judge"] = [
        {
            "action": "pick",
            "option_id": "r_sum",
            "model": "anthropic/claude-sonnet-5-5",
            "est_cost_usd": 0.4,
            "tokens_in": 10,
            "tokens_out": 3,
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost_usd": 0.01},
            "rationale": "the sum",
        }
    ]
    case = judge_loop.run_one(
        item,
        judge_loop.ScriptAsk(item["script"]),
        judge_loop.ScriptJudge(item["judge"]),
        explore_all=False,
        max_turns=4,
        judge_model="anthropic/claude-sonnet-5-5",
    )
    assert case["serving_prompt_tokens"] == 12
    assert case["serving_completion_tokens"] == 6
    assert case["serving_cost_usd"] == pytest.approx(0.5)
    assert case["judge_prompt_tokens"] == 10
    assert case["judge_completion_tokens"] == 3
    assert case["judge_cost_usd"] == pytest.approx(0.4)
    assert case["prompt_tokens"] == 22
    assert case["cost_usd"] == pytest.approx(0.9)


def test_fde_and_52_carry_space_and_gold_rows(tmp_path: Path) -> None:
    import yaml

    fde = judge_loop.load_fde()
    hr = next(item for item in fde if item["id"] == "hr01_headcount_by_dept")
    retail = {item["space_id"] for item in fde if item["company"] == "retail"}
    assert hr["space_id"] == judge_loop.fde_space_id("hr")
    assert retail == {judge_loop.fde_space_id("retail")}
    assert hr["space_id"] not in retail
    assert hr["gold_columns"] == ["dept_name", "headcount"]
    assert hr["gold_rows"][0] == ["Engineering", 86]
    with pytest.raises(judge_loop.LoopError) as exc:
        judge_loop.stamp_space(fde, "one-space")
    assert exc.value.code == "space_id_not_per_company"
    blanks = [{"company": "hr", "space_id": ""}, {"company": "hr", "space_id": "kept"}]
    judge_loop.stamp_space(blanks, "new")
    assert blanks[0]["space_id"] == "new"
    assert blanks[1]["space_id"] == "kept"

    folder = tmp_path / "tests" / "fixtures" / "curated_ceo"
    folder.mkdir(parents=True)
    questions = []
    oracles = {}
    for index in range(52):
        company = "finance" if index < 26 else "ops"
        qid = f"q{index}"
        questions.append(
            {"id": qid, "space": company, "question": "What?", "expect": "answer", "ordered": False}
        )
        oracles[qid] = {"sql": "select 1", "rows": [[index]], "columns": ["n"]}
    pack = {
        "spaces": {"finance": "space-fin", "ops": "space-ops"},
        "questions": questions,
    }
    (folder / "questions.yaml").write_text(yaml.safe_dump(pack), encoding="utf-8")
    (folder / "oracles.yaml").write_text(yaml.safe_dump({"oracles": oracles}), encoding="utf-8")
    loaded = judge_loop.load_52(tmp_path)
    assert loaded[0]["space_id"] == "space-fin"
    assert loaded[0]["gold_rows"] == [[0]]
    assert loaded[0]["gold_columns"] == ["n"]
    assert loaded[26]["space_id"] == "space-ops"
    assert loaded[26]["gold_rows"] == [[26]]
    real = judge_loop.load_52()
    finance = {item["space_id"] for item in real if item["company"] == "finance"}
    ops = {item["space_id"] for item in real if item["company"] == "ops"}
    assert finance == {"cccccccc-cccc-cccc-cccc-cccccccccccc"}
    assert ops == {"dddddddd-dddd-dddd-dddd-dddddddddddd"}


def test_http_errors_are_infra_and_stay_out_of_accuracy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError, URLError

    def status(*_args: object, **_kwargs: object) -> object:
        raise HTTPError("http://x", 503, "no", Message(), BytesIO(b""))

    monkeypatch.setattr(judge_loop, "urlopen", status)
    with pytest.raises(judge_loop.InfraError) as http_exc:
        judge_loop._http_post("http://x", {}, {})
    assert http_exc.value.code == "http_503"

    def down(*_args: object, **_kwargs: object) -> object:
        raise URLError("down")

    monkeypatch.setattr(judge_loop, "urlopen", down)
    with pytest.raises(judge_loop.InfraError) as transport_exc:
        judge_loop._http_post("http://x", {}, {})
    assert transport_exc.value.code == "http_unreachable"

    class Boom:
        def start(self, item: dict) -> dict:
            if item["id"] == "bad":
                raise judge_loop.InfraError("http_500")
            return {
                "badge": "L2_VALIDATED",
                "abstained": False,
                "rows": [[1]],
                "served_model": "anthropic/claude-haiku-5-5",
            }

        def pick(self, _env: dict, _option: str) -> dict:
            raise AssertionError("pick")

        def say(self, _env: dict, _text: str) -> dict:
            raise AssertionError("say")

        def branch(self, _item: dict, _option: str) -> dict:
            raise AssertionError("branch")

    def judge(_view: dict) -> dict:
        raise AssertionError("judge")

    ok = {
        "id": "ok",
        "question": "How many?",
        "expect": "answer",
        "ordered": False,
        "gold_rows": [[1]],
        "space_id": "s",
    }
    bad = {**ok, "id": "bad", "question": "bad"}
    report = judge_loop.run(
        [ok, bad],
        stub=False,
        explore_all=False,
        iterations=1,
        max_turns=2,
        label="before",
        lessons=tmp_path / "lessons.jsonl",
        diff_path=tmp_path / "prompt.diff",
        judge_model="anthropic/claude-sonnet-5-5",
        role="reason",
        api_url="",
        enabled=True,
        ask_factory=lambda _item: Boom(),
        judge_factory=lambda _item: judge,
    )
    by_id = {case["id"]: case for case in report["cases"]}
    assert by_id["bad"]["verdict"] == "infra_error"
    assert by_id["bad"]["reason"] == "http_500"
    assert by_id["ok"]["verdict"] == "correct"
    assert report["last"]["infra_error"] == 1
    assert report["last"]["WRONG"] == 0
    assert report["last"]["abstain"] == 0
    assert report["last"]["accuracy"] == "1/1"
    assert report["last"]["total"] == 2


def test_openvault_transport_catches_ov_call_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.ov_chat import OvCallError

    seen: dict[str, object] = {}

    def boom(body: dict, **kwargs: object) -> dict:
        seen["strict"] = body.get("strict")
        seen["header"] = kwargs.get("extra_headers")
        raise OvCallError("ov_unreachable")

    monkeypatch.setattr("dms_core.ov_chat.post_chat", boom)
    with pytest.raises(judge_loop.InfraError) as exc:
        judge_loop.openvault_transport(
            {"role": "reason", "model": "anthropic/claude-sonnet-5-5", "strict": True}
        )
    assert exc.value.code == "ov_unreachable"
    assert seen["strict"] is True
    assert seen["header"] == {"X-OpenVault-Strict": "true"}


def test_judge_model_is_pinned_and_must_differ() -> None:
    view = {
        "question": "What did we bill?",
        "ask_back": "Which total?",
        "options": [{"id": "r_sum", "text": "The sum"}],
        "schema": "orders(amount)",
        "ontology": "",
    }
    body = judge_loop.judge_request(view, model="anthropic/claude-sonnet-5-5", role="reason")
    assert body["strict"] is True
    assert body["model"] == "anthropic/claude-sonnet-5-5"
    raw = {
        "model": "anthropic/claude-sonnet-5-5",
        "served_model": "anthropic/claude-opus-5-5",
        "choices": [{"message": {"content": json.dumps({"action": "abstain"})}}],
    }
    assert judge_loop.model_of(raw) == "anthropic/claude-opus-5-5"
    pack = judge_loop.load_pack(str(FIXTURE))
    item = pack[0]
    item["judge"] = [
        {
            "action": "pick",
            "option_id": "r_sum",
            "model": "anthropic/claude-opus-5-5",
            "rationale": "wrong hop",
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
    assert case["verdict"] == "infra_error"
    assert case["reason"] == "judge_pin_miss"
    assert case["judge_served_model"] == "anthropic/claude-opus-5-5"
    assert all(call[0] != "pick" for call in ask.calls)


def test_empty_yes_is_a_failure_and_is_not_clicked() -> None:
    script = {
        "first": {
            "badge": "ABSTAIN",
            "abstained": True,
            "served_model": "anthropic/claude-haiku-5-5",
            "reconfirm": {"suggested_question": "  ", "token": "tok", "reason_code": "empty"},
        },
        "picks": {
            "yes": {
                "badge": "L2_VALIDATED",
                "abstained": False,
                "rows": [[1]],
                "served_model": "anthropic/claude-haiku-5-5",
            }
        },
    }

    def boom(_view: dict) -> dict:
        raise AssertionError("judge called")

    ask = judge_loop.ScriptAsk(script)
    case = judge_loop.run_one(
        {"id": "empty", "question": "How are we doing?", "expect": "answer", "gold_rows": [[1]]},
        ask,
        boom,
        explore_all=True,
        max_turns=4,
        judge_model="anthropic/claude-sonnet-5-5",
    )
    assert case["verdict"] == "failure"
    assert case["reason"] == "empty_suggested_question"
    assert ask.calls == [("start", "")]
    assert judge_loop.askback_parts(script["first"]) == ("", [])


def test_extra_columns_fail_strict_and_pass_asked_columns() -> None:
    gold = [{"dept": "A", "n": 1}]
    served = [{"dept": "A", "n": 1, "extra": 9}]
    assert judge_loop.rows_match(gold, served, ordered=False) is False
    assert (
        judge_loop.rows_match_on_asked_columns(gold, served, ["dept", "n"], ordered=False) is True
    )
    item = {
        "id": "wide",
        "question": "Headcount?",
        "expect": "answer",
        "ordered": False,
        "gold_rows": [["A", 1]],
        "gold_columns": ["dept", "n"],
    }
    env = {
        "badge": "L2_VALIDATED",
        "abstained": False,
        "served_model": "anthropic/claude-haiku-5-5",
        "rows": [{"n": 1, "extra": 9, "dept": "A"}],
    }

    def boom(_view: dict) -> dict:
        raise AssertionError("judge")

    case = judge_loop.run_one(
        item,
        judge_loop.ScriptAsk({"first": env, "picks": {}}),
        boom,
        explore_all=False,
        max_turns=2,
        judge_model="anthropic/claude-sonnet-5-5",
    )
    assert case["verdict"] == "WRONG"
    assert case["rows_match"] is False
    assert case["rows_match_on_asked_columns"] is True
