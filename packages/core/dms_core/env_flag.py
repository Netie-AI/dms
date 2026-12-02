"""DMS env feature flags: on only for the exact string ``1`` after strip.

Unset, empty, ``true``, ``yes``, ``on``, and every other value stay off.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

_ON_SAMPLE = "1"


def env_flag_raw(raw: object) -> bool:
    """Interpret one env value. Only the digit ``1`` (after strip) is on."""
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return False
    return str(raw).strip() == _ON_SAMPLE


def env_flag_on(
    name: str,
    *,
    source: Mapping[str, str] | None = None,
    default: str = "",
) -> bool:
    """Read ``name`` from ``source`` or ``os.environ``. Default applies when unset."""
    src = os.environ if source is None else source
    return env_flag_raw(src.get(name, default))