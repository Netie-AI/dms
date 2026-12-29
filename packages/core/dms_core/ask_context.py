"""What the ask route knows about this ask that the model should be told."""

from __future__ import annotations

from contextvars import ContextVar, Token

_space_name: ContextVar[str] = ContextVar("dms_ask_space_name", default="")


def set_space_name(name: str) -> Token[str]:
    return _space_name.set(name.strip())


def reset_space_name(token: Token[str]) -> None:
    _space_name.reset(token)


def space_name() -> str:
    """The name of the Space being asked in, or ""."""
    return _space_name.get()
