"""Universal source connector routes. Mounted only when the flag is the digit 1.

Documented mount snippet (applied later in one coordinated app.py change):

    from dms_api.routes import universal_connectors as universal_connectors_routes
    universal_connectors_routes.mount_if_enabled(app)
"""

from __future__ import annotations

from typing import Any, Literal

from cortex_client.gate import compliance_gate
from dms_core.universal_connectors.base import (
    ConnectorError,
    extract_catalog,
    redact,
    supported_kinds,
)
from dms_core.universal_connectors.flag import enabled
from dms_core.universal_connectors.harness import HarnessError
from dms_core.universal_connectors.mapper import MapperError, map_catalogs
from dms_core.universal_connectors.models import SOURCE_KINDS
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from dms_api.gatekeeping import enforce

router = APIRouter(prefix="/v1/universal-connectors", tags=["universal-connectors"])

Kind = Literal["dynamodb", "mongodb", "salesforce", "mssql", "openapi"]


class CatalogIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Kind
    connection: dict[str, Any] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)


class MapIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    catalogs: list[dict[str, Any]] = Field(min_length=1)


def mount_if_enabled(app: Any) -> bool:
    """Mount router only when ``DMS_UNIVERSAL_CONNECTORS=1``. Returns True if mounted."""
    if not enabled():
        return False
    app.include_router(router)
    return True


def _client(request: Request) -> Any:
    return getattr(request.app.state, "cortex", None)


@router.get("/kinds")
def list_kinds() -> dict[str, Any]:
    return {"kinds": list(SOURCE_KINDS), "supported": supported_kinds()}


@router.post("/catalog")
def post_catalog(body: CatalogIn, request: Request) -> dict[str, Any]:
    decision = compliance_gate(
        action="universal_connectors.catalog",
        actor="system",
        metadata={"task_id": "universal_connectors.catalog", "kind": body.kind},
        client=_client(request),
    )
    enforce(decision, mutation=False)
    try:
        catalog = extract_catalog(body.kind, body.connection, body.options)
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code}) from None
    return redact(catalog.to_dict())


@router.post("/map")
def post_map(body: MapIn, request: Request) -> dict[str, Any]:
    decision = compliance_gate(
        action="universal_connectors.map",
        actor="system",
        metadata={
            "task_id": "universal_connectors.map",
            "n_catalogs": len(body.catalogs),
        },
        client=_client(request),
    )
    enforce(decision, mutation=False)
    try:
        proposal = map_catalogs(body.catalogs)
    except MapperError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code}) from None
    except HarnessError as exc:
        raise HTTPException(status_code=503, detail={"code": exc.code}) from None
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code}) from None
    return redact(proposal)
