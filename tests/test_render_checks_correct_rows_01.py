"""E4-LABEL-01 / E10-PIVOT-01 / E10-NAMED-AGENT-01: the render checks serve correct rows.

Found by the offline v3 proof run (5 of 100 refused with the correct SQL):

- E4 read the ``100.0`` in an unaliased column name (``(100.0 * count_star() ...)``),
  which the listing prints as its label, as a stated figure, and withheld the answer.
- E10 called one row of conditional aggregates ("June vs May": a FILTER per month)
  an ungrouped scalar answering a breakdown.
- E10 read "sites managed by Siti Nurhaliza" as a grouping ("by ...").

A plain total for a breakdown ask still demotes, and a figure the result does not
hold is still withheld. Asserted on the POST /v1/chat/ask envelope (rules 10, 10a).
No model: the SQL is planted; a stand-in Cortex runs exactly what DMS submits.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest

OPS_SPACE = "dddddddd-dddd-dddd-dddd-dddddddddddd"  # locations, inventory, shipments
FINANCE_SPACE = "cccccccc-cccc-cccc-cccc-cccccccccccc"  # transactions, suppliers, ...


def _lake(path: Path) -> Path:
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE shipments (shipment_id VARCHAR, status VARCHAR)")
    con.executemany(
        "INSERT INTO shipments VALUES (?, ?)",
        [("S-1", "DELAYED"), ("S-2", "DELIVERED"), ("S-3", "DELIVERED"), ("S-4", "DELIVERED")],
    )
    con.execute(
        "CREATE TABLE transactions (txn_id VARCHAR, location_id VARCHAR, timestamp TIMESTAMP)"
    )
    con.executemany(
        "INSERT INTO transactions VALUES (?, ?, ?)",
        [
            ("T-1", "LOC-1", "2026-05-03 10:00:00"),
            ("T-2", "LOC-1", "2026-06-04 10:00:00"),
            ("T-3", "LOC-2", "2026-06-05 10:00:00"),
            ("T-4", "LOC-1", "2026-06-06 10:00:00"),
        ],
    )
    con.execute(
        "CREATE TABLE locations (location_id VARCHAR, location_name VARCHAR, manager_name VARCHAR)"
    )
    con.executemany(
        "INSERT INTO locations VALUES (?, ?, ?)",
        [("LOC-1", "Penang", "Siti Nurhaliza"), ("LOC-2", "Johor", "Ahmad Ali")],
    )
    con.execute("CREATE TABLE inventory (sku VARCHAR, category VARCHAR, quantity_kg DOUBLE)")
    con.execute("INSERT INTO inventory VALUES ('K-1', 'FOOD', 2.5), ('K-2', 'CHEMICALS', 4.0)")
    con.execute("CREATE TABLE suppliers (supplier_id VARCHAR, country VARCHAR)")
    con.execute("INSERT INTO suppliers VALUES ('SUP-1', 'Malaysia')")
    con.close()
    return path


def _ask(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, question: str, space_id: str, sql: str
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
            json={"question": question, "session_id": "ses_e4e10", "space_id": space_id},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    body = response.json()
    assert_envelope_valid(body)
    return body, submitted




def _render_refusal(body: dict[str, Any]) -> str | None:
    for note in body.get("assumptions") or []:
        if "(E4)" in str(note) or "(E10/FF-01)" in str(note):
            return str(note)
    return None


SERVED = [
    (
        "what % of all shipments are DELAYED?",
        OPS_SPACE,
        "SELECT 100.0 * COUNT(*) FILTER (WHERE status = 'DELAYED') / COUNT(*) FROM shipments",
        25.0,
    ),
    (
        "how many transactions happened at sites managed by Siti Nurhaliza",
        FINANCE_SPACE,
        "SELECT COUNT(*) AS n FROM transactions t JOIN locations l "
        "ON t.location_id = l.location_id "
        "WHERE l.manager_name = 'Siti Nurhaliza'",
        3,
    ),
    (
        "transactions in june vs may 2026, which month more and by how many",
        FINANCE_SPACE,
        "SELECT COUNT(*) FILTER (WHERE timestamp >= TIMESTAMP '2026-05-01' "
        "AND timestamp < TIMESTAMP '2026-06-01') AS may, "
        "COUNT(*) FILTER (WHERE timestamp >= TIMESTAMP '2026-06-01' "
        "AND timestamp < TIMESTAMP '2026-07-01') AS june FROM transactions",
        3,
    ),
]


@pytest.mark.parametrize(("question", "space_id", "sql", "figure"), SERVED)
def test_a_correct_row_is_served_with_its_figure(
    question: str,
    space_id: str,
    sql: str,
    figure: float,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Red on main: withheld by E4 (column-name digits) or E10 (pivot / named agent)."""
    body, submitted = _ask(monkeypatch, tmp_path, question=question, space_id=space_id, sql=sql)
    assert _render_refusal(body) is None, body.get("assumptions")
    assert body["abstained"] is False, body["text"]
    assert body["badge"] != "ABSTAIN"
    assert len(body["rows"]) == 1
    assert figure in [v for v in body["rows"][0].values() if isinstance(v, (int, float))]
    assert f"{figure:g}" in body["text"], body["text"]
    assert submitted


def test_a_plain_total_for_a_breakdown_ask_still_demotes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    body, _ = _ask(
        monkeypatch,
        tmp_path,
        question="total inventory kg for each category",
        space_id=FINANCE_SPACE,
        sql="SELECT SUM(quantity_kg) AS total_kg FROM inventory",
    )
    assert "(E10/FF-01)" in str(body.get("assumptions")), body.get("assumptions")
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["values"] == []


def test_a_figure_the_result_does_not_hold_is_still_an_orphan() -> None:
    from dms_executor.envelope import orphan_money_figures

    col = "(100.0 * count_star() FILTER (WHERE (status = 'DELAYED')))"
    listing = f"Found 1 row(s).\n  - {col}=25"
    rows = [{col: 25.0}]
    assert orphan_money_figures(listing, [{"value": 25.0}], rows) == []
    assert orphan_money_figures(listing + " up 12.5", [{"value": 25.0}], rows) == [12.5]
    # Without the rows the label is still read: callers that hold no result keep the old rule.
    assert orphan_money_figures(listing, [{"value": 25.0}]) == [100.0]


def test_a_lower_case_by_is_still_a_grouping() -> None:
    from dms_executor.envelope import _requests_multiple_rows

    assert _requests_multiple_rows("orders shipped by carrier") is True
    assert _requests_multiple_rows("total sales by region") is True
    assert _requests_multiple_rows("transactions at sites managed by Siti Nurhaliza") is False


def test_which_x_at_which_y_and_for_every_are_multi_row_asks() -> None:
    """Live 2026-12-17: E12 treated a per-product list as a one-total ask."""
    from dms_executor.envelope import _requests_multiple_rows, _requests_single_total

    stockout = (
        "Which products at which branches are below the reorder level, "
        "and how many units short are we? Biggest shortfall first."
    )
    every_product = (
        "For every product, do the last four weeks of till sales match the stock "
        "we counted on the shelves?"
    )
    assert _requests_multiple_rows(stockout) is True
    assert _requests_single_total(stockout) is False
    assert _requests_multiple_rows(every_product) is True
    assert _requests_single_total(every_product) is False
    # Bare "every" is not a per-item ask. CERTIFIED-RECHECK-01 R9 uses this
    # wording for a one-number total; E12 must not demote it.
    contract_total = (
        "Across every supplier lot, what does the stock cost us in total?"
    )
    assert _requests_multiple_rows(contract_total) is False
    assert _requests_single_total(contract_total) is True
    assert _requests_single_total("How many units short are we?") is True
    assert _requests_single_total("What is total inventory quantity?") is True
    assert _requests_multiple_rows("How many units short are we?") is False
