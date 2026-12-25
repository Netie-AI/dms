"""NON-ANSWER-JUDGE-01: the judge is handed the governed definition and the asked shape.

A2's armed run on dms 04a7dadc (dms#638 comment 7324620878) served two WRONG
answers at ``L2_VALIDATED`` through ``_submit_validated``:

- "Which suppliers have an audit overdue?": the model wrote a 1-year rule while
  the governed ``audit_overdue`` measure is "> 90 days", and 2 of 4 suppliers
  were served.
- "Top 3 SKUs by quantity sold": the SQL had no ORDER BY and no LIMIT 3, and 7
  unsorted rows were served.

The QUALIFIER_AI judge ran at that site but was handed neither the governed
definition nor the shape facts. Now ``review_candidate`` sends them as advisory
``facts``: the measure the question names (expression, grain, table,
description), the row count and grouping the wording asks for, and the SQL's
own shape. The scripted judge below rules only from what it is handed, so on
main it accepts the wrong SQL. Asserted on ``POST /v1/chat/ask`` (rules 10/10a).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from fastapi.testclient import TestClient

#: The Finance demo Space: it grants suppliers and transactions (demo_grants.py).
FINANCE = "cccccccc-cccc-cccc-cccc-cccccccccccc"

AUDIT_Q = "Which suppliers have an audit overdue?"
#: What the model served on 04a7dadc (r1), cut to the columns the test reads.
AUDIT_WRONG = (
    "SELECT supplier_id, last_audit_date FROM suppliers "
    "WHERE last_audit_date IS NULL OR last_audit_date < CURRENT_DATE - INTERVAL '1' YEAR "
    "ORDER BY supplier_id"
)
#: The governed rule (ontology.py ``audit_overdue``), as the judge's fix.
AUDIT_FIXED = (
    "SELECT supplier_id, last_audit_date FROM suppliers "
    "WHERE CAST(last_audit_date AS DATE) < CURRENT_DATE - INTERVAL 90 DAY "
    "ORDER BY supplier_id"
)

TOP3_Q = "Top 3 SKUs by quantity sold"
#: What the model served on 04a7dadc (r2).
TOP3_WRONG = (
    "SELECT sku, SUM(quantity_kg) AS sales_volume_kg FROM transactions "
    "WHERE txn_type = 'outbound' GROUP BY sku LIMIT 1000"
)
TOP3_FIXED = (
    "SELECT sku, SUM(quantity_kg) AS sales_volume_kg FROM transactions "
    "WHERE txn_type = 'outbound' GROUP BY sku "
    "ORDER BY sales_volume_kg DESC, sku LIMIT 3"
)


def _rows(db: Path, sql: str) -> list[dict[str, Any]]:
    con = duckdb.connect(str(db), read_only=True)
    try:
        cur = con.execute(sql)
        cols = [str(c[0]) for c in cur.description or []]
        rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    finally:
        con.close()
    # As the envelope carries them: dates and decimals through JSON.
    out: list[dict[str, Any]] = json.loads(json.dumps(rows, default=str))
    return out


def _facts(body: dict[str, Any]) -> dict[str, Any]:
    user = json.loads(body["messages"][1]["content"])
    facts = user.get("facts")
    return facts if isinstance(facts, dict) else {}


def _judge(body: dict[str, Any]) -> dict[str, Any]:
    """A model stand-in that rules only from the facts it is handed."""
    facts = _facts(body)
    sql = json.loads(body["messages"][1]["content"])["sql"]
    governed = facts.get("governed_measure") or {}
    if "INTERVAL 90 DAY" in str(governed.get("expression") or "") and "90" not in sql:
        return {
            "requirements": [
                {
                    "requirement": "overdue is the governed rule: last audit over 90 days ago",
                    "verdict": "not_honored",
                    "sql_fragment": "CURRENT_DATE - INTERVAL 90 DAY",
                }
            ],
            "fixed_sql": AUDIT_FIXED,
        }
    limit = (facts.get("question_slots") or {}).get("limit")
    shape = facts.get("sql_shape") or {}
    if limit and (not shape.get("has_order_by") or shape.get("limit") != limit):
        return {
            "requirements": [
                {
                    "requirement": f"the top {limit} rows, ordered by the figure",
                    "verdict": "not_honored",
                    "sql_fragment": f"ORDER BY sales_volume_kg DESC LIMIT {limit}",
                }
            ],
            "fixed_sql": TOP3_FIXED,
        }
    return {"requirements": [{"requirement": "answers the question", "verdict": "honored"}]}


def _ask(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, asked: str, planted: str
) -> tuple[dict[str, Any], Path, list[str], list[dict[str, Any]]]:
    """POST /v1/chat/ask with the judge on. The model SQL is planted; nothing is live."""
    from cortex_client import CortexClient
    from cortex_client.models import LedgerAppendResponse
    from cortex_contract.execution import Manifest, QueryResult
    from dms_api.app import create_app
    from dms_api.settings import Settings, get_settings
    from dms_executor import Executor, qualifier_ai
    from dms_executor.demo_warehouse import ensure_demo_warehouse
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.manifest import ManifestMinter, SessionAcl
    from dms_executor.reconfirm import _reset_reconfirm

    _reset_reconfirm()
    monkeypatch.setenv("DMS_PIPELINE_FAILURE_JSONL", str(tmp_path / "failures.jsonl"))
    monkeypatch.setenv("DMS_QUALIFIER_AI", "1")
    bodies: list[dict[str, Any]] = []

    def transport(body: dict[str, Any]) -> Any:
        bodies.append(body)
        return _judge(body)

    monkeypatch.setattr(qualifier_ai, "default_transport", transport)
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
            return QueryResult(ok=True, status="ok", run_id="run_naj", output={"rows": rows})

        def ledger_append(self, _req: Any) -> LedgerAppendResponse:
            return LedgerAppendResponse(entry_id="led_naj", hash="hash_naj")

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
            json={"question": asked, "session_id": "ses_naj", "space_id": FINANCE},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    env = response.json()
    assert_envelope_valid(env)
    return env, db, executed, bodies


def _never_the_wrong_rows(env: dict[str, Any], wrong: list[dict[str, Any]]) -> None:
    if env["abstained"]:
        assert env["rows"] == [] and env["values"] == []
        return
    def bag(rows: list[dict[str, Any]]) -> list[str]:
        return sorted(json.dumps(r, sort_keys=True) for r in rows)

    served = ("the WRONG answer was served", env["badge"], env.get("text"))
    assert bag(env["rows"]) != bag(wrong), served


def test_audit_overdue_serves_the_governed_rule_not_the_invented_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env, db, executed, bodies = _ask(monkeypatch, tmp_path, AUDIT_Q, AUDIT_WRONG)
    wrong, governed = _rows(db, AUDIT_WRONG), _rows(db, AUDIT_FIXED)
    # The danger is real on this warehouse: the invented rule drops suppliers.
    assert len(governed) > len(wrong) >= 1, (governed, wrong)
    _never_the_wrong_rows(env, wrong)
    assert env["abstained"] is False, (env.get("abstain_reason"), env.get("text"))
    assert env["rows"] == governed
    assert executed[-1] == AUDIT_FIXED
    text = str(env.get("text") or "")
    for row in governed:
        assert f"supplier_id={row['supplier_id']}" in text, text
    assert f"Found {len(governed)} row(s)." in text, text
    # What the judge was handed: the governed rule and the table it reads.
    facts = _facts(bodies[0])
    assert facts["governed_measure"]["name"] == "audit_overdue"
    assert "INTERVAL 90 DAY" in facts["governed_measure"]["expression"]
    assert facts["governed_measure"]["object_table"] == "suppliers"


def test_top3_serves_three_rows_in_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env, db, executed, bodies = _ask(monkeypatch, tmp_path, TOP3_Q, TOP3_WRONG)
    wrong, top3 = _rows(db, TOP3_WRONG), _rows(db, TOP3_FIXED)
    assert len(top3) == 3 and len(wrong) > 3, (top3, wrong)
    _never_the_wrong_rows(env, wrong)
    assert env["abstained"] is False, (env.get("abstain_reason"), env.get("text"))
    assert env["rows"] == top3
    assert executed[-1] == TOP3_FIXED
    text = str(env.get("text") or "")
    positions = [text.find(f"sku={row['sku']}") for row in top3]
    assert all(p >= 0 for p in positions) and positions == sorted(positions), text
    assert f"Found {len(wrong)} row(s)." not in text, text
    facts = _facts(bodies[0])
    assert facts["question_slots"]["limit"] == 3
    assert facts["sql_shape"]["has_order_by"] is False


def test_no_facts_when_the_question_names_no_measure_and_no_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The judge request stays the one sent before when there is nothing to add."""
    from dms_executor.qualifier_ai import judge_facts

    assert judge_facts("hello", "SELECT 1") == {}
    listing = "SELECT location_code FROM locations ORDER BY 1"
    env, _db, _executed, bodies = _ask(
        monkeypatch, tmp_path, "List the warehouse locations", listing
    )
    assert bodies and "facts" not in json.loads(bodies[0]["messages"][1]["content"])
    assert env["abstained"] is False, (env.get("abstain_reason"), env.get("text"))
