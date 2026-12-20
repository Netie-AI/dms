"""Ontology readiness routes. Behaviour is a 404 unless ``DMS_ONTO_READINESS`` is on.

POST /api/onto-readiness/assess|rank|verify-sql|plan|export|import
"""

from __future__ import annotations

from typing import Any, Literal

from cortex_client import compliance_gate
from dms_core.onto_readiness.flag import FLAG, is_onto_readiness_enabled
from dms_core.onto_readiness.interchange import export_snapshot, import_snapshot
from dms_core.onto_readiness.models import (
    AuthorityEntry,
    InterchangeFormat,
    ReadinessReport,
    SpaceSnapshot,
)
from dms_core.onto_readiness.ontorank import rank_entries
from dms_core.onto_readiness.planner import plan_actions
from dms_core.onto_readiness.scorer import assess_space
from dms_core.onto_readiness.sql_verifier import verify_sql
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from dms_api.deps import CortexDep, SettingsDep
from dms_api.gatekeeping import enforce

router = APIRouter(prefix="/api/onto-readiness", tags=["onto-readiness"])

FormatName = Literal["jsonld", "turtle", "odcs_json", "odcs_yaml"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AssessIn(_In):
    snapshot: SpaceSnapshot


class RankIn(_In):
    entries: list[AuthorityEntry] = Field(min_length=1, max_length=4096)


class VerifySqlIn(_In):
    sql: str = Field(min_length=1, max_length=20000)
    snapshot: SpaceSnapshot
    metric_names: list[str] = Field(default_factory=list, max_length=64)


class PlanIn(_In):
    report: ReadinessReport


class ExportIn(_In):
    snapshot: SpaceSnapshot
    format: FormatName


class ImportIn(_In):
    payload: str = Field(min_length=1, max_length=2_000_000)
    format: FormatName


def _require_flag() -> None:
    if not is_onto_readiness_enabled():
        raise HTTPException(status_code=404, detail="onto_readiness_disabled")


@router.post("/assess")
def assess(body: AssessIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    _require_flag()
    decision = compliance_gate(
        action="onto_readiness.assess",
        actor=settings.dms_actor_user_id,
        metadata={
            "task_id": "onto_readiness.assess",
            "flag": FLAG,
            "space_id": body.snapshot.space_id,
        },
        client=cortex,
    )
    enforce(decision, mutation=False)
    return assess_space(body.snapshot).model_dump(mode="json")


@router.post("/rank")
def rank(body: RankIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    _require_flag()
    decision = compliance_gate(
        action="onto_readiness.rank",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "onto_readiness.rank", "flag": FLAG, "entries": len(body.entries)},
        client=cortex,
    )
    enforce(decision, mutation=False)
    return rank_entries(body.entries).model_dump(mode="json")


@router.post("/verify-sql")
def verify(body: VerifySqlIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    _require_flag()
    decision = compliance_gate(
        action="onto_readiness.verify_sql",
        actor=settings.dms_actor_user_id,
        metadata={
            "task_id": "onto_readiness.verify_sql",
            "flag": FLAG,
            "space_id": body.snapshot.space_id,
        },
        client=cortex,
    )
    enforce(decision, mutation=False)
    result = verify_sql(body.sql, body.snapshot, metric_names=body.metric_names)
    return result.model_dump(mode="json")


@router.post("/plan")
def plan(body: PlanIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    _require_flag()
    decision = compliance_gate(
        action="onto_readiness.plan",
        actor=settings.dms_actor_user_id,
        metadata={
            "task_id": "onto_readiness.plan",
            "flag": FLAG,
            "space_id": body.report.space_id,
        },
        client=cortex,
    )
    enforce(decision, mutation=False)
    return plan_actions(body.report).model_dump(mode="json")


@router.post("/export")
def export_onto(body: ExportIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    _require_flag()
    decision = compliance_gate(
        action="onto_readiness.export",
        actor=settings.dms_actor_user_id,
        metadata={
            "task_id": "onto_readiness.export",
            "flag": FLAG,
            "space_id": body.snapshot.space_id,
            "format": body.format,
        },
        client=cortex,
    )
    enforce(decision, mutation=False)
    text = export_snapshot(body.snapshot, InterchangeFormat(body.format))
    return {"format": body.format, "payload": text}


@router.post("/import")
def import_onto(body: ImportIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    _require_flag()
    decision = compliance_gate(
        action="onto_readiness.import",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "onto_readiness.import", "flag": FLAG, "format": body.format},
        client=cortex,
    )
    enforce(decision, mutation=True)
    snapshot = import_snapshot(body.payload, InterchangeFormat(body.format))
    return snapshot.model_dump(mode="json")
