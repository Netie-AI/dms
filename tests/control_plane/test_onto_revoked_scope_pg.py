"""F-TBD-55 (dms#523), Postgres store: a revoke in one Space is not read in another.

The ask-path proof is in tests/test_onto_space_scope_01.py (memory store).
This checks ``PostgresOntologyDataStore.revoked_items(space_id)``.
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from dms_core.control_plane.onto_data import PostgresOntologyDataStore


def _measure() -> dict[str, object]:
    return {
        "status": "proposed",
        "served": False,
        "measures": [
            {
                "name": "a_private_margin",
                "grain": "orders",
                "expression": "SUM(amount)",
                "description": "Space A's own margin definition",
            }
        ],
    }


def test_postgres_revoked_items_are_space_scoped(monkeypatch: pytest.MonkeyPatch) -> None:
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
            (tenant, "rv-" + tenant.split("-", 1)[0], "rv"),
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
    stored = store.store_proposal(_measure(), created_by=actor, space_id=space_a, tenant_id=tenant)
    assert store.approve_version(stored["version_id"], actor) == len(stored["items"])
    for item in stored["items"]:
        store.revoke(item["id"], actor=actor)
    assert [row["kind"] for row in store.revoked_items(space_a)] == ["measure"]
    assert store.revoked_items(space_b) == []
    monkeypatch.setenv("DMS_ONTO_SPACE_SCOPE", "0")
    assert [row["kind"] for row in store.revoked_items(space_b)] == ["measure"]
