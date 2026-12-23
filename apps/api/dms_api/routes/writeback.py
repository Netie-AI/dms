"""Governed write-back routes. Mounted only when ``DMS_GOVERNED_WRITEBACK`` is 1.

Documented mount (applied later in one coordinated ``app.py`` change, not here)::

    from dms_api.routes import writeback as writeback_routes
    writeback_routes.mount_if_enabled(app)
"""

from __future__ import annotations

from typing import Any

from cortex_client.gate import compliance_gate
from dms_core.writeback.engine import WritebackEngine
from dms_core.writeback.flag import FLAG, enabled
from dms_core.writeback.models import WritebackError
from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

# Same fail-closed posture as dms_api.gatekeeping.enforce. Inlined so this
# router can be imported without loading dms_api.app.
_NO_DECISION = frozenset({"gate_unavailable", "gate_task_unknown"})

router = APIRouter(prefix="/v1/writeback", tags=["writeback"])


class OperationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(min_length=1, max_length=16)
    selector: dict[str, Any] = Field(default_factory=dict)
    changes: dict[str, Any] = Field(default_factory=dict)


class DraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: str = Field(min_length=1, max_length=200)
    operations: list[OperationIn] = Field(default_factory=list)
    reason: str = Field(default="", max_length=2000)
    requested_by: str = Field(default="", max_length=200)
    plain_text: str = Field(default="", max_length=8000)
    include_samples: bool = False


class ApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=200)


class RollbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: bool = False


def mount_if_enabled(app: Any) -> bool:
    """Mount router only when ``DMS_GOVERNED_WRITEBACK=1``. Returns True if mounted."""
    if not enabled():
        return False
    app.include_router(router)
    return True


def _actor(request: Request, body_actor: str = "", header_actor: str | None = None) -> str:
    return (header_actor or body_actor or request.headers.get("x-dms-actor") or "user").strip()


def _engine(request: Request) -> WritebackEngine:
    eng = getattr(request.app.state, "writeback_engine", None)
    if eng is None:
        eng = WritebackEngine.from_env()
        request.app.state.writeback_engine = eng
    return eng


def _f5_kwargs(request: Request, action: str, actor: str) -> dict[str, Any]:
    return {
        "action": action,
        "actor": actor,
        "metadata": {"task_id": action},
        "client": getattr(request.app.state, "cortex", None),
    }


def _enforce(decision: Any, *, mutation: bool = True) -> None:
    if getattr(decision, "allowed", False):
        return
    reason = getattr(decision, "reason", None) or "gate_denied"
    if reason in _NO_DECISION and not mutation:
        return
    raise HTTPException(status_code=403, detail=reason)


def _err(exc: WritebackError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"detail": exc.code})


def _action_body(spec: Any) -> dict[str, Any]:
    return spec.public_dict()


@router.post("/actions")
def draft_action(
    body: DraftIn,
    request: Request,
    x_dms_actor: str | None = Header(default=None, alias="X-DMS-Actor"),
) -> Any:
    actor = _actor(request, body.requested_by, x_dms_actor)
    _enforce(compliance_gate(**_f5_kwargs(request, "writeback.draft", actor)))
    try:
        spec = _engine(request).draft(
            target=body.target,
            operations=[item.model_dump() for item in body.operations],
            reason=body.reason,
            requested_by=body.requested_by or actor,
            plain_text=body.plain_text,
            include_samples=body.include_samples,
            actor=actor,
        )
    except WritebackError as exc:
        return _err(exc)
    return _action_body(spec)


@router.post("/actions/{action_id}/dry-run")
def dry_run_action(
    action_id: str,
    request: Request,
    x_dms_actor: str | None = Header(default=None, alias="X-DMS-Actor"),
) -> Any:
    actor = _actor(request, header_actor=x_dms_actor)
    _enforce(compliance_gate(**_f5_kwargs(request, "writeback.dry_run", actor)))
    try:
        spec = _engine(request).dry_run(action_id, actor=actor)
    except WritebackError as exc:
        return _err(exc)
    return _action_body(spec)


@router.post("/actions/{action_id}/sandbox")
def sandbox_action(
    action_id: str,
    request: Request,
    x_dms_actor: str | None = Header(default=None, alias="X-DMS-Actor"),
) -> Any:
    actor = _actor(request, header_actor=x_dms_actor)
    _enforce(compliance_gate(**_f5_kwargs(request, "writeback.sandbox", actor)))
    try:
        spec = _engine(request).sandbox(action_id, actor=actor)
    except WritebackError as exc:
        return _err(exc)
    return _action_body(spec)


@router.post("/actions/{action_id}/policy-check")
def blast_radius(
    action_id: str,
    request: Request,
    x_dms_actor: str | None = Header(default=None, alias="X-DMS-Actor"),
) -> Any:
    actor = _actor(request, header_actor=x_dms_actor)
    _enforce(compliance_gate(**_f5_kwargs(request, "writeback.blast_radius", actor)))
    try:
        spec = _engine(request).blast_check(action_id, actor=actor)
    except WritebackError as exc:
        return _err(exc)
    return _action_body(spec)


@router.post("/actions/{action_id}/confirm")
def confirm_action(
    action_id: str,
    request: Request,
    x_dms_actor: str | None = Header(default=None, alias="X-DMS-Actor"),
) -> Any:
    actor = _actor(request, header_actor=x_dms_actor)
    _enforce(compliance_gate(**_f5_kwargs(request, "writeback.confirm", actor)))
    try:
        token, expires_at, spec = _engine(request).confirm(action_id, actor=actor)
    except WritebackError as exc:
        return _err(exc)
    return {
        "action_id": spec.action_id,
        "expires_at": expires_at,
        "state": str(spec.state),
        "token": token,
    }


@router.post("/actions/{action_id}/apply")
def apply_action(
    action_id: str,
    body: ApplyIn,
    request: Request,
    x_dms_actor: str | None = Header(default=None, alias="X-DMS-Actor"),
) -> Any:
    actor = _actor(request, header_actor=x_dms_actor)
    _enforce(compliance_gate(**_f5_kwargs(request, "writeback.apply", actor)))
    try:
        spec = _engine(request).apply(action_id, token=body.token, actor=actor)
    except WritebackError as exc:
        return _err(exc)
    return _action_body(spec)


@router.post("/actions/{action_id}/rollback")
def rollback_action(
    action_id: str,
    request: Request,
    body: RollbackIn | None = None,
    x_dms_actor: str | None = Header(default=None, alias="X-DMS-Actor"),
) -> Any:
    actor = _actor(request, header_actor=x_dms_actor)
    _enforce(compliance_gate(**_f5_kwargs(request, "writeback.rollback", actor)))
    force = bool(body.force) if body is not None else False
    try:
        spec = _engine(request).rollback(action_id, force=force, actor=actor)
    except WritebackError as exc:
        return _err(exc)
    return _action_body(spec)


@router.get("/actions/{action_id}")
def get_action(
    action_id: str,
    request: Request,
    x_dms_actor: str | None = Header(default=None, alias="X-DMS-Actor"),
) -> Any:
    actor = _actor(request, header_actor=x_dms_actor)
    _enforce(
        compliance_gate(**_f5_kwargs(request, "writeback.read", actor)),
        mutation=False,
    )
    try:
        spec = _engine(request).get(action_id)
    except WritebackError as exc:
        return _err(exc)
    return _action_body(spec)


@router.get("/ledger/verify")
def verify_ledger(
    request: Request,
    x_dms_actor: str | None = Header(default=None, alias="X-DMS-Actor"),
) -> Any:
    actor = _actor(request, header_actor=x_dms_actor)
    _enforce(
        compliance_gate(**_f5_kwargs(request, "writeback.ledger_verify", actor)),
        mutation=False,
    )
    try:
        result = _engine(request).verify_ledger()
    except WritebackError as exc:
        return _err(exc)
    return result.to_dict()


__all__ = ["FLAG", "mount_if_enabled", "router"]
