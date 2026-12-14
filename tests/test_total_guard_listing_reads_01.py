"""TOTAL-GUARD-LISTING-01: a CTE read again in a filter, or listed twice, is served.

TOTAL-GUARD-01 (dms#531) proved single reads by refusing any CTE read twice and
any comma or CROSS join. That refused correct answers the offline v3 proof run
planted (7 of 100): "the top supplier by shipment count" as ``WHERE n = (SELECT
MAX(n) FROM t)``, "most vs cheapest" as ``FROM hi, lo`` over one CTE. Neither
aggregates a repeated row. Now a repeated row (a relation read twice in one FROM
tree, or a join with no ON) may be listed, and refuses the moment it, or anything
reading it, aggregates or windows.

Asserted on the POST /v1/chat/ask envelope (rules 10, 10a). No model: the SQL is
planted; a stand-in Cortex runs exactly what DMS submits.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest

OPS_SPACE = "dddddddd-dddd-dddd-dddd-dddddddddddd"  # locations, inventory, shipments


def _lake(path: Path) -> Path:
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE shipments (shipment_id VARCHAR, supplier_id VARCHAR, carrier VARCHAR, "
        "status VARCHAR, cost_myr DOUBLE, quantity_kg DOUBLE)"
    )
    con.executemany(
        "INSERT INTO shipments VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("S-1", "SUP-1", "DHL", "DELAYED", 10.0, 1.0),
            ("S-2", "SUP-1", "DHL", "DELAYED", 20.0, 2.0),
            ("S-3", "SUP-1", "DHL", "DELIVERED", 30.0, 3.0),
            ("S-4", "SUP-2", "GDEX", "DELAYED", 5.0, 1.0),
            ("S-5", "SUP-2", "GDEX", "DELIVERED", 5.0, 1.0),
            ("S-6", "SUP-3", "JNT", "DELIVERED", 40.0, 2.0),
        ],
    )
    con.execute("CREATE TABLE locations (location_id VARCHAR, location_name VARCHAR)")
    con.execute("INSERT INTO locations VALUES ('LOC-1', 'Penang'), ('LOC-2', 'Johor')")
    con.execute("CREATE TABLE inventory (sku VARCHAR, quantity_kg DOUBLE)")
    con.execute("INSERT INTO inventory VALUES ('K-1', 1.0)")
    con.close()
    return path

def _ask(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, question: str, sql: str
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
            json={"question": question, "session_id": "ses_tgl", "space_id": OPS_SPACE},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    body = response.json()
    assert_envelope_valid(body)
    return body, submitted


def _guard_refusal(body: dict[str, Any]) -> bool:
    return "repeated_input" in str(body.get("text")) + str(body.get("assumptions"))


SERVED = [
    (
        "top supplier by shipment count - what is the total shipping cost for them?",
        "WITH t AS (SELECT supplier_id, COUNT(*) AS n, SUM(cost_myr) AS total FROM shipments "
        "GROUP BY supplier_id) "
        "SELECT supplier_id, total FROM t WHERE n = (SELECT MAX(n) FROM t)",
        [{"supplier_id": "SUP-1", "total": 60.0}],
        "60",
    ),
    (
        "cost per kg by carrier - who is most expensive vs cheapest and the gap",
        "WITH c AS (SELECT carrier, SUM(cost_myr) / SUM(quantity_kg) AS cpk FROM shipments "
        "GROUP BY carrier), "
        "hi AS (SELECT * FROM c ORDER BY cpk DESC LIMIT 1), "
        "lo AS (SELECT * FROM c ORDER BY cpk ASC LIMIT 1) "
        "SELECT hi.carrier AS highest_carrier, hi.cpk AS highest, lo.carrier AS lowest_carrier, "
        "lo.cpk AS lowest, hi.cpk - lo.cpk AS gap FROM hi, lo",
        [
            {
                "highest_carrier": "JNT",
                "highest": 20.0,
                "lowest_carrier": "GDEX",
                "lowest": 5.0,
                "gap": 15.0,
            }
        ],
        "15",
    ),
]


@pytest.mark.parametrize(("question", "sql", "rows", "figure"), SERVED)
def test_a_listing_over_a_reread_cte_is_served(
    question: str,
    sql: str,
    rows: list[dict[str, Any]],
    figure: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Red on main: refused repeated_input:unproven_single_read."""
    body, submitted = _ask(monkeypatch, tmp_path, question=question, sql=sql)
    assert not _guard_refusal(body), body.get("text")
    assert body["abstained"] is False, body["text"]
    assert body["badge"] != "ABSTAIN"
    assert body["rows"] == rows
    assert figure in body["text"], body["text"]
    assert submitted


REFUSED = [
    (  # a self-join of an aggregate, summed: every carrier total counted once per match
        "WITH t AS (SELECT carrier, SUM(cost_myr) AS total FROM shipments GROUP BY carrier) "
        "SELECT SUM(a.total) AS total FROM t a JOIN t b ON a.carrier = b.carrier"
    ),
    (  # a comma join of one CTE with itself, counted: 3 carriers read as 9
        "WITH t AS (SELECT carrier, SUM(cost_myr) AS total FROM shipments GROUP BY carrier) "
        "SELECT COUNT(*) AS total FROM t a, t b"
    ),
    (  # a listing that reads one CTE twice, then summed one level up
        "WITH t AS (SELECT carrier, SUM(cost_myr) AS total FROM shipments GROUP BY carrier), "
        "p AS (SELECT a.total FROM t a, t b) SELECT SUM(total) AS total FROM p"
    ),
]


@pytest.mark.parametrize("sql", REFUSED)
def test_a_repeated_row_that_reaches_an_aggregate_still_refuses(
    sql: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    body, submitted = _ask(
        monkeypatch, tmp_path, question="what is the total shipping cost", sql=sql
    )
    assert _guard_refusal(body), (body.get("text"), body.get("assumptions"))
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["rows"] == []
    assert body["values"] == []
    assert submitted == []


def test_the_proof_alone_refuses_a_repeated_row_under_an_aggregate() -> None:
    """The proof, not only the named rules before it, refuses each shape."""
    import sqlglot
    from dms_executor import total_guard as tg

    for sql in REFUSED:
        with pytest.raises(tg._Unproven):
            tg._prove(sqlglot.parse_one(sql, read="duckdb"))
    for _question, sql, _rows, _figure in SERVED:
        tg._prove(sqlglot.parse_one(sql, read="duckdb"))