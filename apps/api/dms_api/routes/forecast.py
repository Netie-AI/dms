"""Level forecast. Mounted only when DMS_FORECAST_PATH is the digit 1.

POST /v1/forecast/runs reads a Space's granted history with read-only SQL,
fits the forecast, and returns per-item usage for 4, 8 and 12 weeks, the
stockout day, and a reorder suggestion. Every figure carries its formula,
its inputs, and the SQL it came from. The provider writes the SQL unless the
caller sends a ``plan`` that names the same role columns; both pass the same
checks. This route does not import the executor. Wiring does.
"""

from __future__ import annotations

import os
from typing import Any

from cortex_client import compliance_gate
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from dms_api.deps import CortexDep, SettingsDep
from dms_api.gatekeeping import enforce
from dms_api.wiring import forecast_run

FLAG = "DMS_FORECAST_PATH"

router = APIRouter(prefix="/v1/forecast", tags=["forecast"])


def enabled() -> bool:
    """True only when the value is the digit 1. Unset, true, and 01 stay off."""
    return os.environ.get(FLAG) == "1"


class PlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    usage_sql: str = Field(min_length=1, max_length=20000)
    level_sql: str | None = Field(default=None, max_length=20000)
    inbound_sql: str | None = Field(default=None, max_length=20000)
    lead_time_sql: str | None = Field(default=None, max_length=20000)
    lead_time_days: float | None = Field(default=None, ge=0, le=365)
    notes: str | None = Field(default=None, max_length=500)


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2000)
    space_id: str = Field(min_length=1, max_length=200)
    plan: PlanIn | None = None
    lead_time_days: float | None = Field(default=None, ge=0, le=365)
    as_of: str | None = Field(default=None, min_length=10, max_length=32)


@router.post("/runs")
def run(body: RunIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    if not enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    decision = compliance_gate(
        action="forecast.run",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "forecast.run", "space_id": body.space_id},
        client=cortex,
    )
    enforce(decision)
    return forecast_run(
        question=body.question,
        space_id=body.space_id,
        plan=body.plan.model_dump() if body.plan is not None else None,
        lead_time_days=body.lead_time_days,
        as_of=body.as_of,
        actor=str(settings.dms_actor_user_id or ""),
        event_id=getattr(decision, "event_id", None),
    )
