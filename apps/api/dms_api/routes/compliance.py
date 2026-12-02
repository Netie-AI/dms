"""Tenant compliance region. Mounted only when the flag is the digit 1."""

from __future__ import annotations

from typing import Any

from cortex_client import compliance_gate
from dms_core.compliance.region import (
    consent_log,
    get_setting,
    pii_tags,
    save_setting,
    tag_columns,
)
from dms_core.control_plane.onto_data import ontology_data_store
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from dms_api.auth_sso import bound_tenant_id
from dms_api.deps import CortexDep, SettingsDep
from dms_api.gatekeeping import enforce

router = APIRouter(prefix="/v1/compliance", tags=["compliance"])


class SettingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    compliance_region: str = ""
    purpose: str = Field(min_length=1, max_length=400)
    consent: bool
    data_residency: str | None = None


class ColumnIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    samples: list[str] = Field(default_factory=list, max_length=20)


class TagIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    table: str
    columns: list[ColumnIn] = Field(min_length=1, max_length=200)


def _steward(settings: SettingsDep) -> None:
    if not ontology_data_store().holds_steward_grant(
        role=settings.dms_actor_role, actor_id=settings.dms_actor_user_id
    ):
        raise HTTPException(status_code=403, detail="steward_grant_required")


def _tenant(settings: SettingsDep) -> str:
    return bound_tenant_id(settings.dms_tenant_id)


def _setting_out(tenant_id: str) -> dict[str, Any]:
    row = get_setting(tenant_id)
    return {
        "compliance_region": row.region,
        "data_residency": row.residency,
        "updated_by": row.updated_by,
        "updated_at": row.updated_at,
    }


@router.get("/settings")
def read_settings(settings: SettingsDep, cortex: CortexDep) -> dict[str, Any]:
    _steward(settings)
    decision = compliance_gate(
        action="compliance.read",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "compliance.read"},
        client=cortex,
    )
    enforce(decision, mutation=False)
    tenant = _tenant(settings)
    return {
        **_setting_out(tenant),
        "consent_log": consent_log(tenant),
        "pii_tags": pii_tags(tenant),
    }


@router.put("/settings")
def write_settings(body: SettingIn, settings: SettingsDep, cortex: CortexDep) -> dict[str, Any]:
    """Save the region. Consent and purpose are appended, not overwritten."""
    _steward(settings)
    decision = compliance_gate(
        action="compliance.write",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "compliance.write", "compliance_region": body.compliance_region},
        client=cortex,
    )
    enforce(decision)
    try:
        save_setting(
            tenant_id=_tenant(settings),
            actor=settings.dms_actor_user_id,
            region=body.compliance_region,
            purpose=body.purpose,
            consent=body.consent,
            residency=body.data_residency,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    tenant = _tenant(settings)
    return {**_setting_out(tenant), "consent_log": consent_log(tenant)}


@router.post("/pii-tags")
def write_pii_tags(body: TagIn, settings: SettingsDep, cortex: CortexDep) -> dict[str, Any]:
    """Tag PII columns. Runs only when the stored region is SG."""
    _steward(settings)
    decision = compliance_gate(
        action="compliance.pii_tag",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "compliance.pii_tag"},
        client=cortex,
    )
    enforce(decision)
    try:
        tagged = tag_columns(
            tenant_id=_tenant(settings),
            actor=settings.dms_actor_user_id,
            table=body.table,
            columns=[column.model_dump() for column in body.columns],
        )
    except ValueError as exc:
        code = str(exc)
        status = 409 if code == "compliance_region_required" else 422
        raise HTTPException(status_code=status, detail=code) from exc
    return {"tagged": tagged}
