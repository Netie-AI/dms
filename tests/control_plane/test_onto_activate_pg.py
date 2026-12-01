"""ONTO-STORE-01 follow-on against real Postgres: confirm a proposed version.

The in-memory twin is ``tests/test_onto_store_one_view_01.py``. This one runs
the activate SQL under RLS: the old active row becomes ``superseded``, the
target ``active``, one ``onto_audit`` row says who, and another tenant cannot
see the version at all.
"""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from dms_core.control_plane.onto_activate import ActivateRefused, activate_version
from dms_core.control_plane.onto_store import PostgresOntologyStore, SourceIdentity
from dms_core.control_plane.session import set_tenant_context


def _alpha_space(conn: psycopg.Connection, tenant: Any) -> Any:
    set_tenant_context(conn, tenant, role="admin")
    row = conn.execute(
        "SELECT id FROM dms.spaces WHERE tenant_id = %s LIMIT 1", (tenant,)
    ).fetchone()
    conn.commit()
    assert row is not None
    return row[0]


def test_activate_under_rls(
    migrated_db: str, conn: psycopg.Connection, two_tenants: dict[str, Any]
) -> None:
    alpha = two_tenants["alpha"]
    space = _alpha_space(conn, alpha)
    store = PostgresOntologyStore(migrated_db, tenant_id=alpha)
    ident = SourceIdentity(kind="postgresql", host="h", database="d", schema="public")
    old = store.reconnect(space_id=space, identity=ident, fingerprint="fp1")
    new = store.reconnect(space_id=space, identity=ident, fingerprint="fp2")
    assert (old.status, new.status) == ("active", "proposed")

    with pytest.raises(ActivateRefused) as unmeasured:
        activate_version(store, space_id=space, version_id=new.id, actor="steward-1")
    assert unmeasured.value.code == "not_measured"
    store.record_snapshot(new.id, body={"catalog": {}}, violations=[], verified=True)

    beta = PostgresOntologyStore(migrated_db, tenant_id=two_tenants["beta"])
    with pytest.raises(ActivateRefused) as hidden:
        activate_version(beta, space_id=space, version_id=new.id, actor="steward-2")
    assert hidden.value.code == "version_not_found"

    out = activate_version(store, space_id=space, version_id=new.id, actor="steward-1")
    assert out["superseded"] == [str(old.id)]
    assert [v.id for v in store.active_for_space(space)] == [new.id]
    assert store.load_by_version(old.id).status == "superseded"  # type: ignore[union-attr]
    set_tenant_context(conn, alpha, role="admin")
    audit = conn.execute(
        "SELECT inputs FROM dms.onto_audit WHERE version_id = %s AND action_type = 'activate'",
        (str(new.id),),
    ).fetchall()
    conn.commit()
    assert len(audit) == 1 and audit[0][0]["actor"] == "steward-1"
    with pytest.raises(ActivateRefused) as again:
        activate_version(store, space_id=space, version_id=new.id, actor="steward-1")
    assert again.value.code == "already_active"
