"""DMS-SEMANTIC-DRAFT-01: richer proposed ontology on connect or landing.

``DMS_SEMANTIC_DRAFT`` defaults off. On, a landing or connect queues a draft
job that stores table and column descriptions, synonyms, unverified links,
starter measures and starter notes as ``proposed``. A missing model still
drafts from schema structure. PII samples never enter the draft. Nothing is
served until a steward approves.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_core.control_plane.connect_grants import register_source
from dms_core.control_plane.connect_grants import reset as reset_grants
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor import auto_onto
from dms_executor.connectors import fire_auto_onto
from dms_executor.ontology import Ontology
from dms_executor.semantic_draft import draft_semantic_layer, enabled

CANARY_EMAIL = "ada@example.com"
CANARY_NAME = "Ada Lovelace"


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    reset_ontology_data_store()
    reset_grants()
    auto_onto.clear_jobs()
    auto_onto.set_runner(lambda work: work())
    auto_onto.set_durable_check(lambda: True)
    monkeypatch.delenv("DMS_SEMANTIC_DRAFT", raising=False)
    monkeypatch.delenv("DMS_AUTO_ONTO", raising=False)
    monkeypatch.delenv("OPENVAULT_URL", raising=False)
    monkeypatch.delenv("OPENVAULT_API_KEY", raising=False)
    yield
    auto_onto.set_runner(None)
    auto_onto.set_durable_check(None)
    auto_onto.clear_jobs()
    reset_ontology_data_store()
    reset_grants()


class _Boom:
    def complete_structured(self, *_a: Any, **_k: Any) -> Any:
        raise RuntimeError("no model")


class _Draft:
    def complete_structured(self, _messages: Any, schema: Any) -> Any:
        return schema.model_validate(
            {
                "objects": [
                    {
                        "table": "orders",
                        "key": ["order_id"],
                        "label": "Order",
                        "description": "one row per customer order",
                        "synonyms": ["sale"],
                        "columns": [
                            {
                                "name": "amount",
                                "description": "order amount in currency",
                                "synonyms": ["value"],
                            },
                            {
                                "name": "email",
                                "description": f"contact {CANARY_EMAIL}",
                                "synonyms": [CANARY_NAME],
                            },
                        ],
                        "instructions": ["Grain is order_id."],
                    },
                    {
                        "table": "customers",
                        "key": ["customer_id"],
                        "label": "Customer",
                        "description": "one row per customer",
                        "synonyms": ["buyer"],
                        "columns": [
                            {"name": "customer_id", "description": "customer key"},
                        ],
                    },
                ],
                "links": [
                    {
                        "from_table": "orders",
                        "from_column": "customer_id",
                        "to_table": "customers",
                        "to_column": "customer_id",
                        "label": "placed by",
                    }
                ],
                "measures": [
                    {
                        "name": "revenue",
                        "table": "orders",
                        "expression": "SUM(amount)",
                        "description": "sum of amount",
                    }
                ],
            }
        )


def _lake(path: Path) -> Path:
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE customers AS SELECT * FROM (VALUES "
        "(1, 'North', 'Ada Lovelace', 'ada@example.com'), "
        "(2, 'South', 'Bob Stone', 'bob@example.com') "
        ") v(customer_id, region, customer_name, email)"
    )
    con.execute(
        "CREATE TABLE orders AS SELECT * FROM (VALUES "
        "(1, 1, 100, DATE '2026-01-01'), "
        "(2, 1, 50, DATE '2026-01-02'), "
        "(3, 2, 70, DATE '2026-01-03'), "
        "(4, 2, 30, DATE '2026-01-04') "
        ") v(order_id, customer_id, amount, order_date)"
    )
    con.close()
    return path


def _blob(items: list[dict[str, Any]]) -> str:
    return json.dumps(items, sort_keys=True, default=str)


def test_flag_is_off_unless_the_digit_one(monkeypatch: pytest.MonkeyPatch) -> None:
    assert enabled() is False
    monkeypatch.setenv("DMS_SEMANTIC_DRAFT", "true")
    assert enabled() is False
    monkeypatch.setenv("DMS_SEMANTIC_DRAFT", " 1")
    assert enabled() is False
    monkeypatch.setenv("DMS_SEMANTIC_DRAFT", "1")
    assert enabled() is True


def test_flag_off_landing_queues_nothing_and_stores_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _lake(tmp_path / "off.duckdb")
    empty = auto_onto.after_landing(
        space_id="s-off", warehouse=path, tables=lambda: ["orders", "customers"], trigger="upload"
    )
    padded = None
    monkeypatch.setenv("DMS_SEMANTIC_DRAFT", "true")
    padded = auto_onto.after_landing(
        space_id="s-off", warehouse=path, tables=lambda: ["orders", "customers"], trigger="upload"
    )
    assert empty is None and padded is None
    assert auto_onto.latest_job("s-off") is None
    store = ontology_data_store()
    assert store.diff(None, space_id="s-off")["proposed_only"] == []
    assert store.approved_items("s-off") == []
    assert Ontology.from_store().objects == {}


def test_flag_off_jobs_route_stays_auto_onto_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    monkeypatch.delenv("DMS_AUTO_ONTO", raising=False)
    monkeypatch.delenv("DMS_SEMANTIC_DRAFT", raising=False)
    get_settings.cache_clear()
    try:
        res = TestClient(create_app()).get("/v1/ontology/data/jobs", params={"space_id": "s"})
    finally:
        get_settings.cache_clear()
    assert res.status_code == 404
    assert res.json()["detail"] == "auto_onto_off"


def test_landing_triggers_a_proposed_draft_when_the_flag_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_SEMANTIC_DRAFT", "1")
    path = _lake(tmp_path / "on.duckdb")
    queued = auto_onto.after_landing(
        space_id="s-on",
        warehouse=path,
        tables=lambda: ["orders", "customers"],
        trigger="upload",
    )
    assert queued is not None
    job = auto_onto.latest_job("s-on")
    assert job is not None
    assert job["status"] == "proposed"
    assert job["trigger"] == "upload"
    assert job["served"] is False
    assert job["layer"] == "semantic"
    assert job["proposed"] > 0
    store = ontology_data_store()
    pending = store.diff(job["version_id"], space_id="s-on")
    assert pending["proposed_only"]
    assert all(row["status"] == "proposed" for row in pending["proposed_only"])
    assert store.approved_items("s-on") == []
    assert Ontology.from_store().objects == {}


def test_connect_triggers_a_draft_job_when_the_flag_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_SEMANTIC_DRAFT", "1")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(tmp_path / "connect.duckdb"))
    path = _lake(tmp_path / "connect.duckdb")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(path))
    register_source(
        source_id="src-1",
        space_id="s-connect",
        connector_id="pg",
        exposed=["orders", "customers"],
        actor="steward",
        token_id="tok",
    )
    fire_auto_onto("src-1", ("orders", "customers"))
    job = auto_onto.latest_job("s-connect")
    assert job is not None
    assert job["trigger"] == "connect"
    assert job["status"] == "proposed"
    assert job["served"] is False
    assert ontology_data_store().approved_items("s-connect") == []


def test_connect_is_a_no_op_when_the_flag_is_off(tmp_path: Path) -> None:
    _lake(tmp_path / "c-off.duckdb")
    register_source(
        source_id="src-off",
        space_id="s-off",
        connector_id="pg",
        exposed=["orders"],
        actor="steward",
        token_id="tok",
    )
    fire_auto_onto("src-off", ("orders",))
    assert auto_onto.latest_job("s-off") is None
    assert ontology_data_store().diff(None, space_id="s-off")["proposed_only"] == []


def test_structural_fallback_with_no_model_drafts_columns_and_synonyms(
    tmp_path: Path,
) -> None:
    path = _lake(tmp_path / "struct.duckdb")
    out = draft_semantic_layer(
        path,
        ["orders", "customers"],
        space_id="s-struct",
        actor="system:semantic-draft",
        client=_Boom(),
        trigger="upload",
    )
    assert out["status"] == "proposed"
    assert out["served"] is False
    assert out["drafted"] == "structural"
    objects = [i for i in out["items"] if i["kind"] == "object"]
    by_name = {i["payload"]["name"]: i["payload"] for i in objects}
    assert "orders" in by_name
    orders = by_name["orders"]
    attrs = {a["name"]: a for a in orders["attributes"]}
    assert "amount" in attrs
    assert attrs["amount"]["description"]
    assert "order_id" in attrs
    assert attrs["order_id"]["synonyms"]
    assert "order id" in attrs["order_id"]["synonyms"]
    assert orders["synonyms"]
    assert orders["instructions"]
    assert any("order_date" in note or "Date column" in note for note in orders["instructions"])
    assert not any("Amount column" in note for note in orders["instructions"])
    measures = [i["payload"] for i in out["items"] if i["kind"] == "measure"]
    assert measures
    assert all("COUNT(" in i["expression"] for i in measures)
    assert not any("SUM(" in i["expression"] for i in measures)
    assert not any(i.get("unit") == "amount" for i in measures)
    assert any(i["kind"] == "link" for i in out["items"])
    assert ontology_data_store().approved_items("s-struct") == []


def test_pii_samples_are_absent_even_when_the_model_quotes_them(tmp_path: Path) -> None:
    path = _lake(tmp_path / "pii.duckdb")
    out = draft_semantic_layer(
        path,
        ["orders", "customers"],
        space_id="s-pii",
        actor="system:semantic-draft",
        client=_Draft(),
        trigger="upload",
    )
    blob = _blob(out["items"])
    assert CANARY_EMAIL not in blob
    assert CANARY_NAME not in blob
    customers = next(i["payload"] for i in out["items"] if i["payload"].get("name") == "customers")
    email = next(a for a in customers["attributes"] if a["name"] == "email")
    assert email["pii"] is True
    assert CANARY_EMAIL not in email["description"]
    orders = next(i["payload"] for i in out["items"] if i["payload"].get("name") == "orders")
    amount = next(a for a in orders["attributes"] if a["name"] == "amount")
    assert "order amount" in amount["description"]
    assert "value" in amount["synonyms"]


def test_drafted_items_are_proposed_and_approval_still_serves(
    tmp_path: Path,
) -> None:
    path = _lake(tmp_path / "gov.duckdb")
    out = draft_semantic_layer(
        path,
        ["orders", "customers"],
        space_id="s-gov",
        actor="system:semantic-draft",
        client=_Boom(),
        trigger="upload",
    )
    store = ontology_data_store()
    assert out["status"] == "proposed"
    assert out["served"] is False
    assert all(i["status"] == "proposed" for i in out["items"])
    assert store.approved_items("s-gov") == []
    assert Ontology.from_store().objects == {}
    n = store.approve_version(out["version_id"], actor="steward")
    assert n == len(out["items"])
    onto = Ontology.from_store()
    assert onto.objects
    assert store.approved_items("s-gov")


class _CountOnly:
    def complete_structured(self, _messages: Any, schema: Any) -> Any:
        return schema.model_validate(
            {
                "objects": [
                    {
                        "table": "orders",
                        "key": ["order_id"],
                        "label": "Order",
                        "description": "one row per order",
                        "synonyms": [],
                        "columns": [],
                        "instructions": [],
                    }
                ],
                "links": [],
                "measures": [
                    {
                        "name": "order_count",
                        "table": "orders",
                        "expression": "COUNT(*)",
                        "description": "number of orders",
                    }
                ],
            }
        )


def test_model_measures_are_not_padded_with_structural_sums(tmp_path: Path) -> None:
    path = tmp_path / "sums.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE orders AS SELECT * FROM (VALUES "
        "(1, 10, 2, 12, 8, 9), "
        "(2, 20, 1, 21, 7, 6) "
        ") v(order_id, amount, qty, total, betrag, montant)"
    )
    con.close()
    out = draft_semantic_layer(
        path,
        ["orders"],
        space_id="s-model-measures",
        actor="system:semantic-draft",
        client=_CountOnly(),
        trigger="upload",
    )
    measures = [i["payload"] for i in out["items"] if i["kind"] == "measure"]
    names = {m["name"] for m in measures}
    exprs = {m["expression"] for m in measures}
    assert names == {"order_count"}
    assert all("COUNT(" in e for e in exprs)
    assert not any("SUM(" in e for e in exprs)
    blob = _blob(out["items"])
    assert "amount_total" not in blob
    assert "qty_total" not in blob
    assert "total_total" not in blob
    assert "betrag_total" not in blob
    assert "montant_total" not in blob
    notes = [
        text
        for item in out["items"]
        if item["kind"] == "object"
        for text in (item["payload"].get("instructions") or [])
    ]
    assert not any("Amount column" in text for text in notes)


def test_jobs_route_lists_the_semantic_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cortex_client.gate import ComplianceDecision
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_SEMANTIC_DRAFT", "1")
    path = _lake(tmp_path / "jobs.duckdb")
    auto_onto.after_landing(
        space_id="s-jobs", warehouse=path, tables=lambda: ["orders"], trigger="upload"
    )

    def allow(*, action: str, **_: Any) -> ComplianceDecision:
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    monkeypatch.setattr("dms_api.routes.ontology.compliance_gate", allow)
    monkeypatch.setattr("dms_api.routes.ontology._require_steward", lambda _s: None)
    get_settings.cache_clear()
    try:
        res = TestClient(create_app()).get("/v1/ontology/data/jobs", params={"space_id": "s-jobs"})
    finally:
        get_settings.cache_clear()
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "proposed"
    assert body["served"] is False
    assert body["layer"] == "semantic"
    assert body["notes"]
    diff = ontology_data_store().diff(body["version_id"], space_id="s-jobs")
    assert diff["proposed_only"]
