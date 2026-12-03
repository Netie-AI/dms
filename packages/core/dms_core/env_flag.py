"""DMS env feature flags: on only when the env value is exactly the string ``1``.

No strip, no case fold. Unset, ``true``, ``yes``, ``on``, whitespace around
``1``, and every other value stay off.
"""

from __future__ import annotations

import os
from collections.abc import Mapping


def env_flag_raw(raw: object) -> bool:
    """Interpret one value. Only the literal ``"1"`` is on (no strip).

    Pydantic may pass a bool when tests construct ``Settings(...)`` directly.
    """
    if isinstance(raw, bool):
        return raw
    return raw == "1"


def env_flag_on(
    name: str,
    *,
    source: Mapping[str, str] | None = None,
) -> bool:
    """``source.get(name) == "1"`` (or ``os.environ``). Missing is off."""
    src = os.environ if source is None else source
    return src.get(name) == "1"