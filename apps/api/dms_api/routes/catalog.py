"""ESTATE-CATALOG-01 (dms#632): the estate catalog and its cluster proposals.

Mounted only when ``DMS_ESTATE_CATALOG`` is the digit ``1``. Off, every path
here is 404 and the app is unchanged. Every route needs the steward grant;
the catalog lists every source, so it is steward data. Mutations go through
``compliance_gate`` before they write or call the model.

The catalog reads the connect store, so it needs ``DMS_CONNECT_V2`` and a
database. A confirmed cluster becomes a Space with exactly the confirmed
tables granted. Nothing here widens a grant at a source.
"""

from __future__ import annotations

import json
from typing import Any

from cortex_client import compliance_gate
from dms_core.control_plane.connect_store import ConnectStoreError
from dms_core.control_plane.onto_data import ontology_data_store
from fastapi import APIRouter, HTTPException, Request

from dms_api.auth_sso import bound_tenant_id
from dms_api.deps import CortexDep, SettingsDep, SpaceStoreDep
from dms_api.gatekeeping import enforce
from dms_api.settings import Settings
from dms_api.wiring import (
    estate_catalog_enabled,
    estate_catalog_page,
    estate_cluster_confirm,
    estate_cluster_list,
    estate_cluster_propose,
    estate_cluster_reject,
)

router = APIRouter(prefix="/v1/catalog", tags=["catalog"])

_MAX_BODY = 65_536
_CODES_400 = frozenset({"table_not_in_proposal", "bad_page"})
_CODES_404 = frozenset({"proposal_not_found", "source_not_found"})
_CODES_409 = frozenset({"proposal_not_open", "table_not_granted", "space_name_taken"})


def enabled() -> bool:
    return estate_catalog_enabled()


def _ready(settings: Settings) -> tuple[str, str]:
    store = ontology_data_store()
    if not store.holds_steward_grant(
        role=settings.dms_actor_role, actor_id=settings.dms_actor_user_id
    ):
        raise HTTPException(status_code=403, detail="steward_grant_required")
    if not settings.dms_connect_v2:
        raise HTTPException(status_code=404, detail="connect_v2_disabled")
    if not settings.database_url:
        raise HTTPException(status_code=503, detail="connect_store_unavailable")
    return settings.database_url, bound_tenant_id(settings.dms_tenant_id)


def _error(exc: Exception) -> HTTPException:
    code = getattr(exc, "code", None) or str(exc)
    if isinstance(exc, ConnectStoreError) and code in {
        "connect_store_unavailable",
        "connect_store_failed",
    }:
        return HTTPException(status_code=503, detail=code)
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail="source_not_found")
    if code in _CODES_400:
        return HTTPException(status_code=400, detail=code)
    if code in _CODES_404:
        return HTTPException(status_code=404, detail=code)
    if code in _CODES_409:
        return HTTPException(status_code=409, detail=code)
    return HTTPException(status_code=400, detail="bad_request")


@router.get("")
def list_catalog(
    settings: SettingsDep,
    cortex: CortexDep,
    offset: int = 0,
    limit: int = 100,
    q: str = "",
) -> dict[str, Any]:
    database_url, tenant_id = _ready(settings)
    decision = compliance_gate(
        action="catalog.list",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "catalog.list"},
        client=cortex,
    )
    enforce(decision, mutation=False)
    try:
        return estate_catalog_page(
            database_url=database_url, tenant_id=tenant_id, offset=offset, limit=limit, q=q
        )
    except Exception as exc:  # noqa: BLE001 - mapped to a named code
        raise _error(exc) from None


@router.get("/clusters")
def list_clusters(settings: SettingsDep) -> dict[str, Any]:
    _ready(settings)
    return estate_cluster_list()


@router.post("/clusters/propose")
def propose_clusters(settings: SettingsDep, cortex: CortexDep) -> dict[str, Any]:
    database_url, tenant_id = _ready(settings)
    decision = compliance_gate(
        action="catalog.cluster.propose",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "catalog.cluster.propose"},
        client=cortex,
    )
    enforce(decision)
    try:
        return estate_cluster_propose(
            database_url=database_url, tenant_id=tenant_id, actor=settings.dms_actor_user_id
        )
    except ConnectStoreError as exc:
        raise _error(exc) from None


async def _body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if len(raw) > _MAX_BODY:
        raise HTTPException(status_code=413, detail="body_too_large")
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="bad_request") from None
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="bad_request")
    return data


@router.post("/clusters/{proposal_id}/confirm", status_code=201)
async def confirm_cluster(
    proposal_id: str,
    request: Request,
    settings: SettingsDep,
    cortex: CortexDep,
    store: SpaceStoreDep,
) -> dict[str, Any]:
    database_url, tenant_id = _ready(settings)
    body = await _body(request)
    tables = body.get("tables")
    if tables is not None and (
        not isinstance(tables, list)
        or not all(
            isinstance(t, dict)
            and isinstance(t.get("source_id"), str)
            and isinstance(t.get("table"), str)
            for t in tables
        )
    ):
        raise HTTPException(status_code=400, detail="bad_request")
    space_name = body.get("space_name")
    if space_name is not None and (
        not isinstance(space_name, str) or not space_name.strip() or len(space_name) > 120
    ):
        raise HTTPException(status_code=400, detail="bad_request")
    decision = compliance_gate(
        action="catalog.cluster.confirm",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "catalog.cluster.confirm", "proposal_id": proposal_id},
        client=cortex,
    )
    enforce(decision)
    try:
        return estate_cluster_confirm(
            store=store,
            database_url=database_url,
            tenant_id=tenant_id,
            proposal_id=proposal_id,
            tables=tables,
            space_name=space_name,
            actor=settings.dms_actor_user_id,
        )
    except Exception as exc:  # noqa: BLE001 - mapped to a named code
        raise _error(exc) from None


@router.post("/clusters/{proposal_id}/reject")
def reject_cluster(proposal_id: str, settings: SettingsDep, cortex: CortexDep) -> dict[str, Any]:
    _ready(settings)
    decision = compliance_gate(
        action="catalog.cluster.reject",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "catalog.cluster.reject", "proposal_id": proposal_id},
        client=cortex,
    )
    enforce(decision)
    try:
        return estate_cluster_reject(proposal_id, actor=settings.dms_actor_user_id)
    except Exception as exc:  # noqa: BLE001 - mapped to a named code
        raise _error(exc) from None
