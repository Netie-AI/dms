"""STUDIO-CONNECT-AUTH-01: a route that makes the server connect to a caller's host needs a caller.

Some routes take a host, port or URL from the request and make the server open
a connection there (a SQL extract, a keys-only catalog read, a git fetch, a
webhook target). With no login in front of Studio, an anonymous caller could
aim the server at any host it can reach (SSRF, internal port probing) and, for
the SQL extract, write the result into the lake.

``DMS_CONNECT_AUTH``: on only when it is exactly the digit ``1``, the same
convention as ``dms_core.harness_sec.enabled()``. ``DMS_HARNESS_SEC=1`` implies
it. Swap scenario (CLAUDE.md rule 6): a deployment that runs without the
harness flag (the VM today) and still must not let anonymous callers make the
server connect to arbitrary hosts.

On: the route refuses with 401 ``connect_auth_required`` before the compliance
gate and before any connection, unless the request carries

- a verified SSO principal (``DMS_SSO=1`` and the middleware bound one), or
- the OpenVault service bearer, matched by ``service_bearer_id``, the same
  check ``/v1/connect/*`` uses.

Off: nothing is checked and the route is unchanged (the laptop dev flow).
Nothing here is on the ask path.
"""

from __future__ import annotations

import os
from typing import Any

from dms_core import harness_sec
from fastapi import HTTPException

from dms_api import auth_sso
from dms_api.wiring import service_bearer_id

FLAG = "DMS_CONNECT_AUTH"
REFUSAL = "connect_auth_required"


def enabled() -> bool:
    """True when ``DMS_CONNECT_AUTH`` is exactly ``1``, or the harness flag is on."""
    return os.environ.get(FLAG, "") == "1" or harness_sec.enabled()


def require_connect_caller(authorization: str | None) -> None:
    """Refuse an anonymous caller when the switch is on. Call before the gate."""
    if not enabled():
        return
    principal = auth_sso.current_principal() if auth_sso.enabled() else None
    if principal is not None and principal.guest_demo:
        raise HTTPException(status_code=403, detail={"code": "guest_demo_forbidden"})
    if principal is not None:
        return
    if service_bearer_id(authorization) is not None:
        return
    raise HTTPException(
        status_code=401,
        detail={"code": REFUSAL},
        headers={"WWW-Authenticate": "Bearer"},
    )


def connect_actor(settings: Any) -> str:
    """Who the gate names for a connect: the signed-in person, else the deployment.

    STUDIO-SIGNIN-01: with ``DMS_SSO=1`` and a verified user bound, the F5 event
    names that user. The service bearer and SSO off keep the deployment actor.
    """
    return auth_sso.verified_user_actor() or settings.dms_actor_user_id
