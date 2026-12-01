"""F-TBD-56 (dms#523), Postgres store: another Space's approved pii mark survives Space scoping.

The ask-path proof is tests/test_onto_pii_scope_01.py (memory store). This
checks the same rule in ``PostgresOntologyDataStore._approved_scoped``.
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from dms_core.control_plane.onto_data import PostgresOntologyDataStore


def _objects() -> dict[str, object]:
    return {
        "status": "proposed",
        "served": False,
        "terms": [
            {
                "name": "Customer",
                "table": "customers",
                "description": "customer",
                "key": ["id"],
                "attributes": [{"source_column": "id"}, {"source_column": "email"}],
            }
        ],
    }


def _pii() -> dict[str, object]:
    return {
        "status": "proposed",
        "served": False,
        "pii": [{"name": "customer_email", "relation": "customers", "column": "email"}],
    }


def test_postgres_keeps_another_spaces_pii_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        pytest.skip("DATABASE_URL is unset; Postgres ontology tests skipped")
    try:
        psycopg.connect(url, connect_timeout=2).close()
    except Exception as exc:
        pytest.skip(f"Postgres unreachable ({type(exc).__name__})")
    from alembic.config import Config
    from dms_core.control_plane.session import set_tenant_context

    from alembic import command

    command.upgrade(Config("alembic.ini"), "head")
    monkeypatch.setenv("DMS_ONTO_SPACE_SCOPE", "1")
    tenant, space_a, space_b = (str(uuid.uuid4()) for _ in range(3))
    conn = psycopg.connect(url)
    try:
        conn.execute(
            "INSERT INTO dms.tenants (id, slug, name) VALUES (%s, %s, %s)",
            (tenant, "pii-" + tenant.split("-", 1)[0], "pii"),
        )
        set_tenant_context(conn, tenant, role="admin")
        conn.execute(
            "INSERT INTO dms.spaces (id, tenant_id, name) VALUES (%s, %s, %s), (%s, %s, %s)",
            (space_a, tenant, "space-a", space_b, tenant, "space-b"),
        )
        conn.commit()
    finally:
        conn.close()
    store = PostgresOntologyDataStore(url, tenant_id=tenant)
    actor = str(uuid.uuid4())
    for body, space in ((_objects(), space_b), (_pii(), space_b)):
        stored = store.store_proposal(body, created_by=actor, space_id=space, tenant_id=tenant)
        assert store.approve_version(stored["version_id"], actor) == len(stored["items"])
    assert [row["kind"] for row in store.approved_items(space_a)] == ["pii"]
