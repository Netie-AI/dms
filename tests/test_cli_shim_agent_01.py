"""CLI shim agent mode: fake binary only. A chat agent with its own tools."""

from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "cli_shim_agent", ROOT / "tools" / "cli_shim" / "server.py"
)
assert _SPEC is not None and _SPEC.loader is not None
shim = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(shim)

READ_ARGS = {"type": "object", "properties": {"limit": {"type": "integer"}}}
TOOLS = [
    {"type": "function", "function": {"name": "ws_write", "parameters": {"type": "object"}}},
    {"type": "function", "function": {"name": "ws_read", "parameters": READ_ARGS}},
]
ASK = [
    {"role": "system", "content": "RULES"},
    {"role": "user", "content": "save it"},
]

# Replies come one line of JSON per call; what it was given is kept.
FAKE = """#!/usr/bin/env python3
import json, sys, time
from pathlib import Path
here = Path(__file__).parent
(here / "rounds").touch()
argv = sys.argv[1:]
seen = here / "seen.json"
calls = json.loads(seen.read_text()) if seen.exists() else []
rules = argv[argv.index("--system-prompt-file") + 1] if "--system-prompt-file" in argv else ""
text = Path(rules).read_text() if rules else None
calls.append({"argv": argv, "stdin": sys.stdin.read(), "rules": text})
seen.write_text(json.dumps(calls))
replies = json.loads((here / "replies.json").read_text())
used = {"input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": 7}
reply = replies[len(calls) - 1]
def say(row): print(json.dumps(row), flush=True)
def ev(**event): say({"type": "stream_event", "event": event})
if reply.startswith("NATIVE"):
    for n in range(40):
        ev(type="message_start", message={"usage": used})
        ev(type="content_block_start", content_block={"type": "tool_use", "name": "ws_read"})
        for part in ('{"path"', ': "a.csv"}'):
            ev(type="content_block_delta", delta={"type": "input_json_delta", "partial_json": part})
        ev(type="message_stop")
        open(here / "rounds", "a").write("x"); time.sleep(0.2)
if reply.startswith("AGAIN"):
    for n in range(40):
        ev(type="message_start", message={"usage": used})
        ev(type="content_block_delta", delta={"type": "text_delta", "text": f"Answer {n}."})
        ev(type="message_stop")
        open(here / "rounds", "a").write("x"); time.sleep(0.2)
if reply.startswith("BLANK"):
    blanks, _, reply = reply[5:].partition(" ")
    for n in range(int(blanks)):
        ev(type="message_start", message={"usage": used})
        ev(type="message_stop")
        open(here / "rounds", "a").write("x"); time.sleep(0.05)
say({"type": "stream_event", "event": {"type": "message_start", "message": {"usage": used}}})
for i in range(0, len(reply), 7):
    delta = {"type": "text_delta", "text": reply[i:i + 7]}
    say({"type": "stream_event", "event": {"type": "content_block_delta", "delta": delta}})
    if "RAMBLE" in reply[:i]:
        time.sleep(30)
say({"type": "result", "session_id": "s", "result": reply, "usage": used})
"""


def _ask(
    tmp_path: Path, replies: list[str], model: str = "claude", timeout: float = 20
) -> tuple[int, Any, list[dict]]:
    (tmp_path / "replies.json").write_text(json.dumps(replies))
    fake = tmp_path / "claude"
    fake.write_text(FAKE)
    fake.chmod(0o755)
    config = shim.ShimConfig(claude_bin=str(fake), cursor_bin="/nope", timeout_s=timeout)
    config.pool.start()
    body = {"model": model, "messages": ASK, "tools": TOOLS}
    status, payload, _backend = shim.handle_chat(body, config)
    return status, payload, json.loads((tmp_path / "seen.json").read_text())


@pytest.fixture(autouse=True)
def _agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLI_SHIM_AGENT", "1")


def test_plain_words_are_an_answer(tmp_path: Path) -> None:
    status, payload, _ = _ask(tmp_path, ["You sold RM 1,200 in {February}."])
    assert status == 200
    assert payload["choices"][0]["message"]["content"] == "You sold RM 1,200 in {February}."
    assert payload["usage"]["prompt_tokens"] == 105


def test_file_content_with_real_line_breaks_and_words_around_it(tmp_path: Path) -> None:
    args = '{"path":"a.csv","content":"a,b\n1,{2}\n"}'
    call = '{"tool_calls":[{"id":"1","name":"ws_write","arguments":' + args + "}]}"
    reply = f"Saving.\n{call}\nDone."
    status, payload, seen = _ask(tmp_path, [reply])
    call = payload["choices"][0]["message"]["tool_calls"][0]["function"]
    assert (status, call["name"]) == (200, "ws_write")
    assert json.loads(call["arguments"])["content"] == "a,b\n1,{2}\n"
    assert len(seen) == 1


def test_a_call_in_tags_is_a_call_and_a_made_up_result_is_dropped(tmp_path: Path) -> None:
    reply = (
        'Let me look.\n<invoke name="ws_read">\n<parameter name="path">a "b".csv</parameter>\n'
        '<parameter name="limit">5</parameter>\n</invoke>\n<invoke name="ws_write">'
        '<parameter name="path">c</parameter><parameter name="content">1 < 2\n</parameter></invoke>'
        '\nTool result: 15\n<invoke name="ws_read"><parameter name="path">z</parameter></invoke>'
    )
    _status, payload, _ = _ask(tmp_path, [reply])
    calls = payload["choices"][0]["message"]["tool_calls"]
    assert [json.loads(c["function"]["arguments"]) for c in calls] == [
        {"path": 'a "b".csv', "limit": 5},
        {"path": "c", "content": "1 < 2\n"},
    ]


@pytest.mark.parametrize(
    "call",
    [
        '{"tool_calls":[{"id":"1","name":"ws_read","arguments":{"path":"a"}}]}',
        '<invoke name="ws_read"><parameter name="path">a</parameter></invoke>',
        '<invoke name="ws_read"><parameter name="path">a</parameter></invoke>\n<function_results>x',
    ],
)
def test_it_stops_reading_when_the_call_is_complete(tmp_path: Path, call: str) -> None:
    began = time.monotonic()
    _status, payload, _ = _ask(tmp_path, [call + "\n\nTool result: RAMBLE made up result " * 3])
    assert time.monotonic() - began < 10
    assert len(payload["choices"][0]["message"]["tool_calls"]) == 1


def test_two_tagged_calls_with_a_gap_are_both_kept(tmp_path: Path) -> None:
    one = '<invoke name="ws_read">\n<parameter name="path">{}</parameter>\n</invoke>\n\n'
    _status, payload, _ = _ask(tmp_path, [one.format("a") + one.format("b")])
    assert len(payload["choices"][0]["message"]["tool_calls"]) == 2


def test_a_slow_model_times_out(tmp_path: Path) -> None:
    status, _payload, _ = _ask(tmp_path, ["RAMBLE and more words than that"], timeout=3)
    assert status == 504


def test_an_unfinished_tag_is_never_shown_to_the_person(tmp_path: Path) -> None:
    cut = '<invoke name="ws_read"><parameter name="path">a'
    status, _payload, seen = _ask(tmp_path, [cut, cut])
    assert status == 502 and len(seen) == 2


def test_broken_call_is_asked_again_once_and_never_shown(tmp_path: Path) -> None:
    broken = '{"tool_calls":[{"id":"1","name":"ws_write","arguments":{"path":"a"'
    good = '{"tool_calls":[{"id":"1","name":"ws_read","arguments":{"path":"a"}}]}'
    status, payload, seen = _ask(tmp_path, [broken, good])
    assert payload["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "ws_read"
    assert "not valid JSON" in seen[1]["stdin"]
    (tmp_path / "seen.json").unlink()
    status, payload, seen = _ask(tmp_path, [broken, broken])
    assert status == 502 and len(seen) == 2


def test_a_tool_nobody_offered_is_not_passed_on(tmp_path: Path) -> None:
    bad = '{"tool_calls":[{"id":"1","name":"Bash","arguments":{"command":"ls"}}]}'
    status, _payload, _ = _ask(tmp_path, [bad, bad])
    assert status == 502


def test_the_cli_has_no_tools_settings_or_saved_chats_of_its_own(tmp_path: Path) -> None:
    _status, _payload, seen = _ask(tmp_path, ["hi"], model="sonnet")
    argv = seen[0]["argv"]
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert {"--strict-mcp-config", "--no-session-persistence"} <= set(argv)
    assert "--resume" not in argv
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert seen[0]["rules"].startswith("RULES") and "ws_write" in seen[0]["rules"]
    assert seen[0]["stdin"] == "User:\nsave it" + shim._YOUR_TURN


def test_two_calls_stay_two_calls_in_a_stream() -> None:
    calls = [{"id": str(i), "type": "function", "function": {"name": "x"}} for i in range(2)]
    chunk = shim.openai_chunks({"tool_calls": calls})[0]
    assert [c["index"] for c in chunk["choices"][0]["delta"]["tool_calls"]] == [0, 1]


def test_off_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLI_SHIM_AGENT")
    status, _payload, seen = _ask(tmp_path, ["plain words"] * 3)
    assert status == 502  # the DMS contract: tools offered, JSON expected
    assert "--tools" not in seen[0]["argv"]


def test_a_call_in_the_clis_own_form_is_a_call_and_ends_the_request(tmp_path: Path) -> None:
    status, payload, seen = _ask(tmp_path, ["NATIVE"])
    call = payload["choices"][0]["message"]["tool_calls"][0]["function"]
    assert (status, call["name"]) == (200, "ws_read")
    assert json.loads(call["arguments"]) == {"path": "a.csv"}
    assert len(seen) == 1 and len((tmp_path / "rounds").read_text()) <= 3


def test_the_cli_never_gets_a_second_round_to_talk_to_itself(tmp_path: Path) -> None:
    """One request once ran for 90 seconds and a million tokens."""
    _status, payload, _ = _ask(tmp_path, ["AGAIN"])
    assert payload["choices"][0]["message"]["content"] == "Answer 0."
    assert len((tmp_path / "rounds").read_text()) <= 3


def test_the_same_call_twice_in_one_reply_is_one_call(tmp_path: Path) -> None:
    one = '<invoke name="ws_read"><parameter name="path">{}</parameter></invoke>\n'
    _status, payload, _ = _ask(tmp_path, [one.format("a") + one.format("b") + one.format("a")])
    calls = payload["choices"][0]["message"]["tool_calls"]
    assert [json.loads(c["function"]["arguments"])["path"] for c in calls] == ["a", "b"]
    assert len({c["id"] for c in calls}) == 2


ONE = '<invoke name="ws_read"><parameter name="path">a</parameter></invoke>'
GROUP = f"<function_calls>\n{ONE}\n</function_calls>"


@pytest.mark.parametrize(
    ("reply", "calls", "said"),
    [
        (f"{GROUP}\n\n{GROUP}\n\nRAMBLE", 1, None),
        (f"{ONE}\n{ONE}\n{ONE}\nRAMBLE", 1, None),
        ("The total is 5.\n\nUser:\nAnd now the next RAMBLE", 0, "The total is 5."),
        ("Done.\n\nTool result id=call_1:\nRAMBLE 7", 0, "Done."),
    ],
)
def test_invented_next_turns_are_cut_at_once(
    tmp_path: Path, reply: str, calls: int, said: str | None
) -> None:
    """One reply once ran to 31,347 letters of made-up turns and took 90 seconds."""
    began = time.monotonic()
    _status, payload, _ = _ask(tmp_path, [reply + " and on it goes for a long while" * 3])
    message = payload["choices"][0]["message"]
    assert time.monotonic() - began < 10
    assert len(message.get("tool_calls") or []) == calls and message.get("content") == said


def test_a_file_that_talks_about_users_is_not_cut(tmp_path: Path) -> None:
    text = "# Guide\n\nUser: the person who signs in.\n\nAssistant: helps them."
    write = {"id": "1", "name": "ws_write", "arguments": {"content": text}}
    call = json.dumps({"tool_calls": [write]})
    _status, payload, _ = _ask(tmp_path, [call])
    got = payload["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
    assert json.loads(got)["content"] == text


def test_a_blank_first_turn_is_not_the_reply(tmp_path: Path) -> None:
    status, payload, _ = _ask(tmp_path, ["BLANK1 It is Press 2."])
    assert status == 200 and payload["choices"][0]["message"]["content"] == "It is Press 2."


def test_blank_turns_without_end_are_given_up(tmp_path: Path) -> None:
    status, _payload, _ = _ask(tmp_path, ["BLANK30 never reached"] * 4)
    assert status == 502
    assert len((tmp_path / "rounds").read_text()) < 30


def test_a_blank_reply_is_asked_for_once_more(tmp_path: Path) -> None:
    """Live on 25 Dec 2026: 3 of 13 turns came back blank, each one a failed job for the person."""
    status, payload, seen = _ask(tmp_path, ["", "The draft is in Mail."])
    assert status == 200 and payload["choices"][0]["message"]["content"] == "The draft is in Mail."
    assert len(seen) == 2 and "last turn was empty" in seen[1]["stdin"]


def test_a_request_ends_with_whose_turn_it_is(tmp_path: Path) -> None:
    _status, _payload, seen = _ask(tmp_path, ["OK."])
    assert seen[0]["stdin"].endswith(shim._YOUR_TURN)


def test_earlier_calls_are_shown_in_the_form_the_rules_ask_for() -> None:
    """Shown in another form, the model wrote 'Tool call: find_records(...)' to the person."""
    fn = {"name": "ws_read", "arguments": '{"limit": 5}'}
    before = {"id": "call_1", "type": "function", "function": fn}
    chat = [
        *ASK,
        {"role": "assistant", "content": None, "tool_calls": [before]},
        {"role": "tool", "tool_call_id": "call_1", "content": "a,b"},
    ]
    _rules, talk = shim.split_agent_prompt(chat, TOOLS)
    call = {"id": "call_1", "name": "ws_read", "arguments": {"limit": 5}}
    assert "Assistant:\n" + json.dumps({"tool_calls": [call]}) in talk
    assert "Assistant tool_calls:" not in talk
