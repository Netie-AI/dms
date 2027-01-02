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
    """The status line is logged after the response is written (handler thread)."""
    caplog.set_level(logging.INFO, logger="cli_shim")
    secret = "PROMPT_BODY_MUST_NOT_APPEAR_xyz"
    httpd = _start(config)
    try:
        httpx.post(
            _url(httpd) + "/v1/chat/completions",
            json={"model": "claude", "messages": [{"role": "user", "content": secret}]},
            timeout=2.0,
        )
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert secret not in caplog.text
    assert "POST /v1/chat/completions" in caplog.text
    assert "latency_ms=" in caplog.text
    assert "backend=" in caplog.text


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
    monkeypatch.setenv("CLI_SHIM_RESUME", "1")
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


def test_default_concurrency_is_6_and_configurable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert shim.DEFAULT_CONCURRENCY == 6
    fake = _fake_cli(tmp_path, CONTENT_CLI)
    default_cfg = shim.ShimConfig(claude_bin=str(fake), cursor_bin=str(fake))
    assert default_cfg.concurrency == 6
    assert default_cfg.effective_concurrency == 6
    assert default_cfg.queue_size == 48
    monkeypatch.setenv("DMS_SHIM_CONCURRENCY", "10")
    assert shim._env_int(shim.CONCURRENCY_ENVS, shim.DEFAULT_CONCURRENCY) == 10


def test_plan_limit_detection_throttles_concurrency_backs_off_and_recovers(
    tmp_path: Path,
) -> None:
    import time

    state_file = tmp_path / "mode.txt"
    calls_file = tmp_path / "calls.txt"
    state_file.write_text("limit", encoding="utf-8")
    calls_file.write_text("0", encoding="utf-8")
    claude_cli = _fake_cli(
        tmp_path,
        f"""
import json
from pathlib import Path
n = int(Path({str(calls_file)!r}).read_text()) + 1
Path({str(calls_file)!r}).write_text(str(n))
mode = Path({str(state_file)!r}).read_text().strip()
if mode == "limit":
    print(json.dumps({{"is_error": True, "result": "You've hit your limit. Try again in 0.25 s"}}))
else:
    print(json.dumps({{"content": "recovered"}}))
""",
    )
    cursor_dir = tmp_path / "cursor"
    cursor_dir.mkdir()
    cursor_cli = _fake_cli(
        cursor_dir,
        f"""
import json, sys
from pathlib import Path
mode = Path({str(state_file)!r}).read_text().strip()
if mode == "both_limit":
    sys.stderr.write("usage limit reached\\n")
    sys.exit(1)
print(json.dumps({{"content": "cursor-fallback"}}))
""",
    )
    cfg = shim.ShimConfig(
        timeout_s=2.0,
        concurrency=6,
        queue_size=16,
        claude_bin=str(claude_cli),
        cursor_bin=str(cursor_cli),
        backoff_s=0.25,
        max_backoff_s=2.0,
    )
    httpd = _start(cfg)
    try:
        base = _url(httpd)
        first = httpx.post(
            base + "/v1/chat/completions",
            json={"model": "claude", "messages": [{"role": "user", "content": "q1"}]},
            timeout=2.0,
        )
        assert first.status_code == 200
        assert first.json()["served_provider"] == "cursor-agent"
        health = httpx.get(base + "/health", timeout=2.0).json()
        assert health["effective_concurrency"] == 3
        assert health["plan_limit_hits"] == 1
        assert "claude" in health["cooling_backends"]
        assert int(calls_file.read_text()) == 1

        # During backoff window, claude is skipped without spawning another CLI process.
        second = httpx.post(
            base + "/v1/chat/completions",
            json={"model": "claude", "messages": [{"role": "user", "content": "q2"}]},
            timeout=2.0,
        )
        assert second.status_code == 200
        assert second.json()["served_provider"] == "cursor-agent"
        assert int(calls_file.read_text()) == 1

        # When every backend hits plan limit, 429 carries Retry-After.
        state_file.write_text("both_limit", encoding="utf-8")
        limited = httpx.post(
            base + "/v1/chat/completions",
            json={"model": "claude", "messages": [{"role": "user", "content": "q3"}]},
            timeout=2.0,
        )
        assert limited.status_code == 429
        assert int(limited.headers.get("retry-after", "0")) >= 1

        # After backoff elapses, clean replies restore effective_concurrency.
        state_file.write_text("ok", encoding="utf-8")
        time.sleep(0.35)
        for _ in range(5):
            ok = httpx.post(
                base + "/v1/chat/completions",
                json={"model": "claude", "messages": [{"role": "user", "content": "q_ok"}]},
                timeout=2.0,
            )
            assert ok.status_code == 200
            assert ok.json()["served_provider"] == "claude-code"
        recovered = httpx.get(base + "/health", timeout=2.0).json()
        assert recovered["effective_concurrency"] == 6
        assert recovered["cooling_backends"] == []
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_shim_backend_pool_least_busy_routing(tmp_path: Path) -> None:
    slow_dir = tmp_path / "slow"
    fast_dir = tmp_path / "fast"
    slow_dir.mkdir()
    fast_dir.mkdir()
    slow_hits = tmp_path / "slow_hits.txt"
    fast_hits = tmp_path / "fast_hits.txt"
    slow_hits.write_text("", encoding="utf-8")
    fast_hits.write_text("", encoding="utf-8")
    slow_cli = _fake_cli(
        slow_dir,
        f"""
import json, time
from pathlib import Path
with Path({str(slow_hits)!r}).open("a", encoding="utf-8") as hits:
    hits.write("x")
time.sleep(0.25)
print(json.dumps({{"content": "from-slow"}}))
""",
    )
    fast_cli = _fake_cli(
        fast_dir,
        f"""
import json, time
from pathlib import Path
with Path({str(fast_hits)!r}).open("a", encoding="utf-8") as hits:
    hits.write("x")
time.sleep(0.02)
print(json.dumps({{"content": "from-fast"}}))
""",
    )
    s1 = _start(shim.ShimConfig(concurrency=4, claude_bin=str(slow_cli), cursor_bin=str(slow_cli)))
    s2 = _start(shim.ShimConfig(concurrency=4, claude_bin=str(fast_cli), cursor_bin=str(fast_cli)))
    front = _start(
        shim.ShimConfig(
            concurrency=6,
            hops=f"{_url(s1)}/v1|claude,{_url(s2)}/v1|claude",
            cursor_bin=str(fast_cli),
        )
    )
    try:
        url = _url(front) + "/v1/chat/completions"
        replies: list[str] = []
        lock = threading.Lock()

        def _call() -> None:
            r = httpx.post(
                url,
                json={"model": "claude", "messages": [{"role": "user", "content": "ping"}]},
                timeout=3.0,
            )
            assert r.status_code == 200
            with lock:
                replies.append(r.json()["choices"][0]["message"]["content"])

        threads = [threading.Thread(target=_call) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(replies) == 6
        assert slow_hits.read_text().count("x") >= 1
        assert fast_hits.read_text().count("x") >= 3
    finally:
        front.shutdown()
        front.server_close()
        s1.shutdown()
        s1.server_close()
        s2.shutdown()
        s2.server_close()


def test_ten_concurrent_asks_p50_improves_over_legacy_concurrency_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """10 concurrent plain-path asks through a fake claude CLI shim show p50 win."""
    import sqlite3
    import statistics
    import time

    from dms_core import ov_chat
    from dms_core.ov_chat import reset_direct_pool
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.plain_path import reset_cache, run_plain

    db = tmp_path / "nw_conc.sqlite"
    con = sqlite3.connect(db)
    con.execute(
        "create table orders (OrderID integer primary key, OrderYear integer, Freight real)"
    )
    con.executemany(
        "insert into orders values (?, ?, ?)",
        [(idx, 1997 if idx <= 8 else 1998, round(10.0 + idx, 2)) for idx in range(1, 15)],
    )
    con.commit()
    con.close()

    # Fake claude CLI: 0.25s per invocation (1:10 scale of 2.5s live NAS CLI calls).
    fake_claude = _fake_cli(
        tmp_path,
        """
import json, sys, time
prompt = sys.argv[-1]
time.sleep(0.25)
if '"name": "list_quantities"' in prompt or '"name":"list_quantities"' in prompt:
    out = {
        "tool_calls": [
            {"id": "q1", "name": "list_quantities", "arguments": {"quantities": [8, 1997]}}
        ]
    }
elif '"name": "return_answer"' in prompt or '"name":"return_answer"' in prompt:
    out = {"tool_calls": [{"id": "a1", "name": "return_answer", "arguments": {
        "direct_answer": "There were {f1} orders placed in 1997.",
        "explanation": "none",
        "chart_hint": "none",
        "caveats": "none",
        "figures": [8]
    }}]}
else:
    out = {"tool_calls": [{"id": "s1", "name": "run_sql", "arguments": {
        "sql": "SELECT COUNT(*) AS n FROM orders WHERE OrderYear = 1997",
        "measures": "orders placed in 1997",
        "answers_question": True,
        "sentence": "There were {f1} orders placed in 1997."
    }}]}
print(json.dumps({"session_id": "s-bench", "result": json.dumps(out)}))
""",
    )

    monkeypatch.setenv("DMS_LLM_DIRECT", "1")
    monkeypatch.setenv("DMS_TENANT_ID", "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    monkeypatch.setenv("DMS_PLAIN_FIRST_CALL_S", "30")

    def _measure_ten(hops_str: str, *, skip_compose_flag: str) -> tuple[float, float, float]:
        monkeypatch.setenv(ov_chat.DIRECT_HOPS_ENV, hops_str)
        monkeypatch.setenv("DMS_PLAIN_SKIP_COMPOSE", skip_compose_flag)
        reset_direct_pool()
        reset_cache()
        latencies_ms: list[float] = []
        errors: list[str] = []
        lock = threading.Lock()
        barrier = threading.Barrier(10)

        def _ask_one(uid: int) -> None:
            barrier.wait(timeout=5.0)
            t0 = time.perf_counter()
            res = run_plain(
                "How many orders were placed in 1997?",
                warehouse=db,
                grantable={"orders"},
                dialect="sqlite",
                space_id="sp_bench",
                session_id=f"ses_{uid}",
            )
            dt_ms = (time.perf_counter() - t0) * 1000.0
            with lock:
                latencies_ms.append(dt_ms)
                env = res.get("envelope")
                if not isinstance(env, dict) or res.get("abstained") is not False:
                    errors.append(str(res))
                else:
                    assert_envelope_valid(env)
                    if env.get("rows") != [{"n": 8}]:
                        errors.append(f"bad rows: {env.get('rows')}")

        workers = [threading.Thread(target=_ask_one, args=(i,)) for i in range(10)]
        wall0 = time.perf_counter()
        for w in workers:
            w.start()
        for w in workers:
            w.join(timeout=30.0)
        wall_ms = (time.perf_counter() - wall0) * 1000.0
        assert not errors, errors
        assert len(latencies_ms) == 10
        ordered = sorted(latencies_ms)
        p50 = statistics.median(ordered)
        p95 = ordered[9]
        return p50, p95, wall_ms

    legacy_shim = _start(
        shim.ShimConfig(
            timeout_s=20.0,
            concurrency=2,
            queue_size=8,
            claude_bin=str(fake_claude),
            cursor_bin=str(fake_claude),
        )
    )
    try:
        legacy_p50, legacy_p95, _ = _measure_ten(
            f"{_url(legacy_shim)}/v1|claude", skip_compose_flag="0"
        )
    finally:
        legacy_shim.shutdown()
        legacy_shim.server_close()

    upgraded_shim = _start(
        shim.ShimConfig(
            timeout_s=20.0,
            concurrency=shim.DEFAULT_CONCURRENCY,
            claude_bin=str(fake_claude),
            cursor_bin=str(fake_claude),
        )
    )
    pool_shim_2 = _start(
        shim.ShimConfig(
            timeout_s=20.0,
            concurrency=shim.DEFAULT_CONCURRENCY,
            claude_bin=str(fake_claude),
            cursor_bin=str(fake_claude),
        )
    )
    try:
        single_3call_p50, single_3call_p95, _ = _measure_ten(
            f"{_url(upgraded_shim)}/v1|claude", skip_compose_flag="0"
        )
        single_p50, single_p95, _ = _measure_ten(
            f"{_url(upgraded_shim)}/v1|claude", skip_compose_flag="1"
        )
        pool_p50, pool_p95, _ = _measure_ten(
            f"{_url(upgraded_shim)}/v1|claude,{_url(pool_shim_2)}/v1|claude",
            skip_compose_flag="1",
        )
    finally:
        upgraded_shim.shutdown()
        upgraded_shim.server_close()
        pool_shim_2.shutdown()
        pool_shim_2.server_close()
        reset_direct_pool()

    # Legacy (c=2, 3 calls * 250ms) p50 is ~3400ms.
    # Concurrency 6 alone (3 calls) drops p50 to ~1250ms; concurrency 6 + scalar
    # compose skip drops p50 to ~260-520ms; 2-shim pool serves all 10 in one wave (~260ms).
    assert single_3call_p50 < legacy_p50 * 0.55, (single_3call_p50, legacy_p50)
    assert single_p50 < legacy_p50 * 0.35, (single_p50, legacy_p50)
    assert pool_p50 < legacy_p50 * 0.25, (pool_p50, legacy_p50)
    assert single_p95 < legacy_p95 * 0.35, (single_p95, legacy_p95)
    assert pool_p95 <= single_p95 + 120.0, (pool_p95, single_p95)


def test_direct_single_tool_json_and_scoped_session_prevent_compose_collision(
    tmp_path: Path,
) -> None:
    """Direct single-tool JSON parses as tool_calls and list_quantities never resumes run_sql."""
    import json

    argv_log = tmp_path / "argv_log.jsonl"
    argv_log.write_text("", encoding="utf-8")
    fake = _fake_cli(
        tmp_path,
        f"""
import json, sys
from pathlib import Path
with Path({str(argv_log)!r}).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
prompt = sys.argv[-1]
if '"name": "list_quantities"' in prompt or '"name":"list_quantities"' in prompt:
    # Direct schema JSON without outer tool_calls wrapper
    out = {{"quantities": [214]}}
elif '"name": "return_answer"' in prompt or '"name":"return_answer"' in prompt:
    out = {{
        "direct_answer": "All 214 items are returned.",
        "explanation": "none",
        "chart_hint": "none",
        "caveats": "none",
        "figures": [214],
    }}
else:
    out = {{"name": "run_sql", "arguments": {{"sql": "SELECT 1"}}}}
print(json.dumps({{"session_id": "sess-sql", "result": json.dumps(out)}}))
""",
    )
    cfg = shim.ShimConfig(concurrency=2, claude_bin=str(fake), cursor_bin=str(fake))
    httpd = _start(cfg)
    try:
        url = _url(httpd) + "/v1/chat/completions"
        sql_tools = [
            {
                "type": "function",
                "function": {
                    "name": "run_sql",
                    "parameters": {
                        "type": "object",
                        "properties": {"sql": {"type": "string"}},
                        "required": ["sql"],
                    },
                },
            }
        ]
        ans_tools = [
            {
                "type": "function",
                "function": {
                    "name": "return_answer",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "direct_answer": {"type": "string"},
                            "explanation": {"type": "string"},
                            "chart_hint": {"type": "string"},
                            "caveats": {"type": "string"},
                            "figures": {"type": "array"},
                        },
                        "required": ["direct_answer", "figures"],
                    },
                },
            }
        ]
        qty_tools = [
            {
                "type": "function",
                "function": {
                    "name": "list_quantities",
                    "parameters": {
                        "type": "object",
                        "properties": {"quantities": {"type": "array"}},
                        "required": ["quantities"],
                    },
                },
            }
        ]
        r1 = httpx.post(
            url,
            json={
                "model": "claude",
                "messages": [
                    {"role": "system", "content": "schema A"},
                    {"role": "user", "content": "q"},
                ],
                "tools": sql_tools,
            },
            timeout=2.0,
        )
        assert r1.status_code == 200
        assert r1.json()["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "run_sql"

        r2 = httpx.post(
            url,
            json={
                "model": "claude",
                "messages": [
                    {"role": "system", "content": "schema A"},
                    {"role": "user", "content": "q"},
                    {"role": "assistant", "tool_calls": []},
                    {"role": "tool", "tool_call_id": "call_1", "content": "{}"},
                    {"role": "user", "content": "<rows>[]</rows>"},
                ],
                "tools": ans_tools,
            },
            timeout=2.0,
        )
        assert r2.status_code == 200
        tc2 = r2.json()["choices"][0]["message"]["tool_calls"][0]
        assert tc2["function"]["name"] == "return_answer"
        assert "All 214 items" in tc2["function"]["arguments"]

        r3 = httpx.post(
            url,
            json={
                "model": "claude",
                "messages": [
                    {"role": "system", "content": "check quantities"},
                    {"role": "user", "content": "<answer>All 214 items</answer>"},
                ],
                "tools": qty_tools,
            },
            timeout=2.0,
        )
        assert r3.status_code == 200
        tc3 = r3.json()["choices"][0]["message"]["tool_calls"][0]
        assert tc3["function"]["name"] == "list_quantities"
        assert json.loads(tc3["function"]["arguments"])["quantities"] == [214]

        invocations = [
            json.loads(line)
            for line in argv_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(invocations) == 3
        # Neither compose (multi-turn) nor list_quantities (different system+tool) resumed sess-sql.
        assert "--resume" not in invocations[1]
        assert "--resume" not in invocations[2]
    finally:
        httpd.shutdown()
        httpd.server_close()


MODEL_CLI = """
import json, sys
picked = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else "the-default"
used = {"helper": {"outputTokens": 3}, picked: {"outputTokens": 40}}
print(json.dumps({"session_id": "s", "result": '{"content": "ok"}', "modelUsage": used}))
"""


@pytest.mark.parametrize(
    ("asked", "env", "answered"),
    [
        ("claude", "", "the-default"),
        ("claude", "claude-sonnet-5-6", "claude-sonnet-5-6"),
        ("sonnet", "", "sonnet"),
        ("opus", "claude-sonnet-5-6", "opus"),
    ],
)
def test_model_is_pinned_and_the_reply_names_who_answered(
    asked: str, env: str, answered: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_SHIM_MODEL", env)
    cfg = _cfg(_fake_cli(tmp_path, MODEL_CLI))
    job = shim.Job("hi", asked, False)
    shim._run_job(job, cfg, {})
    assert job.status == 200
    assert job.payload["choices"][0]["message"]["content"] == "ok"
    assert job.payload["served_model"] == answered
    assert job.payload["model"] == f"claude-code/{answered}"


def test_plain_text_is_kept_when_tools_were_offered() -> None:
    tools = [{"type": "function", "function": {"name": "run_sql", "parameters": {}}}]
    message = shim.parse_cli_output("4 lots.", had_tools=True, tools=tools)
    assert message == {"role": "assistant", "content": "4 lots."}
    assert shim.parse_cli_output("", had_tools=True, tools=tools) is None
    assert shim.parse_cli_output("{not json", had_tools=True, tools=tools) is None
    blank = shim.parse_cli_output('{"content": ""}', had_tools=False, tools=None)
    assert blank == {"role": "assistant", "content": ""}


def test_pinned_model_does_not_fail_over_to_another_backend() -> None:
    assert shim.backend_chain("claude-sonnet-5-6") == ["claude"]
    assert shim.backend_chain("claude") == ["claude", "cursor-agent"]


def test_pinned_empty_reply_retries_the_same_backend(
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
                json={
                    "model": "claude-sonnet-5-6",
                    "messages": [{"role": "user", "content": "hi"}],
                },
                timeout=3.0,
            )
        assert reply.status_code == 502
        assert "empty_reply" in caplog.text
        assert "cursor-agent" not in caplog.text
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_reply_names_the_backend_when_the_cli_names_no_model(tmp_path: Path) -> None:
    fake = _fake_cli(tmp_path, CONTENT_CLI)
    httpd = _start(_cfg(fake))
    try:
        reply = httpx.post(
            _url(httpd) + "/v1/chat/completions",
            json={
                "model": "claude-sonnet-5-6",
                "messages": [{"role": "user", "content": "hi"}],
            },
            timeout=3.0,
        )
        assert reply.status_code == 200
        body = reply.json()
        assert body["served_model"] == "claude"
        assert body["served_model"] != "claude-sonnet-5-6"
        assert body["served_provider"] == "claude-code"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_requested_json_schema_reaches_the_cli() -> None:
    """A CLI has no response_format. Dropped, the AO compile refused 5 of 7 tables."""
    schema = {"type": "object", "properties": {"terms": {"type": "array"}}}
    fmt = {"type": "json_schema", "json_schema": {"name": "R", "schema": schema}}
    prompt = shim.build_prompt([{"role": "user", "content": "q"}], None, fmt)
    assert '"terms"' in prompt and "JSON Schema" in prompt
    assert "JSON Schema" not in shim.build_prompt([{"role": "user", "content": "q"}], None)
