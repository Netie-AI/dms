"""PROFILE-CARD-01 part (a) (dms#647): read one Space's lake profile card.

Mounted only when ``DMS_PROFILE_CARD`` is the digit ``1``. Off, the path is
404 and the app is unchanged. The card lists every granted object with
column stats, so it is steward data: the steward grant is required. It is a
read; it writes nothing and calls no model, and the gate still sees it.
Nothing here feeds the ask context.
"""

from __future__ import annotations

from typing import Any

from cortex_client import compliance_gate
from dms_core.control_plane.onto_data import ontology_data_store
from fastapi import APIRouter, HTTPException

from dms_api.deps import CortexDep, SettingsDep, SpaceStoreDep
from dms_api.gatekeeping import enforce
from dms_api.wiring import profile_card_enabled, space_profile_card

router = APIRouter(prefix="/v1/profile", tags=["profile"])


def enabled() -> bool:
    return profile_card_enabled()


@router.get("/spaces/{space_id}")
def space_profile(
    space_id: str,
    settings: SettingsDep,
    cortex: CortexDep,
    store: SpaceStoreDep,
    refresh: bool = False,
) -> dict[str, Any]:
    if not ontology_data_store().holds_steward_grant(
        role=settings.dms_actor_role, actor_id=settings.dms_actor_user_id
    ):
        raise HTTPException(status_code=403, detail="steward_grant_required")
    if store.get(space_id) is None:
        raise HTTPException(status_code=404, detail="space_not_found")
    decision = compliance_gate(
        action="profile.read",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "profile.read", "space_id": space_id},
        client=cortex,
    )
    enforce(decision, mutation=False)
    return space_profile_card(space_id, refresh=refresh)
