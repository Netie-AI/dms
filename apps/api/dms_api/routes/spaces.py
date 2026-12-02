"""Spaces — scope objects: what a question is allowed to see.

Backed by the demo-core memory store (Postgres repos parked P-DMS-2). Creation is
therefore in-process and disappears on restart; ``persisted`` on the response says
so rather than letting the UI imply a Space survived a redeploy that it did not.
"""

from __future__ import annotations

from typing import Any

from cortex_client import compliance_gate
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from dms_api.deps import CortexDep, SettingsDep, SpaceStoreDep, StoreBindingDep
from dms_api.gatekeeping import enforce

router = APIRouter(prefix="/v1/spaces", tags=["spaces"])


def _sql_source_rows(space_id: str) -> list[dict[str, Any]]:
    """SQL pulls recorded on this Space. Empty when the lake cannot be read."""
    from dms_executor.bronze import list_bronze_tables

    try:
        rows = list_bronze_tables(space_id=space_id)
    except Exception:  # noqa: BLE001
        return []
    return [row for row in rows if row.get("source_kind") == "sql"]


def _sql_source_count(space_id: str) -> int:
    return len(_sql_source_rows(space_id))


class SpaceOut(BaseModel):
    id: str
    name: str
    source_count: int
    member_count: int


class SpaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


@router.get("")
def list_spaces(store: SpaceStoreDep, binding: StoreBindingDep) -> dict[str, Any]:
    spaces = [
        SpaceOut(
            id=s.id,
            name=s.name,
            source_count=s.source_count,
            member_count=s.member_count,
        ).model_dump()
        for s in store.list_spaces()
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
    return SpaceOut(
        id=s.id,
        name=s.name,
        source_count=max(s.source_count, _sql_source_count(space_id)),
        member_count=s.member_count,
    )


@router.get("/{space_id}/sources")
def space_sources(space_id: str, store: SpaceStoreDep, settings: SettingsDep) -> dict[str, Any]:
    """Sources attached to this Space — the concrete answer to "what can it see"."""
    if store.get(space_id) is None:
        raise HTTPException(status_code=404, detail="space_not_found")
    from dms_api.routes.library import list_sources

    try:
        sources = [s for s in list_sources(settings) if s.get("space_id") == space_id]
    except Exception:  # noqa: BLE001 -- postgres sources must not 500 the Space
        sources = []
    seen = {str(s.get("ref") or "") for s in sources}
    for row in _sql_source_rows(space_id):
        ref = str(row.get("source") or row.get("table") or "")
        if ref in seen:
            continue
        sources.append(
            {
                "id": str(row.get("table") or ""),
                "kind": "sql",
                "ref": ref,
                "scope": "space",
                "space_id": space_id,
                "space_name": None,
                "row_count": row.get("row_count"),
                "truncated": row.get("truncated"),
            }
        )
    return {"space_id": space_id, "sources": sources, "count": len(sources)}
