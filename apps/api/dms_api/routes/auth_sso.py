"""Login and OIDC callbacks. Mounted only when ``DMS_SSO`` is the digit 1."""

from __future__ import annotations

from typing import Any, NoReturn

from cortex_client import compliance_gate
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from dms_api.auth_sso import (
    AuthError,
    attach_oidc_state_cookie,
    attach_session_cookie,
    begin_oidc,
    clear_oidc_state_cookie,
    clear_session_cookie,
    finish_oidc,
    guest_demo_enabled,
    guest_demo_space_id,
    issue_guest_demo,
    list_auth_providers,
    login,
    logout,
    me,
)
from dms_api.deps import CortexDep, SettingsDep
from dms_api.gatekeeping import enforce

router = APIRouter(prefix="/v1/auth", tags=["auth"])


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)
    #: Which of this user's companies. Omitted when they belong to one.
    #: Checked against membership. It is not the ledger actor.
    company: str | None = None


def _raise(exc: AuthError) -> NoReturn:
    detail: dict[str, Any] = {"code": exc.code}
    if exc.extra:
        detail.update(exc.extra)
    raise HTTPException(status_code=exc.status, detail=detail) from None


def _session_json(payload: dict[str, str], request: Request) -> JSONResponse:
    response = JSONResponse(payload)
    attach_session_cookie(
        response,
        payload["token"],
        request,
        guest_demo=payload.get("guest_demo") == "true",
    )
    return response


@router.get("/providers")
def auth_providers() -> dict[str, Any]:
    """Which SSO providers and guest demo are configured. No secret values."""
    return list_auth_providers()


@router.post("/login")
def auth_login(body: LoginIn, request: Request, cortex: CortexDep) -> JSONResponse:
    # A session is a write. The password stays in this process. The gate sees
    # the action only, and an unreachable gate does not mint a session.
    decision = compliance_gate(
        action="auth.login",
        resource="/v1/auth/login",
        metadata={"task_id": "auth.login"},
        client=cortex,
    )
    enforce(decision)
    try:
        payload = login(email=body.email, password=body.password, company=body.company)
    except AuthError as exc:
        _raise(exc)
    return _session_json(payload, request)


@router.post("/guest-demo")
def auth_guest_demo(request: Request, cortex: CortexDep, settings: SettingsDep) -> JSONResponse:
    """Opt-in, isolated demo session. Flag off is 403. Pin is ``DMS_GUEST_DEMO_SPACE_ID``."""
    if not guest_demo_enabled():
        raise HTTPException(status_code=403, detail={"code": "guest_demo_disabled"})
    space_id = guest_demo_space_id()
    if space_id is None:
        raise HTTPException(status_code=404, detail={"code": "guest_demo_space_unconfigured"})
    store = getattr(request.app.state, "space_store", None)
    held = store.get(space_id) if store is not None else None
    if held is None:
        raise HTTPException(status_code=404, detail={"code": "guest_demo_space_missing"})
    decision = compliance_gate(
        action="auth.guest_demo",
        resource="/v1/auth/guest-demo",
        metadata={"task_id": "auth.guest_demo"},
        client=cortex,
    )
    enforce(decision)
    try:
        payload = issue_guest_demo(space_id=space_id, tenant_id=settings.dms_tenant_id)
    except AuthError as exc:
        _raise(exc)
    return _session_json(payload, request)


@router.post("/logout")
def auth_logout(request: Request, cortex: CortexDep) -> JSONResponse:
    # STUDIO-SIGNIN-01: Sign out ends the session on the server too, so a copied
    # token stops working. Ending a session is a write, so the gate sees it first.
    decision = compliance_gate(
        action="auth.logout",
        resource="/v1/auth/logout",
        metadata={"task_id": "auth.logout"},
        client=cortex,
    )
    enforce(decision)
    try:
        logout(request.headers)
        cookie = request.cookies.get("dms_session", "").strip()
        if cookie:
            logout({"authorization": f"Bearer {cookie}"})
    except AuthError as exc:
        _raise(exc)
    response = JSONResponse({"ok": True})
    clear_session_cookie(response)
    clear_oidc_state_cookie(response)
    return response


@router.get("/me")
def auth_me() -> dict[str, str]:
    try:
        return me()
    except AuthError as exc:
        _raise(exc)


@router.get("/oidc/{provider}/start")
def oidc_start(
    request: Request,
    provider: str,
    redirect_uri: str = Query(min_length=8, max_length=2048),
) -> RedirectResponse:
    try:
        url, state = begin_oidc(provider, redirect_uri, request)
    except AuthError as exc:
        _raise(exc)
    response = RedirectResponse(url, status_code=302)
    attach_oidc_state_cookie(response, state, request)
    return response


@router.get("/oidc/{provider}/callback")
def oidc_callback(
    request: Request,
    provider: str,
    code: str = "",
    state: str = "",
) -> Response:
    cookie_state = request.cookies.get("dms_oidc_state")
    try:
        payload = finish_oidc(provider, code, state, cookie_state)
    except AuthError as exc:
        _raise(exc)
    accept = (request.headers.get("accept") or "").lower()
    if "text/html" in accept:
        response: Response = RedirectResponse("/", status_code=302)
        attach_session_cookie(response, payload["token"], request)
        clear_oidc_state_cookie(response)
        return response
    response = _session_json(payload, request)
    clear_oidc_state_cookie(response)
    return response
