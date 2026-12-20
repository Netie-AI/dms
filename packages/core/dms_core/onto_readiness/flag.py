"""``DMS_ONTO_READINESS`` is off unless the value is the digit ``1``.

Unset, ``0``, ``false``, ``true``, and any other value keep the new routes
disabled so existing production paths stay byte-identical. Swap: another env
name with the same default-off contract.
"""

from __future__ import annotations

import os

FLAG = "DMS_ONTO_READINESS"


def is_onto_readiness_enabled() -> bool:
    """True only when ``DMS_ONTO_READINESS`` is exactly ``1``. Unset is off."""
    return os.environ.get(FLAG) == "1"
