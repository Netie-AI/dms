"""Space catalog port — Postgres when DATABASE_URL set; memory fallback for tests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class SpaceRecord:
    id: str
    name: str
    source_count: int
    member_count: int


@runtime_checkable
class SpaceStorePort(Protocol):
    def list_spaces(self) -> list[SpaceRecord]: ...

    def get(self, space_id: str) -> SpaceRecord | None: ...

    def create(self, name: str, owner_email: str | None = None) -> SpaceRecord:
        """Create a Space. Raises ``ValueError('space_name_taken')`` on conflict.

        ``owner_email`` is the signed-in person who created it, and is then its
        only member. Without one the deployment's own steward is.

        Declared on the port rather than probed with ``getattr`` at the call
        site: creating a Space is not an optional capability, and treating it as
        one meant the Postgres store shipped without it and answered 501 on the
        first write after DATABASE_URL was set.
        """
        ...


@runtime_checkable
class SpaceMembersPort(Protocol):
    """SPACE-ACCESS-01 (dms#268): who belongs to a Space, by sign-in email.

    The facts live in ``dms.space_members``. The people map
    (``dms_core.people_map``) is a directory of who works where, and never makes
    anyone a member (PEOPLE-MAP-GRANT-01).
    """

    def is_member(self, space_id: str, email: str) -> bool: ...

    def list_members(self, space_id: str) -> list[str]: ...

    def set_member(self, space_id: str, email: str, member: bool) -> bool:
        """Add or remove one person. False when the Space does not exist."""
        ...


def member_email(email: str) -> str:
    """The one spelling a member is stored and matched under."""
    return str(email or "").strip().lower()
