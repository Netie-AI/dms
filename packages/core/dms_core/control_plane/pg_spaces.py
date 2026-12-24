"""Postgres Spaces repository (T3) — RLS via set_tenant_context."""

from __future__ import annotations

from uuid import UUID

import psycopg

from dms_core.control_plane.session import AppRole, set_tenant_context
from dms_core.control_plane.spaces import SpaceRecord, member_email


def _user_id(conn: psycopg.Connection, tenant_id: str, email: str) -> str:
    """The ``dms.users`` row for a sign-in email, made when it is new.

    Only ``dms_admin`` may write ``dms.users``. The role is for this transaction,
    and the caller sets its own again.
    """
    set_tenant_context(conn, tenant_id, role="admin")
    row = conn.execute(
        """
        INSERT INTO dms.users (email) VALUES (%s)
        ON CONFLICT (email) DO UPDATE SET email = EXCLUDED.email
        RETURNING id::text
        """,
        (member_email(email),),
    ).fetchone()
    assert row is not None
    return str(row[0])


class PostgresSpaceStore:
    def __init__(
        self,
        conninfo: str,
        *,
        tenant_id: UUID | str,
        role: AppRole = "steward",
    ) -> None:
        self._conninfo = conninfo
        self._tenant_id = str(tenant_id)
        self._role = role

    def list_spaces(self) -> list[SpaceRecord]:
        with psycopg.connect(self._conninfo) as conn:
            set_tenant_context(conn, self._tenant_id, role=self._role)
            rows = conn.execute(
                """
                SELECT s.id::text, s.name,
                       (SELECT COUNT(*) FROM dms.data_sources d
                         WHERE d.space_id = s.id AND d.tenant_id = s.tenant_id),
                       (SELECT COUNT(*) FROM dms.space_members m
                         WHERE m.space_id = s.id AND m.tenant_id = s.tenant_id)
                  FROM dms.spaces s
                 WHERE s.tenant_id::text = %s AND s.state = 'active'
                 ORDER BY s.name
                """,
                (self._tenant_id,),
            ).fetchall()
            conn.commit()
        return [
            SpaceRecord(id=r[0], name=r[1], source_count=int(r[2]), member_count=int(r[3]))
            for r in rows
        ]

    def create(self, name: str, owner_email: str | None = None) -> SpaceRecord:
        """Persist a Space and make its creator the first member.

        The memory store has had this since the beginning; this one did not, and
        the route reached it through ``getattr(store, "create", None)`` — so
        creating a Space worked right up until Postgres was actually wired, then
        started answering 501. Both stores now satisfy the same port, and the
        port declares ``create``, so a store missing it is a type error rather
        than a runtime capability gap discovered in production.

        The member row is what makes ``member_count`` 1 on the way out, matching
        the memory store's contract, and it is what a Space ACL will read once
        the ask path stops minting a demo manifest.

        SPACE-ACCESS-01: with a signed-in ``owner_email`` that person is the
        creator and the only member, not whoever the tenant's first row names.
        """
        clean = name.strip()
        if not clean:
            raise ValueError("space_name_required")
        with psycopg.connect(self._conninfo) as conn:
            owner = _user_id(conn, self._tenant_id, owner_email) if owner_email else None
            set_tenant_context(conn, self._tenant_id, role="steward")
            try:
                row = conn.execute(
                    """
                    INSERT INTO dms.spaces (tenant_id, name, created_by)
                    VALUES (%s, %s, COALESCE(%s::uuid,
                                     (SELECT user_id FROM dms.memberships
                                       WHERE tenant_id::text = %s LIMIT 1)))
                    RETURNING id::text, name
                    """,
                    (self._tenant_id, clean, owner, self._tenant_id),
                ).fetchone()
            except psycopg.errors.UniqueViolation as exc:
                # UNIQUE (tenant_id, name) — same 409 the memory store produces,
                # so the route's existing conflict branch keeps working.
                conn.rollback()
                raise ValueError("space_name_taken") from exc
            assert row is not None
            space_id = row[0]
            if owner is not None:
                conn.execute(
                    "INSERT INTO dms.space_members (space_id, tenant_id, user_id) "
                    "VALUES (%s, %s, %s)",
                    (space_id, self._tenant_id, owner),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO dms.space_members (space_id, tenant_id, user_id)
                    SELECT %s, %s, user_id FROM dms.memberships
                     WHERE tenant_id::text = %s LIMIT 1
                    """,
                    (space_id, self._tenant_id, self._tenant_id),
                )
            members = conn.execute(
                """
                SELECT COUNT(*) FROM dms.space_members
                 WHERE space_id::text = %s AND tenant_id::text = %s
                """,
                (space_id, self._tenant_id),
            ).fetchone()
            conn.commit()
        return SpaceRecord(
            id=space_id,
            name=row[1],
            source_count=0,
            member_count=int(members[0]) if members else 0,
        )

    def get(self, space_id: str) -> SpaceRecord | None:
        with psycopg.connect(self._conninfo) as conn:
            set_tenant_context(conn, self._tenant_id, role=self._role)
            row = conn.execute(
                """
                SELECT s.id::text, s.name,
                       (SELECT COUNT(*) FROM dms.data_sources d
                         WHERE d.space_id = s.id AND d.tenant_id = s.tenant_id),
                       (SELECT COUNT(*) FROM dms.space_members m
                         WHERE m.space_id = s.id AND m.tenant_id = s.tenant_id)
                  FROM dms.spaces s
                 WHERE s.tenant_id::text = %s AND s.id::text = %s
                """,
                (self._tenant_id, space_id),
            ).fetchone()
            conn.commit()
        if row is None:
            return None
        return SpaceRecord(
            id=row[0], name=row[1], source_count=int(row[2]), member_count=int(row[3])
        )

    # -- SPACE-ACCESS-01: members, by sign-in email ---------------------------

    def is_member(self, space_id: str, email: str) -> bool:
        with psycopg.connect(self._conninfo) as conn:
            set_tenant_context(conn, self._tenant_id, role="viewer")
            row = conn.execute(
                """
                SELECT 1
                  FROM dms.space_members m
                  JOIN dms.spaces s ON s.id = m.space_id AND s.tenant_id = m.tenant_id
                  JOIN dms.users u ON u.id = m.user_id
                 WHERE m.tenant_id::text = %s AND m.space_id::text = %s
                   AND lower(u.email) = %s
                """,
                (self._tenant_id, space_id, member_email(email)),
            ).fetchone()
            conn.commit()
        return row is not None

    def list_members(self, space_id: str) -> list[str]:
        with psycopg.connect(self._conninfo) as conn:
            set_tenant_context(conn, self._tenant_id, role="viewer")
            rows = conn.execute(
                """
                SELECT u.email
                  FROM dms.space_members m JOIN dms.users u ON u.id = m.user_id
                 WHERE m.tenant_id::text = %s AND m.space_id::text = %s
                 ORDER BY u.email
                """,
                (self._tenant_id, space_id),
            ).fetchall()
            conn.commit()
        return [str(r[0]) for r in rows]

    def set_member(self, space_id: str, email: str, member: bool) -> bool:
        if self.get(space_id) is None:
            return False
        with psycopg.connect(self._conninfo) as conn:
            if member:
                user = _user_id(conn, self._tenant_id, email)
                conn.execute(
                    """
                    INSERT INTO dms.space_members (space_id, tenant_id, user_id)
                    VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
                    """,
                    (space_id, self._tenant_id, user),
                )
            else:
                set_tenant_context(conn, self._tenant_id, role="admin")
                conn.execute(
                    """
                    DELETE FROM dms.space_members
                     WHERE tenant_id::text = %s AND space_id::text = %s
                       AND user_id IN (SELECT id FROM dms.users WHERE lower(email) = %s)
                    """,
                    (self._tenant_id, space_id, member_email(email)),
                )
            conn.commit()
        return True
