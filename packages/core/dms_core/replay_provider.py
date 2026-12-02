"""File replay for the DMS model client. Tests and dry runs only.

Selected only when ``DMS_REPLAY_PROVIDER`` is the exact digit 1. Serving
never sets that flag. When it is on, ``post_chat`` does not open a network
socket and does not read a key: it writes the full request under
``DMS_REPLAY_DIR`` and reads the matching reply file. A missing reply is
``replay_reply_missing``, never an empty completion or a canned SQL.

Swap: a recorded OpenAI-style chat envelope on disk instead of OpenVault HTTP.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from dms_core.ov_chat import Egress, OvCallError

FLAG = "DMS_REPLAY_PROVIDER"
DIR_ENV = "DMS_REPLAY_DIR"
CODE_MISSING = "replay_reply_missing"
CODE_DIR = "replay_dir_missing"
CODE_UNREADABLE = "replay_reply_unreadable"
UNTAGGED = "_untagged"

_TURN: ContextVar[str] = ContextVar("dms_replay_turn", default="")
_SEQ: ContextVar[int] = ContextVar("dms_replay_seq", default=0)


class ReplayReplyMissing(OvCallError):
    """The request was written; the matching reply file is not there."""

    def __init__(self, *, request_path: str, reply_path: str) -> None:
        self.request_path = request_path
        self.reply_path = reply_path
        super().__init__(CODE_MISSING)
        self.args = (
            f"{CODE_MISSING}: wrote {request_path}; missing reply {reply_path}",
        )


class ReplayReplyUnreadable(OvCallError):
    """The reply file exists but is not a chat completion object."""

    def __init__(self, *, reply_path: str, why: str) -> None:
        self.reply_path = reply_path
        super().__init__(CODE_UNREADABLE)
        self.args = (f"{CODE_UNREADABLE}: {reply_path}: {why}",)


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_REPLAY_PROVIDER`` is the digit 1."""
    source = os.environ if env is None else env
    return str(source.get(FLAG) or "").strip() == "1"


def replay_dir(env: Mapping[str, str] | None = None) -> Path | None:
    source = os.environ if env is None else env
    raw = str(source.get(DIR_ENV) or "").strip()
    return Path(raw) if raw else None


@contextmanager
def bind_turn(turn_id: str) -> Iterator[None]:
    """Name the next request files ``{turn}/call_NNN_*.json``."""
    token_t = _TURN.set(str(turn_id or "").strip() or UNTAGGED)
    token_s = _SEQ.set(0)
    try:
        yield
    finally:
        _TURN.reset(token_t)
        _SEQ.reset(token_s)


def maybe_replay(body: Mapping[str, Any], egress: Egress) -> dict[str, Any] | None:
    """Serve from disk when the flag is on. None leaves ``post_chat`` on HTTP.

    Flag on never falls through: a missing dir or missing reply is an error,
    not OpenVault.
    """
    if not enabled():
        return None
    folder = replay_dir()
    if folder is None:
        raise OvCallError(CODE_DIR)
    return complete(body, egress, folder)


def complete(
    body: Mapping[str, Any], egress: Egress, folder: Path
) -> dict[str, Any]:
    """Write the request, then return the matching reply object."""
    seq = _SEQ.get() + 1
    _SEQ.set(seq)
    turn = _TURN.get() or UNTAGGED
    slot = folder / turn
    slot.mkdir(parents=True, exist_ok=True)
    request_path = slot / f"call_{seq:03d}_request.json"
    reply_path = slot / f"call_{seq:03d}_reply.json"
    request_path.write_text(
        json.dumps(_request_dump(body, egress, seq=seq, turn=turn), indent=2)
        + "\n",
        encoding="utf-8",
    )
    if not reply_path.is_file():
        raise ReplayReplyMissing(
            request_path=str(request_path), reply_path=str(reply_path)
        )
    try:
        raw = json.loads(reply_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ReplayReplyUnreadable(
            reply_path=str(reply_path), why=type(exc).__name__
        ) from None
    if not _is_chat_reply(raw):
        raise ReplayReplyUnreadable(
            reply_path=str(reply_path),
            why="need a chat completion object with choices[0].message",
        )
    return raw


def _request_dump(
    body: Mapping[str, Any], egress: Egress, *, seq: int, turn: str
) -> dict[str, Any]:
    payload = dict(body)
    messages = payload.get("messages")
    tools = payload.get("tools")
    return {
        "seq": seq,
        "turn": turn,
        "role": egress.role,
        "sends": sorted(item.value for item in egress.sends),
        "local": egress.local,
        "system": _system_text(messages),
        "tools": tools if tools is not None else None,
        "body": _jsonable(payload),
    }


def _system_text(messages: Any) -> str:
    if not isinstance(messages, list):
        return ""
    parts: list[str] = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        if str(item.get("role") or "") != "system":
            continue
        content = item.get("content")
        if isinstance(content, str) and content.strip():
            parts.append(content)
    return "\n\n".join(parts)


def _is_chat_reply(raw: Any) -> bool:
    if not isinstance(raw, dict):
        return False
    choices = raw.get("choices")
    if not isinstance(choices, list) or not choices:
        return False
    first = choices[0]
    if not isinstance(first, dict):
        return False
    message = first.get("message")
    return isinstance(message, dict)


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


__all__ = [
    "CODE_DIR",
    "CODE_MISSING",
    "CODE_UNREADABLE",
    "DIR_ENV",
    "FLAG",
    "ReplayReplyMissing",
    "ReplayReplyUnreadable",
    "bind_turn",
    "complete",
    "enabled",
    "maybe_replay",
    "replay_dir",
]
