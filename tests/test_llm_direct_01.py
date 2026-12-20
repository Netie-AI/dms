"""DMS_LLM_DIRECT: demo hops without OpenVault. Mocked HTTP only. No real keys."""

from __future__ import annotations

import logging
import stat
from typing import Any

import httpx
import pytest
from dms_core.ov_chat import (
    ANTHROPIC_BASE,
    ANTHROPIC_MODEL,
    CHAT_PATH,
    CODE_DIRECT_HOPS_INVALID,
    CODE_DIRECT_KEY_ENV,
    CODE_DIRECT_KEYED_HOST,
    CODE_DIRECT_KEYS_PERMS,
    CODE_KEY_MISSING,
    DIRECT_FLAG,
    DIRECT_HOPS_ENV,
    DIRECT_KEYS_FILE_ENV,
    KEYED_HOSTS_ENV,
    NVIDIA_BASE,
    NVIDIA_MODEL,
    Egress,
    OvCallError,
    Sends,
    direct_enabled,
    direct_hops,
    is_production_tenant,
    post_chat,
    warn_direct_startup,
)

DEMO_TENANT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
PLANTED_OV = "ov_" + "test_llm_direct_01"
FAKE_URL = "http://ov.invalid"
EG = Egress(role="sql", sends=frozenset({Sends.QUESTION}))
PLANTED_NVIDIA = "nvidia-test-not-a-real-key-aaaa"
PLANTED_GEMINI = "gemini-test-not-a-real-key-bbbb"
PLANTED_ANTHROPIC = "sk-ant-test-direct-fallback-nl93-not-a-key"
SHIM_THEN_SONNET = (
    f"http://127.0.0.1:8091/v1|claude,{ANTHROPIC_BASE}|{ANTHROPIC_MODEL}|ANTHROPIC_API_KEY"
)


def _reply(content: str = '{"ok": true}') -> dict[str, Any]:
    return {"choices": [{"message": {"content": content}}]}


class _OV:
    def __init__(self, answers: list[tuple[int, Any, dict[str, str]]]) -> None:
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"url": url, **kwargs})
        index = min(len(self.calls) - 1, len(self.answers) - 1)
        status, payload, headers = self.answers[index]
        return httpx.Response(status, json=payload, headers=headers)


def _off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(DIRECT_FLAG, raising=False)
    monkeypatch.setenv("OPENVAULT_API_KEY", PLANTED_OV)
    monkeypatch.setenv("OPENVAULT_URL", FAKE_URL)
    monkeypatch.delenv("CORTEX_API_KEY", raising=False)


def _on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(DIRECT_FLAG, "1")
    monkeypatch.setenv("DMS_TENANT_ID", DEMO_TENANT)
    for name in (
        "OPENVAULT_API_KEY",
        "CORTEX_API_KEY",
        "OPENVAULT_URL",
        DIRECT_HOPS_ENV,
        DIRECT_KEYS_FILE_ENV,
        KEYED_HOSTS_ENV,
        "ANTHROPIC_API_KEY",
        "DMS_EGRESS_GATE",
    ):
        monkeypatch.delenv(name, raising=False)


def test_flag_off_uses_openvault_and_requires_ov_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _off(monkeypatch)
    ov = _OV([(200, _reply(), {})])
    body = {
        "role": "sql",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [{"type": "function"}],
    }
    out = post_chat(body, egress=EG, post=ov)
    assert out == _reply()
    assert len(ov.calls) == 1
    sent = ov.calls[0]
    assert sent["url"] == FAKE_URL + CHAT_PATH
    assert sent["headers"]["Authorization"] == f"Bearer {PLANTED_OV}"
    assert sent["json"]["role"] == "sql"
    assert "model" not in sent["json"]
    assert sent["json"]["tools"] == body["tools"]
    monkeypatch.delenv("OPENVAULT_API_KEY", raising=False)
    with pytest.raises(OvCallError) as info:
        post_chat({"role": "sql"}, egress=EG, post=ov)
    assert info.value.code == CODE_KEY_MISSING


def test_flag_on_skips_ov_key_and_hits_shim_hops(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    ov = _OV([(200, _reply("direct"), {})])
    tools = [{"type": "function", "function": {"name": "list_tables", "parameters": {}}}]
    out = post_chat(
        {"role": "sql", "messages": [{"role": "user", "content": "hi"}], "tools": tools},
        egress=EG,
        post=ov,
    )
    assert out["choices"] == _reply("direct")["choices"]
    assert out["served_provider"] == "claude-code"
    assert out["served_model"]
    assert len(ov.calls) == 1
    sent = ov.calls[0]
    assert sent["url"] == "http://127.0.0.1:8091/v1/chat/completions"
    assert "Authorization" not in sent["headers"]
    assert sent["json"]["model"] == "claude"
    assert "role" not in sent["json"]
    assert sent["json"]["tools"] == tools


def test_flag_on_walks_on_429_and_forwards_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    monkeypatch.setenv(
        DIRECT_HOPS_ENV,
        "http://127.0.0.1:8091/v1|claude,http://127.0.0.1:8091/v1|cursor-agent",
    )
    ov = _OV(
        [
            (429, {"error": {"type": "busy"}}, {}),
            (200, _reply("second"), {}),
        ]
    )
    tools = [{"type": "function", "function": {"name": "run_sql"}}]
    out = post_chat({"role": "sql", "tools": tools, "messages": []}, egress=EG, post=ov)
    assert out["choices"] == _reply("second")["choices"]
    assert out["served_provider"] == "cursor-agent"
    assert len(ov.calls) == 2
    assert ov.calls[0]["json"]["model"] == "claude"
    assert ov.calls[1]["json"]["model"] == "cursor-agent"
    assert ov.calls[0]["json"]["tools"] == tools
    assert ov.calls[1]["json"]["tools"] == tools


@pytest.mark.parametrize("status", [402, 404, 410, 503])
def test_flag_on_walks_listed_statuses(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    _on(monkeypatch)
    monkeypatch.setenv(
        DIRECT_HOPS_ENV,
        "http://127.0.0.1:8091/v1|claude,http://127.0.0.1:8091/v1|cursor-agent",
    )
    ov = _OV([(status, {"error": {"type": "x"}}, {}), (200, _reply("ok"), {})])
    out = post_chat({"role": "sql"}, egress=EG, post=ov)
    assert out["choices"] == _reply("ok")["choices"]
    assert len(ov.calls) == 2


def test_flag_on_walks_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    monkeypatch.setenv(
        DIRECT_HOPS_ENV,
        "http://127.0.0.1:8091/v1|claude,http://127.0.0.1:8091/v1|cursor-agent",
    )

    class _TO:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
            self.calls.append(str(kwargs.get("json", {}).get("model")))
            if kwargs.get("json", {}).get("model") == "claude":
                raise httpx.TimeoutException("hop timeout")
            return httpx.Response(200, json=_reply("after-timeout"))

    ov = _TO()
    out = post_chat({"role": "sql"}, egress=EG, post=ov)
    assert out["choices"] == _reply("after-timeout")["choices"]
    assert ov.calls == ["claude", "cursor-agent"]


def test_flag_on_does_not_walk_400(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    monkeypatch.setenv(
        DIRECT_HOPS_ENV,
        "http://127.0.0.1:8091/v1|claude,http://127.0.0.1:8091/v1|cursor-agent",
    )
    ov = _OV([(400, {"error": {"type": "bad"}}, {}), (200, _reply("no"), {})])
    with pytest.raises(OvCallError) as info:
        post_chat({"role": "sql"}, egress=EG, post=ov)
    assert info.value.status == 400
    assert len(ov.calls) == 1


def test_production_tenant_refuses_direct_and_keeps_openvault(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(DIRECT_FLAG, "1")
    monkeypatch.setenv("DMS_TENANT_ID", "cccccccc-cccc-cccc-cccc-cccccccccccc")
    monkeypatch.setenv("OPENVAULT_API_KEY", PLANTED_OV)
    monkeypatch.setenv("OPENVAULT_URL", FAKE_URL)
    assert is_production_tenant() is True
    assert direct_enabled() is False
    with caplog.at_level(logging.ERROR):
        line = warn_direct_startup()
    assert line is not None
    assert "refused" in line
    assert "customer tenant" in line
    ov = _OV([(200, _reply("ov"), {})])
    out = post_chat({"role": "sql"}, egress=EG, post=ov)
    assert out == _reply("ov")
    assert ov.calls[0]["url"] == FAKE_URL + CHAT_PATH
    assert ov.calls[0]["headers"]["Authorization"] == f"Bearer {PLANTED_OV}"


def test_keys_file_mode_600_sends_bearer_and_never_logs_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _on(monkeypatch)
    path = tmp_path / "llm.keys"
    path.write_text(
        f"NVIDIA_API_KEY={PLANTED_NVIDIA}\nGEMINI_API_KEY={PLANTED_GEMINI}\n",
        encoding="utf-8",
    )
    path.chmod(0o600)
    monkeypatch.setenv(DIRECT_KEYS_FILE_ENV, str(path))
    monkeypatch.setenv(DIRECT_HOPS_ENV, f"{NVIDIA_BASE}|{NVIDIA_MODEL}|nvidia")
    ov = _OV([(200, _reply("nv"), {})])
    with caplog.at_level(logging.DEBUG):
        out = post_chat(
            {"role": "sql", "messages": [{"role": "user", "content": "hi"}]},
            egress=EG,
            post=ov,
        )
    assert out["choices"] == _reply("nv")["choices"]
    assert out["served_provider"] == "nvidia"
    sent = ov.calls[0]
    assert sent["url"] == NVIDIA_BASE + "/chat/completions"
    assert sent["headers"]["Authorization"] == f"Bearer {PLANTED_NVIDIA}"
    assert sent["json"]["model"] == NVIDIA_MODEL
    blob = caplog.text
    assert PLANTED_NVIDIA not in blob
    assert PLANTED_GEMINI not in blob


def test_keys_file_mode_644_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    _on(monkeypatch)
    path = tmp_path / "llm.keys"
    path.write_text(f"NVIDIA_API_KEY={PLANTED_NVIDIA}\n", encoding="utf-8")
    path.chmod(0o644)
    monkeypatch.setenv(DIRECT_KEYS_FILE_ENV, str(path))
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    ov = _OV([(200, _reply("no"), {})])
    with pytest.raises(OvCallError) as info:
        post_chat({"role": "sql"}, egress=EG, post=ov)
    assert info.value.code == CODE_DIRECT_KEYS_PERMS
    assert ov.calls == []


def test_default_hops_are_shim_only_even_with_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    _on(monkeypatch)
    path = tmp_path / "llm.keys"
    path.write_text(f"NVIDIA_API_KEY={PLANTED_NVIDIA}\n", encoding="utf-8")
    path.chmod(0o600)
    monkeypatch.setenv(DIRECT_KEYS_FILE_ENV, str(path))
    hops = direct_hops()
    assert [hop.model for hop in hops] == ["claude", "cursor-agent"]
    assert all("127.0.0.1" in hop.url for hop in hops)


def test_startup_warning_when_on(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _on(monkeypatch)
    with caplog.at_level(logging.WARNING):
        line = warn_direct_startup()
    assert line is not None
    assert "DMS_LLM_DIRECT=1 is on" in line
    assert PLANTED_NVIDIA not in (line + caplog.text)


def test_flag_off_startup_is_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(DIRECT_FLAG, raising=False)
    assert warn_direct_startup() is None
    assert direct_enabled() is False


def test_digit_true_does_not_enable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(DIRECT_FLAG, "true")
    monkeypatch.setenv("DMS_TENANT_ID", DEMO_TENANT)
    assert direct_enabled() is False


def test_empty_200_walks_to_the_next_hop(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _on(monkeypatch)
    monkeypatch.setenv(
        DIRECT_HOPS_ENV,
        "http://127.0.0.1:8091/v1|claude,http://127.0.0.1:8091/v1|cursor-agent",
    )
    empty = {"choices": [{"message": {"role": "assistant", "content": ""}}]}
    ov = _OV([(200, empty, {}), (200, _reply("second"), {})])
    with caplog.at_level(logging.INFO):
        out = post_chat({"role": "sql"}, egress=EG, post=ov)
    assert out["choices"] == _reply("second")["choices"]
    assert out["served_provider"] == "cursor-agent"
    assert len(ov.calls) == 2
    assert "empty_reply" in caplog.text


def test_bare_loopback_urls_parse_as_claude_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    monkeypatch.setenv(
        DIRECT_HOPS_ENV,
        "http://127.0.0.1:8091/v1,http://127.0.0.1:8092/v1",
    )
    hops = direct_hops()
    assert [(h.url, h.model) for h in hops] == [
        ("http://127.0.0.1:8091/v1", "claude"),
        ("http://127.0.0.1:8092/v1", "claude"),
    ]


def test_comma_separated_shim_pool_routes_least_busy_and_cools_down_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    from dms_core.ov_chat import direct_hop_stats, reset_direct_pool

    _on(monkeypatch)
    reset_direct_pool()
    monkeypatch.setenv(
        DIRECT_HOPS_ENV,
        "http://127.0.0.1:8091/v1|claude,"
        "http://127.0.0.1:8092/v1|claude,"
        "http://127.0.0.1:8093/v1|claude,"
        "http://127.0.0.1:8091/v1|cursor-agent",
    )
    entered_8091 = threading.Event()
    release_8091 = threading.Event()
    seen_urls: list[str] = []
    lock = threading.Lock()
    fail_8091 = {"on": False}

    def _pool_sender(url: str, **kwargs: Any) -> httpx.Response:
        with lock:
            seen_urls.append(url)
        if "8091" in url and kwargs.get("json", {}).get("model") == "claude":
            if fail_8091["on"]:
                return httpx.Response(
                    429,
                    json={"error": {"type": "plan_limit"}},
                    headers={"Retry-After": "15"},
                )
            entered_8091.set()
            release_8091.wait(timeout=3.0)
        return httpx.Response(200, json=_reply(url))

    holder = threading.Thread(
        target=lambda: post_chat({"role": "sql"}, egress=EG, post=_pool_sender)
    )
    holder.start()
    assert entered_8091.wait(timeout=2.0)
    try:
        out_a = post_chat({"role": "sql"}, egress=EG, post=_pool_sender)
        out_b = post_chat({"role": "sql"}, egress=EG, post=_pool_sender)
        chosen = {
            out_a["choices"][0]["message"]["content"],
            out_b["choices"][0]["message"]["content"],
        }
        assert chosen == {
            "http://127.0.0.1:8092/v1/chat/completions",
            "http://127.0.0.1:8093/v1/chat/completions",
        }
    finally:
        release_8091.set()
        holder.join(timeout=2.0)

    reset_direct_pool()
    seen_urls.clear()
    fail_8091["on"] = True
    walked = post_chat({"role": "sql"}, egress=EG, post=_pool_sender)
    assert "8092" in walked["choices"][0]["message"]["content"]
    stats = direct_hop_stats()
    assert stats[("http://127.0.0.1:8091/v1/chat/completions", "claude")]["cooling_down"] is True
    seen_urls.clear()
    after_cool = post_chat({"role": "sql"}, egress=EG, post=_pool_sender)
    assert after_cool["served_provider"] == "claude-code"
    assert all("8091" not in u for u in seen_urls)
    reset_direct_pool()


def _assert_key_hidden(blob: str, exc: BaseException | None = None) -> None:
    assert PLANTED_ANTHROPIC not in blob
    if exc is not None:
        assert PLANTED_ANTHROPIC not in str(exc)
        assert PLANTED_ANTHROPIC not in repr(exc)
        code = getattr(exc, "code", "")
        assert PLANTED_ANTHROPIC not in str(code)


def test_keyed_hop_sends_bearer_only_on_allowlisted_host(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _on(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED_ANTHROPIC)
    monkeypatch.setenv(DIRECT_HOPS_ENV, f"{ANTHROPIC_BASE}|{ANTHROPIC_MODEL}|ANTHROPIC_API_KEY")
    ov = _OV([(200, _reply("sonnet"), {})])
    body = {"role": "sql", "messages": [{"role": "user", "content": "hi"}]}
    with caplog.at_level(logging.DEBUG):
        out = post_chat(body, egress=EG, post=ov)
    assert out["choices"] == _reply("sonnet")["choices"]
    assert out["served_provider"] == "anthropic-api"
    assert out["served_model"] == ANTHROPIC_MODEL
    sent = ov.calls[0]
    assert sent["url"] == ANTHROPIC_BASE + "/chat/completions"
    assert sent["headers"]["Authorization"] == f"Bearer {PLANTED_ANTHROPIC}"
    assert sent["json"]["model"] == ANTHROPIC_MODEL
    _assert_key_hidden(caplog.text)


def test_shim_then_sonnet_sends_no_key_on_loopback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _on(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED_ANTHROPIC)
    monkeypatch.setenv(DIRECT_HOPS_ENV, SHIM_THEN_SONNET)
    ov = _OV([(200, _reply("shim"), {})])
    with caplog.at_level(logging.DEBUG):
        out = post_chat({"role": "sql"}, egress=EG, post=ov)
    assert out["served_provider"] == "claude-code"
    assert len(ov.calls) == 1
    assert "Authorization" not in ov.calls[0]["headers"]
    assert ov.calls[0]["url"] == "http://127.0.0.1:8091/v1/chat/completions"
    _assert_key_hidden(caplog.text)


def test_fallback_on_shim_connection_refused_stamps_anthropic_api(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _on(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED_ANTHROPIC)
    monkeypatch.setenv(DIRECT_HOPS_ENV, SHIM_THEN_SONNET)

    class _DownThenApi:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
            self.calls.append({"url": url, **kwargs})
            if "127.0.0.1" in url:
                raise httpx.ConnectError("Connection refused")
            return httpx.Response(200, json=_reply("from-api"))

    ov = _DownThenApi()
    with caplog.at_level(logging.DEBUG):
        out = post_chat({"role": "sql"}, egress=EG, post=ov)
    assert out["choices"] == _reply("from-api")["choices"]
    assert out["served_provider"] == "anthropic-api"
    assert out["served_model"] == ANTHROPIC_MODEL
    assert len(ov.calls) == 2
    assert "Authorization" not in ov.calls[0]["headers"]
    assert ov.calls[1]["headers"]["Authorization"] == f"Bearer {PLANTED_ANTHROPIC}"
    assert ov.calls[1]["url"] == ANTHROPIC_BASE + "/chat/completions"
    _assert_key_hidden(caplog.text)


def test_fallback_on_shim_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED_ANTHROPIC)
    monkeypatch.setenv(DIRECT_HOPS_ENV, SHIM_THEN_SONNET)

    class _TO:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
            self.calls.append(url)
            if "127.0.0.1" in url:
                raise httpx.TimeoutException("hop timeout")
            return httpx.Response(200, json=_reply("after-timeout"))

    ov = _TO()
    out = post_chat({"role": "sql"}, egress=EG, post=ov)
    assert out["served_provider"] == "anthropic-api"
    assert ov.calls == [
        "http://127.0.0.1:8091/v1/chat/completions",
        ANTHROPIC_BASE + "/chat/completions",
    ]


def test_fallback_on_shim_5xx(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED_ANTHROPIC)
    monkeypatch.setenv(DIRECT_HOPS_ENV, SHIM_THEN_SONNET)
    ov = _OV([(503, {"error": {"type": "busy", "code": "queue"}}, {}), (200, _reply("api"), {})])
    out = post_chat({"role": "sql"}, egress=EG, post=ov)
    assert out["served_provider"] == "anthropic-api"
    assert len(ov.calls) == 2
    assert ov.calls[1]["headers"]["Authorization"] == f"Bearer {PLANTED_ANTHROPIC}"


def test_no_fallback_on_400(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _on(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED_ANTHROPIC)
    monkeypatch.setenv(DIRECT_HOPS_ENV, SHIM_THEN_SONNET)
    ov = _OV([(400, {"error": {"type": "bad_request"}}, {}), (200, _reply("no"), {})])
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(OvCallError) as info:
            post_chat({"role": "sql"}, egress=EG, post=ov)
    assert info.value.status == 400
    assert info.value.code == "ov_http_400"
    assert len(ov.calls) == 1
    _assert_key_hidden(caplog.text, info.value)


def test_non_allowlisted_keyed_host_is_refused(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _on(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED_ANTHROPIC)
    monkeypatch.setenv(
        DIRECT_HOPS_ENV,
        "https://evil.example.test/v1|claude-sonnet-5-5|ANTHROPIC_API_KEY",
    )
    ov = _OV([(200, _reply("stolen"), {})])
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(OvCallError) as info:
            post_chat({"role": "sql"}, egress=EG, post=ov)
    assert info.value.code == CODE_DIRECT_KEYED_HOST
    assert ov.calls == []
    _assert_key_hidden(caplog.text, info.value)


def test_keyed_hosts_env_extends_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED_ANTHROPIC)
    monkeypatch.setenv(KEYED_HOSTS_ENV, "llm.example.test")
    monkeypatch.setenv(
        DIRECT_HOPS_ENV,
        "https://llm.example.test/v1|demo-model|ANTHROPIC_API_KEY",
    )
    ov = _OV([(200, _reply("ok"), {})])
    out = post_chat({"role": "sql"}, egress=EG, post=ov)
    assert out["served_provider"] == "llm_direct"
    assert ov.calls[0]["headers"]["Authorization"] == f"Bearer {PLANTED_ANTHROPIC}"
    assert ov.calls[0]["url"] == "https://llm.example.test/v1/chat/completions"


def test_offbox_keyed_hop_asks_leave_gate_when_flag_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _on(monkeypatch)
    monkeypatch.setenv("DMS_EGRESS_GATE", "1")
    monkeypatch.setenv("OPENVAULT_URL", FAKE_URL)
    monkeypatch.setenv("OPENVAULT_API_KEY", PLANTED_OV)
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED_ANTHROPIC)
    monkeypatch.setenv(DIRECT_HOPS_ENV, f"{ANTHROPIC_BASE}|{ANTHROPIC_MODEL}|ANTHROPIC_API_KEY")
    gate_calls: list[dict[str, Any]] = []

    def _gate(url: str, **kwargs: Any) -> httpx.Response:
        gate_calls.append({"url": url, **kwargs})
        return httpx.Response(200, json={"allowed": True, "action": "leave", "reasons": []})

    monkeypatch.setattr("dms_core.ov_chat._gate_post", _gate)
    ov = _OV([(200, _reply("api"), {})])
    out = post_chat({"role": "sql"}, egress=EG, post=ov)
    assert out["served_provider"] == "anthropic-api"
    assert len(gate_calls) == 1
    assert gate_calls[0]["url"] == FAKE_URL + "/api/gate/check"
    assert gate_calls[0]["json"]["action"] == "leave"


def test_loopback_skips_leave_gate_when_flag_on(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    monkeypatch.setenv("DMS_EGRESS_GATE", "1")
    monkeypatch.setenv("OPENVAULT_URL", FAKE_URL)
    gate_calls: list[str] = []

    def _gate(url: str, **kwargs: Any) -> httpx.Response:
        gate_calls.append(url)
        return httpx.Response(200, json={"allowed": False, "reasons": ["vault is sealed"]})

    monkeypatch.setattr("dms_core.ov_chat._gate_post", _gate)
    ov = _OV([(200, _reply("local"), {})])
    out = post_chat({"role": "sql"}, egress=EG, post=ov)
    assert out["served_provider"] == "claude-code"
    assert gate_calls == []


def test_invalid_key_env_name_is_hops_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    monkeypatch.setenv(
        DIRECT_HOPS_ENV,
        f"{ANTHROPIC_BASE}|{ANTHROPIC_MODEL}|not a key",
    )
    ov = _OV([(200, _reply("no"), {})])
    with pytest.raises(OvCallError) as info:
        post_chat({"role": "sql"}, egress=EG, post=ov)
    assert info.value.code == CODE_DIRECT_HOPS_INVALID
    assert ov.calls == []


def test_openvault_api_key_as_hop_env_is_refused(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _on(monkeypatch)
    monkeypatch.setenv("OPENVAULT_API_KEY", PLANTED_OV)
    monkeypatch.setenv(
        DIRECT_HOPS_ENV,
        f"{ANTHROPIC_BASE}|{ANTHROPIC_MODEL}|OPENVAULT_API_KEY",
    )
    ov = _OV([(200, _reply("stolen"), {})])
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(OvCallError) as info:
            post_chat({"role": "sql"}, egress=EG, post=ov)
    assert info.value.code == CODE_DIRECT_KEY_ENV
    assert ov.calls == []
    assert PLANTED_OV not in caplog.text
    assert PLANTED_OV not in str(info.value)


def test_ov_prefix_value_is_not_sent_offbox(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _on(monkeypatch)
    planted = "ov_planted_on_anthropic_env"
    monkeypatch.setenv("ANTHROPIC_API_KEY", planted)
    monkeypatch.setenv(DIRECT_HOPS_ENV, f"{ANTHROPIC_BASE}|{ANTHROPIC_MODEL}|ANTHROPIC_API_KEY")
    ov = _OV([(200, _reply("stolen"), {})])
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(OvCallError) as info:
            post_chat({"role": "sql"}, egress=EG, post=ov)
    assert info.value.code == CODE_DIRECT_KEY_ENV
    assert ov.calls == []
    assert planted not in caplog.text
    assert planted not in str(info.value)


def test_anthropic_hop_adapts_temperature_and_json_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _on(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED_ANTHROPIC)
    monkeypatch.setenv(DIRECT_HOPS_ENV, SHIM_THEN_SONNET)

    class _DownThenApi:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
            self.calls.append({"url": url, **kwargs})
            if "127.0.0.1" in url:
                raise httpx.ConnectError("Connection refused")
            return httpx.Response(200, json=_reply("from-api"))

    body = {
        "role": "sql",
        "messages": [{"role": "user", "content": "hi"}],
        "temperature": 0,
        "top_p": 0.9,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "Reply", "schema": {"type": "object"}},
        },
    }
    ov = _DownThenApi()
    out = post_chat(body, egress=EG, post=ov)
    assert out["served_provider"] == "anthropic-api"
    shim_json = ov.calls[0]["json"]
    assert shim_json["temperature"] == 0
    assert shim_json["top_p"] == 0.9
    assert "strict" not in shim_json["response_format"]["json_schema"]
    api_json = ov.calls[1]["json"]
    assert "temperature" not in api_json
    assert "top_p" not in api_json
    assert api_json["response_format"]["json_schema"]["strict"] is True
    assert api_json["model"] == ANTHROPIC_MODEL


def test_loopback_keeps_temperature_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    ov = _OV([(200, _reply("ok"), {})])
    post_chat({"role": "sql", "temperature": 0, "messages": []}, egress=EG, post=ov)
    assert ov.calls[0]["json"]["temperature"] == 0
