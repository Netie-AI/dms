"""ONTO-STORE-01 follow-on: a steward confirms a proposed ontology version.

dms#279 left the store read/reconnect only: a changed schema fingerprint makes
a new ``proposed`` version, "and the old one stays active until a steward
confirms the new one". Nothing could confirm it, so a source whose schema
changed kept serving the old catalog forever. This is that confirm.

One transition, one transaction, one audit row:

- the target must be this Space's version, ``proposed``, and measured (it has
  a snapshot, so the steward confirms something they could see);
- the version that was ``active`` for the same source identity becomes
  ``superseded``;
- the target becomes ``active``;
- ``onto_audit`` gets ``action_type = 'activate'`` with who and what.

Only the ``status`` column changes. A version's fingerprint, identity and
snapshots are never rewritten (the #279 rule against overwriting in place is
about content; ``superseded`` exists in the status CHECK for this step). The
caller runs the steward check and ``compliance_gate`` first.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from dms_core.control_plane.onto_store import (
    OntoAudit,
    OntologyStore,
    OntologyVersion,
    PostgresOntologyStore,
    load_by_version,
)


class ActivateRefused(Exception):
    """A named reason the version cannot become active."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def activate_version(store: Any, *, space_id: UUID, version_id: UUID, actor: str) -> dict[str, Any]:
    """Make ``version_id`` the active version for its source. Raises ``ActivateRefused``.

    Codes: ``version_not_found`` (absent, or another Space's), ``already_active``,
    ``superseded``, ``not_measured``. ``actor`` is recorded in the audit inputs
    (``actor_user_id`` references ``dms.users`` and an SSO subject may not be one).
    """
    if isinstance(store, PostgresOntologyStore):
        return _activate_pg(store, space_id=space_id, version_id=version_id, actor=actor)
    if isinstance(store, OntologyStore):
        return _activate_memory(store, space_id=space_id, version_id=version_id, actor=actor)
    raise ActivateRefused("store_cannot_activate")


def _check(version: OntologyVersion | None, space_id: UUID) -> OntologyVersion:
    if version is None or version.space_id != space_id:
        raise ActivateRefused("version_not_found")
    if version.status == "active":
        raise ActivateRefused("already_active")
    if version.status == "superseded":
        raise ActivateRefused("superseded")
    return version


def _result(version_id: UUID, superseded: list[UUID]) -> dict[str, Any]:
    return {
        "version_id": str(version_id),
        "status": "active",
        "superseded": [str(v) for v in superseded],
    }


def _activate_memory(
    store: OntologyStore, *, space_id: UUID, version_id: UUID, actor: str
) -> dict[str, Any]:
    with store._lock:
        target = _check(store.load_by_version(version_id), space_id)
        if store.latest_snapshot(version_id) is None:
            raise ActivateRefused("not_measured")
        superseded: list[UUID] = []
        out: list[OntologyVersion] = []
        for version in store._versions:
            if version.id == target.id:
                out.append(replace(version, status="active"))
            elif (
                version.space_id == target.space_id
                and version.identity == target.identity
                and version.status == "active"
            ):
                superseded.append(version.id)
                out.append(replace(version, status="superseded"))
            else:
                out.append(version)
        store._versions[:] = out
        result = _result(target.id, superseded)
        store._audit.append(
            OntoAudit(
                id=uuid4(),
                version_id=target.id,
                actor_user_id=None,
                action_type="activate",
                inputs={"version_id": str(target.id), "actor": actor},
                result=result,
                created_at=datetime.now(UTC),
                tenant_id=target.tenant_id,
            )
        )
        return result


def _activate_pg(
    store: PostgresOntologyStore, *, space_id: UUID, version_id: UUID, actor: str
) -> dict[str, Any]:
    with store._conn() as conn:
        # Row lock: two stewards confirming at once serialise here.
        locked = conn.execute(
            "SELECT id FROM dms.ontology_version WHERE id = %s FOR UPDATE",
            (str(version_id),),
        ).fetchone()
        target = _check(load_by_version(conn, version_id) if locked else None, space_id)
        measured = conn.execute(
            "SELECT 1 FROM dms.onto_snapshot WHERE version_id = %s LIMIT 1",
            (str(target.id),),
        ).fetchone()
        if measured is None:
            raise ActivateRefused("not_measured")
        ident = target.identity
        rows = conn.execute(
            """
            UPDATE dms.ontology_version SET status = 'superseded'
             WHERE space_id = %s
               AND source_kind = %s AND source_host = %s
               AND source_database = %s AND source_schema = %s
               AND status = 'active'
            RETURNING id
            """,
            (str(target.space_id), ident.kind, ident.host, ident.database, ident.schema),
        ).fetchall()
        superseded = [UUID(str(r[0])) for r in rows]
        conn.execute(
            "UPDATE dms.ontology_version SET status = 'active' "
            "WHERE id = %s AND status = 'proposed'",
            (str(target.id),),
        )
        result = _result(target.id, superseded)
        conn.execute(
            """
            INSERT INTO dms.onto_audit (
              tenant_id, version_id, action_type, inputs, result
            ) VALUES (%s, %s, 'activate', %s::jsonb, %s::jsonb)
            """,
            (
                str(target.tenant_id or store._tenant_id),
                str(target.id),
                json.dumps({"version_id": str(target.id), "actor": actor}),
                json.dumps(result),
            ),
        )
        return result
