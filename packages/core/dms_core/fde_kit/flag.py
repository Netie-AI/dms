"""``DMS_FDE_DEPLOY_KIT`` is off unless the value is the digit 1."""

from __future__ import annotations

import os

FLAG = "DMS_FDE_DEPLOY_KIT"
DISABLED = "fde_deploy_kit_disabled"


def enabled() -> bool:
    """True only when ``DMS_FDE_DEPLOY_KIT`` is ``1`` after stripping. Unset is off."""
    return os.environ.get(FLAG, "").strip() == "1"


class FdeKitDisabled(RuntimeError):
    """The 20-day kit flag is not the digit 1. The caller writes nothing."""

    def __init__(self) -> None:
        self.code = DISABLED
        super().__init__(DISABLED)


def require_enabled() -> None:
    if not enabled():
        raise FdeKitDisabled()
