"""Login and OIDC callbacks. Mounted only when ``DMS_SSO`` is the digit 1."""

from __future__ import annotations

from typing import NoReturn

from cortex_client import compliance_gate
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from dms_api.auth_sso import AuthError, begin_oidc, finish_oidc, login, logout, me
from dms_api.deps import CortexDep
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
    raise HTTPException(status_code=exc.status, detail={"code": exc.code}) from None


@router.post("/login")
def auth_login(body: LoginIn, cortex: CortexDep) -> dict[str, str]:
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
        return login(email=body.email, password=body.password, company=body.company)
    except AuthError as exc:
        _raise(exc)


@router.post("/logout")
def auth_logout(request: Request, cortex: CortexDep) -> dict[str, bool]:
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
    except AuthError as exc:
        _raise(exc)
    return {"ok": True}


@router.get("/me")
def auth_me() -> dict[str, str]:
    try:
        return me()
    except AuthError as exc:
        _raise(exc)


@router.get("/oidc/{provider}/start")
def oidc_start(
    provider: str,
    redirect_uri: str = Query(min_length=8, max_length=2048),
) -> RedirectResponse:
    try:
        url = begin_oidc(provider, redirect_uri)
    except AuthError as exc:
        _raise(exc)
    return RedirectResponse(url, status_code=302)


@router.get("/oidc/{provider}/callback")
def oidc_callback(provider: str, code: str = "", state: str = "") -> dict[str, str]:
    try:
        return finish_oidc(provider, code, state)
    except AuthError as exc:
        _raise(exc)
