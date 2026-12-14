"""Safe caller resolution for Space operations and chat asks.

1. Real per-user identity: when ``DMS_SSO=1`` is active and a verified user
   principal is bound, resolves that principal's ``user_id`` / ``email`` (and
   matches any registered ``person_id`` in the target Space).
2. Dev/demo persona testing (``X-DMS-Act-As``): honoured ONLY on a non-production
   demo tenant (``DMS_SSO`` off, ``DMS_HARNESS_SEC`` off, ``DMS_ENV`` not
   production) when either:
   - ``DMS_ASK_MODE`` is ``demo`` or ``test``; or
   - ``DMS_LLM_DIRECT=1`` AND ``DMS_DEMO_PERSONA=1``.
3. Production protection: sending ``X-DMS-Act-As`` outside those exact dev/demo
   conditions fails closed with HTTP 403 ``persona_switch_forbidden``.
"""

from __future__ import annotations

import os
import re

from dms_core import harness_sec
from dms_core.control_plane.connect_secrets import value_has_secret_shape
from dms_core.ov_chat import DEMO_TENANT_IDS, direct_enabled, is_production_tenant
from dms_core.people_map import space_map_store
from fastapi import HTTPException, Request

from dms_api import auth_sso
from dms_api.settings import Settings

ACT_AS_HEADER = "x-dms-act-as"
DEMO_PERSONA_FLAG = "DMS_DEMO_PERSONA"
_PERSON_ID_RE = re.compile(r"^[A-Za-z0-9_.:@-]{1,120}$")
_PROD_ENVS = frozenset({"prod", "production"})


def persona_switch_allowed(settings: Settings) -> bool:
    """True only when safe dev/demo persona switching is explicitly enabled."""
    if harness_sec.enabled() or auth_sso.enabled():
        return False
    if os.environ.get("DMS_ENV", "").strip().lower() in _PROD_ENVS:
        return False
    if is_production_tenant():
        return False
    cfg_tenant = str(settings.dms_tenant_id or "").strip()
    if cfg_tenant and cfg_tenant not in DEMO_TENANT_IDS:
        return False
    env_mode = os.environ.get("DMS_ASK_MODE", "").strip().lower()
    mode = env_mode or str(settings.dms_ask_mode or "").strip().lower()
    if mode in {"demo", "test"}:
        return True
    if direct_enabled() and os.environ.get(DEMO_PERSONA_FLAG, "").strip() == "1":
        return True
    return False


def _match_sso_principal(principal: auth_sso.Principal, space_id: str | None) -> str:
    candidates = [principal.user_id]
    email = (principal.email or "").strip().lower()
    if email:
        candidates.append(email)
        local_part = email.split("@", 1)[0].strip()
        if local_part:
            candidates.append(local_part)
    if space_id:
        smap = space_map_store()
        for cand in candidates:
            found = smap.get_person(space_id, cand)
            if found is not None:
                return found.person_id
    return principal.user_id


def resolve_space_caller(
    request: Request,
    settings: Settings,
    *,
    space_id: str | None = None,
) -> str:
    """Resolve the active caller for Space permissions, refusing illegal overrides."""
    raw_override = request.headers.get(ACT_AS_HEADER)
    if raw_override is not None:
        if not persona_switch_allowed(settings):
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "persona_switch_forbidden",
                    "message": (
                        "Switching users via X-DMS-Act-As is disabled in production. "
                        "Enable only with DMS_ASK_MODE=demo|test or "
                        "DMS_LLM_DIRECT=1 with DMS_DEMO_PERSONA=1 on a demo tenant."
                    ),
                },
            )
        person_id = raw_override.strip()
        if (
            not person_id
            or not _PERSON_ID_RE.fullmatch(person_id)
            or value_has_secret_shape(person_id)
        ):
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "invalid_act_as_person",
                    "message": "X-DMS-Act-As must be a valid person identifier.",
                },
            )
        return person_id

    if auth_sso.enabled():
        principal = auth_sso.current_principal()
        if principal is not None and principal.kind == "user":
            return _match_sso_principal(principal, space_id)

    return str(settings.dms_actor_user_id or "").strip()
