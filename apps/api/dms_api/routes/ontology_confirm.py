"""Customer confirm and edit. Mounted only when the flag is the digit 1."""

from __future__ import annotations

from typing import Any

from cortex_client import compliance_gate
from dms_core.control_plane.onto_data import (
    _public_item,
    approved_for_space,
    ontology_data_store,
    proposed_for_space,
)
from dms_core.ontology_confirm import clean_changes, public_customer
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from dms_api.deps import CortexDep, SettingsDep
from dms_api.gatekeeping import enforce

router = APIRouter(prefix="/v1/ontology/customer", tags=["ontology"])

_KINDS = frozenset({"object", "link", "measure"})


class EditIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fields: dict[str, str] = Field(min_length=1)


def _steward(settings: SettingsDep) -> None:
    store = ontology_data_store()
    if not store.holds_steward_grant(
        role=settings.dms_actor_role, actor_id=settings.dms_actor_user_id
    ):
        raise HTTPException(status_code=403, detail="steward_grant_required")


def _owned(item_id: str, settings: SettingsDep, space_id: str):
    """404 when the item is missing or it is not this tenant's Space."""
    space = (space_id or "").strip()
    row = None
    if space:
        row = ontology_data_store().item_for_caller(
            item_id, tenant_id=settings.dms_tenant_id, space_id=space
        )
    if row is None:
        raise HTTPException(status_code=404, detail="ontology_item_not_found")
    if row.kind not in _KINDS:
        raise HTTPException(status_code=422, detail="kind_not_customer")
    return row


def _proposed(space_id: str, tenant_id: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row in proposed_for_space(space_id, tenant_id=tenant_id):
        if isinstance(row, dict) and row.get("kind") in _KINDS and row.get("status") == "proposed":
            rows.append(public_customer(row))
    return rows


@router.get("")
def list_customer_ontology(
    settings: SettingsDep,
    cortex: CortexDep,
    space_id: str,
) -> dict[str, Any]:
    """Proposed and confirmed objects, links, and measures for one Space."""
    space = (space_id or "").strip()
    if not space:
        raise HTTPException(status_code=400, detail="space_id_required")
    _steward(settings)
    decision = compliance_gate(
        action="ontology.customer_list",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "ontology.customer_list", "space_id": space},
        client=cortex,
    )
    enforce(decision, mutation=False)
    tenant = settings.dms_tenant_id
    confirmed = [
        public_customer(row)
        for row in approved_for_space(space, tenant_id=tenant)
        if row.get("kind") in _KINDS
    ]
    return {"space_id": space, "proposed": _proposed(space, tenant), "confirmed": confirmed}


@router.post("/{item_id}/edit")
def edit_customer_ontology(
    item_id: str,
    body: EditIn,
    settings: SettingsDep,
    cortex: CortexDep,
    space_id: str,
) -> dict[str, Any]:
    """Edit one proposal in the caller's Space. A mismatch is 404."""
    _steward(settings)
    decision = compliance_gate(
        action="ontology.customer_edit",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "ontology.customer_edit", "item_id": item_id},
        client=cortex,
    )
    enforce(decision)
    current = _owned(item_id, settings, space_id)
    try:
        changes = clean_changes(current.kind, body.fields)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    edited = ontology_data_store().edit_item(
        item_id,
        actor=settings.dms_actor_user_id,
        changes=changes,
        tenant_id=settings.dms_tenant_id,
        space_id=space_id,
    )
    if edited is None:
        raise HTTPException(status_code=404, detail="ontology_item_not_found")
    return public_customer(_public_item(edited))


@router.post("/{item_id}/confirm")
def confirm_customer_ontology(
    item_id: str,
    settings: SettingsDep,
    cortex: CortexDep,
    space_id: str,
) -> dict[str, Any]:
    """Confirm one proposed item in the caller's Space. A mismatch is 404."""
    _steward(settings)
    decision = compliance_gate(
        action="ontology.customer_confirm",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "ontology.customer_confirm", "item_id": item_id},
        client=cortex,
    )
    enforce(decision)
    _owned(item_id, settings, space_id)
    row = ontology_data_store().confirm_item(
        item_id,
        actor=settings.dms_actor_user_id,
        tenant_id=settings.dms_tenant_id,
        space_id=space_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="ontology_item_not_found")
    return public_customer(_public_item(row))
