"""SEMANTIC-IMPORT-02: an imported semantic model serves an ask once a steward confirms it.

The harness critic (lane B, 2026-12-01) found the semantic_import parsers
"feed nothing". The cause: ``validate._catalog`` keyed the lake's columns on
the bare table name, while grants name Studio uploads ``bronze.<table>``, so
every uploaded table was ``table_absent`` and nothing became a proposal.

Here a fresh CSV Space goes: upload -> import an OSI model naming the uploaded
tables -> the model's entities, relationship and metric are stored proposed ->
the ask abstains -> a steward confirms the version -> the same ask answers.
Asserted on the envelope, the rows and the rendered text (rule 10 / 10a).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor.envelope import assert_envelope_valid
from test_onto_propose_e2e_01 import _app, _ask

OSI = {
    "version": "0.1.1",
    "semantic_model": {
        "name": "sales",
        "description": "Orders and the customers who placed them",
        "datasets": [
            {
                "name": "orders",
                "source": "bronze.orders",
                "description": "one row per customer order",
                "primary_key": ["order_id"],
                "fields": [
                    {"name": "order_id", "expression": {"sql": "order_id"}},
                    {"name": "customer_id", "expression": {"sql": "customer_id"}},
                    {"name": "amount", "expression": {"sql": "amount"}},
                ],
                "metrics": [
                    {
                        "name": "revenue",
                        "description": "total revenue, the summed order amount",
                        "expression": {"sql": "SUM(amount)"},
                    }
                ],
            },
            {
                "name": "customers",
                "source": "bronze.customers",
                "description": "one row per customer",
                "primary_key": ["customer_id"],
                "fields": [
                    {"name": "customer_id", "expression": {"sql": "customer_id"}},
                    {"name": "region", "expression": {"sql": "region"}},
                ],
            },
        ],
        "relationships": [
            {
                "name": "orders_customers",
                "from": "orders",
                "to": "customers",
                "from_columns": ["customer_id"],
                "to_columns": ["customer_id"],
            }
        ],
        "metrics": [],
    },
}


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


def test_an_imported_model_over_uploaded_tables_serves_once_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_SEMANTIC_IMPORT", "1")
    monkeypatch.setenv("DMS_ACTOR_ROLE", "steward")
    seen: list[str] = []
    path = tmp_path / "import.duckdb"
    app, space_id = _app(path, monkeypatch, seen)
    import dms_api.routes.semantic_import as routes
    from cortex_client.gate import ComplianceDecision

    def allow(*, action: str, **_: Any) -> ComplianceDecision:
        seen.append(action)
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    monkeypatch.setattr(routes, "compliance_gate", allow)
    client = TestClient(app)

    saved = client.post(
        f"/v1/spaces/{space_id}/semantic-import",
        files={"file": ("model.json", json.dumps(OSI).encode(), "application/json")},
        data={"dry_run": "false"},
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["served"] is False
    statuses = {(i["kind"], i["name"]): i["status"] for i in body["items"]}
    assert statuses[("entity", "orders")] == "proposed", body["items"]
    assert statuses[("entity", "customers")] == "proposed"
    assert statuses[("relationship", "orders_customers")] == "proposed"
    assert statuses[("measure", "revenue")] == "proposed"
    version_id = body["version_id"]
    assert version_id
    assert "semantic.import" in seen
    assert ontology_data_store().approved_items(space_id) == []

    before, _ = _ask(app, path, space_id, monkeypatch)
    assert_envelope_valid(before)
    assert before.get("abstained") is True
    assert not before.get("rows")

    ok = client.post(f"/v1/ontology/data/versions/{version_id}/approve")
    assert ok.status_code == 200, ok.text
    approved = ontology_data_store().approved_items(space_id)
    assert approved and all(row["source"] == "import:osi" for row in approved)

    env, posts = _ask(app, path, space_id, monkeypatch)
    assert_envelope_valid(env)
    assert env.get("abstained") is not True, env.get("text")
    got = {str(r["region"]): int(r["revenue"]) for r in env.get("rows") or []}
    assert got == {"North": 150, "South": 100}
    text = str(env.get("text") or "")
    assert "150" in text and "100" in text, text
    assert "SUM(amount)" in json.dumps(posts)  # the imported metric reached the model
