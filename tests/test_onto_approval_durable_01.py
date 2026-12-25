"""An approval is never a 200 that the next restart forgets.

With a database configured and ``DMS_ONTO_PG`` off the items live in memory, so
the approve routes refuse and say why. The restart itself, against Postgres, is
``tests/control_plane/test_onto_approval_restart_pg.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from dms_api.app import create_app
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from fastapi.testclient import TestClient

SPACE = "0b8f9a52-6c3e-4f0a-9d59-0f4f3a1c2d10"
LINK = {
    "name": "cn_invoice",
    "from_object": "bronze.erp_credit_note",
    "from_columns": ["inv_ref"],
    "to_object": "bronze.erp_ar_invoice",
    "to_columns": ["invoice_no"],
}


@pytest.fixture(autouse=True)
def _app_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from cortex_client.gate import ComplianceDecision

    def _allow(*, action: str, **_: Any) -> ComplianceDecision:
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    monkeypatch.setattr("dms_api.routes.ontology.compliance_gate", _allow)
    monkeypatch.setenv("DMS_ONTO_CONFIRM", "1")
    for name in ("DMS_ONTO_PG", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


def _proposed() -> tuple[str, str]:
    stored = ontology_data_store().store_proposal(
        {
            "status": "proposed",
            "source": "onto-propose-ai",
            "import_items": [{"kind": "link", "payload": LINK}],
        },
        created_by="11111111-1111-4111-8111-111111111111",
        space_id=SPACE,
    )
    return str(stored["version_id"]), str(stored["items"][0]["id"])


@pytest.mark.parametrize("route", ["items", "versions"])
def test_with_a_database_and_no_pg_store_an_approval_is_refused(
    monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    client = TestClient(create_app())
    version, item = _proposed()
    monkeypatch.setenv("DATABASE_URL", "postgresql://dms@127.0.0.1:1/dms")

    target = item if route == "items" else version
    reply = client.post(f"/v1/ontology/data/{route}/{target}/approve")

    assert reply.status_code == 409, reply.text
    assert reply.json()["detail"]["code"] == "approval_not_saved"
    assert "DMS_ONTO_PG=1" in reply.json()["detail"]["message"]
    assert ontology_data_store().approved_items(SPACE) == []


def test_with_no_database_an_approval_works_as_before() -> None:
    client = TestClient(create_app())
    _version, item = _proposed()
    reply = client.post(f"/v1/ontology/data/items/{item}/approve")
    assert reply.status_code == 200, reply.text
    assert [row["id"] for row in ontology_data_store().approved_items(SPACE)] == [item]
