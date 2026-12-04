"""WALL-CLOCK-01 (F-TBD-133): a figure that depends on today is not served on old data.

Found by the real-inference proof run 2026-12-04 (Cortex lane, the live default). The
planner wrote ``expected_arrival < CURRENT_DATE`` on a lake that ends 2026-07-09 while
the clock read 2026-12-04: "how many J&T shipments are delayed" was served as 1471
under a green badge (140 are DELAYED), "how many shipments are late" as 9005.

The figure is withheld and the badge demoted ("fix, not switch off", step 1). The same
lake answered with literal dates is served, and the same SQL on current data is served.
Asserted on the POST /v1/chat/ask envelope (rules 10, 10a). No model: the SQL is
planted; a stand-in Cortex runs exactly what DMS submits.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

OPS_SPACE = "dddddddd-dddd-dddd-dddd-dddddddddddd"  # locations, inventory, shipments
OLD = (date(2026, 7, 9) - datetime.now(UTC).date()).days  # the proof lake ends 2026-07-09


def _lake(path: Path, shift: int) -> Path:
    """Three J&T shipments. The last arrival (the data's end) is today + ``shift`` days."""
    end = datetime.now(UTC).date() + timedelta(days=shift)
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE shipments (shipment_id VARCHAR, carrier VARCHAR, status VARCHAR, "
        "expected_arrival DATE, actual_arrival DATE)"
    )
    con.executemany(
        "INSERT INTO shipments VALUES (?, ?, ?, ?, ?)",
        [
            ("S-1", "J&T Express", "DELAYED", end - timedelta(days=9), None),
            ("S-2", "J&T Express", "DELIVERED", end - timedelta(days=2), end),
            ("S-3", "J&T Express", "PENDING", end, None),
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
    shift: int,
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
    db = _lake(tmp_path / "engine.duckdb", shift)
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
            json={"question": question, "session_id": "ses_clock01", "space_id": space_id},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    body = response.json()
    assert_envelope_valid(body)
    return body, submitted


CLOCK_SQL = (
    "SELECT COUNT(*) AS delayed_count FROM shipments WHERE carrier ILIKE '%J&T%' "
    "AND (LOWER(status) = 'delayed' OR (actual_arrival IS NOT NULL "
    "AND actual_arrival > expected_arrival) OR (actual_arrival IS NULL "
    "AND expected_arrival < CURRENT_DATE))"
)


def test_a_clock_figure_on_old_data_is_withheld(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Red on main: served 3 under a green badge (the T013 shape)."""
    body, submitted = _ask(
        monkeypatch, tmp_path, question="how many J&T shipments are delayed",
        space_id=OPS_SPACE, sql=CLOCK_SQL, shift=OLD,
    )
    assert submitted
    assert body["abstained"] is True, body["text"]
    assert body["badge"] == "ABSTAIN"
    assert body["values"] == []
    assert "WALL-CLOCK-01" in str(body.get("assumptions")), body.get("assumptions")
    assert "delayed_count=3" not in body["text"]
    assert "the data it reads ends on 09 Jul 2026" in body["text"], body["text"]


def test_the_same_question_with_a_dated_query_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    body, _ = _ask(
        monkeypatch, tmp_path, question="how many J&T shipments are delayed",
        space_id=OPS_SPACE,
        sql="SELECT COUNT(*) AS delayed_count FROM shipments "
        "WHERE carrier = 'J&T Express' AND status = 'DELAYED'",
        shift=OLD,
    )
    assert body["abstained"] is False, body["text"]
    assert body["badge"] != "ABSTAIN"
    assert [r["delayed_count"] for r in body["rows"]] == [1]
    assert "delayed_count=1" in body["text"], body["text"]


def test_a_clock_query_on_current_data_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    body, _ = _ask(
        monkeypatch, tmp_path, question="how many J&T shipments are delayed",
        space_id=OPS_SPACE, sql=CLOCK_SQL, shift=30,
    )
    assert "WALL-CLOCK-01" not in str(body.get("assumptions"))
    assert body["abstained"] is False, body["text"]
    assert [r["delayed_count"] for r in body["rows"]] == [2]


def test_the_rule_reads_sql_and_data_only(tmp_path: Path) -> None:
    from dms_executor.wall_clock import stale_clock

    db = _lake(tmp_path / "unit.duckdb", OLD)
    today = datetime.now(UTC).date()
    assert stale_clock(CLOCK_SQL, db) is not None
    assert stale_clock("SELECT COUNT(*) FROM shipments WHERE expected_arrival < now()", db)
    assert stale_clock(
        "WITH s AS (SELECT * FROM shipments) SELECT COUNT(*) FROM s x "
        "WHERE x.expected_arrival < today()", db
    ) is not None
    # No clock, no lake, or data that reaches today: nothing is claimed.
    dated = "SELECT COUNT(*) FROM shipments WHERE expected_arrival < DATE '2026-07-01'"
    assert stale_clock(dated, db) is None
    assert stale_clock(CLOCK_SQL, None) is None
    assert stale_clock(CLOCK_SQL, db, today=date(2026, 7, 10)) is None
    hit = stale_clock(CLOCK_SQL, db, today=today)
    assert hit is not None and hit.data_end == date(2026, 7, 9)
    # The clock judges expected_arrival; the data's end is read off actual_arrival.
    assert hit.columns == ("shipments.actual_arrival",)


def test_an_expiry_date_alone_says_nothing_about_where_the_data_ends(tmp_path: Path) -> None:
    """"Which items are expired" over an expiry date alone is not withheld.

    An expiry date is a forward date: its maximum is not the data's end. With no
    other date column in the tables read, staleness cannot be shown, so the rule
    is silent (the curated cq_expired_items question on the demo lake).
    """
    from dms_executor.wall_clock import stale_clock

    db = tmp_path / "stock.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE inventory (sku VARCHAR, expiry_date DATE)")
    con.execute("INSERT INTO inventory VALUES ('A', DATE '2020-01-15'), ('B', NULL)")
    con.close()
    expired = "SELECT sku FROM inventory WHERE expiry_date < CURRENT_DATE"
    assert stale_clock(expired, db) is None
    # With a restock date, the stock data has an end: expiring since then is unknown.
    con = duckdb.connect(str(db))
    con.execute("ALTER TABLE inventory ADD COLUMN last_restocked DATE")
    con.execute("UPDATE inventory SET last_restocked = DATE '2026-06-25'")
    con.close()
    hit = stale_clock(expired, db, today=date(2026, 12, 4))
    assert hit is not None and hit.data_end == date(2026, 6, 25)
    assert hit.columns == ("inventory.last_restocked",)
