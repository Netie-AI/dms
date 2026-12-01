"""ONTO-PROPOSE-02 on a database landing, not an upload (dms#282, dms#283).

The FDE runs land each company through ``db_connector.ingest_source_database``
(SQLite, as ``scripts/verify/foreign_armed.land_fde`` does), not through Studio
upload. This proves the same public flow serves those Spaces:

land a SQLite database into the Space -> ``POST /v1/ontology/data/propose``
(the model drafts over the Space's granted tables) -> one
``POST /v1/ontology/data/versions/{id}/approve`` by a steward -> ``POST
/v1/chat/ask`` answers a two-table question (strict xfail until F-TBD-74).

Asserted on the envelope, rows and rendered text (rule 10 / 10a). Model and
Cortex are faked in-process, as in ``test_onto_propose_e2e_01``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_onto_propose_e2e_01 as e2e
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor.envelope import assert_envelope_valid


@pytest.fixture(autouse=True)
def _reset_store() -> Iterator[None]:
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


def _sqlite(root: Path) -> str:
    name = "fde_shop.sqlite"
    con = sqlite3.connect(root / name)
    con.executescript(
        """
        CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, region TEXT);
        CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id INTEGER, amount INTEGER);
        INSERT INTO customers VALUES (1, 'North'), (2, 'South');
        INSERT INTO orders VALUES (1, 1, 100), (2, 1, 50), (3, 2, 70), (4, 2, 30);
        """
    )
    con.commit()
    con.close()
    return name


def _draft(orders: str, customers: str) -> dict[str, Any]:
    return {
        "objects": [
            {"table": orders, "key": ["order_id"], "label": "Order", "description": "an order"},
            {"table": customers, "key": ["customer_id"], "label": "Customer"},
        ],
        "links": [
            {
                "from_table": orders,
                "from_column": "customer_id",
                "to_table": customers,
                "to_column": "customer_id",
                "label": "placed by",
            }
        ],
        "measures": [
            {
                "name": "revenue",
                "table": orders,
                "expression": "SUM(amount)",
                "description": "total revenue, the summed order amount",
            }
        ],
    }


def _land_draft_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, Path, str, str, str]:
    from dms_executor import Executor
    from dms_executor.db_connector import SourceConfig, ingest_source_database
    from fastapi.testclient import TestClient

    path = tmp_path / "landed.duckdb"
    seen: list[str] = []
    app, space_id = e2e._app(path, monkeypatch, seen, ingest=False)

    src = tmp_path / "sources"
    src.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(src))
    cfg = SourceConfig(kind="sqlite", host="localhost", user="", password="", database=_sqlite(src))
    ext = ingest_source_database(cfg, path=path, space_id=space_id)
    assert len(ext.pulls) == 2

    granted = Executor(cortex=None, warehouse_path=path).grantable_tables(space_id=space_id)
    orders = next(t for t in granted if t.endswith("orders"))
    customers = next(t for t in granted if t.endswith("customers"))

    monkeypatch.setattr(
        "ao_vendor.llm.ov_client.default_transport", lambda *_a, **_k: _draft(orders, customers)
    )
    client = TestClient(app)
    res = client.post("/v1/ontology/data/propose", params={"space_id": space_id})
    assert res.status_code == 200, res.text
    proposal = res.json()
    assert proposal["status"] == "proposed", proposal
    kinds = sorted(i["kind"] for i in proposal["items"])
    assert kinds == ["link", "measure", "object", "object"], proposal.get("dropped")
    assert "ontology.propose" in seen

    # One call, by the deployment steward identity, confirms the whole draft.
    ok = client.post(f"/v1/ontology/data/versions/{proposal['version_id']}/approve")
    assert ok.status_code == 200, ok.text
    assert ok.json()["approved"] == 4
    assert "ontology.approve_version" in seen
    approved = {i["payload"]["name"] for i in ontology_data_store().approved_items(space_id)}
    assert "revenue" in approved
    return app, path, space_id, orders, customers


def test_a_database_landing_is_drafted_and_confirmed_in_one_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _land_draft_confirm(tmp_path, monkeypatch)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "F-TBD-74: SQL-source tables land as bronze.main_<t> (public_<t> on Postgres); "
        "envelope._sheet_siblings reads the shared schema prefix as one workbook's "
        "sheets and the F32 scope-conflict demote abstains a confirmed join."
    ),
)
def test_the_confirmed_database_space_answers_a_join(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, path, space_id, orders, customers = _land_draft_confirm(tmp_path, monkeypatch)
    monkeypatch.setattr(
        e2e,
        "JOIN_SQL",
        f"SELECT c.region, SUM(o.amount) AS revenue FROM {orders} o "
        f"JOIN {customers} c ON o.customer_id = c.customer_id "
        "GROUP BY c.region ORDER BY c.region",
    )
    env, _posts = e2e._ask(app, path, space_id, monkeypatch)
    assert_envelope_valid(env)
    assert env.get("abstained") is not True, env.get("text")
    got = {str(r["region"]): int(r["revenue"]) for r in env.get("rows") or []}
    assert got == {"North": 150, "South": 100}
    text = str(env.get("text") or "")
    assert "150" in text and "100" in text, text
