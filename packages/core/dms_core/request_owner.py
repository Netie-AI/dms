"""The request owner a clarify card or reconfirm token belongs to (dms#654).

The SSO middleware binds ``tenant_id:user_id`` for each verified request. With
SSO off nothing is bound, the owner is None, and a card or token stays a
bearer id exactly as before. A card saved with an owner answers only that
owner: anyone else, including an anonymous caller, gets the same not-found
as an unknown id, and the card is not consumed.

The executor may not import ``dms_api``, so the key lives here.
"""

from __future__ import annotations

from contextvars import ContextVar, Token

_OWNER: ContextVar[str | None] = ContextVar("dms_request_owner", default=None)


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
