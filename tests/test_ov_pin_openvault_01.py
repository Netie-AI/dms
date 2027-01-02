"""When DMS_MODEL_PIN_FILE is set, the OpenVault path sends model and strict."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from dms_core import model_pin, ov_chat

PINNED = "claude-sonnet-5-6"


class _Reply:
    def __init__(self, status: int, data: dict[str, Any]) -> None:
        self.status_code = status
        self.headers: dict[str, str] = {}
        self._data = data

    def json(self) -> dict[str, Any]:
        return self._data


def test_unpinned_openvault_sends_neither_model_nor_strict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DMS_LLM_DIRECT", raising=False)
    monkeypatch.delenv(model_pin.PIN_ENV, raising=False)
    monkeypatch.setenv("OPENVAULT_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("OPENVAULT_API_KEY", "ov_test_key_for_pin")
    seen: list[dict[str, Any]] = []

    def post(url: str, *, headers: Any, json: dict[str, Any], timeout: Any) -> _Reply:  # noqa: A002
        seen.append(dict(json))
        return _Reply(200, {"choices": [{"message": {"content": "ok"}}], "model": "other"})

    egress = ov_chat.Egress(role="sql", sends=frozenset({ov_chat.Sends.QUESTION}))
    ov_chat.post_chat(
        {"role": "sql", "messages": [{"role": "user", "content": "q"}]},
        egress=egress,
        post=post,
        default_wait_s=1,
    )
    assert seen
    assert "model" not in seen[0]
    assert "strict" not in seen[0]


def test_pinned_openvault_sends_model_and_strict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("DMS_LLM_DIRECT", raising=False)
    monkeypatch.setenv("OPENVAULT_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("OPENVAULT_API_KEY", "ov_test_key_for_pin")
    path = tmp_path / "pin.json"
    path.write_text(json.dumps({"model": PINNED}), encoding="utf-8")
    monkeypatch.setenv(model_pin.PIN_ENV, str(path))
    seen: list[dict[str, Any]] = []

    def post(url: str, *, headers: Any, json: dict[str, Any], timeout: Any) -> _Reply:  # noqa: A002
        seen.append(dict(json))
        return _Reply(
            200,
            {
                "choices": [{"message": {"content": "ok"}}],
                "model": PINNED,
                "served_model": PINNED,
            },
        )

    egress = ov_chat.Egress(role="sql", sends=frozenset({ov_chat.Sends.QUESTION}))
    reply = ov_chat.post_chat(
        {"role": "sql", "messages": [{"role": "user", "content": "q"}]},
        egress=egress,
        post=post,
        default_wait_s=1,
    )
    assert seen[0]["model"] == PINNED
    assert seen[0]["strict"] is True
    assert reply["served_model"] == PINNED
