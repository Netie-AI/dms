"""F-TBD-79 (#541), A2 rt11: a plan that groups by ``product`` finds ``bronze.products``.

The drafter stores each object under the landed table name, so a semantic
plan naming the thing the way a question does (``product``) was
``unknown_object``. The drafter now also proposes ``grain`` items: the
object's label, its bare stem (the ``main_`` / ``public_`` landing prefix
off) and the stem's singular. The steward confirms them with the draft. A
name two objects would claim is dropped and named, never resolved.

The test asserts the stored items, then compiles ``revenue by product`` on
the confirmed ontology and checks the rows it returns (rule 10).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import duckdb
import pytest
import test_onto_propose_e2e_01 as e2e
from dms_core.control_plane.onto_data import reset_ontology_data_store, use_ask_space
from dms_executor.onto_propose import (
    DraftObject,
    OntologyDraft,
    _alias_items,
)
from dms_executor.ontology import Ontology

FILES = {
    "products.csv": b"product_id,product_name\n10,Widget\n11,Gadget\n",
    "orders.csv": b"order_id,product_id,amount\n1,10,100\n2,11,50\n3,10,70\n",
}
DRAFT = {
    "objects": [
        {"table": "bronze.products", "key": ["product_id"], "label": "Product"},
        {"table": "bronze.orders", "key": ["order_id"], "label": "Sales order"},
    ],
    "links": [
        {
            "from_table": "bronze.orders",
            "from_column": "product_id",
            "to_table": "bronze.products",
            "to_column": "product_id",
            "label": "product",
        }
    ],
    "measures": [
        {
            "name": "revenue",
            "table": "bronze.orders",
            "expression": "SUM(amount)",
            "description": "order revenue",
        }
    ],
}


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


def test_a_confirmed_draft_groups_by_the_name_a_question_uses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    path = tmp_path / "alias.duckdb"
    app, space_id = e2e._app(path, monkeypatch, [], ingest=False)
    client = TestClient(app)
    got = client.post(
        "/v1/studio/ingest-batch",
        data={"space_id": space_id},
        files=[("files", (n, b, "text/csv")) for n, b in FILES.items()],
    )
    assert got.status_code == 200, got.text
    monkeypatch.setattr(
        "ao_vendor.llm.ov_client.default_transport", lambda *_a: json.dumps(DRAFT)
    )
    res = client.post("/v1/ontology/data/propose", params={"space_id": space_id})
    assert res.status_code == 200, res.text
    proposal = res.json()
    assert proposal["status"] == "proposed", proposal

    grains = {
        i["payload"]["name"]: i["payload"]["object"]
        for i in proposal["items"]
        if i["kind"] == "grain"
    }
    assert grains == {
        "product": "bronze.products",
        "products": "bronze.products",
        "sales_order": "bronze.orders",
        "orders": "bronze.orders",
        "order": "bronze.orders",
    }

    # Before the steward confirms, nothing resolves.
    with use_ask_space(space_id):
        assert "product" not in Ontology.from_store().grain_aliases

    ok = client.post(f"/v1/ontology/data/versions/{proposal['version_id']}/approve")
    assert ok.status_code == 200, ok.text
    with use_ask_space(space_id):
        onto = Ontology.from_store()
    assert onto.resolve_object("product") == "bronze.products"
    con = duckdb.connect(str(path), read_only=True)
    try:
        assert onto.verify(con) == []
        compiled = onto.compile("revenue", group_by=[("product", "product_name")])
        sql = getattr(compiled, "sql", compiled)
        assert isinstance(sql, str), compiled
        rows = {str(r[0]): int(r[1]) for r in con.execute(sql).fetchall()}
    finally:
        con.close()
    assert rows == {"Widget": 170, "Gadget": 50}


def test_a_name_two_objects_claim_is_dropped_and_named() -> None:
    draft = OntologyDraft(
        objects=[
            DraftObject(table="bronze.main_order", key=["id"], label=""),
            DraftObject(table="bronze.main_orders", key=["id"], label=""),
        ]
    )
    objects = {"bronze.main_order": ["id"], "bronze.main_orders": ["id"]}
    items, dropped = _alias_items(draft, objects)
    named = {i["payload"]["name"]: i["payload"]["object"] for i in items}
    assert named == {"orders": "bronze.main_orders"}  # the landing prefix is off
    assert dropped == [{"kind": "grain", "item": "order", "reason": "ambiguous_alias"}]
