"""Rung 1: the claude -p Messages shim, driven by the official anthropic SDK and a fake claude."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import anthropic
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "provider_standins"))
import claude_cli_messages as shim  # noqa: E402
import common  # noqa: E402

KEY = "local-test-key-not-real"

FAKE = textwrap.dedent('''
    import json, os, sys, time
    d = os.environ["FAKE_DIR"]
    argv = sys.argv[1:]
    stdin = sys.stdin.read()
    n = len(os.listdir(d))
    t0 = time.time()
    sysfile = argv[argv.index("--system-prompt-file") + 1]
    with open(os.path.join(d, f"call{n}.json"), "w", encoding="utf-8") as fh:
        json.dump({"argv": argv, "stdin": stdin,
                   "system": open(sysfile, encoding="utf-8").read()}, fh)
    mode = os.environ.get("FAKE_MODE", "text")
    if mode == "fail":
        sys.stderr.write("boom")
        sys.exit(1)
    time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
    usage = {"input_tokens": 3, "cache_read_input_tokens": 4, "output_tokens": 5}
    if "--json-schema" in argv:
        out = {"type": "result", "is_error": False, "result": "",
               "structured_output": {"content": "looking", "tool_calls": [
                   {"name": "get_weather", "arguments": {"city": "KL"}}]}, "usage": usage}
    else:
        out = {"type": "result", "is_error": False, "result": "hello from fake claude",
               "usage": usage}
    with open(os.path.join(d, f"time{n}.json"), "w") as fh:
        json.dump([t0, time.time()], fh)
    print(json.dumps(out))
''')


@pytest.fixture
def env(tmp_path, monkeypatch):
    calls = tmp_path / "calls"
    calls.mkdir()
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE, encoding="utf-8")
    if os.name == "nt":
        exe = tmp_path / "fake_claude.cmd"
        exe.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        exe = tmp_path / "fake_claude"
        exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        exe.chmod(0o755)
    monkeypatch.setenv("SHIM_CLAUDE", str(exe))
    monkeypatch.setenv("CLAUDE_CLI_SHIM_KEY", KEY)
    monkeypatch.setenv("FAKE_DIR", str(calls))
    monkeypatch.delenv("FAKE_MODE", raising=False)
    monkeypatch.delenv("FAKE_SLEEP", raising=False)
    srv, url = shim.serve_in_thread("127.0.0.1", 0)
    yield url, calls
    srv.shutdown()
    srv.server_close()


def client(url: str, key: str = KEY) -> anthropic.Anthropic:
    return anthropic.Anthropic(base_url=url, api_key=key, max_retries=0)


def recorded(calls: Path) -> list[dict]:
    return [json.loads(p.read_text("utf-8")) for p in sorted(calls.glob("call*.json"))]


def test_text_reply_is_a_message(env):
    url, _ = env
    raw = client(url).messages.with_raw_response.create(
        model="claude-haiku-5-5", max_tokens=64, messages=[{"role": "user", "content": "hi"}])
    assert raw.headers[common.PROVIDER_HEADER] == "claude-cli"
    assert raw.headers["x-netie-served-model"] == "claude-cli/haiku"
    assert raw.headers["request-id"].startswith("req_cli_")
    msg = raw.parse()
    assert isinstance(msg, anthropic.types.Message)
    assert msg.content[0].text == "hello from fake claude"
    assert msg.stop_reason == "end_turn"
    assert msg.model == "claude-haiku-5-5"
    assert (msg.usage.input_tokens, msg.usage.output_tokens) == (7, 5)


def test_wrong_key_is_authentication_error(env):
    url, _ = env
    with pytest.raises(anthropic.AuthenticationError):
        client(url, "wrong").messages.create(
            model="claude-haiku-5-5", max_tokens=8, messages=[{"role": "user", "content": "x"}])


def test_bad_request_is_400(env):
    url, _ = env
    with pytest.raises(anthropic.BadRequestError):
        client(url).messages.create(
            model="claude-haiku-5-5", max_tokens=8,
            messages=[{"role": "assistant", "content": "x"}])


def test_models_list(env):
    url, _ = env
    ids = [m.id for m in client(url).models.list()]
    assert ids == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]


def test_argv_and_system_file(env):
    url, calls = env
    client(url).messages.create(
        model="claude-opus-5-5", max_tokens=64, system="Be terse.",
        messages=[{"role": "user", "content": "hi there"}])
    (call,) = recorded(calls)
    argv = call["argv"]
    print("ARGV", argv)
    assert "--bare" not in argv
    assert argv[0] == "-p"
    for flag, value in (("--output-format", "json"), ("--tools", ""), ("--setting-sources", ""),
                        ("--model", "opus")):
        assert argv[argv.index(flag) + 1] == value
    assert "--strict-mcp-config" in argv
    assert "--no-session-persistence" in argv
    assert "--json-schema" not in argv
    assert call["system"] == "Be terse."
    assert call["stdin"] == "hi there"


def test_tools_roundtrip(env):
    url, calls = env
    tools = [{"name": "get_weather", "description": "weather",
              "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}}}]
    c = client(url)
    msg = c.messages.create(model="claude-sonnet-5-5", max_tokens=64, tools=tools,
                            messages=[{"role": "user", "content": "weather in KL?"}])
    assert msg.stop_reason == "tool_use"
    use = [b for b in msg.content if b.type == "tool_use"]
    assert len(use) == 1 and use[0].name == "get_weather" and use[0].input == {"city": "KL"}
    assert use[0].id.startswith("toolu_")
    c.messages.create(model="claude-sonnet-5-5", max_tokens=64, tools=tools, messages=[
        {"role": "user", "content": "weather in KL?"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": use[0].id,
                                           "name": "get_weather", "input": {"city": "KL"}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": use[0].id,
                                      "content": "31C and humid"}]}])
    first, second = recorded(calls)
    assert "--json-schema" in first["argv"]
    assert "get_weather" in first["system"]
    assert f"tool_use {use[0].id} get_weather" in second["stdin"]
    assert f"### tool result ({use[0].id})\n31C and humid" in second["stdin"]
    assert second["stdin"].endswith("### assistant (your turn)\n")


def test_stream_yields_full_text(env):
    url, _ = env
    with client(url).messages.stream(
            model="claude-haiku-5-5", max_tokens=64,
            messages=[{"role": "user", "content": "hi"}]) as s:
        text = "".join(s.text_stream)
        final = s.get_final_message()
    assert text == "hello from fake claude"
    assert final.stop_reason == "end_turn"


def test_claude_failure_is_500(env, monkeypatch):
    url, _ = env
    monkeypatch.setenv("FAKE_MODE", "fail")
    with pytest.raises(anthropic.InternalServerError):
        client(url).messages.create(
            model="claude-haiku-5-5", max_tokens=8, messages=[{"role": "user", "content": "x"}])


def test_requests_never_overlap(env, monkeypatch):
    import concurrent.futures as cf
    url, calls = env
    monkeypatch.setenv("FAKE_SLEEP", "0.5")

    def go(_):
        return client(url).messages.create(
            model="claude-haiku-5-5", max_tokens=8, messages=[{"role": "user", "content": "x"}])

    with cf.ThreadPoolExecutor(2) as pool:
        list(pool.map(go, range(2)))
    spans = sorted(json.loads(p.read_text()) for p in calls.glob("time*.json"))
    assert len(spans) == 2
    assert spans[0][1] <= spans[1][0]


def test_refuses_non_loopback(monkeypatch):
    monkeypatch.setenv("CLAUDE_CLI_SHIM_KEY", KEY)
    with pytest.raises(common.NonLoopbackBind):
        shim.make_server("0.0.0.0", 0)
    assert shim.main(["--host", "0.0.0.0", "--port", "0"]) == 2


def test_key_required(monkeypatch):
    monkeypatch.delenv("CLAUDE_CLI_SHIM_KEY", raising=False)
    with pytest.raises(SystemExit) as ei:
        shim.make_server("127.0.0.1", 0)
    assert ei.value.code == 2


def test_cli_entry_refuses_non_loopback(monkeypatch):
    env = dict(os.environ, CLAUDE_CLI_SHIM_KEY=KEY)
    r = subprocess.run([sys.executable, str(Path(shim.__file__)), "--host", "0.0.0.0"],
                       env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 2
