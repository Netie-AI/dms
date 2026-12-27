"""Modelling studio. Mounted only when DMS_ML_STUDIO is the digit 1.

POST /v1/studio/ml/runs starts a background fit in one Space.
GET /v1/studio/ml/runs/{run_id}?space_id= returns the saved card to the
actor and Space that started it.
POST /v1/studio/ml/forecasts starts a chat forecast from an answer whose
model declared a forecast. It needs DMS_STUDIO_WORKFLOWS=1 as well. The SQL
is the answer's own, checked again in the executor; the fit is Netie's
script. The run record keeps the SQL, the script and every step.

The provider plans the SQL and writes the paragraph. This route does not
import the executor. Wiring does.
"""

from __future__ import annotations

import os

from cortex_client import compliance_gate
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from dms_api.deps import CortexDep, SettingsDep, SpaceStoreDep
from dms_api.gatekeeping import enforce
from dms_api.wiring import MlStudioBusy, ml_forecast_start, ml_read, ml_start

FLAG = "DMS_ML_STUDIO"

router = APIRouter(prefix="/v1/studio/ml", tags=["studio"])


def enabled() -> bool:
    """True only when the value is the digit 1. Unset, true, and 01 stay off."""
    return os.environ.get(FLAG) == "1"


def forecast_enabled() -> bool:
    """Chat forecasts: DMS_ML_STUDIO and DMS_STUDIO_WORKFLOWS both the digit 1."""
    return enabled() and os.environ.get(WORKFLOWS_FLAG) == "1"


WORKFLOWS_FLAG = "DMS_STUDIO_WORKFLOWS"
_IDENT = r"^[A-Za-z_][A-Za-z0-9_]*$"


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2000)
    space_id: str = Field(min_length=1, max_length=200)


@router.post("/runs", status_code=202)
def start_run(body: RunIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, str]:
    if not enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    decision = compliance_gate(
        action="studio.ml_run",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "studio.ml_run", "space_id": body.space_id},
        client=cortex,
    )
    enforce(decision)
    try:
        doc = ml_start(
            question=body.question,
            space_id=body.space_id,
            actor=str(settings.dms_actor_user_id or ""),
            event_id=getattr(decision, "event_id", None),
        )
    except PermissionError:
        raise HTTPException(status_code=404, detail="Not Found") from None
    except MlStudioBusy:
        raise HTTPException(status_code=429, detail="ml_studio_busy") from None
    return {"run_id": str(doc["run_id"]), "status": str(doc["status"])}


class ForecastIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2000)
    space_id: str = Field(min_length=1, max_length=200)
    sql: str = Field(min_length=1, max_length=20000)
    month_column: str = Field(min_length=1, max_length=128, pattern=_IDENT)
    value_column: str = Field(min_length=1, max_length=128, pattern=_IDENT)
    months_ahead: int = Field(ge=1, le=12)
    #: The month in two columns: this one holds the year, ``month_column`` 1 to 12.
    year_column: str | None = Field(default=None, min_length=1, max_length=128, pattern=_IDENT)


@router.post("/forecasts", status_code=202)
def start_forecast(
    body: ForecastIn, cortex: CortexDep, settings: SettingsDep, store: SpaceStoreDep
) -> dict[str, str]:
    if not forecast_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    if store.get(body.space_id) is None:
        raise HTTPException(status_code=404, detail="space_not_found")
    decision = compliance_gate(
        action="studio.ml_run",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "studio.ml_run", "space_id": body.space_id, "kind": "forecast"},
        client=cortex,
    )
    enforce(decision)
    try:
        doc = ml_forecast_start(
            question=body.question,
            space_id=body.space_id,
            sql=body.sql,
            month_column=body.month_column,
            value_column=body.value_column,
            months_ahead=body.months_ahead,
            year_column=body.year_column,
            actor=str(settings.dms_actor_user_id or ""),
            event_id=getattr(decision, "event_id", None),
        )
    except PermissionError:
        raise HTTPException(status_code=404, detail="Not Found") from None
    except MlStudioBusy:
        raise HTTPException(status_code=429, detail="ml_studio_busy") from None
    return {"run_id": str(doc["run_id"]), "status": str(doc["status"])}


@router.get("/runs/{run_id}")
def read_run(
    run_id: str,
    cortex: CortexDep,
    settings: SettingsDep,
    space_id: str = Query(..., min_length=1, max_length=200),
) -> dict[str, object]:
    if not enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    decision = compliance_gate(
        action="studio.ml_read",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "studio.ml_read", "space_id": space_id},
        client=cortex,
    )
    enforce(decision, mutation=False)
    doc = ml_read(run_id, actor=str(settings.dms_actor_user_id or ""), space_id=space_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="run_not_found")
    return doc
