"""SPACE-ACCESS-01 (dms#268): who belongs to which Space. Mounted with ``DMS_SSO`` on.

An admin sees and changes the members of every Space of their company: someone has
to let the first person in. That is all the admin role adds. Reading a Space's rows
takes membership from an admin too, and adding yourself is a gated, named change.
A steward does the same for the Spaces they belong to.
"""

from __future__ import annotations

from typing import Any

from cortex_client import compliance_gate
from dms_core.control_plane.spaces import SpaceMembersPort
from dms_core.request_owner import may_use_space
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from dms_api.connect_auth import connect_actor
from dms_api.deps import CortexDep, SettingsDep, SpaceStoreDep
from dms_api.gatekeeping import enforce
from dms_api.space_access import person_role

router = APIRouter(prefix="/v1/space-members", tags=["spaces"])


class MemberIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    space_id: str = Field(min_length=1, max_length=128)
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")
    #: true adds the person, false takes them out.
    member: bool


def _may_manage(space_id: str) -> bool:
    return person_role() in {None, "admin"} or may_use_space(space_id)


def _members(store: Any) -> SpaceMembersPort:
    if not isinstance(store, SpaceMembersPort):
        raise HTTPException(status_code=503, detail={"code": "space_members_unavailable"})
    return store


@router.get("")
def read_members(store: SpaceStoreDep, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    decision = compliance_gate(
        action="space.members.read",
        actor=connect_actor(settings),
        metadata={"task_id": "space.members.read"},
        client=cortex,
    )
    enforce(decision, mutation=False)
    held = _members(store)
    return {
        "spaces": [
            {"space_id": s.id, "name": s.name, "members": held.list_members(s.id)}
            for s in store.list_spaces()
            if _may_manage(s.id)
        ]
    }


@router.post("")
def change_member(
    body: MemberIn, store: SpaceStoreDep, cortex: CortexDep, settings: SettingsDep
) -> dict[str, Any]:
    held = _members(store)
    if not _may_manage(body.space_id) or store.get(body.space_id) is None:
        raise HTTPException(status_code=404, detail="space_not_found")
    decision = compliance_gate(
        action="space.members.change",
        actor=connect_actor(settings),
        metadata={
            "task_id": "space.members.change",
            "space_id": body.space_id,
            "member": body.member,
        },
        client=cortex,
    )
    enforce(decision)
    if not held.set_member(body.space_id, body.email, body.member):
        raise HTTPException(status_code=404, detail="space_not_found")
    return {"space_id": body.space_id, "members": held.list_members(body.space_id)}
