"""FORECAST-WORD-COLUMN-01: a forecast word that is the asker's own column word decides nothing.

The regex router refused every question about ``shipments.expected_arrival`` as a
forecast ("history is not a forecast"), because ``expected`` is a forecast word.
Found by the offline v3 proof run: 6 of 100 answerable questions refused with the
correct SQL in hand. Asserted on the POST /v1/chat/ask envelope (rules 10, 10a).
No model: the SQL is planted; a stand-in Cortex runs exactly what DMS submits.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest

OPS_SPACE = "dddddddd-dddd-dddd-dddd-dddddddddddd"  # locations, inventory, shipments
FINANCE_SPACE = "cccccccc-cccc-cccc-cccc-cccccccccccc"  # no shipments

MAY_SQL = (
    "SELECT COUNT(*) AS shipments FROM shipments "
    "WHERE expected_arrival >= DATE '2026-05-01' AND expected_arrival < DATE '2026-06-01'"
)
#: No period in the question: the qualifier check (a separate fix) is not in play.
GDEX_SQL = (
    "SELECT COUNT(*) AS shipments FROM shipments "
    "WHERE carrier = 'GDEX' AND expected_arrival IS NOT NULL"
)


def _lake(path: Path) -> Path:
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE shipments (shipment_id VARCHAR, status VARCHAR, carrier VARCHAR, "
        "expected_arrival DATE, cost_myr DOUBLE)"
    )
    rows = [
        ("SHP-1", "DELIVERED", "DHL", "2026-04-28", 10.0),
        ("SHP-2", "DELIVERED", "DHL", "2026-05-03", 20.0),
        ("SHP-3", "IN_TRANSIT", "GDEX", "2026-05-17", 30.0),
        ("SHP-4", "DELAYED", "GDEX", "2026-05-31", 40.0),
        ("SHP-5", "DELIVERED", "JNT", "2026-06-02", 50.0),
    ]
    con.executemany("INSERT INTO shipments VALUES (?, ?, ?, ?, ?)", rows)
    con.execute("CREATE TABLE locations (location_id VARCHAR, location_name VARCHAR)")
    con.execute("INSERT INTO locations VALUES ('LOC-1', 'Penang Distribution')")
    con.execute("CREATE TABLE inventory (sku VARCHAR, quantity_kg DOUBLE)")
    con.execute("INSERT INTO inventory VALUES ('SKU-1', 5.0)")
    con.execute("CREATE TABLE transactions (txn_id VARCHAR, amount DOUBLE)")
    con.execute("INSERT INTO transactions VALUES ('T-1', 1.0)")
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
            json={"question": question, "session_id": "ses_fwc", "space_id": space_id},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    body = response.json()
    assert_envelope_valid(body)
    return body, submitted


def _predictive(body: dict[str, Any]) -> bool:
    return any("predictive" in str(a) for a in body.get("assumptions") or [])


@pytest.mark.parametrize(
    "question",
    [
        "how many GDEX shipments have an expected arrival date",
        "GDEX shipments expected, how many",
    ],
)
def test_expected_is_the_column_word_and_the_count_is_served(
    question: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Red on main: refused as 'predictive: history is not a forecast'."""
    body, submitted = _ask(
        monkeypatch, tmp_path, question=question, space_id=OPS_SPACE, sql=GDEX_SQL
    )
    assert not _predictive(body), body.get("assumptions")
    assert body["abstained"] is False, body["text"]
    assert body["badge"] != "ABSTAIN"
    assert body["rows"] == [{"shipments": 2}]
    assert "2" in body["text"]
    assert submitted, "the SQL never reached the executor"


@pytest.mark.parametrize(
    "question",
    [
        "what will shipments be next month",  # a hard word: will, next month
        "forecast shipments expected in July 2026",  # forecast decides even beside a column word
        "projected shipments for May 2026",  # projected is no column word here
    ],
)
def test_a_real_forecast_word_still_refuses(
    question: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    body, submitted = _ask(
        monkeypatch, tmp_path, question=question, space_id=OPS_SPACE, sql=MAY_SQL
    )
    assert _predictive(body), body.get("assumptions")
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["rows"] == []
    assert submitted == []


def test_a_column_the_space_is_not_granted_excuses_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``expected_arrival`` is in the file but not in Finance's grant."""
    body, submitted = _ask(
        monkeypatch,
        tmp_path,
        question="expected transaction amount in May 2026",
        space_id=FINANCE_SPACE,
        sql="SELECT SUM(amount) AS amount FROM transactions",
    )
    assert _predictive(body), body.get("assumptions")
    assert body["abstained"] is True
    assert body["rows"] == []
    assert submitted == []


def test_column_words_are_whole_words() -> None:
    from dms_executor.demo_ask import _is_predictive, column_words

    words = column_words(["expected_arrival", "project_id", "Estimated Cost"])
    assert words >= {"expected", "arrival", "project", "estimated", "cost"}
    assert _is_predictive("shipments expected in May 2026", columns=words) is False
    assert _is_predictive("projected spend in May 2026", columns=words) is True
    assert _is_predictive("shipments expected in May 2026") is True  # no columns: old rule
