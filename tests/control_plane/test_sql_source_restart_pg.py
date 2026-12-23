"""A connected SQL source and its grants survive a restart of the API process.

Found in the client rehearsal: after ``docker restart`` the Space, the landed
rows and the ontology were still there, but every table grant was gone and the
AI compile refused ``ao_no_granted_tables``.
"""

from __future__ import annotations

import uuid

import psycopg
import pytest
from dms_core.control_plane import connect_grants
from dms_core.control_plane.session import set_tenant_context
from fastapi.testclient import TestClient


def _tenant_and_space(url: str) -> tuple[str, str]:
    tenant, space = str(uuid.uuid4()), str(uuid.uuid4())
    with psycopg.connect(url) as conn:
        conn.execute(
            "INSERT INTO dms.tenants (id, slug, name) VALUES (%s, %s, 'Restart')",
            (tenant, f"restart-{tenant[:8]}"),
        )
        set_tenant_context(conn, tenant, role="admin")
        conn.execute(
            "INSERT INTO dms.spaces (id, tenant_id, name) VALUES (%s, %s, 'AR')",
            (space, tenant),
        )
    return tenant, space


def test_grants_on_a_landed_sql_source_survive_a_restart(
    migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, space = _tenant_and_space(migrated_db)
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    monkeypatch.setenv("DMS_TENANT_ID", tenant)
    monkeypatch.setenv("DMS_SQL_SOURCE_BIND", "1")
    from dms_api.app import create_app
    from dms_api.wiring import (
        grant_connected_tables,
        register_landed_sql_source,
        revoke_connected_tables,
    )

    connect_grants.reset()
    names = ["bronze.erp_debtor", "bronze.erp_invoice", "bronze.erp_receipt"]
    with TestClient(create_app()):
        source_id = register_landed_sql_source(
            space_id=space, ref="mysql://erp:3306/books", names=names
        )
        grant_connected_tables(source_id=source_id, tables=names, actor="s", token_id="t")
        revoke_connected_tables(source_id=source_id, tables=names[2:], actor="s", token_id="t")
    connect_grants.reset()  # what a restart does to process memory

    with TestClient(create_app()):
        listed = connect_grants.sources_for_space(space)
        assert [row["id"] for row in listed] == [source_id]
        assert listed[0]["exposed_tables"] == names
        assert listed[0]["granted_tables"] == names[:2]
        assert connect_grants.granted_tables(space) == tuple(names[:2])
    connect_grants.reset()
