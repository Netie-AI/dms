"""CLI shim: fake binaries only. Never starts a real claude or cursor-agent."""

from __future__ import annotations

import importlib.util
import logging
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "cli_shim_server", ROOT / "tools" / "cli_shim" / "server.py"
)
assert _SPEC is not None and _SPEC.loader is not None
shim = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(shim)


def _fake_cli(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "fake_cli"
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


CONTENT_CLI = """
import json, os, sys
from pathlib import Path
dump = os.environ.get("CLI_FAKE_DUMP")
if dump:
    Path(dump).write_text(sys.argv[-1], encoding="utf-8")
env_dump = os.environ.get("CLI_FAKE_ENV")
if env_dump:
    Path(env_dump).write_text(os.environ.get("ANTHROPIC_API_KEY") or "", encoding="utf-8")
print(json.dumps({"content": "ok"}))
"""

TOOL_CLI = """
import json, os, sys
from pathlib import Path
dump = os.environ.get("CLI_FAKE_DUMP")
if dump:
    Path(dump).write_text(sys.argv[-1], encoding="utf-8")
print(json.dumps({"tool_calls": [{"id": "call_1", "name": "list_tables", "arguments": {}}]}))
"""

SLEEP_CLI = """
import json, time
time.sleep(float(__import__("os").environ.get("CLI_FAKE_SLEEP", "0.4")))
print(json.dumps({"content": "slept"}))
"""


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    fake = _fake_cli(tmp_path, CONTENT_CLI)
    monkeypatch.setenv("CLI_SHIM_CLAUDE", str(fake))
    monkeypatch.setenv("CLI_SHIM_CURSOR_AGENT", str(fake))
    return shim.ShimConfig(
        timeout_s=2.0,
        concurrency=2,
        queue_size=0,
        claude_bin=str(fake),
        cursor_bin=str(fake),
    )


def _cfg(
    fake: Path,
    *,
    timeout_s: float = 2.0,
    concurrency: int = 1,
    queue_size: int = 0,
    cursor: Path | None = None,
) -> Any:
    return shim.ShimConfig(
        timeout_s=timeout_s,
        concurrency=concurrency,
        queue_size=queue_size,
        claude_bin=str(fake),
        cursor_bin=str(cursor or fake),
    )


def _start(config: Any) -> Any:
    httpd = shim.serve(config, port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd


def _url(httpd: Any) -> str:
    return f"http://127.0.0.1:{httpd.server_address[1]}"


def test_refuses_to_start_when_anthropic_key_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "planted-anthropic-key-must-not-start")
    with pytest.raises(SystemExit) as info:
        shim.main(["--port", "0"])
    assert "ANTHROPIC_API_KEY" in str(info.value)


def test_refuses_non_loopback_bind() -> None:
    with pytest.raises(SystemExit) as info:
        shim.serve(shim.ShimConfig(), host="0.0.0.0")
    assert "127.0.0.1" in str(info.value)


def test_health_and_completion(config: Any) -> None:
    httpd = _start(config)
    try:
        base = _url(httpd)
        health = httpx.get(base + "/health", timeout=2.0)
        assert health.status_code == 200
        assert health.json()["ok"] is True
        reply = httpx.post(
            base + "/v1/chat/completions",
            json={"model": "claude", "messages": [{"role": "user", "content": "hi"}]},
            timeout=2.0,
        )
        assert reply.status_code == 200
        body = reply.json()
        message = body["choices"][0]["message"]
        assert message["content"] == "ok"
        assert body["served_provider"] == "claude-code"
        assert body["served_model"]
        assert str(body["model"]).startswith("claude-code/")
        assert httpd.server_address[0] == "127.0.0.1"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_tools_in_prompt_and_openai_tool_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dump = tmp_path / "prompt.txt"
    fake = _fake_cli(tmp_path, TOOL_CLI)
    monkeypatch.setenv("CLI_FAKE_DUMP", str(dump))
    config = _cfg(fake)
    httpd = _start(config)
    try:
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "list_tables",
                    "description": "list granted tables",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ]
        reply = httpx.post(
            _url(httpd) + "/v1/chat/completions",
            json={
                "model": "claude",
                "messages": [{"role": "user", "content": "tables?"}],
                "tools": tools,
            },
            timeout=2.0,
        )
        assert reply.status_code == 200
        message = reply.json()["choices"][0]["message"]
        assert message["tool_calls"][0]["function"]["name"] == "list_tables"
        assert message["tool_calls"][0]["type"] == "function"
        prompt = dump.read_text(encoding="utf-8")
        assert "list_tables" in prompt
        assert "list granted tables" in prompt
        assert "tool_calls" in prompt
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_role_tool_results_reach_the_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dump = tmp_path / "prompt.txt"
    fake = _fake_cli(tmp_path, CONTENT_CLI)
    monkeypatch.setenv("CLI_FAKE_DUMP", str(dump))
    config = _cfg(fake)
    httpd = _start(config)
    try:
        reply = httpx.post(
            _url(httpd) + "/v1/chat/completions",
            json={
                "model": "claude",
                "messages": [
                    {"role": "user", "content": "count"},
                    {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "run_sql", "arguments": "{}"},
                            }
                        ],
                    },
                    {"role": "tool", "tool_call_id": "call_1", "content": "rows=3"},
                ],
            },
            timeout=2.0,
        )
        assert reply.status_code == 200
        prompt = dump.read_text(encoding="utf-8")
        assert "Tool result id=call_1" in prompt
        assert "rows=3" in prompt
        assert "run_sql" in prompt
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_stream_sse(config: Any) -> None:
    httpd = _start(config)
    try:
        reply = httpx.post(
            _url(httpd) + "/v1/chat/completions",
            json={
                "model": "claude",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": True,
            },
            timeout=2.0,
        )
        assert reply.status_code == 200
        assert "text/event-stream" in reply.headers.get("content-type", "")
        text = reply.text
        assert "data:" in text
        assert "[DONE]" in text
        assert "ok" in text
        assert ": progress" in text
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_concurrency_limit_returns_429(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_cli(tmp_path, SLEEP_CLI)
    monkeypatch.setenv("CLI_FAKE_SLEEP", "1")
    config = _cfg(fake, timeout_s=3.0)
    httpd = _start(config)
    try:
        url = _url(httpd) + "/v1/chat/completions"
        body = {"model": "claude", "messages": [{"role": "user", "content": "hi"}]}
        statuses: list[int] = []

        def _one() -> None:
            statuses.append(httpx.post(url, json=body, timeout=3.0).status_code)

        t1 = threading.Thread(target=_one)
        t2 = threading.Thread(target=_one)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        assert sorted(statuses) == [200, 429]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_timeout_returns_5xx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_cli(tmp_path, SLEEP_CLI)
    monkeypatch.setenv("CLI_FAKE_SLEEP", "2")
    config = _cfg(fake, timeout_s=0.2)
    httpd = _start(config)
    try:
        reply = httpx.post(
            _url(httpd) + "/v1/chat/completions",
            json={"model": "claude", "messages": [{"role": "user", "content": "hi"}]},
            timeout=3.0,
        )
        assert reply.status_code == 504
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_logs_omit_prompt_bodies(config: Any, caplog: pytest.LogCaptureFixture) -> None:
    secret = "PROMPT_BODY_MUST_NOT_APPEAR_xyz"
    httpd = _start(config)
    try:
        with caplog.at_level(logging.INFO, logger="cli_shim"):
            httpx.post(
                _url(httpd) + "/v1/chat/completions",
                json={"model": "claude", "messages": [{"role": "user", "content": secret}]},
                timeout=2.0,
            )
        assert secret not in caplog.text
        assert "POST /v1/chat/completions" in caplog.text
        assert "latency_ms=" in caplog.text
        assert "backend=" in caplog.text
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_child_env_strips_anthropic_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_dump = tmp_path / "env.txt"
    fake = _fake_cli(tmp_path, CONTENT_CLI)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "planted-anthropic-key-must-not-leak")
    monkeypatch.setenv("CLI_FAKE_ENV", str(env_dump))
    config = _cfg(fake)
    status, _raw = shim.run_cli("claude", "hi", config)
    assert status == 200
    assert env_dump.read_text(encoding="utf-8") == ""


def test_cursor_agent_backend(tmp_path: Path) -> None:
    fake = _fake_cli(tmp_path, CONTENT_CLI)
    config = _cfg(fake)
    httpd = _start(config)
    try:
        reply = httpx.post(
            _url(httpd) + "/v1/chat/completions",
            json={"model": "cursor-agent", "messages": [{"role": "user", "content": "hi"}]},
            timeout=2.0,
        )
        assert reply.status_code == 200
        assert reply.json()["choices"][0]["message"]["content"] == "ok"
    finally:
        httpd.shutdown()
        httpd.server_close()


FAIL_CLI = """
import sys
sys.stderr.write("rate limit exceeded\\n")
sys.exit(1)
"""

SESSION_CLI = """
import json, os, sys
from pathlib import Path
dump = os.environ.get("CLI_FAKE_DUMP")
if dump:
    Path(dump).write_text(" ".join(sys.argv), encoding="utf-8")
if "--resume" in sys.argv:
    print(json.dumps({"session_id": "sess-1", "result": json.dumps({"content": "resumed"})}))
else:
    print(json.dumps({"session_id": "sess-1", "result": json.dumps({"content": "first"})}))
"""


EMPTY_CLI = """
import json
print(json.dumps({"content": ""}))
"""


def test_empty_200_fails_over_to_cursor_and_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    empty = _fake_cli(tmp_path, EMPTY_CLI)
    good_dir = tmp_path / "ok"
    good_dir.mkdir()
    good = _fake_cli(good_dir, CONTENT_CLI)
    config = _cfg(empty, cursor=good)
    httpd = _start(config)
    try:
        with caplog.at_level(logging.INFO, logger="cli_shim"):
            reply = httpx.post(
                _url(httpd) + "/v1/chat/completions",
                json={"model": "claude", "messages": [{"role": "user", "content": "hi"}]},
                timeout=3.0,
            )
        assert reply.status_code == 200
        body = reply.json()
        assert body["choices"][0]["message"]["content"] == "ok"
        assert body["served_provider"] == "cursor-agent"
        assert "empty_reply" in caplog.text
        assert "PROMPT" not in caplog.text
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_failover_claude_to_cursor_on_rate_limit(tmp_path: Path) -> None:
    bad = _fake_cli(tmp_path, FAIL_CLI)
    good_dir = tmp_path / "ok"
    good_dir.mkdir()
    good = _fake_cli(good_dir, CONTENT_CLI)
    config = _cfg(bad, cursor=good)
    httpd = _start(config)
    try:
        reply = httpx.post(
            _url(httpd) + "/v1/chat/completions",
            json={"model": "claude", "messages": [{"role": "user", "content": "hi"}]},
            timeout=3.0,
        )
        assert reply.status_code == 200
        assert reply.json()["choices"][0]["message"]["content"] == "ok"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_queue_waits_instead_of_429(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_cli(tmp_path, SLEEP_CLI)
    monkeypatch.setenv("CLI_FAKE_SLEEP", "0.3")
    config = _cfg(fake, timeout_s=3.0, queue_size=1)
    httpd = _start(config)
    try:
        url = _url(httpd) + "/v1/chat/completions"
        body = {"model": "claude", "messages": [{"role": "user", "content": "hi"}]}
        statuses: list[int] = []

        def _one() -> None:
            statuses.append(httpx.post(url, json=body, timeout=3.0).status_code)

        t1 = threading.Thread(target=_one)
        t2 = threading.Thread(target=_one)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        assert sorted(statuses) == [200, 200]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_warm_session_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dump = tmp_path / "argv.txt"
    fake = _fake_cli(tmp_path, SESSION_CLI)
    monkeypatch.setenv("CLI_FAKE_DUMP", str(dump))
    config = _cfg(fake)
    httpd = _start(config)
    try:
        url = _url(httpd) + "/v1/chat/completions"
        first = httpx.post(
            url,
            json={"model": "claude", "messages": [{"role": "user", "content": "one"}]},
            timeout=2.0,
        )
        assert first.status_code == 200
        assert first.json()["choices"][0]["message"]["content"] == "first"
        second = httpx.post(
            url,
            json={"model": "claude", "messages": [{"role": "user", "content": "two"}]},
            timeout=2.0,
        )
        assert second.status_code == 200
        assert second.json()["choices"][0]["message"]["content"] == "resumed"
        assert "--resume" in dump.read_text(encoding="utf-8")
        assert "sess-1" in dump.read_text(encoding="utf-8")
    finally:
        httpd.shutdown()
        httpd.server_close()
