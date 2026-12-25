"""The date a Space counts from (TRIAL-01). A steward sets it; every ask reads it."""

from __future__ import annotations

from datetime import date
from typing import Any

from cortex_client import compliance_gate
from dms_core.control_plane.onto_data import ontology_data_store
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from dms_api.deps import CortexDep, SettingsDep
from dms_api.gatekeeping import enforce
from dms_api.wiring import get_space_period, set_space_period

router = APIRouter(prefix="/v1/studio/period", tags=["studio"])


class PeriodIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    space_id: str = Field(min_length=1, max_length=128)
    day: date | None = None


@router.get("")
def read_period(space_id: str = Query(min_length=1, max_length=128)) -> dict[str, Any]:
    return {"space_id": space_id, "day": get_space_period(space_id=space_id)}


@router.put("")
def set_period(body: PeriodIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    actor = str(settings.dms_actor_user_id or "").strip()
    if not ontology_data_store().holds_steward_grant(role=settings.dms_actor_role, actor_id=actor):
        raise HTTPException(status_code=403, detail="steward_grant_required")
    decision = compliance_gate(
        action="studio.period_set",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "studio.period_set", "space_id": body.space_id},
        client=cortex,
    )
    enforce(decision)
    day = None if body.day is None else body.day.isoformat()
    return {"space_id": body.space_id, "day": set_space_period(body.space_id, day, actor)}
