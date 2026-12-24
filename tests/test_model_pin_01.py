"""MODEL-PIN-01: a pinned install never switches model silently."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from dms_core import model_pin, ov_chat

PINNED = "claude-sonnet-5-6"
OLD = "claude-sonnet-5-5"


class _Reply:
    def __init__(self, status: int, data: dict[str, Any]) -> None:
        self.status_code = status
        self.headers: dict[str, str] = {}
        self._data = data

    def json(self) -> dict[str, Any]:
        return self._data


def _said(model: str | None) -> dict[str, Any]:
    out: dict[str, Any] = {"choices": [{"message": {"content": "ok"}}]}
    if model:
        out["model"] = model
    return out


def _model(sent: list[str], served: dict[str, tuple[int, str | None]]):
    """A stand-in model endpoint: asked name -> (status, the name it says served)."""

    def post(url: str, *, headers: Any, json: dict[str, Any], timeout: Any) -> _Reply:  # noqa: A002
        sent.append(str(json.get("model") or ""))
        status, name = served[sent[-1]] if sent[-1] in served else served["*"]
        return _Reply(status, _said(name))

    return post


@pytest.fixture(autouse=True)
def _direct(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_LLM_DIRECT", "1")
    monkeypatch.delenv("DMS_TENANT_ID", raising=False)
    monkeypatch.setenv("DMS_LLM_DIRECT_HOPS", "http://127.0.0.1:1/v1|claude")
    monkeypatch.delenv(model_pin.PIN_ENV, raising=False)
    ov_chat.reset_direct_pool()


def _pin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **pin: str) -> None:
    path = tmp_path / "model_pin.json"
    path.write_text(json.dumps(pin), encoding="utf-8")
    monkeypatch.setenv(model_pin.PIN_ENV, str(path))


def _ask(post: Any) -> Any:
    egress = ov_chat.Egress(role="sql", sends=frozenset({ov_chat.Sends.QUESTION}))
    body = {"role": "sql", "messages": [{"role": "user", "content": "q"}]}
    return ov_chat.post_chat(body, egress=egress, post=post)


def test_unpinned_sends_the_hop_name_and_takes_any_model() -> None:
    sent: list[str] = []
    reply = _ask(_model(sent, {"*": (200, "something-else")}))
    assert sent == ["claude"]
    assert reply["served_model"] == "something-else"


def test_pinned_asks_for_the_pin_and_accepts_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _pin(monkeypatch, tmp_path, model=PINNED)
    sent: list[str] = []
    reply = _ask(_model(sent, {"*": (200, f"claude-code/{PINNED}-20260929")}))
    assert sent == [PINNED]
    assert "model_fallback" not in reply


@pytest.mark.parametrize("served", ["claude-haiku-5-5", None])
def test_another_or_unnamed_model_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, served: str | None
) -> None:
    _pin(monkeypatch, tmp_path, model=PINNED, last_good=OLD)
    with pytest.raises(ov_chat.OvModelPin) as raised:
        _ask(_model([], {"*": (200, served)}))
    assert raised.value.code == ov_chat.CODE_MODEL_NOT_PINNED


@pytest.mark.parametrize("status", [404, 410])
def test_gone_pin_uses_last_good_and_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: int
) -> None:
    _pin(monkeypatch, tmp_path, model=PINNED, last_good=OLD)
    sent: list[str] = []
    reply = _ask(_model(sent, {PINNED: (status, None), OLD: (200, OLD)}))
    assert sent == [PINNED, OLD]
    assert reply["model_fallback"] == f"{PINNED} -> {OLD}"


def test_gone_pin_with_no_last_good_never_walks_to_another_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(
        "DMS_LLM_DIRECT_HOPS", "http://127.0.0.1:1/v1|claude,http://127.0.0.1:1/v1|cursor-agent"
    )
    _pin(monkeypatch, tmp_path, model=PINNED)
    sent: list[str] = []
    with pytest.raises(ov_chat.OvModelPin) as raised:
        _ask(_model(sent, {PINNED: (404, None), "*": (200, "cursor-agent")}))
    assert raised.value.code == ov_chat.CODE_MODEL_GONE
    assert sent == [PINNED]


def test_a_pin_file_that_cannot_be_read_refuses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(model_pin.PIN_ENV, str(tmp_path / "missing.json"))
    with pytest.raises(ov_chat.OvModelPin) as raised:
        _ask(_model([], {"*": (200, PINNED)}))
    assert raised.value.code == ov_chat.CODE_MODEL_PIN_INVALID
