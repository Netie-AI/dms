"""``DMS_STUDIO_WORKFLOWS`` is off unless the value is the digit 1."""

from __future__ import annotations

import os

FLAG = "DMS_STUDIO_WORKFLOWS"


def enabled() -> bool:
    """True only for ``1`` after stripping. Unset, ``true``, and ``01`` stay off."""
    return os.environ.get(FLAG, "0").strip() == "1"
