"""The request owner a clarify card or reconfirm token belongs to (dms#654).

The SSO middleware binds ``tenant_id:user_id`` for each verified request. With
SSO off nothing is bound, the owner is None, and a card or token stays a
bearer id exactly as before. A card saved with an owner answers only that
owner: anyone else, including an anonymous caller, gets the same not-found
as an unknown id, and the card is not consumed.

The executor may not import ``dms_api``, so the key lives here.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from contextvars import ContextVar, Token

_OWNER: ContextVar[str | None] = ContextVar("dms_request_owner", default=None)


#: SPACE-ACCESS-01 (dms#268). Bound for a signed-in person only: "may this person
#: use this Space?". Nothing bound (login off, the service bearer, a background
#: job) means no person to ask about, and grants stay as they were.
_SPACE_CHECK: ContextVar[Callable[[str], bool] | None] = ContextVar(
    "dms_space_check", default=None
)


def bind_space_check(check: Callable[[str], bool]) -> Token[Callable[[str], bool] | None]:
    return _SPACE_CHECK.set(check)


def reset_space_check(token: Token[Callable[[str], bool] | None]) -> None:
    _SPACE_CHECK.reset(token)


def person_bound() -> bool:
    """True while a signed-in person's request is being served."""
    return _SPACE_CHECK.get() is not None


def sign_in_on() -> bool:
    """``DMS_SSO`` is exactly ``1``, the reading ``dms_api.auth_sso.enabled`` makes.

    For a rule that must hold for every caller of a sign-in install, the service
    bearer and a worker thread included, not only while a person is bound.
    """
    return os.environ.get("DMS_SSO", "0") == "1"


def may_use_space(space_id: str | None) -> bool:
    """False when a signed-in person is not a member of ``space_id``.

    No Space at all is the company-wide scope, which holds every Space's tables,
    so it is refused to a person too.
    """
    check = _SPACE_CHECK.get()
    if check is None:
        return True
    space = str(space_id or "")
    return bool(space) and check(space)


def owner_key(tenant_id: str, user_id: str) -> str | None:
    tenant = str(tenant_id or "").strip()
    user = str(user_id or "").strip()
    return f"{tenant}:{user}" if tenant and user else None


def current_owner() -> str | None:
    return _OWNER.get()


def bind_owner(owner: str | None) -> Token[str | None]:
    return _OWNER.set(owner)


def reset_owner(token: Token[str | None]) -> None:
    _OWNER.reset(token)


def owner_matches(stored: object) -> bool:
    """True for an unowned entry, or when the caller is its owner."""
    if stored is None:
        return True
    return stored == _OWNER.get()


def choice_owner(space_id: str | None = None, session_id: str | None = None) -> str | None:
    """Who a stored choice answers: the SSO principal, else the session, else the Space.

    None only when none of those is present. A choice that has one stores this
    string, so the clarify id is not a bearer token for that plan.
    """
    principal = _OWNER.get()
    if isinstance(principal, str) and principal.strip():
        return principal
    session = str(session_id or "").strip()
    if session:
        return f"session:{session}"
    space = str(space_id or "").strip()
    if space:
        return f"space:{space}"
    return None
