"""UX-CREATE-PREMIUM-01. Cursor v1 stream ticks, progress, plain failures.

Create only. The ask serving path is not imported.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from dms_core.create_generator import GeneratorError, default_cursor
from dms_core.create_progress import bind, snapshot
from dms_core.harness_sec import enabled as harness_enabled

from tests.test_create_surface_01 import (
    CURSOR_KEY,
    HEADERS,
    _allow,
    _app,
    _client,
    _cursor_record,
    _no_stream,
    _open,
    _patch,
    _usage,
)

GEN = Path("packages/core/dms_core/create_generator.py")


def test_adapter_stays_on_cursor_v1() -> None:
    source = GEN.read_text(encoding="utf-8")
    assert "/v1/agents" in source
    assert "/v0/agents" not in source
    assert "/v1/agents/{agent_id}/runs/{run_id}/stream" in source
    assert "artifacts/download" in source


def test_progress_endpoint_ticks_and_hides_the_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = _client(monkeypatch, tmp_path, "1")
    _patch(monkeypatch, [_usage(_app(), 11, 0.02)])
    session_id = _open(client)
    idle = client.get(f"/v1/studio/create/sessions/{session_id}/progress", headers=HEADERS)
    assert idle.status_code == 200, idle.text
    assert idle.json()["ticks"] == []
    view = client.post(f"/v1/studio/create/sessions/{session_id}/generate", headers=HEADERS)
    assert view.status_code == 200, view.text
    body = client.get(f"/v1/studio/create/sessions/{session_id}/progress", headers=HEADERS).json()
    labels = [item["label"] for item in body["ticks"]]
    assert "Reading the schema" in labels
    assert "Asking the generator" in labels
    assert "Checking" in labels
    dumped = json.dumps(body)
    assert CURSOR_KEY not in dumped
    assert "sk-" not in dumped
    assert "{" not in body["label"]


def test_cursor_stream_ticks_without_tool_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    monkeypatch.setenv("CURSOR_AGENTS_URL", "https://cursor.example")
    monkeypatch.setattr("dms_core.create_generator.time.sleep", lambda _seconds: None)
    recorded = _cursor_record()
    agent = "bc-00000000-0000-0000-0000-000000000001"
    run = "run-00000000-0000-0000-0000-000000000001"
    result = {
        "runId": run,
        "status": "FINISHED",
        "text": json.dumps(recorded["file"]),
    }
    lines = [
        "event: status",
        f'data: {{"runId":"{run}","status":"RUNNING"}}',
        "",
        "event: assistant",
        'data: {"text":"I will write the deck now."}',
        "",
        "event: tool_call",
        'data: {"callId":"call-1","name":"read_file","status":"running","args":{"path":"SECRET"}}',
        "",
        "event: result",
        "data: " + json.dumps(result),
        "",
        "event: done",
        "data: {}",
        "",
    ]

    class _Stream:
        status_code = 200

        def __enter__(self) -> _Stream:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def raise_for_status(self) -> None:
            return None

        def iter_lines(self) -> Any:
            yield from lines

    def stream(method: str, url: str, **kwargs: Any) -> _Stream:
        assert method == "GET"
        assert url == f"https://cursor.example/v1/agents/{agent}/runs/{run}/stream"
        assert kwargs["headers"]["Accept"] == "text/event-stream"
        assert kwargs["auth"] == (CURSOR_KEY, "")
        return _Stream()

    class _Resp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._payload

    def post(url: str, **kwargs: Any) -> _Resp:
        assert "/v0/" not in url
        assert url == "https://cursor.example/v1/agents"
        return _Resp(recorded["create"])

    def get(url: str, **kwargs: Any) -> _Resp:
        if url.endswith("/artifacts"):
            return _Resp({"items": []})
        raise AssertionError(url)

    monkeypatch.setattr(httpx, "stream", stream)
    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(httpx, "get", get)
    with bind("sess-stream"):
        raw = default_cursor({"prompt": {"text": "Build the deck"}}, CURSOR_KEY)
        body = snapshot("sess-stream")
    assert raw["content"]["title"] == "Orders deck"
    labels = [item["label"] for item in body["ticks"]]
    assert "The Cursor agent is writing" in labels
    assert "I will write the deck now." in labels
    assert "Reading a file" in labels
    dumped = json.dumps(body)
    assert "SECRET" not in dumped
    assert CURSOR_KEY not in dumped
    assert CURSOR_KEY not in json.dumps(raw)


def test_cursor_poll_ticks_when_stream_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    monkeypatch.setenv("CURSOR_AGENTS_URL", "https://cursor.example")
    monkeypatch.setattr("dms_core.create_generator.time.sleep", lambda _seconds: None)
    _no_stream(monkeypatch)
    recorded = _cursor_record()
    run_gets = {"n": 0}

    class _Resp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._payload

    def post(url: str, **kwargs: Any) -> _Resp:
        assert url == "https://cursor.example/v1/agents"
        return _Resp(recorded["create"])

    def get(url: str, **kwargs: Any) -> _Resp:
        agent = "bc-00000000-0000-0000-0000-000000000001"
        run = "run-00000000-0000-0000-0000-000000000001"
        if url == f"https://cursor.example/v1/agents/{agent}/runs/{run}":
            run_gets["n"] += 1
            if run_gets["n"] == 1:
                pending = dict(recorded["run"])
                pending["status"] = "RUNNING"
                return _Resp(pending)
            return _Resp(recorded["run"])
        if url.endswith("/artifacts"):
            return _Resp({"items": []})
        raise AssertionError(url)

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(httpx, "get", get)
    with bind("sess-poll"):
        raw = default_cursor({"prompt": {"text": "Build the deck"}}, CURSOR_KEY)
        body = snapshot("sess-poll")
    assert raw["status"] == "FINISHED"
    labels = [item["label"] for item in body["ticks"]]
    assert "The Cursor agent is writing" in labels
    assert "Collecting the files" in labels


def test_failures_are_sentences_not_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    client = _client(monkeypatch, tmp_path, "1")
    monkeypatch.setenv("DMS_CREATE_GENERATOR", "cursor_api")
    monkeypatch.setenv("CURSOR_API_KEY", CURSOR_KEY)
    monkeypatch.delenv("DMS_CREATE_CURSOR_REPO", raising=False)
    session_id = _open(client)
    missing = client.post(f"/v1/studio/create/sessions/{session_id}/generate", headers=HEADERS)
    assert missing.status_code == 400
    assert missing.json()["detail"] == (
        "The Create repo is not set, so nothing was sent to Cursor."
    )
    assert "{" not in missing.json()["detail"]
    assert CURSOR_KEY not in missing.text


def test_harness_lock_stays_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _allow(monkeypatch)
    monkeypatch.setenv("DMS_CREATE", "1")
    monkeypatch.setenv("DMS_CREATE_GENERATOR", "cursor_api")
    monkeypatch.setenv("DMS_HARNESS_SEC", "1")
    monkeypatch.setenv("CURSOR_API_KEY", CURSOR_KEY)
    assert harness_enabled() is True
    client = _client(monkeypatch, tmp_path, "1")
    monkeypatch.setenv("DMS_CREATE_GENERATOR", "cursor_api")
    monkeypatch.setenv("DMS_HARNESS_SEC", "1")
    session_id = _open(client)
    refused = client.post(f"/v1/studio/create/sessions/{session_id}/generate", headers=HEADERS)
    assert refused.status_code == 400
    assert refused.json()["detail"] == (
        "Direct Cursor Create is refused while the harness lock is on."
    )
    with pytest.raises(GeneratorError) as exc:
        from dms_core.create_generator import selected_provider

        selected_provider()
    assert exc.value.code == "cursor_direct_refused"
    assert CURSOR_KEY not in str(exc.value)


def test_progress_is_not_on_the_ask_path() -> None:
    ask = Path("packages/executor/dms_executor/generative_ask.py").read_text(encoding="utf-8")
    assert "create_progress" not in ask
    assert "DMS_CREATE" not in ask
    route = Path("apps/api/dms_api/routes/studio_create.py").read_text(encoding="utf-8")
    assert "/sessions/{session_id}/progress" in route
    chat = Path("apps/api/dms_api/routes/chat.py").read_text(encoding="utf-8")
    assert "create_progress" not in chat
