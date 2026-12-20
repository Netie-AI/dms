"""``DMS_ONTO_READINESS`` is off unless the value is ``1`` or ``true``.

Unset, ``0``, ``false``, and any other value keep the new routes disabled so
existing production paths stay byte-identical. Swap: another env name with the
same default-off contract.
"""

from __future__ import annotations

import os

FLAG = "DMS_ONTO_READINESS"


def is_onto_readiness_enabled() -> bool:
    """True only for exact ``1`` or stripped ``true``. Unset, ``0``, ``false`` stay off."""
    raw = os.environ.get(FLAG)
    if raw is None:
        return False
    if raw == "1":
        return True
    return raw.strip().lower() == "true"
