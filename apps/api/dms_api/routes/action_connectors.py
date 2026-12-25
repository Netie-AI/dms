"""Generic governed action connectors. ``DMS_ACTION_CONNECTORS=1`` only.

Every path 404s while the flag is off. Mutations call ``compliance_gate``.
"""

from __future__ import annotations

from typing import Any

from cortex_client import compliance_gate
from dms_core.action_connectors.flag import enabled, live_dispatch_enabled
from dms_core.action_connectors.loader import load_manifests
from dms_core.action_connectors.runner import (
    ConnectorError,
    list_audit,
    list_connectors,
    propose,
)
from dms_core.action_connectors.runner import confirm as confirm_proposal
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from dms_api.deps import CortexDep, SettingsDep
from dms_api.gatekeeping import enforce

router = APIRouter(prefix="/v1/studio/action-connectors", tags=["studio"])


def _require_on() -> None:
    if not enabled():
        raise HTTPException(status_code=404, detail="Not Found")


def _actor(settings: Any) -> str:
    return str(getattr(settings, "dms_actor_user_id", "") or "")


def _role(settings: Any) -> str:
    return str(getattr(settings, "dms_actor_role", "") or "")


def _vault_secret(ref: str) -> str:
    """Reveal an OpenVault secret by ref. The value is never logged here."""
    from dms_api.wiring import load_vault_secret

    value = load_vault_secret(ref)
    return value if isinstance(value, str) else ""


def _http(exc: ConnectorError) -> HTTPException:
    code = str(exc) if exc.args else "connector_error"
    if code in {"connector_not_found", "proposal_not_found"}:
        return HTTPException(status_code=404, detail=code)
    if code in {
        "blocked_by_policy",
        "manager_approval_required",
        "manager_role_required",
        "manager_must_be_distinct_actor",
        "human_confirmation_required",
        "proposal_already_confirmed",
        "live_url_not_allowed",
        "live_vault_required",
        "live_secret_ref_required",
    }:
        return HTTPException(status_code=403, detail=code)
    return HTTPException(status_code=400, detail=code)


class ProposeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connector_id: str = Field(min_length=1, max_length=128)
    request: str = Field(min_length=1, max_length=8000)
    evidence_rows: list[dict[str, Any]] = Field(default_factory=list)
    payload: dict[str, Any] | None = None


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmed: bool
    manager_approved: bool = False
    live_dispatch: bool = False
    payload: dict[str, Any] | None = None


@router.get("/status")
def connectors_status() -> dict[str, Any]:
    _require_on()
    return {
        "enabled": True,
        "live_dispatch": live_dispatch_enabled(),
        "connector_count": len(load_manifests()),
    }


@router.get("/list")
def connectors_list() -> dict[str, Any]:
    _require_on()
    return {"connectors": list_connectors()}


@router.post("/propose")
def connectors_propose(body: ProposeIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    _require_on()
    decision = compliance_gate(
        action="studio.action_connectors_propose",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "studio.action_connectors_propose"},
        client=cortex,
    )
    enforce(decision)
    try:
        return propose(
            connector_id=body.connector_id,
            request=body.request,
            evidence_rows=body.evidence_rows,
            payload=body.payload,
            actor=_actor(settings),
            actor_role=_role(settings),
        )
    except ConnectorError as exc:
        raise _http(exc) from None


@router.post("/proposals/{proposal_id}/confirm")
def connectors_confirm(
    proposal_id: str,
    body: ConfirmIn,
    cortex: CortexDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    _require_on()
    decision = compliance_gate(
        action="studio.action_connectors_confirm",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "studio.action_connectors_confirm"},
        client=cortex,
    )
    enforce(decision)
    try:
        return confirm_proposal(
            proposal_id=proposal_id,
            confirmed=body.confirmed,
            manager_approved=body.manager_approved,
            live_dispatch=body.live_dispatch,
            payload=body.payload,
            actor=_actor(settings),
            actor_role=_role(settings),
            secret_loader=_vault_secret if body.live_dispatch else None,
        )
    except ConnectorError as exc:
        raise _http(exc) from None


@router.get("/audit")
def connectors_audit(limit: int = 100) -> dict[str, Any]:
    _require_on()
    cap = 100 if limit < 1 else min(limit, 500)
    return {"records": list_audit(limit=cap)}
