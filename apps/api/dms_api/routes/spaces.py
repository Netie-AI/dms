"""Spaces — scope objects: what a question is allowed to see.

Backed by the demo-core memory store (Postgres repos parked P-DMS-2). Creation is
therefore in-process and disappears on restart; ``persisted`` on the response says
so rather than letting the UI imply a Space survived a redeploy that it did not.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from cortex_client import compliance_gate
from dms_core.request_owner import may_use_space
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from dms_api.connect_auth import connect_actor, require_connect_caller
from dms_api.deps import CortexDep, SettingsDep, SpaceStoreDep, StoreBindingDep
from dms_api.gatekeeping import enforce
from dms_api.wiring import (
    activate_space_ontology_version,
    effective_space_source_counts,
    space_ontology,
    space_ontology_rederive,
)

router = APIRouter(prefix="/v1/spaces", tags=["spaces"])


class SpaceOut(BaseModel):
    id: str
    name: str
    source_count: int
    member_count: int


class SpaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


@router.get("")
def list_spaces(store: SpaceStoreDep, binding: StoreBindingDep) -> dict[str, Any]:
    # SPACE-ACCESS-01: a person sees the Spaces they belong to, and no count of others.
    records = [s for s in store.list_spaces() if may_use_space(s.id)]
    counts = effective_space_source_counts(records)
    spaces = [
        SpaceOut(
            id=s.id,
            name=s.name,
            source_count=counts.get(str(s.id), s.source_count),
            member_count=s.member_count,
        ).model_dump()
        for s in records
    ]
    return {
        "spaces": spaces,
        "persisted": binding.persistent,
        "storage": binding.as_dict(),
        "hint": binding.hint,
    }


@router.post("", status_code=201)
def create_space(
    body: SpaceCreate,
    store: SpaceStoreDep,
    settings: SettingsDep,
    cortex: CortexDep,
    binding: StoreBindingDep,
) -> dict[str, Any]:
    # A Space is a scope object: creating one defines what a future question may
    # see, so it goes through the gate like every other mutation on this API.
    decision = compliance_gate(
        action="space.create",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "space.create", "name": body.name},
        client=cortex,
    )
    enforce(decision)
    from dms_api.gov_guard import guard_feature

    guard_feature(settings, "create")

    try:
        record = store.create(body.name.strip())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "space": SpaceOut(
            id=record.id,
            name=record.name,
            source_count=record.source_count,
            member_count=record.member_count,
        ).model_dump(),
        # From the store that actually bound, never from the setting: with
        # DATABASE_URL set and Postgres unreachable this used to answer
        # persisted=true for a Space living in process memory.
        "persisted": binding.persistent,
        "hint": binding.hint,
        "storage": binding.as_dict(),
    }


@router.get("/{space_id}")
def get_space(space_id: str, store: SpaceStoreDep) -> SpaceOut:
    s = store.get(space_id)
    if s is None:
        raise HTTPException(status_code=404, detail="space_not_found")
    counts = effective_space_source_counts([s])
    return SpaceOut(
        id=s.id,
        name=s.name,
        source_count=counts.get(str(s.id), s.source_count),
        member_count=s.member_count,
    )


@router.get("/{space_id}/sources")
def space_sources(space_id: str, store: SpaceStoreDep, settings: SettingsDep) -> dict[str, Any]:
    """Sources attached to this Space — the concrete answer to "what can it see"."""
    if store.get(space_id) is None:
        raise HTTPException(status_code=404, detail="space_not_found")
    # The route function's space_id default is a FastAPI Query object. Calling
    # it as a plain function made that object the filter, and UUID() raised
    # AttributeError only when DATABASE_URL was set.
    from dms_api.routes.library import _list_sources

    sources = _list_sources(settings, space_id=space_id)
    return {"space_id": space_id, "sources": sources, "count": len(sources)}


# --- ONTO-DERIVE-01 (dms#277): the Space's own ontology, shown honestly --------


class OntologySourceIn(BaseModel):
    """A source connection for a keys-only catalog read. Never stored, never echoed."""

    kind: Literal["sqlserver", "mysql", "postgresql", "sqlite"]
    host: str
    database: str
    user: str
    password: str = Field(default="", max_length=256)
    port: int | None = None
    encrypt: bool = True
    trust_server_certificate: bool = False


class OntologyDeriveIn(BaseModel):
    source: OntologySourceIn | None = None


@router.get("/{space_id}/ontology")
def get_space_ontology(space_id: str, store: SpaceStoreDep) -> dict[str, Any]:
    """Objects and links with verified/unverified status and the violation that failed."""
    if store.get(space_id) is None:
        raise HTTPException(status_code=404, detail="space not found")
    return space_ontology(space_id)


@router.post("/{space_id}/ontology/versions/{version_id}/activate")
def activate_space_ontology(
    space_id: str,
    version_id: str,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    """ONTO-STORE-01: confirm a proposed source version; the old one is superseded.

    ``DMS_ONTO_ACTIVATE`` off is 404. Steward only. A version that is not
    proposed, or has no measurement to look at, is a 409 naming why.
    """
    import os

    from dms_core.control_plane.onto_data import ontology_data_store

    if os.environ.get("DMS_ONTO_ACTIVATE", "").strip() != "1":
        raise HTTPException(status_code=404, detail="onto_activate_off")
    if store.get(space_id) is None:
        raise HTTPException(status_code=404, detail="space not found")
    if not ontology_data_store().holds_steward_grant(
        role=settings.dms_actor_role, actor_id=settings.dms_actor_user_id
    ):
        raise HTTPException(status_code=403, detail="steward_grant_required")
    decision = compliance_gate(
        action="spaces.ontology.activate",
        actor=settings.dms_actor_user_id,
        metadata={
            "task_id": "spaces.ontology.activate",
            "space_id": space_id,
            "version_id": version_id,
        },
        client=cortex,
    )
    enforce(decision)
    return activate_space_ontology_version(
        space_id, version_id, actor=settings.dms_actor_user_id
    )


@router.post("/{space_id}/ontology/derive")
def derive_space_ontology(
    space_id: str,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
    body: OntologyDeriveIn | None = None,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """Re-derive and re-verify an existing Space's ontology. Reads keys, never rows."""
    if body is not None and body.source is not None:
        # STUDIO-CONNECT-AUTH-01: a source means a connection to the caller's host.
        require_connect_caller(authorization)
    if store.get(space_id) is None:
        raise HTTPException(status_code=404, detail="space not found")
    decision = compliance_gate(
        action="spaces.ontology.derive",
        actor=connect_actor(settings),
        metadata={"task_id": "spaces.ontology.derive", "space_id": space_id},
        client=cortex,
    )
    enforce(decision)
    source = body.source.model_dump() if body is not None and body.source is not None else None
    return space_ontology_rederive(space_id, source=source)


class OrphanThresholdIn(BaseModel):
    """Steward ratio of child rows that may reference a missing parent. 0 refuses."""

    ratio: float = Field(ge=0.0, le=1.0)


@router.get("/{space_id}/orphan-threshold")
def get_orphan_threshold(space_id: str, store: SpaceStoreDep) -> dict[str, Any]:
    """The recorded ratio. Flag off reports 0 and does not apply a stored value."""
    from dms_core.orphan_threshold import fk_orphan_disclose_enabled, orphan_threshold_record

    if store.get(space_id) is None:
        raise HTTPException(status_code=404, detail="space not found")
    if not fk_orphan_disclose_enabled():
        return {"space_id": space_id, "ratio": 0.0, "set_by": None, "enabled": False}
    row = orphan_threshold_record(space_id)
    if row is None:
        return {"space_id": space_id, "ratio": 0.0, "set_by": None, "enabled": True}
    return {
        "space_id": space_id,
        "ratio": row.ratio,
        "set_by": row.set_by,
        "enabled": True,
    }


@router.put("/{space_id}/orphan-threshold")
def put_orphan_threshold(
    space_id: str,
    body: OrphanThresholdIn,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    """Record who set the ratio. The default stays 0 until this is called."""
    from dms_core.orphan_threshold import fk_orphan_disclose_enabled, set_orphan_threshold

    if store.get(space_id) is None:
        raise HTTPException(status_code=404, detail="space not found")
    if not fk_orphan_disclose_enabled():
        raise HTTPException(status_code=404, detail="orphan_threshold_disabled")
    decision = compliance_gate(
        action="spaces.orphan_threshold.set",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "spaces.orphan_threshold.set", "space_id": space_id},
        client=cortex,
    )
    enforce(decision)
    try:
        row = set_orphan_threshold(space_id, body.ratio, actor=settings.dms_actor_user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "space_id": row.space_id,
        "ratio": row.ratio,
        "set_by": row.set_by,
        "enabled": True,
    }
