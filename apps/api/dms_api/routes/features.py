"""Always-on read of optional feature flags.

The UI fetches this once and skips routes that stay unmounted while a flag
is off. Only the digit 1 turns a flag on. This path does not mount those
routes, and it is not a mutation, so it does not call the compliance gate.
"""

from __future__ import annotations

import os

from dms_core.control_plane.action_types import actions_enabled
from dms_core.control_plane.ready_flow import guide_enabled
from dms_core.governance import enabled as gov_enabled
from dms_core.signing.flag import enabled as sign_enabled
from fastapi import APIRouter

router = APIRouter(prefix="/v1/features", tags=["features"])

# Same digit check as insight_proof.enabled. That module stays off the
# importer list (tests/test_insight_proof_01.py).
_INSIGHT_PROOF = "DMS_INSIGHT_PROOF"
_PROOF_PANEL = "DMS_PROOF_PANEL"


def _digit(name: str) -> bool:
    return os.environ.get(name, "0").strip() == "1"


def _exact_digit(name: str) -> bool:
    """On only for the exact digit 1. No strip. Unset, 01, true, and padded 1 stay off."""
    return os.environ.get(name) == "1"


@router.get("")
def read_features() -> dict[str, bool]:
    return {
        "ready_guide": guide_enabled(),
        "sign": sign_enabled(),
        "insight_proof": _digit(_INSIGHT_PROOF),
        "gov_console": gov_enabled(),
        "actions": actions_enabled(),
        "proof_panel": _exact_digit(_PROOF_PANEL),
        "figure_drill": os.environ.get("DMS_FIGURE_DRILL", "0") == "1",
    }
