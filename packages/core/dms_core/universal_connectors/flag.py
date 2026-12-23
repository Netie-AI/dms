"""``DMS_UNIVERSAL_CONNECTORS`` is off unless the value is the digit 1."""

from __future__ import annotations

import os

FLAG = "DMS_UNIVERSAL_CONNECTORS"


def enabled() -> bool:
    """True only when ``DMS_UNIVERSAL_CONNECTORS`` is ``1`` after stripping.

    Unset, ``0``, ``true``, ``yes``, and ``01`` stay off.
    """
    return os.environ.get(FLAG, "0").strip() == "1"
