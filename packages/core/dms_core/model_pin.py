"""MODEL-PIN-01: the one model an install was gated on.

``DMS_MODEL_PIN_FILE`` names a small JSON file,
``{"model": ..., "last_good": ..., "aliases": {model: [other exact names]}}``,
written by ``scripts/verify/model_gate.py adopt``. Unset (the default) changes
nothing. Set, ``dms_core.ov_chat`` serves only replies that name the pinned model,
or ``last_good`` when the pinned name is gone, and says so on the answer. A file
that cannot be read refuses every call: a pin that is silently ignored is the
silent switch it exists to stop.

Swap scenario (CLAUDE.md rule 6): a new model release, or a retired one. Once
OpenVault can hold the pin per install, this file goes away.
"""

from __future__ import annotations

import functools
import json
import os
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

PIN_ENV = "DMS_MODEL_PIN_FILE"
#: Set by a lane that will write the fallback note on its answer.
_NOTES: ContextVar[list[str] | None] = ContextVar("dms_model_fallback_notes", default=None)


class PinInvalid(ValueError):
    pass


@dataclass(frozen=True)
class Pin:
    model: str
    last_good: str = ""
    aliases: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


def load() -> Pin | None:
    path = os.environ.get(PIN_ENV, "").strip()
    if not path:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        model = str(data.get("model") or "").strip()
        last_good = str(data.get("last_good") or "").strip()
        aliases = {
            str(name): tuple(str(other) for other in others)
            for name, others in (data.get("aliases") or {}).items()
            if isinstance(others, list)
        }
    except (OSError, ValueError, AttributeError):
        raise PinInvalid(path) from None
    if not model:
        raise PinInvalid(path)
    return Pin(model, "" if last_good == model else last_good, aliases)


def served_name(reply: Any) -> str:
    """The name the provider put on the reply. Empty when it named none."""
    if not isinstance(reply, dict):
        return ""
    if "served_reported" in reply:
        return str(reply["served_reported"] or "").strip()
    return str(reply.get("served_model") or reply.get("model") or "").strip()


def same(served: str, wanted: str, pin: Pin) -> bool:
    """Exact id, or a name the pin file lists for it. Nothing is matched by part."""
    if not served or not wanted:
        return False
    return served == wanted or served in pin.aliases.get(wanted, ())


@contextmanager
def noting_fallback() -> Iterator[list[str]]:
    """Wrap a lane that writes the fallback note. Outside it a stand-in is refused."""
    notes: list[str] = []
    token = _NOTES.set(notes)
    try:
        yield notes
    finally:
        _NOTES.reset(token)


def can_say_fallback() -> bool:
    return _NOTES.get() is not None


def note_fallback(text: str) -> None:
    notes = _NOTES.get()
    if notes is not None and text not in notes:
        notes.append(text)


_Lane = TypeVar("_Lane", bound=Callable[..., Any])


def says_fallback(lane: _Lane) -> _Lane:
    """A lane that may use ``last_good``: the note goes on the envelope it returns."""

    @functools.wraps(lane)
    def run(*args: Any, **kwargs: Any) -> Any:
        with noting_fallback() as notes:
            out = lane(*args, **kwargs)
        env = out.get("envelope", out) if isinstance(out, dict) else None
        if notes and isinstance(env, dict):
            said = env.get("assumptions")
            if not isinstance(said, list):
                said = env["assumptions"] = []
            said.extend(f"model_fallback: {note}" for note in notes)
        return out

    return run  # type: ignore[return-value]
