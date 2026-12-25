"""ONTO-DRAFT-SPLIT-01: a draft cut off at the model's output cap is drafted in parts.

A2 (FDE hr, 6 tables, 2026-12-02): the ``ontology`` hop stopped at
finish_reason=length after 1604 characters, the JSON did not parse, and the
whole draft refused ``output_invalid``. The cap is OpenVault's. The drafter now
halves the tables and drafts each half, down to one table, so the draft does
not depend on it.

The fake model here imitates a cap: a reply for more than two tables is cut
off mid-string. ``suppliers`` never drafts, even alone, so a part that fails at
one table is dropped and named while the rest is kept. A link across two parts
(orders -> customers or orders -> products, whichever split) is still proposed
and re-measured. After one steward confirm the join answers through
``/v1/chat/ask`` (envelope, rows, text; rule 10 / 10a).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_onto_propose_e2e_01 as e2e
from dms_core.control_plane.onto_data import reset_ontology_data_store
from dms_executor.envelope import assert_envelope_valid
from dms_executor.onto_propose import PART_PROMPT

FILES = {
    "customers.csv": b"customer_id,region\n1,North\n2,South\n",
    "orders.csv": (
        b"order_id,customer_id,product_id,amount\n1,1,10,100\n2,1,11,50\n3,2,10,70\n4,2,11,30\n"
    ),
    "products.csv": b"product_id,product_name\n10,Widget\n11,Gadget\n",
    "suppliers.csv": b"supplier_id,supplier_name\n7,Acme\n8,Globex\n",
}
KEYS = {
    "bronze.customers": "customer_id",
    "bronze.orders": "order_id",
    "bronze.products": "product_id",
    "bronze.suppliers": "supplier_id",
}


@pytest.fixture(autouse=True)
def _reset_store() -> Iterator[None]:
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


def _capped_model(calls: list[dict[str, Any]]) -> Any:
    def fake_ov(_url: str, _headers: dict[str, str], body: dict[str, Any]) -> Any:
        system = str(body["messages"][0]["content"])
        ctx = json.loads(body["messages"][1]["content"])
        names = [t["table"] for t in ctx["tables"]]
        calls.append({"tables": names, "system": system, "context": ctx})
        if len(names) > 2 or "bronze.suppliers" in names:
            return '{"objects":[{"table":"bronze.' + names[0][7:] + '","key":["'  # cut off
        draft: dict[str, Any] = {"objects": [], "links": [], "measures": []}
        for name in names:
            draft["objects"].append({"table": name, "key": [KEYS[name]], "label": name[7:]})
        if "bronze.orders" in names:
            for parent, col in (
                ("bronze.customers", "customer_id"),
                ("bronze.products", "product_id"),
            ):
                draft["links"].append(
                    {
                        "from_table": "bronze.orders",
                        "from_column": col,
                        "to_table": parent,
                        "to_column": col,
                        "label": parent[7:],
                    }
                )
            draft["measures"].append(
                {
                    "name": "revenue",
                    "table": "bronze.orders",
                    "expression": "SUM(amount)",
                    "description": "total revenue, the summed order amount",
                }
            )
        return json.dumps(draft)

    return fake_ov


def test_a_capped_reply_is_drafted_in_parts_and_the_join_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    path = tmp_path / "split.duckdb"
    app, space_id = e2e._app(path, monkeypatch, [], ingest=False)
    client = TestClient(app)
    got = client.post(
        "/v1/studio/ingest-batch",
        data={"space_id": space_id},
        files=[("files", (n, b, "text/csv")) for n, b in FILES.items()],
    )
    assert got.status_code == 200, got.text

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", _capped_model(calls))
    res = client.post("/v1/ontology/data/propose", params={"space_id": space_id})
    assert res.status_code == 200, res.text
    proposal = res.json()
    assert proposal["status"] == "proposed", proposal

    # One call for all four, cut off; then halves, then quarters where needed.
    assert len(calls[0]["tables"]) == 4
    assert all(len(c["tables"]) <= 2 for c in calls[1:])
    assert PART_PROMPT not in calls[0]["system"]
    for part in calls[1:]:
        assert PART_PROMPT in part["system"]
        others = {o["table"] for o in part["context"]["other_tables"]}
        assert others == set(KEYS) - set(part["tables"])  # every other table, by name
        assert all("rows" not in o for o in part["context"]["other_tables"])

    kept = {(i["kind"], i["payload"]["name"]) for i in proposal["items"]}
    assert {("object", t) for t in ("bronze.customers", "bronze.orders", "bronze.products")} <= kept
    assert ("object", "bronze.suppliers") not in kept
    links = {name for kind, name in kept if kind == "link"}
    assert links == {
        "ai:bronze.orders.customer_id->bronze.customers.customer_id",
        "ai:bronze.orders.product_id->bronze.products.product_id",
    }
    assert ("measure", "revenue") in kept
    dropped = {(d["kind"], d["item"], d["reason"]) for d in proposal["dropped"]}
    assert ("table", "bronze.suppliers", "draft_output_invalid") in dropped
    named = {item for kind, item, _r in dropped if kind == "table"}
    assert named == {"bronze.suppliers"}, dropped  # only the cut is named, not the split

    ok = client.post(f"/v1/ontology/data/versions/{proposal['version_id']}/approve")
    assert ok.status_code == 200, ok.text
    env, _ = e2e._ask(app, path, space_id, monkeypatch)
    assert_envelope_valid(env)
    assert env.get("abstained") is not True, env.get("text")
    rows = {str(r["region"]): int(r["revenue"]) for r in env.get("rows") or []}
    assert rows == {"North": 150, "South": 100}
    text = str(env.get("text") or "")
    assert "150" in text and "100" in text, text


def test_one_table_that_never_parses_still_refuses_output_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    path = tmp_path / "one.duckdb"
    app, space_id = e2e._app(path, monkeypatch, [], ingest=False)
    client = TestClient(app)
    got = client.post(
        "/v1/studio/ingest-batch",
        data={"space_id": space_id},
        files=[("files", ("suppliers.csv", FILES["suppliers.csv"], "text/csv"))],
    )
    assert got.status_code == 200, got.text
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", _capped_model(calls))
    res = client.post("/v1/ontology/data/propose", params={"space_id": space_id})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "refused" and body["reason"] == "output_invalid", body
    assert len(calls) == 1  # nothing to split


def test_the_draft_asks_for_an_output_budget_and_fits_in_one_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fake OpenVault that cuts a reply at the budget, as its 1024 default did.

    About 4 characters a token; no ``max_tokens`` in the body means 1024. The
    three-table draft (~6k characters with padded descriptions) does not fit
    in the default and fits in ``DRAFT_MAX_TOKENS``.
    """
    from dms_executor.onto_propose import DRAFT_MAX_TOKENS
    from fastapi.testclient import TestClient

    path = tmp_path / "budget.duckdb"
    app, space_id = e2e._app(path, monkeypatch, [], ingest=False)
    client = TestClient(app)
    files = {n: b for n, b in FILES.items() if n != "suppliers.csv"}
    got = client.post(
        "/v1/studio/ingest-batch",
        data={"space_id": space_id},
        files=[("files", (n, b, "text/csv")) for n, b in files.items()],
    )
    assert got.status_code == 200, got.text
    budgets: list[Any] = []

    def budgeted(_url: str, _headers: dict[str, str], body: dict[str, Any]) -> Any:
        budgets.append(body.get("max_tokens"))
        ctx = json.loads(body["messages"][1]["content"])
        pad = "x" * 2000  # a long description per object, as the live model wrote
        draft = {
            "objects": [
                {"table": t["table"], "key": [KEYS[t["table"]]], "description": pad}
                for t in ctx["tables"]
            ],
            "links": [],
            "measures": [],
        }
        text = json.dumps(draft)
        cap = 4 * int(body.get("max_tokens") or 1024)
        return text if len(text) <= cap else text[:cap]

    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", budgeted)
    res = client.post("/v1/ontology/data/propose", params={"space_id": space_id})
    assert res.status_code == 200, res.text
    proposal = res.json()
    assert proposal["status"] == "proposed", proposal
    assert budgets == [DRAFT_MAX_TOKENS]  # one call, with the budget
    kept = {i["payload"]["name"] for i in proposal["items"] if i["kind"] == "object"}
    assert kept == {"bronze.customers", "bronze.orders", "bronze.products"}


def test_output_budget_is_sent_only_inside_its_block() -> None:
    from ao_vendor.llm.messages import HumanMessage
    from ao_vendor.llm.ov_client import build_request_body
    from dms_core.ov_chat import output_budget
    from dms_executor.onto_propose import OntologyDraft

    msgs = [HumanMessage(content="ping")]
    assert "max_tokens" not in build_request_body(msgs, OntologyDraft)
    with output_budget(8192):
        assert build_request_body(msgs, OntologyDraft)["max_tokens"] == 8192
    with output_budget(10**9):
        assert build_request_body(msgs, OntologyDraft)["max_tokens"] == 32000
    assert "max_tokens" not in build_request_body(msgs, OntologyDraft)
