"""``DMS_ACTION_CONNECTORS`` is off unless the value is the digit 1."""

from __future__ import annotations

import os

FLAG = "DMS_ACTION_CONNECTORS"
LIVE_FLAG = "DMS_ACTION_CONNECTORS_LIVE_DISPATCH"
DIR_ENV = "DMS_ACTION_CONNECTORS_DIR"
AUDIT_ENV = "DMS_ACTION_CONNECTORS_AUDIT_PATH"


def enabled() -> bool:
    """True only when ``DMS_ACTION_CONNECTORS`` is the exact digit ``1``."""
    return os.environ.get(FLAG, "") == "1"


def live_dispatch_enabled() -> bool:
    """True only when ``DMS_ACTION_CONNECTORS_LIVE_DISPATCH`` is the digit ``1``."""
    return os.environ.get(LIVE_FLAG, "") == "1"
