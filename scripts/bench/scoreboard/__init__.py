"""Cold-start unseen-database scoreboard. Not a product path.

``DMS_COLD_SCOREBOARD`` defaults off. Only the digit ``1`` sends a live ask.
Offline CI grades a committed synthetic stub and does not need the flag.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

FLAG = "DMS_COLD_SCOREBOARD"
EMPTY_SURFACE = {"prompt": None, "envelope": None, "route": None}
OFFLINE_LABEL = "offline stub, not an accuracy score"


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when the flag is the digit 1. Unset is off."""
    raw = (env if env is not None else os.environ).get(FLAG, "")
    return str(raw).strip() == "1"


def surface() -> dict[str, Any]:
    """Product prompt, envelope, and route. This runner never changes them."""
    return dict(EMPTY_SURFACE)
