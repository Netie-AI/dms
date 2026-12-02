"""ONTO-PROPOSE hints: measured link candidates reach the drafting model (lane B).

``DMS_ONTO_PROPOSE_HINTS=1`` adds ``link_candidates`` to the draft context:
pairs #731's ``inclusion_candidates`` measured on the Space's tables (any key
type, here a text code), as counts only. The model still proposes; DMS still
re-measures every link it keeps. Flag off, the wire is the v1 prompt.

Asserted on what leaves DMS (the OpenVault body), on the stored proposal, and
on the answer after a steward confirms it: envelope, rows and rendered text
(rule 10 / 10a).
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

ORDERS = b"order_id,customer_code,amount\n1,C-ADA,100\n2,C-ADA,50\n3,C-BOB,70\n4,C-BOB,30\n"
CUSTOMERS = b"code,region\nC-ADA,North\nC-BOB,South\nC-CY,East\n"

DRAFT: dict[str, Any] = {
    "objects": [
        {"table": "bronze.orders", "key": ["order_id"], "label": "Order"},
        {"table": "bronze.customers", "key": ["code"], "label": "Customer"},
    ],
    "links": [
        {
            "from_table": "bronze.orders",
            "from_column": "customer_code",
            "to_table": "bronze.customers",
            "to_column": "code",
            "label": "placed by",
        }
    ],
    "measures": [
        {
            "name": "revenue",
            "table": "bronze.orders",
            "expression": "SUM(amount)",
            "description": "total revenue, the summed order amount",
        }
    ],
}


@pytest.fixture(autouse=True)
def _reset_store() -> Iterator[None]:
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


def _space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, hints: bool
) -> tuple[Any, Path, str]:
    from fastapi.testclient import TestClient

    path = tmp_path / "hints.duckdb"
    app, space_id = e2e._app(path, monkeypatch, [], ingest=False)
    monkeypatch.delenv("DMS_ONTO_PROPOSE_SAMPLES", raising=False)
    if hints:
        monkeypatch.setenv("DMS_ONTO_PROPOSE_HINTS", "1")
    else:
        monkeypatch.delenv("DMS_ONTO_PROPOSE_HINTS", raising=False)
    got = TestClient(app).post(
        "/v1/studio/ingest-batch",
        data={"space_id": space_id},
        files=[
            ("files", ("orders.csv", ORDERS, "text/csv")),
            ("files", ("customers.csv", CUSTOMERS, "text/csv")),
        ],
    )
    assert got.status_code == 200, got.text
    return app, path, space_id


def _propose(app: Any, space_id: str, monkeypatch: pytest.MonkeyPatch) -> tuple[dict, list]:
    from fastapi.testclient import TestClient

    sent: list[dict[str, Any]] = []

    def fake_ov(_url: str, _headers: dict[str, str], body: dict[str, Any]) -> Any:
        sent.append(body)
        return DRAFT

    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", fake_ov)
    res = TestClient(app).post("/v1/ontology/data/propose", params={"space_id": space_id})
    assert res.status_code == 200, res.text
    return res.json(), sent


def _context(sent: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    assert len(sent) == 1
    msgs = sent[0]["messages"]
    return str(msgs[0]["content"]), json.loads(msgs[1]["content"])


def test_hints_carry_the_measured_text_key_link_and_no_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    app, path, space_id = _space(tmp_path, monkeypatch, hints=True)
    proposal, sent = _propose(app, space_id, monkeypatch)
    system, context = _context(sent)

    assert "link_candidates" in system
    hints = context["link_candidates"]
    hit = [
        h
        for h in hints
        if (h["child"], h["column"], h["parent"], h["parent_column"])
        == ("bronze.orders", "customer_code", "bronze.customers", "code")
    ]
    assert hit and hit[0]["key_type"] == "text", hints
    assert (hit[0]["matched"], hit[0]["total"]) == (2, 2)
    wire = json.dumps(sent)
    for raw in ("C-ADA", "C-BOB", "North", "South"):
        assert raw not in wire, raw  # counts only; samples flag is off

    assert proposal["status"] == "proposed", proposal
    link = next(i for i in proposal["items"] if i["kind"] == "link")
    assert link["payload"]["evidence"]["coverage"] == 1.0  # DMS re-measured it

    ok = TestClient(app).post(f"/v1/ontology/data/versions/{proposal['version_id']}/approve")
    assert ok.status_code == 200, ok.text
    monkeypatch.setattr(
        e2e,
        "JOIN_SQL",
        "SELECT c.region, SUM(o.amount) AS revenue FROM bronze.orders o "
        "JOIN bronze.customers c ON o.customer_code = c.code "
        "GROUP BY c.region ORDER BY c.region",
    )
    env, _ = e2e._ask(app, path, space_id, monkeypatch)
    assert_envelope_valid(env)
    assert env.get("abstained") is not True, env.get("text")
    got = {str(r["region"]): int(r["revenue"]) for r in env.get("rows") or []}
    assert got == {"North": 150, "South": 100}
    text = str(env.get("text") or "")
    assert "150" in text and "100" in text, text


def test_flag_off_sends_the_v1_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.onto_propose import SYSTEM_PROMPT

    app, _path, space_id = _space(tmp_path, monkeypatch, hints=False)
    proposal, sent = _propose(app, space_id, monkeypatch)
    system, context = _context(sent)
    assert system == SYSTEM_PROMPT
    assert "link_candidates" not in context
    assert proposal["status"] == "proposed", proposal
