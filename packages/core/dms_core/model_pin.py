"""MODEL-PIN-01: the one model an install was gated on.

``DMS_MODEL_PIN_FILE`` names a small JSON file, ``{"model": ..., "last_good": ...}``,
written by ``scripts/verify/model_gate.py adopt``. Unset (the default) changes
nothing. Set, ``dms_core.ov_chat`` serves only replies that name the pinned model,
or ``last_good`` when the pinned name is gone, and says so on the answer. A file
that cannot be read refuses every call: a pin that is silently ignored is the
silent switch it exists to stop.

Swap scenario (CLAUDE.md rule 6): a new model release, or a retired one. Once
OpenVault can hold the pin per install, this file goes away.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PIN_ENV = "DMS_MODEL_PIN_FILE"
_DATE_SUFFIX = re.compile(r"-20\d{6}$")


class PinInvalid(ValueError):
    pass


@dataclass(frozen=True)
class Pin:
    model: str
    last_good: str = ""


def load() -> Pin | None:
    path = os.environ.get(PIN_ENV, "").strip()
    if not path:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        model = str(data.get("model") or "").strip()
        last_good = str(data.get("last_good") or "").strip()
    except (OSError, ValueError, AttributeError):
        raise PinInvalid(path) from None
    if not model:
        raise PinInvalid(path)
    return Pin(model, "" if last_good == model else last_good)


def _plain(name: str) -> str:
    """Provider prefix and release date are not a different model."""
    return _DATE_SUFFIX.sub("", name.strip().rsplit("/", 1)[-1].casefold())


def served_name(reply: Any) -> str:
    if not isinstance(reply, dict) or reply.get("model_unverified"):
        return ""
    return str(reply.get("served_model") or reply.get("model") or "").strip()


def same(served: str, wanted: str) -> bool:
    return bool(served and wanted) and _plain(served) == _plain(wanted)
