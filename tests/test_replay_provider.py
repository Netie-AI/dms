"""Replay provider contract. No model HTTP and no keys.

DMS_REPLAY_PROVIDER is the digit 1 only. Serving never sets it. A missing
reply is replay_reply_missing, never an empty completion.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from dms_core.ov_chat import Egress, OvCallError, Sends, post_chat
from dms_core.replay_provider import (
    CODE_DIR,
    CODE_MISSING,
    CODE_UNREADABLE,
    DIR_ENV,
    FLAG,
    ReplayReplyMissing,
    ReplayReplyUnreadable,
    bind_turn,
    enabled,
)

ROOT = Path(__file__).resolve().parents[1]
EG = Egress(role="sql", sends=frozenset({Sends.QUESTION, Sends.SCHEMA}))
BODY = {
    "role": "sql",
    "messages": [
        {"role": "system", "content": "You write one read-only SELECT."},
        {"role": "user", "content": "QUESTION: how many lots?"},
    ],
    "max_tokens": 1500,
}


def _reply(content: str) -> dict[str, Any]:
    return {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "served_provider": "replay",
    }


def test_flag_accepts_only_the_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    assert enabled() is False
    for token in ("", "0", "true", "yes", "on", "2"):
        monkeypatch.setenv(FLAG, token)
        assert enabled() is False
    monkeypatch.setenv(FLAG, "1")
    assert enabled() is True


def test_flag_off_still_requires_a_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    monkeypatch.delenv("OPENVAULT_API_KEY", raising=False)
    monkeypatch.delenv("CORTEX_API_KEY", raising=False)
    monkeypatch.setenv(DIR_ENV, str(tmp_path))
    with pytest.raises(OvCallError) as info:
        post_chat(BODY, egress=EG)
    assert info.value.code == "ov_api_key_missing"


def test_flag_on_without_dir_does_not_hit_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.delenv(DIR_ENV, raising=False)
    monkeypatch.delenv("OPENVAULT_API_KEY", raising=False)

    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("http")

    with pytest.raises(OvCallError) as info:
        post_chat(BODY, egress=EG, post=boom)
    assert info.value.code == CODE_DIR


def test_missing_reply_writes_the_request_and_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(DIR_ENV, str(tmp_path))
    with bind_turn("q01"):
        with pytest.raises(ReplayReplyMissing) as info:
            post_chat(BODY, egress=EG)
    err = info.value
    assert err.code == CODE_MISSING
    request = Path(err.request_path)
    assert request.is_file()
    dumped = json.loads(request.read_text(encoding="utf-8"))
    assert dumped["role"] == "sql"
    assert dumped["seq"] == 1
    assert dumped["turn"] == "q01"
    assert "You write one read-only SELECT." in dumped["system"]
    assert dumped["body"]["messages"][1]["content"].endswith("how many lots?")
    assert dumped["sends"] == ["question", "schema"]
    assert not Path(err.reply_path).exists()


def test_matching_reply_is_returned_and_http_is_not_called(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(DIR_ENV, str(tmp_path))
    slot = tmp_path / "q02"
    slot.mkdir()
    (slot / "call_001_reply.json").write_text(
        json.dumps(_reply("```sql\nSELECT 1\n```")) + "\n", encoding="utf-8"
    )

    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("http")

    with bind_turn("q02"):
        out = post_chat(BODY, egress=EG, post=boom)
    assert out["choices"][0]["message"]["content"] == "```sql\nSELECT 1\n```"
    dumped = json.loads((slot / "call_001_request.json").read_text(encoding="utf-8"))
    assert dumped["seq"] == 1


def test_unreadable_reply_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(DIR_ENV, str(tmp_path))
    slot = tmp_path / "q03"
    slot.mkdir()
    (slot / "call_001_reply.json").write_text("{not json", encoding="utf-8")
    with bind_turn("q03"):
        with pytest.raises(ReplayReplyUnreadable) as info:
            post_chat(BODY, egress=EG)
    assert info.value.code == CODE_UNREADABLE


def test_reply_without_choices_is_not_a_silent_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(DIR_ENV, str(tmp_path))
    slot = tmp_path / "q04"
    slot.mkdir()
    (slot / "call_001_reply.json").write_text("{}\n", encoding="utf-8")
    with bind_turn("q04"):
        with pytest.raises(ReplayReplyUnreadable):
            post_chat(BODY, egress=EG)


def test_sequential_calls_use_matching_reply_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(DIR_ENV, str(tmp_path))
    slot = tmp_path / "q05"
    slot.mkdir()
    (slot / "call_001_reply.json").write_text(
        json.dumps(_reply("first")) + "\n", encoding="utf-8"
    )
    (slot / "call_002_reply.json").write_text(
        json.dumps(_reply("second")) + "\n", encoding="utf-8"
    )
    with bind_turn("q05"):
        first = post_chat(BODY, egress=EG)
        second = post_chat(BODY, egress=EG)
    assert first["choices"][0]["message"]["content"] == "first"
    assert second["choices"][0]["message"]["content"] == "second"


def test_role_mismatch_still_refuses_before_replay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(DIR_ENV, str(tmp_path))
    with pytest.raises(ValueError, match="egress_role_mismatch"):
        post_chat({"role": "reason"}, egress=EG)


def test_serving_trees_do_not_select_replay() -> None:
    forbidden = ("apps/api", "deploy", ".env.example")
    hits: list[str] = []
    for rel in forbidden:
        path = ROOT / rel
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            if FLAG in text or DIR_ENV in text:
                hits.append(rel)
            continue
        for file in path.rglob("*"):
            if not file.is_file() or file.suffix in {".png", ".jpg", ".webp"}:
                continue
            try:
                text = file.read_text(encoding="utf-8")
            except UnicodeError:
                continue
            if FLAG in text or DIR_ENV in text:
                hits.append(str(file.relative_to(ROOT)))
    assert hits == []
