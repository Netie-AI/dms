"""E10-RANK-PLACE-01 (F-TBD-137, refs #48): a place in a ranking is not a dropped grouping.

Found by the real-inference proof run 2026-12-04. "Where does Klang Logistics Park rank
on capacity, 1 being the biggest" (U052) was written right by the model (RANK() over
every location, filtered to Klang: rank 5) and refused by E10: "rank on" reads as a
grouped ask, and the answer was one row with no GROUP BY.

E10 now reads the SQL: a ranking window whose value the row carries, with no predicate
on that value and no LIMIT 1, is the ranking with one row picked out by a name. "Top 3"
answered as ``WHERE rn = 1`` or ``LIMIT 1`` still demotes. Asserted on the POST
/v1/chat/ask envelope (rules 10, 10a). No model: the SQL is planted.

Not in this change: "average spend per consignment" (U022) and "by end of 15 June"
(T030). Their SQL carries nothing that tells a unit rate or a cut-off date from a
dropped grouping; that needs the question read by the judge, not a new word rule.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest

#: Grants locations, inventory and shipments.
OPS_SPACE = "dddddddd-dddd-dddd-dddd-dddddddddddd"


def _lake(path: Path) -> Path:
    """Six sites; Klang is fifth by capacity."""
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE locations (location_id VARCHAR, location_name VARCHAR, capacity_kg INTEGER)"
    )
    con.executemany(
        "INSERT INTO locations VALUES (?, ?, ?)",
        [
            ("L1", "Shah Alam Hub", 900),
            ("L2", "Penang Port DC", 800),
            ("L3", "Johor Bahru DC", 700),
            ("L4", "Kuantan Depot", 600),
            ("L5", "Klang Logistics Park", 500),
            ("L6", "Ipoh Store", 400),
        ],
    )
    con.close()
    return path


def _ask(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    question: str,
    space_id: str,
    sql: str,
) -> tuple[dict[str, Any], list[str]]:
    from cortex_client import CortexClient
    from cortex_client.models import LedgerAppendResponse
    from cortex_contract.execution import Manifest, QueryResult
    from dms_api.app import create_app
    from dms_api.settings import Settings, get_settings
    from dms_executor import Executor
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.manifest import ManifestMinter, SessionAcl
    from dms_executor.reconfirm import _reset_reconfirm
    from fastapi.testclient import TestClient

    _reset_reconfirm()
    monkeypatch.setenv("DMS_PIPELINE_FAILURE_JSONL", str(tmp_path / "failures.jsonl"))
    db = _lake(tmp_path / "engine.duckdb")
    monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(db))
    submitted: list[str] = []

    class _Product(CortexClient):
        def compute_insights(self, _question: str, **_kwargs: Any) -> dict[str, Any]:
            return {"query_sql": sql, "plan_source": "ontology_plan"}

        def complete(self, _prompt: str) -> str:
            return "no"

        def submit(self, req: Any) -> QueryResult:
            plan = req.plan if isinstance(req.plan, dict) else {}
            if plan.get("kind") != "sql":
                return QueryResult(ok=True, status="ok", run_id="bind", output={})
            text = str((req.body or {}).get("sql") or "")
            submitted.append(text)
            con = duckdb.connect(str(db), read_only=True)
            try:
                cur = con.execute(text)
                cols = [d[0] for d in cur.description or []]
                rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
            finally:
                con.close()
            return QueryResult(ok=True, status="ok", run_id="run", output={"rows": rows})

        def ledger_append(self, _req: Any) -> LedgerAppendResponse:
            return LedgerAppendResponse(entry_id="led", hash="hash")

        def ask(self, _req: Any) -> Any:
            raise AssertionError("contract ask")

    class _RouteCortex:
        def complete(self, _prompt: str) -> str:
            return "no"

    minter = ManifestMinter()

    def _mint(acl: SessionAcl) -> Manifest:
        return Manifest(
            session_id=acl.session_id,
            org_id=acl.org_id,
            space_id=acl.space_id,
            pool_id=acl.pool_id,
            issuer_key_id="test-kid",
            allowed_paths=list(acl.allowed_paths),
            row_predicates=dict(acl.row_predicates),
            issued_at="2026-07-30T00:00:00+00:00",
            expires_at="2026-07-30T01:00:00+00:00",
            signature="dGVzdHNpZw",
        )

    monkeypatch.setattr(minter, "mint_manifest", _mint)
    monkeypatch.setattr(minter, "fetch_intermediate", lambda: None)
    monkeypatch.setattr(minter, "close", lambda: None)
    monkeypatch.setattr(minter, "invalidate", lambda *_a, **_k: None)
    product = _Product("http://127.0.0.1:9")
    try:
        app = create_app()
        app.state.ask_service = Executor(cortex=product, minter=minter, warehouse_path=db)
        app.state.cortex = _RouteCortex()
        app.dependency_overrides[get_settings] = lambda: Settings(
            _env_file=None,  # type: ignore[call-arg]
            dms_ask_mode="live",
            dms_demo_fallback=False,
        )
        response = TestClient(app).post(
            "/v1/chat/ask",
            json={"question": question, "session_id": "ses_rankplace01", "space_id": space_id},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    body = response.json()
    assert_envelope_valid(body)
    return body, submitted



U052_SQL = (
    "SELECT location_name, capacity_kg, capacity_rank FROM (SELECT location_name, "
    "capacity_kg, RANK() OVER (ORDER BY capacity_kg DESC) AS capacity_rank FROM locations) "
    "WHERE location_name = 'Klang Logistics Park'"
)


def test_one_sites_place_in_the_ranking_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Red on main: E10 demoted it as a dropped grouping (U052)."""
    body, submitted = _ask(
        monkeypatch, tmp_path,
        question="where does Klang Logistics Park rank on capacity, 1 being the biggest",
        space_id=OPS_SPACE, sql=U052_SQL,
    )
    assert submitted, body["text"]
    assert body["abstained"] is False, body["text"]
    assert body["badge"] != "ABSTAIN"
    assert [(r["location_name"], r["capacity_rank"]) for r in body["rows"]] == [
        ("Klang Logistics Park", 5)
    ]
    assert "5" in body["text"], body["text"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT location_name, rn FROM (SELECT location_name, ROW_NUMBER() OVER "
        "(ORDER BY capacity_kg DESC) AS rn FROM locations) WHERE rn = 1",
        "SELECT location_name, RANK() OVER (ORDER BY capacity_kg DESC) AS r "
        "FROM locations ORDER BY r LIMIT 1",
    ],
)
def test_top_three_cut_to_one_row_still_demotes(
    sql: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    body, _ = _ask(
        monkeypatch, tmp_path, question="top 3 locations by capacity",
        space_id=OPS_SPACE, sql=sql,
    )
    assert body["badge"] == "ABSTAIN" or body["abstained"] is True, body
    assert body["values"] == []


def test_the_rule_reads_only_the_sql() -> None:
    from dms_executor.envelope import _should_demote_shape_mismatch

    row = [{"location_name": "Klang Logistics Park", "capacity_kg": 500, "capacity_rank": 5}]
    q = "where does Klang Logistics Park rank on capacity"
    assert _should_demote_shape_mismatch(question=q, sql=U052_SQL, rows=row) is False
    # The rank is computed but not returned: the row is a total, not a place.
    total = (
        "SELECT SUM(capacity_kg) AS total FROM (SELECT capacity_kg, "
        "RANK() OVER (ORDER BY capacity_kg) AS r FROM locations)"
    )
    assert _should_demote_shape_mismatch(question=q, sql=total, rows=[{"total": 1}]) is True
    qualify = (
        "SELECT location_name, RANK() OVER (ORDER BY capacity_kg DESC) AS r "
        "FROM locations QUALIFY r <= 1"
    )
    assert _should_demote_shape_mismatch(
        question="top 3 sites by capacity", sql=qualify, rows=[{"location_name": "x", "r": 1}]
    ) is True
