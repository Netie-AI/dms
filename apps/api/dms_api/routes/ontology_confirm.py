"""Customer confirm and edit. Mounted only when the flag is the digit 1."""

from __future__ import annotations

from typing import Any

from cortex_client import compliance_gate
from dms_core.control_plane.onto_data import _public_item, ontology_data_store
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


def _gate(settings: SettingsDep, cortex: CortexDep, action: str, item_id: str) -> None:
    decision = compliance_gate(
        action=action,
        actor=settings.dms_actor_user_id,
        metadata={"task_id": action, "item_id": item_id},
        client=cortex,
    )
    enforce(decision)


def _load(item_id: str):
    row = ontology_data_store().get_item(item_id)
    if row is None:
        raise HTTPException(status_code=404, detail="ontology_item_not_found")
    if row.kind not in _KINDS:
        raise HTTPException(status_code=422, detail="kind_not_customer")
    return row


def _proposed(space_id: str) -> list[dict[str, Any]]:
    diff = ontology_data_store().diff(space_id=space_id)
    rows: list[dict[str, Any]] = []
    for key in ("proposed_only", "changed", "same"):
        for row in diff.get(key) or []:
            if (
                isinstance(row, dict)
                and row.get("kind") in _KINDS
                and row.get("status") == "proposed"
            ):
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
    store = ontology_data_store()
    confirmed = [
        public_customer(row)
        for row in store.approved_items(space)
        if row.get("kind") in _KINDS
    ]
    return {"space_id": space, "proposed": _proposed(space), "confirmed": confirmed}


@router.post("/{item_id}/edit")
def edit_customer_ontology(
    item_id: str,
    body: EditIn,
    settings: SettingsDep,
    cortex: CortexDep,
) -> dict[str, Any]:
    """Edit one proposal. The result is a new version and stays proposed."""
    _steward(settings)
    _gate(settings, cortex, "ontology.customer_edit", item_id)
    current = _load(item_id)
    try:
        changes = clean_changes(current.kind, body.fields)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    edited = ontology_data_store().edit_item(
        item_id, actor=settings.dms_actor_user_id, changes=changes
    )
    if edited is None:
        raise HTTPException(status_code=404, detail="ontology_item_not_found")
    return public_customer(_public_item(edited))


@router.post("/{item_id}/confirm")
def confirm_customer_ontology(
    item_id: str,
    settings: SettingsDep,
    cortex: CortexDep,
) -> dict[str, Any]:
    """Confirm one proposed item. Records who, when, and the version."""
    _steward(settings)
    _gate(settings, cortex, "ontology.customer_confirm", item_id)
    _load(item_id)
    row = ontology_data_store().confirm_item(item_id, actor=settings.dms_actor_user_id)
    if row is None:
        raise HTTPException(status_code=404, detail="ontology_item_not_found")
    return public_customer(_public_item(row))
