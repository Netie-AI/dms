"""QUAL-DATE-SPAN-01: a date range, a dated day and GROUP BY 1 honour the asked qualifier.

QUAL-GUARD-01 looked for the month's *name* in the SQL, so the correct filter
``>= '2026-06-01' AND < '2026-07-01'`` read as "June not honoured". "15 June 2026"
read as the whole month, and ``GROUP BY 1`` hid the grouped column. Found by the
offline v3 proof run (8 of 100 refused with the correct SQL). A span in another
month, a different day, or another grouped column still refuses.

Asserted on the POST /v1/chat/ask envelope (rules 10, 10a). No model: the SQL is
planted; a stand-in Cortex runs exactly what DMS submits.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest

# locations, inventory, transactions, suppliers
FINANCE_SPACE = "cccccccc-cccc-cccc-cccc-cccccccccccc"


def _lake(path: Path) -> Path:
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE transactions (txn_id VARCHAR, timestamp TIMESTAMP, amount DOUBLE)"
    )
    con.executemany(
        "INSERT INTO transactions VALUES (?, ?, ?)",
        [
            ("T-1", "2026-05-30 10:00:00", 1.0),
            ("T-2", "2026-06-01 09:00:00", 2.0),
            ("T-3", "2026-06-10 23:00:00", 3.0),
            ("T-4", "2026-06-11 08:00:00", 4.0),
            ("T-5", "2026-06-30 12:00:00", 5.0),
            ("T-6", "2026-07-01 00:00:00", 6.0),
        ],
    )
    con.execute(
        "CREATE TABLE inventory (sku VARCHAR, category VARCHAR, region VARCHAR, quantity_kg DOUBLE)"
    )
    con.executemany(
        "INSERT INTO inventory VALUES (?, ?, ?, ?)",
        [
            ("S-1", "CHEMICALS", "North", 10.0),
            ("S-2", "CHEMICALS", "South", 5.0),
            ("S-3", "FOOD", "North", 7.0),
        ],
    )
    con.execute("CREATE TABLE locations (location_id VARCHAR, location_name VARCHAR)")
    con.execute("INSERT INTO locations VALUES ('LOC-1', 'Penang Distribution')")
    con.execute("CREATE TABLE suppliers (supplier_id VARCHAR, country VARCHAR)")
    con.execute("INSERT INTO suppliers VALUES ('SUP-1', 'Malaysia')")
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
            json={"question": question, "session_id": "ses_qds", "space_id": FINANCE_SPACE},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    body = response.json()
    assert_envelope_valid(body)
    return body, submitted


def _qualifier_refusal(body: dict[str, Any]) -> str | None:
    for note in body.get("assumptions") or []:
        if "unhonored_qualifier" in str(note):
            return str(note)
    return None


SERVED = [
    (
        "how many transactions in June 2026",
        "SELECT COUNT(*) AS n FROM transactions "
        "WHERE timestamp >= TIMESTAMP '2026-06-01' AND timestamp < TIMESTAMP '2026-07-01'",
        [{"n": 4}],
    ),
    (
        "transaction count up to and including 10 June 2026",
        "SELECT COUNT(*) AS n FROM transactions WHERE timestamp < TIMESTAMP '2026-06-11'",
        [{"n": 3}],
    ),
    (
        "total kg by category in inventory, biggest first",
        "SELECT category, SUM(quantity_kg) AS total_kg FROM inventory GROUP BY 1 "
        "ORDER BY total_kg DESC",
        [{"category": "CHEMICALS", "total_kg": 15.0}, {"category": "FOOD", "total_kg": 7.0}],
    ),
]


@pytest.mark.parametrize(("question", "sql", "rows"), SERVED)
def test_the_asked_span_is_honoured_and_the_rows_are_served(
    question: str,
    sql: str,
    rows: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Red on main: refused as unhonored_qualifier (month name / GROUP BY 1)."""
    body, submitted = _ask(monkeypatch, tmp_path, question=question, sql=sql)
    assert _qualifier_refusal(body) is None, body.get("assumptions")
    assert body["abstained"] is False, body["text"]
    assert body["badge"] != "ABSTAIN"
    assert body["rows"] == rows
    for row in rows:
        shown = row.get("n", row.get("total_kg"))
        assert f"{shown:g}" in body["text"], body["text"]
    assert submitted


REFUSED = [
    (
        "how many transactions in June 2026",  # the span is May
        "SELECT COUNT(*) AS n FROM transactions "
        "WHERE timestamp >= TIMESTAMP '2026-05-01' AND timestamp < TIMESTAMP '2026-06-01'",
        "month=june",
    ),
    (
        "how many transactions in June 2026",  # open-ended: starts in June, never ends
        "SELECT COUNT(*) AS n FROM transactions WHERE timestamp >= TIMESTAMP '2026-06-01'",
        "month=june",
    ),
    (
        "transaction count up to and including 10 June 2026",  # a different day
        "SELECT COUNT(*) AS n FROM transactions WHERE timestamp < TIMESTAMP '2026-06-20'",
        "date=2026-06-10",
    ),
    (
        "total kg by category in inventory",  # GROUP BY 1 is region
        "SELECT region, SUM(quantity_kg) AS total_kg FROM inventory GROUP BY 1",
        "group_by=category",
    ),
]


@pytest.mark.parametrize(("question", "sql", "code"), REFUSED)
def test_a_span_that_is_not_the_asked_one_still_refuses(
    question: str, sql: str, code: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    body, submitted = _ask(monkeypatch, tmp_path, question=question, sql=sql)
    note = _qualifier_refusal(body)
    assert note is not None and code in note, body.get("assumptions")
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["rows"] == []
    assert submitted == []


def test_a_dated_day_is_one_day_not_the_month() -> None:
    from cortex_client.qualifiers import extract_qualifiers

    assert ("time_filter", "date=2026-06-15") in extract_qualifiers("alerts by end of 15 June 2026")
    assert ("time_filter", "date=2026-06-15") in extract_qualifiers("alerts by June 15, 2026")
    assert ("time_filter", "month=june") not in extract_qualifiers("alerts by end of 15 June 2026")
    assert ("time_filter", "month=june") in extract_qualifiers("alerts in June 2026")
