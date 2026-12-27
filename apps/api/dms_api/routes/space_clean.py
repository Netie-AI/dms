"""SPACE-CLEAN-01 (PRD 1b): what is wrong in a Space's tables, and the fixes for it.

Mounted only when ``DMS_SPACE_CLEAN`` is the digit ``1``. Off, every path here
is 404 and the app is unchanged.

Space-scoped on purpose. ``/v1/pipelines/*`` is company-wide and takes free
yaml; it is not connected to this screen. Here a table must be one the Space
may read (its grants), and every step goes through ``compliance_gate``: the
looks as reads, Apply and Undo as mutations. Looking shows example values, so,
as with the profile card, it is a steward's screen.

Nothing is applied unapproved (dms#541): a scan proposes, and only a person's
Apply writes, into new ``silver`` and ``quarantine`` tables. The source and its
bronze copy are never written.
"""

from __future__ import annotations

from typing import Any

from cortex_client import compliance_gate
from dms_core.control_plane.onto_data import ontology_data_store
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from dms_api.deps import CortexDep, SettingsDep, SpaceStoreDep
from dms_api.gatekeeping import enforce
from dms_api.wiring import (
    SpaceCleanRefused,
    space_clean_apply,
    space_clean_enabled,
    space_clean_start,
    space_clean_status,
    space_clean_tables,
    space_clean_undo,
    space_clean_view,
)

router = APIRouter(prefix="/v1/spaces/{space_id}/clean", tags=["space_clean"])

_TABLE = Field(min_length=1, max_length=256)


def enabled() -> bool:
    return space_clean_enabled()


class ScanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Empty: every table the Space may read.
    tables: list[str] = Field(default_factory=list, max_length=500)


class ApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    table: str = _TABLE
    fixes: list[str] = Field(default_factory=list, max_length=2000)
    #: Finding id to ``day_first`` or ``month_first``, for dates that read two ways.
    choices: dict[str, str] = Field(default_factory=dict)


class UndoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    table: str = _TABLE


def _ready(space_id: str, store: Any, settings: Any) -> str:
    actor = str(settings.dms_actor_user_id or "").strip()
    if not ontology_data_store().holds_steward_grant(role=settings.dms_actor_role, actor_id=actor):
        raise HTTPException(status_code=403, detail="steward_grant_required")
    if store.get(space_id) is None:
        raise HTTPException(status_code=404, detail="space_not_found")
    return actor


def _refused(exc: SpaceCleanRefused) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"detail": exc.problem})


@router.get("", response_model=None)
def clean_tables(
    space_id: str, settings: SettingsDep, cortex: CortexDep, store: SpaceStoreDep
) -> dict[str, Any] | JSONResponse:
    actor = _ready(space_id, store, settings)
    decision = compliance_gate(
        action="space_clean.read",
        actor=actor,
        metadata={"task_id": "space_clean.read", "space_id": space_id},
        client=cortex,
    )
    enforce(decision, mutation=False)
    return {"space_id": space_id, "tables": space_clean_tables(space_id)}


@router.post("/scans", status_code=202, response_model=None)
def start_clean_scan(
    space_id: str, body: ScanIn, settings: SettingsDep, cortex: CortexDep, store: SpaceStoreDep
) -> dict[str, Any] | JSONResponse:
    actor = _ready(space_id, store, settings)
    decision = compliance_gate(
        action="space_clean.scan",
        actor=actor,
        metadata={"task_id": "space_clean.scan", "space_id": space_id, "tables": len(body.tables)},
        client=cortex,
    )
    enforce(decision, mutation=False)
    try:
        return space_clean_start(space_id, body.tables)
    except SpaceCleanRefused as exc:
        return _refused(exc)


@router.get("/scans/{job_id}", response_model=None)
def read_clean_scan(
    space_id: str, job_id: str, settings: SettingsDep, cortex: CortexDep, store: SpaceStoreDep
) -> dict[str, Any] | JSONResponse:
    actor = _ready(space_id, store, settings)
    decision = compliance_gate(
        action="space_clean.read",
        actor=actor,
        metadata={"task_id": "space_clean.read", "space_id": space_id},
        client=cortex,
    )
    enforce(decision, mutation=False)
    try:
        return space_clean_status(space_id, job_id)
    except SpaceCleanRefused as exc:
        return _refused(exc)


@router.get("/table", response_model=None)
def read_clean_table(
    space_id: str,
    settings: SettingsDep,
    cortex: CortexDep,
    store: SpaceStoreDep,
    table: str = Query(min_length=1, max_length=256),
) -> dict[str, Any] | JSONResponse:
    actor = _ready(space_id, store, settings)
    decision = compliance_gate(
        action="space_clean.read",
        actor=actor,
        metadata={"task_id": "space_clean.read", "space_id": space_id, "table": table},
        client=cortex,
    )
    enforce(decision, mutation=False)
    try:
        return space_clean_view(space_id, table)
    except SpaceCleanRefused as exc:
        return _refused(exc)


@router.post("/apply", response_model=None)
def apply_clean(
    space_id: str, body: ApplyIn, settings: SettingsDep, cortex: CortexDep, store: SpaceStoreDep
) -> dict[str, Any] | JSONResponse:
    actor = _ready(space_id, store, settings)
    decision = compliance_gate(
        action="space_clean.apply",
        actor=actor,
        metadata={
            "task_id": "space_clean.apply",
            "space_id": space_id,
            "table": body.table,
            "fixes": len(body.fixes),
        },
        client=cortex,
    )
    enforce(decision, mutation=True)
    try:
        return space_clean_apply(
            space_id, body.table, chosen=body.fixes, choices=body.choices, actor=actor
        )
    except SpaceCleanRefused as exc:
        return _refused(exc)


@router.post("/undo", response_model=None)
def undo_clean(
    space_id: str, body: UndoIn, settings: SettingsDep, cortex: CortexDep, store: SpaceStoreDep
) -> dict[str, Any] | JSONResponse:
    actor = _ready(space_id, store, settings)
    decision = compliance_gate(
        action="space_clean.undo",
        actor=actor,
        metadata={"task_id": "space_clean.undo", "space_id": space_id, "table": body.table},
        client=cortex,
    )
    enforce(decision, mutation=True)
    try:
        return space_clean_undo(space_id, body.table, actor=actor)
    except SpaceCleanRefused as exc:
        return _refused(exc)
