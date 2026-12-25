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
    _ask(_model(sent, {"*": (200, PINNED)}))
    assert sent == [PINNED]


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
    with model_pin.noting_fallback() as notes:
        _ask(_model(sent, {PINNED: (status, None), OLD: (200, OLD)}))
    assert sent == [PINNED, OLD]
    assert notes == [f"{PINNED} -> {OLD}"]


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


@pytest.mark.parametrize(
    ("pin", "served"),
    [
        ("claude-sonnet-4-20250514", "claude-sonnet-4-20261201"),
        ("claude-sonnet-4-20250514", "claude-sonnet-4"),
        ("openai/llama-3", "evil/llama-3"),
        ("claude-sonnet-5-6", "claude-sonnet-5-6-mini"),
    ],
)
def test_only_the_exact_id_is_the_pinned_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pin: str, served: str
) -> None:
    _pin(monkeypatch, tmp_path, model=pin)
    with pytest.raises(ov_chat.OvModelPin):
        _ask(_model([], {"*": (200, served)}))


def test_an_alias_counts_only_when_the_pin_file_names_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "model_pin.json"
    path.write_text(json.dumps({"model": PINNED, "aliases": {PINNED: [f"host/{PINNED}"]}}))
    monkeypatch.setenv(model_pin.PIN_ENV, str(path))
    assert _ask(_model([], {"*": (200, f"host/{PINNED}")}))


def test_a_nameless_reply_is_not_given_the_asked_name() -> None:
    reply = _ask(_model([], {"*": (200, None)}))
    assert not reply.get("served_model")
    assert not str(reply.get("model") or "")


def test_a_lane_that_cannot_say_so_refuses_the_stand_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _pin(monkeypatch, tmp_path, model=PINNED, last_good=OLD)
    sent: list[str] = []
    with pytest.raises(ov_chat.OvModelPin) as raised:
        ov_chat.post_chat(
            {"messages": []},
            egress=ov_chat.Egress(role="sql", sends=frozenset({ov_chat.Sends.QUESTION})),
            post=_model(sent, {PINNED: (404, None), OLD: (200, OLD)}),
        )
    assert raised.value.code == ov_chat.CODE_MODEL_GONE and sent == [PINNED]


@pytest.mark.parametrize("lane", ["ml_studio_and_forecast"])
def test_the_studio_and_forecast_model_call_refuses_the_stand_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, lane: str
) -> None:
    import httpx
    from dms_executor.ai_floor_direct import ov_chat as studio_chat

    _pin(monkeypatch, tmp_path, model=PINNED, last_good=OLD)
    monkeypatch.setattr(httpx, "post", _model([], {PINNED: (404, None), OLD: (200, OLD)}))
    with pytest.raises(ov_chat.OvCallError):
        studio_chat("sql", [{"role": "user", "content": "q"}], timeout=5.0)
