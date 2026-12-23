"""``DMS_ML_INSIGHTS_ENGINE`` is off unless the value is the digit 1."""

from __future__ import annotations

import os

FLAG = "DMS_ML_INSIGHTS_ENGINE"


def is_ml_insights_enabled() -> bool:
    """True only when ``DMS_ML_INSIGHTS_ENGINE`` is the digit ``1``.

    Unset, ``0``, ``false``, ``true``, ``yes``, and padded values stay off.
    Swap: delete the flag and the package is unreachable from the product
    routes because they 404 when this returns False.
    """
    return os.environ.get(FLAG, "0") == "1"


enabled = is_ml_insights_enabled
