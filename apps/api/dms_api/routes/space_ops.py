"""Space-scoped people-aware data map, data requests, and query-in-place API routes."""

from __future__ import annotations

from typing import Any, Literal
from uuid import uuid4

from cortex_client import compliance_gate
from dms_core.people_map import (
    InplaceSourceConfig,
    RequestStatus,
    space_map_store,
)
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from dms_api.deps import AskServiceDep, CortexDep, SettingsDep, SpaceStoreDep
from dms_api.gatekeeping import enforce
from dms_api.persona_actor import persona_switch_allowed, resolve_space_caller
from dms_api.space_access import person_role
from dms_api.wiring import inplace_direct_query, inplace_introspect_source, source_file_allowed

router = APIRouter(prefix="/v1/spaces/{space_id}", tags=["space-ops"])


def _ensure_space(store: Any, space_id: str) -> Any:
    space = store.get(space_id)
    if space is None:
        raise HTTPException(status_code=404, detail="space_not_found")
    space_name = getattr(space, "name", "")
    if space_name:
        space_map_store().note_space_name(space_id, str(space_name))
    return space


class PersonUpsertBody(BaseModel):
    person_id: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=160)
    job_role: str = Field(min_length=1, max_length=160)
    team: str = Field(min_length=1, max_length=120)
    location: str = Field(min_length=1, max_length=120)
    chat_channel: str = Field(default="", max_length=160)
    can_gather: bool = False
    gather_scope: list[str] = Field(default_factory=list, max_length=32)


class MappedSourceUpsertBody(BaseModel):
    source_id: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=200)
    kind: str = Field(min_length=1, max_length=60)
    owner_person_id: str = Field(min_length=1, max_length=120)
    location: str = Field(default="", max_length=120)
    tables: list[str] = Field(default_factory=list, max_length=64)
    query_person_ids: list[str] | None = Field(default=None, max_length=128)
    origin_uri: str = Field(default="", max_length=300)
    description: str = Field(default="", max_length=500)
    in_place: bool = False


class InplaceSourceRegisterBody(BaseModel):
    source_id: str | None = Field(default=None, max_length=120)
    alias: str = Field(min_length=1, max_length=63)
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["postgresql", "mysql", "mariadb", "sqlserver", "sqlite", "duckdb"]
    host: str = Field(default="", max_length=253)
    port: int = Field(default=0, ge=0, le=65535)
    database: str = Field(min_length=1, max_length=300)
    db_user: str = Field(default="", max_length=120)
    password: str = Field(default="", max_length=256)
    cred_ref: str = Field(default="", max_length=200)
    tls: bool = False
    tables: list[str] = Field(default_factory=list, max_length=64)
    owner_person_id: str | None = Field(default=None, max_length=120)
    query_person_ids: list[str] | None = Field(default=None, max_length=128)
    location: str = Field(default="", max_length=120)
    description: str = Field(default="", max_length=500)
    verify_connection: bool = True


class DataRequestCreateBody(BaseModel):
    request_id: str | None = Field(default=None, max_length=120)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=500)
    target_person_id: str = Field(min_length=1, max_length=120)
    source_id: str | None = Field(default=None, max_length=120)
    due_date: str | None = Field(default=None, max_length=20)


class DataRequestUpdateBody(BaseModel):
    status: RequestStatus
    source_id: str | None = Field(default=None, max_length=120)
    received_at: str | None = Field(default=None, max_length=40)


class InplaceQueryBody(BaseModel):
    sql: str = Field(min_length=1, max_length=8000)


@router.get("/people-map")
def get_space_people_map(
    space_id: str,
    request: Request,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
    as_of_date: str | None = Query(default=None),
) -> dict[str, Any]:
    _ensure_space(store, space_id)
    caller = resolve_space_caller(request, settings, space_id=space_id)
    decision = compliance_gate(
        action="spaces.people_map.read",
        actor=caller,
        metadata={"task_id": "spaces.people_map.read", "space_id": space_id},
        client=cortex,
    )
    enforce(decision, mutation=False)
    try:
        snap = space_map_store().space_people_map_snapshot(
            space_id,
            caller_person_id=caller,
            as_of_date=as_of_date,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    snap["persona_switch_allowed"] = persona_switch_allowed(settings)
    return snap


@router.post("/people", status_code=201)
def upsert_space_person(
    space_id: str,
    body: PersonUpsertBody,
    request: Request,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    _ensure_space(store, space_id)
    caller = resolve_space_caller(request, settings, space_id=space_id)
    decision = compliance_gate(
        action="spaces.people.upsert",
        actor=caller,
        metadata={"task_id": "spaces.people.upsert", "space_id": space_id},
        client=cortex,
    )
    enforce(decision)
    try:
        person = space_map_store().upsert_person(
            space_id=space_id,
            person_id=body.person_id,
            name=body.name,
            job_role=body.job_role,
            team=body.team,
            location=body.location,
            chat_channel=body.chat_channel,
            can_gather=body.can_gather,
            gather_scope=body.gather_scope,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"person": person.as_dict()}


@router.post("/data-sources", status_code=201)
def upsert_space_data_source(
    space_id: str,
    body: MappedSourceUpsertBody,
    request: Request,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    _ensure_space(store, space_id)
    caller = resolve_space_caller(request, settings, space_id=space_id)
    decision = compliance_gate(
        action="spaces.data_sources.upsert",
        actor=caller,
        metadata={"task_id": "spaces.data_sources.upsert", "space_id": space_id},
        client=cortex,
    )
    enforce(decision)
    try:
        rec = space_map_store().upsert_mapped_source(
            space_id=space_id,
            source_id=body.source_id,
            name=body.name,
            kind=body.kind,
            owner_person_id=body.owner_person_id,
            location=body.location,
            tables=body.tables,
            query_person_ids=body.query_person_ids,
            origin_uri=body.origin_uri,
            description=body.description,
            in_place=body.in_place,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"source": rec.as_dict()}


@router.post("/inplace-sources", status_code=201)
def register_space_inplace_source(
    space_id: str,
    body: InplaceSourceRegisterBody,
    request: Request,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
    ask: AskServiceDep,
) -> dict[str, Any]:
    _ensure_space(store, space_id)
    caller = resolve_space_caller(request, settings, space_id=space_id)
    decision = compliance_gate(
        action="spaces.inplace_source.register",
        actor=caller,
        metadata={
            "task_id": "spaces.inplace_source.register",
            "space_id": space_id,
            "kind": body.kind,
        },
        client=cortex,
    )
    enforce(decision)
    if person_role() is not None and body.kind in {"sqlite", "duckdb"}:
        # SPACE-ACCESS-01: this names a file on the server, and DMS keeps every
        # Space's rows in one. A person may name files in the operator's folder.
        if not source_file_allowed(ask, body.database.strip()):
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "source_file_not_allowed",
                    "message": (
                        "Put the file in the folder DMS_SQLITE_SOURCE_ROOT names, "
                        "and give its full path."
                    ),
                },
            )
    source_id = (body.source_id or f"src_{body.alias}_{uuid4().hex[:6]}").strip()
    try:
        cfg = InplaceSourceConfig(
            source_id=source_id,
            space_id=space_id,
            alias=body.alias.strip(),
            name=body.name.strip(),
            kind=body.kind,
            host=body.host.strip(),
            port=body.port,
            database=body.database.strip(),
            user=body.db_user.strip(),
            password=body.password,
            cred_ref=body.cred_ref.strip(),
            tls=body.tls,
            tables=tuple(t.strip() for t in body.tables if t.strip()),
        )
        exposed_tables: list[str] = [t if "." in t else f"{cfg.alias}.{t}" for t in cfg.tables]
        if body.verify_connection:
            info = inplace_introspect_source(ask, cfg)
            exposed_tables = sorted(t["name"] for t in info["tables"].values())
        space_map_store().register_inplace_source(
            cfg,
            owner_person_id=body.owner_person_id,
            query_person_ids=body.query_person_ids,
            location=body.location,
            description=body.description,
            exposed_tables=exposed_tables,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except Exception as exc:
        detail = f"source_probe_failed:{type(exc).__name__}"
        raise HTTPException(status_code=400, detail=detail) from None
    return {
        "source": cfg.as_dict(),
        "exposed_tables": exposed_tables,
    }


@router.post("/inplace-query")
def run_space_inplace_query(
    space_id: str,
    body: InplaceQueryBody,
    request: Request,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
    ask: AskServiceDep,
) -> dict[str, Any]:
    _ensure_space(store, space_id)
    caller = resolve_space_caller(request, settings, space_id=space_id)
    decision = compliance_gate(
        action="spaces.inplace_query.run",
        actor=caller,
        metadata={"task_id": "spaces.inplace_query.run", "space_id": space_id},
        client=cortex,
    )
    enforce(decision)
    try:
        return inplace_direct_query(
            ask,
            space_id=space_id,
            sql=body.sql,
            caller_person_id=caller,
        )
    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail={"code": "source_permission_denied", "message": str(exc)},
        ) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/data-requests")
def list_space_data_requests(
    space_id: str,
    request: Request,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
    status: Literal["all", "pending", "requested", "received", "overdue"] = Query(default="all"),
    as_of_date: str | None = Query(default=None),
) -> dict[str, Any]:
    _ensure_space(store, space_id)
    caller = resolve_space_caller(request, settings, space_id=space_id)
    decision = compliance_gate(
        action="spaces.data_requests.list",
        actor=caller,
        metadata={"task_id": "spaces.data_requests.list", "space_id": space_id},
        client=cortex,
    )
    enforce(decision, mutation=False)
    try:
        snap = space_map_store().space_people_map_snapshot(
            space_id,
            caller_person_id=caller,
            as_of_date=as_of_date,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    reqs = snap["data_requests"]
    if status == "pending":
        reqs = [r for r in reqs if r["is_pending"]]
    elif status != "all":
        reqs = [r for r in reqs if r["status"] == status]
    return {
        "space_id": space_id,
        "count": len(reqs),
        "data_requests": reqs,
        "pending_senders": snap["pending_senders"],
    }


@router.post("/data-requests", status_code=201)
def create_space_data_request(
    space_id: str,
    body: DataRequestCreateBody,
    request: Request,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    _ensure_space(store, space_id)
    caller = resolve_space_caller(request, settings, space_id=space_id)
    decision = compliance_gate(
        action="spaces.data_requests.create",
        actor=caller,
        metadata={
            "task_id": "spaces.data_requests.create",
            "space_id": space_id,
            "target_person_id": body.target_person_id,
        },
        client=cortex,
    )
    enforce(decision)
    req_id = (body.request_id or f"req_{uuid4().hex[:10]}").strip()
    try:
        rec = space_map_store().create_data_request(
            space_id=space_id,
            request_id=req_id,
            title=body.title,
            description=body.description,
            requested_by_person_id=caller,
            target_person_id=body.target_person_id,
            source_id=body.source_id,
            due_date=body.due_date,
            enforce_gather=True,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'\"")) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    snap = space_map_store().space_people_map_snapshot(space_id, caller_person_id=caller)
    enriched = next(
        (r for r in snap["data_requests"] if r["request_id"] == rec.request_id),
        rec.as_dict(),
    )
    return {"data_request": enriched}


@router.patch("/data-requests/{request_id}")
def update_space_data_request(
    space_id: str,
    request_id: str,
    body: DataRequestUpdateBody,
    request: Request,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    _ensure_space(store, space_id)
    caller = resolve_space_caller(request, settings, space_id=space_id)
    decision = compliance_gate(
        action="spaces.data_requests.update",
        actor=caller,
        metadata={
            "task_id": "spaces.data_requests.update",
            "space_id": space_id,
            "request_id": request_id,
            "status": body.status,
        },
        client=cortex,
    )
    enforce(decision)
    try:
        rec = space_map_store().update_data_request(
            space_id,
            request_id,
            status=body.status,
            source_id=body.source_id,
            received_at=body.received_at,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'\"")) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    snap = space_map_store().space_people_map_snapshot(space_id, caller_person_id=caller)
    enriched = next(
        (r for r in snap["data_requests"] if r["request_id"] == rec.request_id),
        rec.as_dict(),
    )
    return {"data_request": enriched}
