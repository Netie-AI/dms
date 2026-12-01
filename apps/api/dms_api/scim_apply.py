"""Apply a directory user to the SSO role, the budget, and the space grant.

The role comes from the saved map. A missing map leaves the person as a
viewer with no space filter. Deactivation revokes sessions in the same call.

The space grant is access control, not only list visibility:
``require_space_grant`` runs before every route and refuses a request that
names a Space outside the signed-in person's grant.
"""

from __future__ import annotations

import json
from typing import Any

from dms_core.governance.store import Assignment
from dms_core.governance.store import get_store as gov_store
from dms_core.scim.store import MapRule, User
from dms_core.scim.store import get_store as scim_store
from fastapi import HTTPException, Request

from dms_api.auth_sso import AuthError
from dms_api.auth_sso import enabled as sso_on
from dms_api.settings import Settings

SPACE_NOT_GRANTED = {
    "code": "space_not_granted",
    "message": "This Space is not in your directory grant.",
}


def apply_directory(_settings: Settings, user: User, rule: MapRule | None) -> str:
    """Return ``linked`` or ``sso_skipped``. Does not read or log a bearer."""
    linked = "sso_skipped"
    if sso_on() and "@" in user.user_name:
        from dms_api.auth_sso import disable_user, enable_user, grant_scim_user

        try:
            uid = grant_scim_user(
                email=user.user_name,
                role=user.role,
                tenant_id=user.tenant_id,
            )
        except AuthError:
            uid = user.sso_user_id
        if uid:
            user.sso_user_id = uid
            if user.active:
                enable_user(uid)
            else:
                disable_user(uid)
            scim_store().save_user(user)
            linked = "linked"
    if rule is not None:
        gov_store().upsert_assignment(
            Assignment(
                tenant_id=user.tenant_id,
                user_id=user.sso_user_id or user.id,
                email=user.user_name,
                role=rule.gov_role,
                daily_usd=rule.daily_usd,
                monthly_usd=rule.monthly_usd,
                daily_tokens=rule.daily_tokens,
                monthly_tokens=rule.monthly_tokens,
                allow_ask=rule.allow_ask,
                allow_create=rule.allow_create,
                allow_connectors=rule.allow_connectors,
                updated_by="scim",
            )
        )
    return linked


def granted_spaces() -> list[str] | None:
    """The signed-in SSO user's SCIM space grant. None means unrestricted.

    None when SCIM or SSO is off, when the caller is not a person (service
    bearer, deployment actor, no session), or when no map gave a grant.
    """
    from dms_core.scim import enabled as scim_on

    if not scim_on() or not sso_on():
        return None
    from dms_api.auth_sso import bound_tenant_id, current_principal
    from dms_api.settings import get_settings

    principal = current_principal()
    if principal is None or principal.kind != "user":
        return None
    grant = scim_store().space_grant(
        bound_tenant_id(get_settings().dms_tenant_id), principal.user_id
    )
    return None if grant is None else list(grant)


def _ids(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str) and item]
    return []


async def requested_space_ids(request: Request) -> list[str]:
    """Every Space id the request names: path, query, JSON body, or form.

    Reads only bodies FastAPI has already parsed (cached JSON bytes or the
    cached form), so the route still sees the same body.
    """
    found: list[str] = []
    found += _ids(request.path_params.get("space_id"))
    for key in ("space_id", "space_ids"):
        found += [value for value in request.query_params.getlist(key) if value]
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type == "application/json" or content_type.endswith("+json"):
        try:
            raw = await request.body()
            data = json.loads(raw) if raw else None
        except (ValueError, RuntimeError):
            data = None
        if isinstance(data, dict):
            found += _ids(data.get("space_id"))
            found += _ids(data.get("space_ids"))
    elif content_type in ("multipart/form-data", "application/x-www-form-urlencoded"):
        try:
            form = await request.form()
        except (ValueError, RuntimeError, AssertionError):
            form = None
        if form is not None:
            found += [value for value in form.getlist("space_id") if isinstance(value, str)]
    return found


async def require_space_grant(request: Request) -> None:
    """403 ``space_not_granted`` when the request names a Space outside the grant."""
    grant = granted_spaces()
    if grant is None:
        return
    allowed = set(grant)
    for space_id in await requested_space_ids(request):
        if space_id not in allowed:
            raise HTTPException(status_code=403, detail=SPACE_NOT_GRANTED)

