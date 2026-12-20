"""ML insights engine routes. Always mounted; 404 unless the flag is the digit 1.

POST /api/ml-insights/frame
POST /api/ml-insights/backtest
POST /api/ml-insights/drivers
POST /api/ml-insights/bundle
"""

from __future__ import annotations

from typing import Any

from cortex_client import compliance_gate
from dms_core.ml_insights.backtest import backtest_series
from dms_core.ml_insights.bundle import assemble_bundle, dumps_bundle
from dms_core.ml_insights.drivers import attribute_and_detect
from dms_core.ml_insights.flag import is_ml_insights_enabled
from dms_core.ml_insights.framer import frame_task
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from dms_api.deps import CortexDep, SettingsDep
from dms_api.gatekeeping import enforce

router = APIRouter(prefix="/api/ml-insights", tags=["ml-insights"])


class TableIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    columns: list[str] = Field(min_length=1)
    rows: list[dict[str, Any] | list[Any]] = Field(default_factory=list, max_length=10_000)
    dtypes: dict[str, str] = Field(default_factory=dict)
    sql: str = ""
    goal: str = Field(default="frame this table", min_length=1, max_length=4000)
    horizon: int = Field(default=6, ge=1, le=365)
    measure: str | None = None
    group: str | None = None
    period: str | None = None
    volume: str | None = None
    season: int | None = Field(default=None, ge=2, le=366)
    narrative: str | None = None


def _as_record(columns: list[str], row: dict[str, Any] | list[Any]) -> dict[str, Any]:
    if isinstance(row, dict):
        return {str(c): row.get(c) for c in columns}
    return {columns[i]: row[i] if i < len(row) else None for i in range(len(columns))}


@router.post("/frame")
def post_frame(body: TableIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    if not is_ml_insights_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    decision = compliance_gate(
        action="ml_insights.frame",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "ml_insights.frame"},
        client=cortex,
    )
    enforce(decision)
    records = [_as_record(body.columns, row) for row in body.rows]
    result = frame_task(
        goal=body.goal,
        columns=body.columns,
        rows=records,
        dtypes=body.dtypes,
        horizon=body.horizon,
    )
    return result.model_dump(mode="json")


@router.post("/backtest")
def post_backtest(body: TableIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    if not is_ml_insights_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    decision = compliance_gate(
        action="ml_insights.backtest",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "ml_insights.backtest"},
        client=cortex,
    )
    enforce(decision)
    measure = body.measure or (body.columns[0] if body.columns else None)
    if measure is None:
        raise HTTPException(status_code=422, detail="measure_required")
    series = []
    for row in body.rows:
        if isinstance(row, dict):
            series.append(row.get(measure))
        else:
            idx = body.columns.index(measure) if measure in body.columns else 0
            series.append(row[idx] if idx < len(row) else None)
    result = backtest_series(
        series,
        horizon=body.horizon,
        season=body.season,
        sql=body.sql,
        data_payload={"columns": body.columns, "rows": body.rows},
    )
    return result.model_dump(mode="json")


@router.post("/drivers")
def post_drivers(body: TableIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    if not is_ml_insights_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    decision = compliance_gate(
        action="ml_insights.drivers",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "ml_insights.drivers"},
        client=cortex,
    )
    enforce(decision)
    if body.measure is None:
        raise HTTPException(status_code=422, detail="measure_required")
    records = [_as_record(body.columns, row) for row in body.rows]
    result = attribute_and_detect(
        records,
        measure=body.measure,
        group=body.group,
        period=body.period,
        volume=body.volume,
        season=body.season,
    )
    return result.model_dump(mode="json")


@router.post("/bundle")
def post_bundle(body: TableIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    if not is_ml_insights_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    decision = compliance_gate(
        action="ml_insights.bundle",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "ml_insights.bundle"},
        client=cortex,
    )
    enforce(decision)
    records = [_as_record(body.columns, row) for row in body.rows]
    bundle = assemble_bundle(
        goal=body.goal,
        columns=body.columns,
        rows=records,
        sql=body.sql,
        narrative=body.narrative,
        dtypes=body.dtypes,
        horizon=body.horizon,
        measure=body.measure,
        group=body.group,
        period=body.period,
        volume=body.volume,
        season=body.season,
    )
    dumped = bundle.model_dump(mode="json")
    dumped["canonical_json"] = dumps_bundle(bundle)
    return dumped
