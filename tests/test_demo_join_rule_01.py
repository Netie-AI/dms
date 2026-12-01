"""DEMO-JOIN-RULE-01: rule 16 runs on the seeded demo Spaces, with the demo links.

Found on main cf263f08 (A1, rule-16 follow-up of the red-team join list): on
the Ops demo Space, "What is the total warehouse capacity?" with the model SQL
``SUM(l.capacity_kg) FROM locations l JOIN inventory i ON ...`` served 630,000
at ``L2_VALIDATED``. The truth is 450,000: each location is counted once per
stock lot it holds. The derived-table and CTE forms of the same join served
630,000 too. A demo Space set ``space_onto`` to None and
``no_ontology_join_reason`` returned None for it, so no join rule ran there;
``total_guard`` leaves joins to rule 16.

Now a demo Space runs the same ``unverified_join_reason`` over the demo
ontology's links, renamed to the tables the SQL reads and measured on the
lake. A child-to-parent join along a declared link still serves. No Space id
(benches) is unchanged. Asserted on ``POST /v1/chat/ask`` (rules 10/10a).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from fastapi.testclient import TestClient

OPS = "dddddddd-dddd-dddd-dddd-dddddddddddd"
FINANCE = "cccccccc-cccc-cccc-cccc-cccccccccccc"

CAPACITY_Q = "What is the total warehouse capacity?"
CAPACITY_TRUE = "SELECT SUM(capacity_kg) AS total FROM locations"
#: Each one counts a location once per inventory lot at it.
FAN_OUT = {
    "flat": (
        "SELECT SUM(l.capacity_kg) AS total FROM locations l "
        "JOIN inventory i ON i.location_id = l.location_id"
    ),
    "derived_table": (
        "SELECT SUM(x.c) AS total FROM (SELECT l.capacity_kg AS c FROM locations l "
        "JOIN inventory i ON i.location_id = l.location_id) x"
    ),
    "cte": (
        "WITH j AS (SELECT l.capacity_kg FROM locations l "
        "JOIN inventory i ON i.location_id = l.location_id) "
        "SELECT SUM(capacity_kg) AS total FROM j"
    ),
}
STOCK_Q = "Stock kg per location"
#: Child to parent along the declared lot_at_location link: each lot once.
STOCK_BY_NAME = (
    "SELECT l.name, SUM(i.quantity_kg) AS kg FROM inventory i "
    "JOIN locations l ON i.location_id = l.location_id GROUP BY l.name ORDER BY l.name"
)


def _rows(db: Path, sql: str) -> list[dict[str, Any]]:
    con = duckdb.connect(str(db), read_only=True)
    try:
        cur = con.execute(sql)
        cols = [str(c[0]) for c in cur.description or []]
        rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    finally:
        con.close()
    out: list[dict[str, Any]] = json.loads(json.dumps(rows, default=str))
    return out


def _ask(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    asked: str,
    planted: str,
    space_id: str,
) -> tuple[dict[str, Any], Path, list[str]]:
    """POST /v1/chat/ask, judge off. The model SQL is planted; nothing is live."""
    from cortex_client import CortexClient
    from cortex_client.models import LedgerAppendResponse
    from cortex_contract.execution import Manifest, QueryResult
    from dms_api.app import create_app
    from dms_api.settings import Settings, get_settings
    from dms_executor import Executor
    from dms_executor.demo_warehouse import ensure_demo_warehouse
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.manifest import ManifestMinter, SessionAcl
    from dms_executor.reconfirm import _reset_reconfirm

    _reset_reconfirm()
    monkeypatch.setenv("DMS_PIPELINE_FAILURE_JSONL", str(tmp_path / "failures.jsonl"))
    monkeypatch.setenv("DMS_QUALIFIER_AI", "0")
    db = ensure_demo_warehouse(tmp_path / "warehouse.duckdb")
    executed: list[str] = []

    class _Product(CortexClient):
        def compute_insights(self, _question: str, **_kwargs: Any) -> dict[str, Any]:
            return {"query_sql": planted, "plan_source": "ontology_plan"}

        def complete(self, _prompt: str) -> str:
            return asked

        def ask(self, _req: Any) -> Any:
            raise AssertionError("contract ask")

        def submit(self, req: Any) -> QueryResult:
            sql = str((getattr(req, "body", None) or {}).get("sql") or "")
            plan = getattr(req, "plan", None)
            kind = plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", None)
            if kind != "sql":
                return QueryResult(ok=True, status="bound", run_id="run_bind")
            executed.append(sql)
            con = duckdb.connect(str(db), read_only=True)
            try:
                cur = con.execute(sql)
                cols = [str(c[0]) for c in cur.description or []]
                rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
            finally:
                con.close()
            return QueryResult(ok=True, status="ok", run_id="run_dj", output={"rows": rows})

        def ledger_append(self, _req: Any) -> LedgerAppendResponse:
            return LedgerAppendResponse(entry_id="led_dj", hash="hash_dj")

    class _RouteCortex:
        def complete(self, _prompt: str) -> str:
            return asked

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
            json={"question": asked, "session_id": "ses_dj", "space_id": space_id},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    env = response.json()
    assert_envelope_valid(env)
    return env, db, executed


def _no_figure(env: dict[str, Any], wrong: float) -> None:
    assert env["abstained"] is True, (env.get("badge"), env.get("text"))
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    text = str(env.get("text") or "")
    for shown in (f"{wrong:.0f}", f"{wrong:,.0f}", f"{wrong:.1f}"):
        assert shown not in text, text


@pytest.mark.parametrize("space_id", [OPS, FINANCE])
@pytest.mark.parametrize("form", sorted(FAN_OUT))
def test_a_fan_out_join_on_a_demo_space_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, form: str, space_id: str
) -> None:
    sql = FAN_OUT[form]
    env, db, executed = _ask(
        monkeypatch, tmp_path, asked=CAPACITY_Q, planted=sql, space_id=space_id
    )
    wrong = _rows(db, sql)[0]["total"]
    true = _rows(db, CAPACITY_TRUE)[0]["total"]
    # The danger is real on this warehouse.
    assert wrong > true, (wrong, true)
    _no_figure(env, float(wrong))
    assert sql not in executed, executed
    # The generate abstain names its gap in the text: the join rule, not a guess.
    said = str(env.get("abstain_reason") or "") + " " + str(env.get("text") or "")
    assert "unverified_join" in said, said


def test_the_one_table_total_still_serves(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env, db, executed = _ask(
        monkeypatch, tmp_path, asked=CAPACITY_Q, planted=CAPACITY_TRUE, space_id=OPS
    )
    true = _rows(db, CAPACITY_TRUE)
    assert env["abstained"] is False, (env.get("abstain_reason"), env.get("text"))
    assert env["rows"] == true
    assert executed == [CAPACITY_TRUE]
    assert "450000" in str(env.get("text") or "").replace(",", ""), env.get("text")


def test_a_child_to_parent_join_on_a_declared_link_still_serves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env, db, executed = _ask(
        monkeypatch, tmp_path, asked=STOCK_Q, planted=STOCK_BY_NAME, space_id=OPS
    )
    truth = _rows(db, STOCK_BY_NAME)
    assert len(truth) >= 2
    assert env["abstained"] is False, (env.get("abstain_reason"), env.get("text"))
    assert env["rows"] == truth
    assert executed == [STOCK_BY_NAME]
    text = str(env.get("text") or "")
    for row in truth:
        assert str(row["name"]) in text, text


def test_no_space_id_keeps_its_old_behaviour(tmp_path: Path) -> None:
    """Benches with no Space id are not gated here; only seeded demo Spaces changed."""
    from dms_executor.demo_warehouse import ensure_demo_warehouse
    from dms_executor.generative_ask import no_ontology_join_reason

    db = ensure_demo_warehouse(tmp_path / "warehouse.duckdb")
    grants = ["locations", "inventory"]
    sql = FAN_OUT["flat"]
    assert no_ontology_join_reason(sql, space_id=None, warehouse=db, grantable=grants) is None
    why = no_ontology_join_reason(sql, space_id=OPS, warehouse=db, grantable=grants)
    assert why is not None and why.startswith("unverified_join:fan_trap"), why
