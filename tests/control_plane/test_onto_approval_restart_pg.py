"""A steward's approval is there after the API process is gone (``DMS_ONTO_PG=1``).

The read after the restart is a second Python process, not a reset of this one.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

import psycopg
import pytest
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_core.control_plane.session import set_tenant_context

_READ = (
    "import json, sys\n"
    "from dms_executor.link_propose import approved_links\n"
    "print(json.dumps(approved_links(sys.argv[1])))\n"
)
LINK = {
    "name": "cn_invoice",
    "from_object": "bronze.erp_credit_note",
    "from_columns": ["inv_ref"],
    "to_object": "bronze.erp_ar_invoice",
    "to_columns": ["invoice_no"],
}


def _after_restart(space: str) -> list[dict[str, Any]]:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    out = subprocess.run(
        [sys.executable, "-c", _READ, space],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_an_approved_link_survives_a_restart(
    monkeypatch: pytest.MonkeyPatch,
    migrated_db: str,
    conn: psycopg.Connection,
    two_tenants: dict[str, Any],
) -> None:
    tenant = two_tenants["alpha"]
    set_tenant_context(conn, tenant, role="admin")
    row = conn.execute(
        "SELECT id::text FROM dms.spaces WHERE tenant_id = %s LIMIT 1", (tenant,)
    ).fetchone()
    conn.commit()
    assert row is not None
    space = str(row[0])
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    monkeypatch.setenv("DMS_ONTO_PG", "1")
    monkeypatch.setenv("DMS_TENANT_ID", str(tenant))
    reset_ontology_data_store()
    try:
        store = ontology_data_store()
        stored = store.store_proposal(
            {
                "status": "proposed",
                "source": "onto-propose-ai",
                "import_items": [{"kind": "link", "payload": LINK}],
            },
            created_by="11111111-1111-4111-8111-111111111111",
            space_id=space,
            tenant_id=str(tenant),
        )
        assert _after_restart(space) == []
        assert store.approve(stored["items"][0]["id"], actor="steward") is not None

        links = _after_restart(space)

        assert [link["from_columns"] for link in links] == [["inv_ref"]], links
    finally:
        reset_ontology_data_store()
