"""ONTO-JOURNEY-01: a fresh database to a first governed answer, no hand edits.

North star (2026-12-02): connect -> auto-draft -> steward confirm -> first
answer on a fresh database. On main the journey that reaches chat is the SQL
source route (connect-v2 ``live`` is not read by ``/v1/chat/ask`` yet, and its
``extract`` mode is lane C's to build). Every step here is a public route:

1. ``POST /v1/studio/sources/sql`` lands a SQLite database into a new Space.
   With ``DMS_AUTO_ONTO=1`` the receipt carries a draft job (ONTO-AUTODRAFT-01).
2. ``GET /v1/ontology/data/jobs`` shows the job ``proposed`` with a version.
3. One ``POST /v1/ontology/data/versions/{id}/approve`` by the steward.
4. ``POST /v1/chat/ask`` answers a two-table question.

The job runs inline (``set_runner``) and the durable-store check is stubbed
true, as in ``test_onto_autodraft_01``. Asserted on the envelope, the rows and
the rendered text (rule 10 / 10a), and the ask before the confirm abstains.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_onto_propose_e2e_01 as e2e
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor import auto_onto
from dms_executor.envelope import assert_envelope_valid

ORDERS, CUSTOMERS = "bronze.main_orders", "bronze.main_customers"
DRAFT: dict[str, Any] = {
    "objects": [
        {"table": ORDERS, "key": ["order_id"], "label": "Order"},
        {"table": CUSTOMERS, "key": ["customer_id"], "label": "Customer"},
    ],
    "links": [
        {
            "from_table": ORDERS,
            "from_column": "customer_id",
            "to_table": CUSTOMERS,
            "to_column": "customer_id",
            "label": "placed by",
        }
    ],
    "measures": [
        {
            "name": "revenue",
            "table": ORDERS,
            "expression": "SUM(amount)",
            "description": "total revenue, the summed order amount",
        }
    ],
}


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    reset_ontology_data_store()
    auto_onto.clear_jobs()
    auto_onto.set_runner(lambda work: work())
    auto_onto.set_durable_check(lambda: True)
    yield
    auto_onto.set_runner(None)
    auto_onto.set_durable_check(None)
    auto_onto.clear_jobs()
    reset_ontology_data_store()


def _database(root: Path) -> str:
    name = "fresh_shop.sqlite"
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


def test_a_fresh_database_reaches_a_first_answer_with_one_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    path = tmp_path / "journey.duckdb"
    seen: list[str] = []
    app, space_id = e2e._app(path, monkeypatch, seen, ingest=False)
    monkeypatch.setenv("DMS_AUTO_ONTO", "1")
    src = tmp_path / "sources"
    src.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(src))
    sent: list[dict[str, Any]] = []

    def fake_ov(_url: str, _headers: dict[str, str], body: dict[str, Any]) -> Any:
        sent.append(body)
        return DRAFT

    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", fake_ov)
    client = TestClient(app)

    # 1. Connect: land the database into the Space; the draft job is queued.
    landed = client.post(
        "/v1/studio/sources/sql",
        json={
            "kind": "sqlite",
            "host": "localhost",
            "database": _database(src),
            "user": "",
            "password": "",
            "space_id": space_id,
        },
    )
    assert landed.status_code == 200, landed.text
    receipt = landed.json()
    assert sorted(t["bronze_table"] for t in receipt["tables"]) == [CUSTOMERS, ORDERS]
    # The source declares no foreign key, so the derived ontology has no link:
    # the join below is served only once the drafted link is confirmed.
    assert receipt["links"]["links"] == []
    job = receipt["auto_onto"]
    assert job["trigger"] == "sql_source"
    assert len(sent) == 1  # the model drafted once, from the landed tables

    # 2. The steward sees the draft: proposed, nothing served.
    got = client.get("/v1/ontology/data/jobs", params={"space_id": space_id})
    assert got.status_code == 200, got.text
    status = got.json()
    assert status["status"] == "proposed", status
    assert status["served"] is False
    version_id = status["version_id"]
    assert ontology_data_store().approved_items(space_id) == []

    join_sql = (
        f"SELECT c.region, SUM(o.amount) AS revenue FROM {ORDERS} o "
        f"JOIN {CUSTOMERS} c ON o.customer_id = c.customer_id "
        "GROUP BY c.region ORDER BY c.region"
    )
    monkeypatch.setattr(e2e, "JOIN_SQL", join_sql)
    before, _ = e2e._ask(app, path, space_id, monkeypatch)
    assert_envelope_valid(before)
    assert before.get("abstained") is True
    assert not before.get("rows")

    # 3. One confirm.
    ok = client.post(f"/v1/ontology/data/versions/{version_id}/approve")
    assert ok.status_code == 200, ok.text
    assert ok.json()["approved"] == 8  # 4 items + 4 grain aliases (F-TBD-79)

    # 4. First answer.
    env, _ = e2e._ask(app, path, space_id, monkeypatch)
    assert_envelope_valid(env)
    assert env.get("abstained") is not True, env.get("text")
    got_rows = {str(r["region"]): int(r["revenue"]) for r in env.get("rows") or []}
    assert got_rows == {"North": 150, "South": 100}
    text = str(env.get("text") or "")
    assert "150" in text and "100" in text, text
    for action in ("studio.sql_source", "ontology.approve_version"):
        assert action in seen, seen
