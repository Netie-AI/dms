"""SDN-BHD-01: "Sdn Bhd" is a company suffix (Berhad), not the Bahraini dinar.

Found by the real-inference proof run 2026-12-04 (U012): "contact person for Malaysia
Supplier 077 Sdn Bhd" ran the right SQL and was refused three times with
"currency_mismatch: ... no BHD conversion is certified", because the ISO token match
was case-insensitive. Most Malaysian company names end in "Sdn Bhd" or "Bhd".

A question that writes the code (BHD, USD) still names a currency, and a currency
the result is not in is still refused. Asserted on the POST /v1/chat/ask envelope
(rules 10, 10a). No model: the SQL is planted; a stand-in Cortex runs what DMS submits.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest

FINANCE_SPACE = "cccccccc-cccc-cccc-cccc-cccccccccccc"  # transactions, suppliers, ...


def _lake(path: Path) -> Path:
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE suppliers (supplier_id VARCHAR, supplier_name VARCHAR, "
        "contact_person VARCHAR, country VARCHAR, lead_time_days INTEGER)"
    )
    con.executemany(
        "INSERT INTO suppliers VALUES (?, ?, ?, ?, ?)",
        [
            ("SUP-077", "Malaysia Supplier 077 Sdn Bhd", "Nurul 77", "Malaysia", 12),
            ("SUP-078", "Penang Freight Bhd", "Lim 78", "Malaysia", 9),
        ],
    )
    con.execute("CREATE TABLE transactions (txn_id VARCHAR, amount_myr DOUBLE)")
    con.execute("INSERT INTO transactions VALUES ('T-1', 10.0)")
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
            json={"question": question, "session_id": "ses_bhd01", "space_id": space_id},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    body = response.json()
    assert_envelope_valid(body)
    return body, submitted


@pytest.mark.parametrize(
    ("question", "sql", "column", "value"),
    [
        (
            "contact person for Malaysia Supplier 077 Sdn Bhd",
            "SELECT contact_person FROM suppliers "
            "WHERE supplier_name = 'Malaysia Supplier 077 Sdn Bhd'",
            "contact_person",
            "Nurul 77",
        ),
        (
            "lead time for Penang Freight Bhd",
            "SELECT lead_time_days FROM suppliers WHERE supplier_name = 'Penang Freight Bhd'",
            "lead_time_days",
            9,
        ),
        (
            "who to call at malaysia supplier 077 sdn bhd",
            "SELECT contact_person FROM suppliers "
            "WHERE supplier_name = 'Malaysia Supplier 077 Sdn Bhd'",
            "contact_person",
            "Nurul 77",
        ),
    ],
)
def test_a_berhad_company_name_is_not_a_currency(
    question: str, sql: str, column: str, value: Any,
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Red on main: refused as currency_mismatch ... no BHD conversion is certified."""
    body, submitted = _ask(
        monkeypatch, tmp_path, question=question, space_id=FINANCE_SPACE, sql=sql
    )
    assert "currency_mismatch" not in str(body.get("assumptions")), body.get("assumptions")
    assert body["abstained"] is False, body["text"]
    assert body["badge"] != "ABSTAIN"
    # A contact person is a named individual, so the name is masked (PII tightening,
    # 2026-12-24). This test is about the currency reading, not about the name.
    if column == "contact_person":
        assert [r[column] for r in body["rows"]] == ["DMSMASK_name_01"]
        assert str(value) not in json.dumps(body, default=str)
    else:
        assert [r[column] for r in body["rows"]] == [value]
        assert str(value) in body["text"], body["text"]
    assert submitted


def test_the_code_written_as_a_code_still_names_the_currency() -> None:
    from dms_executor.sql_currency import asked_currencies

    assert asked_currencies("revenue in BHD") == frozenset({"BHD"})
    assert asked_currencies("revenue in usd") == frozenset({"USD"})
    named = asked_currencies("revenue in USD for Malaysia Supplier 077 Sdn Bhd")
    assert named == frozenset({"USD"})
    assert asked_currencies("Malaysia Supplier 077 Sdn Bhd") == frozenset()
    assert asked_currencies("MALAYSIA SUPPLIER 077 SDN BHD") == frozenset()
    assert asked_currencies("Penang Freight Bhd") == frozenset()


def test_a_named_currency_the_result_is_not_in_is_still_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    body, _ = _ask(
        monkeypatch,
        tmp_path,
        question="total transaction amount in BHD",
        space_id=FINANCE_SPACE,
        sql="SELECT SUM(amount_myr) AS total FROM transactions",
    )
    assert body["abstained"] is True, body["text"]
    assert body["badge"] == "ABSTAIN"
    assert body["values"] == []
