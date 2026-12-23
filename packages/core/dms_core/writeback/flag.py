"""``DMS_GOVERNED_WRITEBACK`` is off unless the value is the digit 1."""

from __future__ import annotations

import os

FLAG = "DMS_GOVERNED_WRITEBACK"


def enabled() -> bool:
    """True only when ``DMS_GOVERNED_WRITEBACK`` is ``1`` after stripping."""
    return os.environ.get(FLAG, "0").strip() == "1"
