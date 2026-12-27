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
from dms_core.skills.flag import enabled as skills_enabled
from dms_core.skills.runner import enabled as skill_runner_enabled
from dms_core.slides import enabled as slides_enabled
from fastapi import APIRouter

from dms_api.routes import catalog, feedback

router = APIRouter(prefix="/v1/features", tags=["features"])

# Same digit check as insight_proof.enabled. That module stays off the
# importer list (tests/test_insight_proof_01.py).
_INSIGHT_PROOF = "DMS_INSIGHT_PROOF"
_CONTEXT_LENS = "DMS_CONTEXT_LENS"
_BUSINESS_VIEW = "DMS_BUSINESS_VIEW"


def _digit(name: str) -> bool:
    return os.environ.get(name, "0").strip() == "1"


@router.get("")
def read_features() -> dict[str, bool]:
    return {
        "ready_guide": guide_enabled(),
        "sign": sign_enabled(),
        "insight_proof": _digit(_INSIGHT_PROOF),
        "context_lens": os.environ.get(_CONTEXT_LENS, "0") == "1",
        "business_view": os.environ.get(_BUSINESS_VIEW, "0") == "1",
        "gov_console": gov_enabled(),
        "actions": actions_enabled(),
        "sources_page": _digit("DMS_SOURCES_PAGE"),
        "figure_drill": os.environ.get("DMS_FIGURE_DRILL", "0") == "1",
        # ONTO-CONFIRM-UX-01 / 124c: the steward's "not personal" confirm with preview.
        "onto_review_ui": _digit("DMS_ONTO_REVIEW_UI"),
        "onto_review": os.environ.get("DMS_ONTO_ASK", "0") == "1",
        # STUDIO-UI-04: Studio asks these four here instead of probing a route that 404s.
        "feedback": feedback.enabled(),
        "skills": skills_enabled(),
        "skill_runner": skill_runner_enabled(),
        "estate_catalog": catalog.enabled(),
        "slides": slides_enabled(),
        # NO-DEAD-END-01 Part C: "You can ask:" under a refusal. The page reads the Space's
        # tables through /v1/context/map, which DMS_CONTEXT_LENS mounts.
        "next_after_refusal": os.environ.get("DMS_NEXT_AFTER_REFUSAL", "0") == "1",
    }
