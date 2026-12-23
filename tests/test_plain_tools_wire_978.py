"""PLAIN-TOOLS-WIRE-01 (#978): the plain path speaks the OpenAI tool wire.

OpenVault's /v1/chat/completions is OpenAI-compatible. The plain path used to send
Anthropic tools (``input_schema``, ``tool_choice {"type": "auto"}``) and read
``content[].tool_use``; OpenAI-compatible hops answered 400, so every ask abstained.

A strict fake OpenVault stands at ``post_chat``. It rejects any request that an
OpenAI-compatible provider would reject, and replies with recorded OpenAI-format
bodies. The ask is then asserted on the rendered answer text, the returned rows and
the envelope (rules 10, 10a). The packaging half checks the API image holds
``prompts/plain``.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import FLAG, prompt_dir, reset_cache, run_plain

ROOT = Path(__file__).resolve().parents[1]
TOOL_NAMES = ["list_tables", "describe_table", "run_sql", "peek_sql", "ask_person"]
TOOL_NAMES = [*TOOL_NAMES, "about_this_service", "list_spellings"]


def _db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("create table orders (id integer primary key, region text, total integer)")
    con.executemany(
        "insert into orders values (?, ?, ?)",
        [(1, "north", 120), (2, "north", 80), (3, "south", 50)],
    )
    con.commit()
    con.close()


def _tool_call_reply(name: str, args: dict[str, Any], call_id: str) -> dict[str, Any]:
    """A recorded OpenAI chat.completion body that carries one tool call."""
    return {
        "id": "chatcmpl-rec",
        "object": "chat.completion",
        "served_model": "gpt-oss-120b",
        "served_provider": "cerebras",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ],
                },
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


def _wire_errors(body: dict[str, Any]) -> list[str]:
    """What an OpenAI-compatible provider rejects in this request."""
    bad: list[str] = []
    tools = body.get("tools")
    if tools is not None:
        for tool in tools:
            fn = tool.get("function") if isinstance(tool, dict) else None
            if (
                not isinstance(tool, dict)
                or tool.get("type") != "function"
                or not isinstance(fn, dict)
                or not fn.get("name")
                or not isinstance(fn.get("parameters"), dict)
                or "input_schema" in tool
                or "name" in tool
            ):
                bad.append("tool_not_openai_function")
        if body.get("tool_choice") != "auto":
            bad.append("tool_choice_not_auto_string")
    pending: set[str] = set()
    for message in body.get("messages", []):
        role = message.get("role")
        if pending and role != "tool":
            bad.append("tool_calls_without_tool_messages")
            pending = set()
        if role == "assistant" and message.get("tool_calls"):
            for call in message["tool_calls"]:
                if call.get("type") != "function" or not isinstance(
                    call["function"].get("arguments"), str
                ):
                    bad.append("tool_call_shape")
                pending.add(call["id"])
        elif role == "tool":
            if message.get("tool_call_id") not in pending or not isinstance(
                message.get("content"), str
            ):
                bad.append("tool_message_shape")
            pending.discard(message.get("tool_call_id"))
        elif role == "user" and isinstance(message.get("content"), list):
            if any(part.get("type") == "tool_result" for part in message["content"]):
                bad.append("anthropic_tool_result")
        elif role == "assistant" and isinstance(message.get("content"), list):
            if any(part.get("type") == "tool_use" for part in message["content"]):
                bad.append("anthropic_tool_use")
    if pending:
        bad.append("tool_calls_without_tool_messages")
    return bad


class FakeOpenVault:
    """Replays recorded replies and 400s any non-OpenAI request, as the live hops did."""

    def __init__(self, replies: list[Any]) -> None:
        self.replies = replies
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, body: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        from dms_core.ov_chat import OvCallError

        snapshot = json.loads(json.dumps(body))
        self.bodies.append(snapshot)
        errors = _wire_errors(snapshot)
        if errors:
            raise OvCallError(f"400 {','.join(sorted(set(errors)))}")
        step = self.replies[len(self.bodies) - 1]
        return step(snapshot) if callable(step) else step


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    reset_cache()


def _answer_reply(text: str, figures: list[float] | None = None) -> Any:
    figs = list(figures) if figures is not None else []

    def _make(_body: dict[str, Any]) -> dict[str, Any]:
        return _tool_call_reply(
            "return_answer",
            {
                "direct_answer": text,
                "explanation": "Summed the north orders.",
                "chart_hint": "none",
                "caveats": "none",
                "figures": figs,
            },
            "call_ans",
        )

    return _make


def _quantities_reply(values: list[float]) -> Any:
    def _make(_body: dict[str, Any]) -> dict[str, Any]:
        return _tool_call_reply("list_quantities", {"quantities": values}, "call_qty")

    return _make


def test_full_tool_loop_on_the_openai_wire_serves_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)
    sql = "select sum(total) as north_total from orders where region = 'north'"
    fake = FakeOpenVault(
        [
            _tool_call_reply("list_tables", {}, "call_1"),
            _tool_call_reply("describe_table", {"table": "orders"}, "call_2"),
            _tool_call_reply("run_sql", {"sql": sql}, "call_3"),
            _answer_reply("The north region sold {f1} in total.", [200]),
            _quantities_reply([200]),
        ]
    )
    monkeypatch.setattr("dms_core.ov_chat.post_chat", fake)

    result = run_plain(
        "what did the north region sell",
        warehouse=db,
        grantable={"orders"},
        dialect="sqlite",
        space_id=None,
        session_id="s",
    )

    env = result["envelope"]
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert env["badge"] == "AI_SQL_RAN"
    assert "200" in env["text"]
    assert "north region sold 200" in env["text"]
    assert env["rows"] == [{"north_total": 200}]
    assert result["tool_turns"] == 3
    assert len(fake.bodies) == 5
    first = fake.bodies[0]
    assert first["tool_choice"] == "auto"
    assert [t["function"]["name"] for t in first["tools"]] == TOOL_NAMES
    assert all("input_schema" not in t for t in first["tools"])
    # The compose call carries only return_answer, also in OpenAI format.
    assert [t["function"]["name"] for t in fake.bodies[3]["tools"]] == ["return_answer"]
    # The model's calls came back to it as tool messages that match the call ids.
    tool_ids = [m["tool_call_id"] for m in fake.bodies[3]["messages"] if m["role"] == "tool"]
    assert tool_ids == ["call_1", "call_2", "call_3"]
    assert env["served_model"] == "gpt-oss-120b"


def test_number_not_in_rows_is_not_served_on_the_openai_wire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)
    sql = "select sum(total) as north_total from orders where region = 'north'"
    fake = FakeOpenVault(
        [
            _tool_call_reply("run_sql", {"sql": sql}, "call_1"),
            _answer_reply("The north region sold 999 in total."),
            _answer_reply("The north region sold 999 in total."),
        ]
    )
    monkeypatch.setattr("dms_core.ov_chat.post_chat", fake)

    result = run_plain(
        "what did the north region sell",
        warehouse=db,
        grantable={"orders"},
        dialect="sqlite",
        space_id=None,
        session_id="s",
    )

    assert result["abstained"] is False
    assert "999" not in str(result["text"])
    assert result["rows"] == [{"north_total": 200}]
    assert "The result is 200." in str(result["text"])


def test_ungranted_table_still_asks_back_on_the_openai_wire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)
    con = sqlite3.connect(db)
    con.execute("create table payroll (who text, pay integer)")
    con.commit()
    con.close()
    fake = FakeOpenVault([_tool_call_reply("run_sql", {"sql": "select pay from payroll"}, "c1")])
    monkeypatch.setattr("dms_core.ov_chat.post_chat", fake)

    result = run_plain(
        "what is the payroll",
        warehouse=db,
        grantable={"orders"},
        dialect="sqlite",
        space_id=None,
        session_id="s",
    )

    env = result["envelope"]
    assert_envelope_valid(env)
    assert env["abstained"] is True
    assert "payroll" in env["text"]
    assert env["rows"] == []


def test_two_calls_in_one_turn_each_get_a_tool_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """run_sql ends the loop mid-turn; the call after it still gets a tool message.

    An assistant message with a tool_call id that has no tool message is a 400 on
    OpenAI-compatible hops, and the compose call that follows would carry it.
    """
    db = tmp_path / "t.sqlite"
    _db(db)
    sql = "select sum(total) as north_total from orders where region = 'north'"
    run = _tool_call_reply("run_sql", {"sql": sql}, "call_1")
    extra = _tool_call_reply("list_tables", {}, "call_2")
    run["choices"][0]["message"]["tool_calls"] += extra["choices"][0]["message"]["tool_calls"]
    fake = FakeOpenVault(
        [
            run,
            _answer_reply("The north region sold {f1} in total.", [200]),
            _quantities_reply([200]),
        ]
    )
    monkeypatch.setattr("dms_core.ov_chat.post_chat", fake)

    env = run_plain(
        "what did the north region sell",
        warehouse=db,
        grantable={"orders"},
        dialect="sqlite",
        space_id=None,
        session_id="s",
    )["envelope"]

    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert "north region sold 200" in env["text"]
    tool_ids = [m["tool_call_id"] for m in fake.bodies[1]["messages"] if m["role"] == "tool"]
    assert tool_ids == ["call_1", "call_2"]


def test_api_image_copies_prompts_and_prompt_dir_resolves_there(tmp_path: Path) -> None:
    dockerfile = (ROOT / "apps" / "api" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"(?m)^COPY prompts \./prompts\s*$", dockerfile)
    # Same layout as the image: packages/executor/dms_executor/plain_path.py under /app.
    skip = shutil.ignore_patterns("__pycache__", "*.egg-info")
    for rel in ("packages/executor", "prompts"):
        shutil.copytree(ROOT / rel, tmp_path / rel, ignore=skip)
    here = tmp_path / "packages" / "executor" / "dms_executor" / "plain_path.py"
    assert (here.resolve().parents[3] / "prompts" / "plain" / "system.md").is_file()
    assert (prompt_dir() / "system.md").is_file()
