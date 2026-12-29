"""FDE-ONBOARD-01 (dms#541): the confirmed send and the per-question decision.

``DMS_FDE_ONBOARD`` defaults to off. While it is not the digit 1, ``app.py`` does
not mount this router, so the paths are a 404 and the OpenAPI document is main's.
Every handler checks the steward grant, then ``compliance_gate``, then calls
through ``wiring``. No body names an actor, a tenant or a role.
"""

from __future__ import annotations

from typing import Any, Literal

from cortex_client import compliance_gate
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from dms_api.auth_sso import bound_tenant_id
from dms_api.deps import CortexDep, SettingsDep
from dms_api.gatekeeping import enforce
from dms_api.routes.ontology import _require_steward
from dms_api.wiring import (
    fde_onboard_decide,
    fde_onboard_enabled,
    fde_onboard_manifest,
    fde_onboard_step,
)

STEPS = ("ontology", "questions", "values")
_STATUS = {"question_not_found": 404, "serving_unavailable": 503}

router = APIRouter(prefix="/v1/spaces", tags=["fde-onboard"])


def enabled() -> bool:
    return fde_onboard_enabled()


class StepBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # A missing digest is the named refusal pack_not_confirmed, not a 422.
    confirmed_sha256: str = Field(default="", max_length=128)


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "revoke"]


def _refused(exc: ValueError) -> HTTPException:
    code = str(getattr(exc, "code", ""))
    if not code:
        raise exc
    return HTTPException(status_code=_STATUS.get(code, 409), detail=code)


@router.get("/{space_id}/onboard/manifest")
def read_manifest(space_id: str, settings: SettingsDep, cortex: CortexDep) -> dict[str, Any]:
    """Every body the steps would send and its digest. Sends and stores nothing."""
    _require_steward(settings)
    decision = compliance_gate(
        action="ontology.propose",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "ontology.propose", "space_id": space_id},
        client=cortex,
    )
    enforce(decision, mutation=False)
    try:
        return fde_onboard_manifest(space_id)
    except ValueError as exc:
        raise _refused(exc) from exc


@router.post("/{space_id}/onboard/questions/{asset_id}/decision")
def decide_question(
    space_id: str,
    asset_id: str,
    body: DecisionBody,
    settings: SettingsDep,
    cortex: CortexDep,
) -> dict[str, Any]:
    """A steward approves or revokes one onboarding question."""
    _require_steward(settings)
    task = f"ontology.{body.decision}"
    decision = compliance_gate(
        action=task,
        actor=settings.dms_actor_user_id,
        metadata={"task_id": task, "space_id": space_id, "item_id": asset_id},
        client=cortex,
    )
    enforce(decision)
    try:
        return fde_onboard_decide(
            space_id, asset_id, decision=body.decision, actor=settings.dms_actor_user_id
        )
    except ValueError as exc:
        raise _refused(exc) from exc


@router.post("/{space_id}/onboard/{step}")
def run_step(
    space_id: str,
    step: str,
    body: StepBody,
    settings: SettingsDep,
    cortex: CortexDep,
) -> dict[str, Any]:
    """Send one step, only if the manifest still hashes to what was confirmed."""
    _require_steward(settings)
    if step not in STEPS:
        raise HTTPException(status_code=404, detail="unknown_step")
    decision = compliance_gate(
        action="ontology.propose",
        actor=settings.dms_actor_user_id,
        metadata={
            "task_id": "ontology.propose",
            "space_id": space_id,
            "step": step,
            "pack_sha256": body.confirmed_sha256,
        },
        client=cortex,
    )
    enforce(decision)
    try:
        return fde_onboard_step(
            space_id,
            step,
            confirmed_sha256=body.confirmed_sha256,
            actor=settings.dms_actor_user_id,
            tenant_id=bound_tenant_id(settings.dms_tenant_id),
        )
    except ValueError as exc:
        raise _refused(exc) from exc
