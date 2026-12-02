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

Rule 16 also reads two derived-table shapes Cortex compiles, so they are not
lost to the demo gate: a whole table (``SELECT *[, per-row extra] FROM t``)
and a dimension grouped on exactly its join key. Their twins refuse: grouped
on another key, a filter inside, a join inside, and ``SELECT DISTINCT``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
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
TOP3_Q = "Top 3 SKUs by quantity sold"
#: Cortex's compile for it in A2's run e0d9df22: a whole-table derived fact and
#: a product dimension grouped on its join key. Rule 16 refused it before.
TOP3_COMPILE = (
    'SELECT d0."sku" AS "product_sku", ROUND(SUM(CASE WHEN f.txn_type IN '
    "('OUT', 'outbound') THEN f.quantity_kg ELSE 0 END), 2) AS \"outbound_kg\"\n"
    "FROM (SELECT *, CAST(ts AS DATE) AS day FROM transactions) f\n"
    "LEFT JOIN (SELECT sku, ANY_VALUE(category) AS category FROM inventory GROUP BY sku) d0 "
    'ON f."sku" = d0."sku"\n'
    'GROUP BY d0."sku"\nORDER BY "outbound_kg" DESC\nLIMIT 3'
)
CATEGORY_Q = "Quantity kg moved per category"
_PER_CATEGORY = (
    "SELECT d.category, SUM(t.quantity_kg) AS kg FROM transactions t JOIN ({dim}) d "
    "ON t.sku = d.sku GROUP BY d.category ORDER BY d.category"
)
#: One row per SKU: each transaction meets its SKU once.
BY_CATEGORY_KEY = _PER_CATEGORY.format(
    dim="SELECT sku, ANY_VALUE(category) AS category FROM inventory GROUP BY sku"
)
#: Each refuses. On a lake where one SKU sits at two locations, the first and
#: the last count that SKU's transactions twice.
TWINS = {
    "grouped_on_another_key": _PER_CATEGORY.format(
        dim="SELECT sku, location_id, ANY_VALUE(category) AS category "
        "FROM inventory GROUP BY sku, location_id"
    ),
    "filter_inside": _PER_CATEGORY.format(
        dim="SELECT sku, ANY_VALUE(category) AS category FROM inventory "
        "WHERE quantity_kg > 0 GROUP BY sku"
    ),
    "join_inside": _PER_CATEGORY.format(
        dim="SELECT i.sku, ANY_VALUE(i.category) AS category FROM inventory i "
        "JOIN locations l ON i.location_id = l.location_id GROUP BY i.sku"
    ),
    "distinct": _PER_CATEGORY.format(
        dim="SELECT DISTINCT sku, location_id, category FROM inventory"
    ),
    # The model's shape in five of the 52 (trap_categoty, cq_top3_category_syn_*).
    "distinct_as_asked": _PER_CATEGORY.format(dim="SELECT DISTINCT sku, category FROM inventory"),
}
WRONG_ON_SECOND_LOT = {"grouped_on_another_key", "distinct"}


def _second_lot(db: Path) -> None:
    """SKU-ALPHA is stocked at a second location: inventory is no longer one row per SKU."""
    con = duckdb.connect(str(db))
    try:
        con.execute(
            "INSERT INTO inventory SELECT * REPLACE ('WH-C' AS location_id, 500.0 AS quantity_kg) "
            "FROM inventory WHERE sku = 'SKU-ALPHA'"
        )
    finally:
        con.close()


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
    prepare: Callable[[Path], None] | None = None,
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
    if prepare is not None:
        prepare(db)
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


def test_a_whole_table_fact_and_a_key_grouped_dimension_serve(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env, db, executed = _ask(
        monkeypatch, tmp_path, asked=TOP3_Q, planted=TOP3_COMPILE, space_id=FINANCE
    )
    truth = _rows(db, TOP3_COMPILE)
    assert len(truth) == 3
    assert env["abstained"] is False, (env.get("abstain_reason"), env.get("text"))
    assert env["rows"] == truth
    assert executed == [TOP3_COMPILE]
    text = str(env.get("text") or "")
    for row in truth:
        assert str(row["product_sku"]) in text, text


def test_a_dimension_grouped_on_its_join_key_serves_where_a_sku_has_two_lots(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env, db, executed = _ask(
        monkeypatch,
        tmp_path,
        asked=CATEGORY_Q,
        planted=BY_CATEGORY_KEY,
        space_id=FINANCE,
        prepare=_second_lot,
    )
    truth = _rows(db, BY_CATEGORY_KEY)
    one_table = _rows(
        db,
        "SELECT i.category, SUM(t.quantity_kg) AS kg FROM transactions t JOIN "
        "(SELECT DISTINCT sku, category FROM inventory) i USING (sku) "
        "GROUP BY i.category ORDER BY i.category",
    )
    assert truth == one_table  # each transaction counted once
    assert env["abstained"] is False, (env.get("abstain_reason"), env.get("text"))
    assert env["rows"] == truth
    assert executed == [BY_CATEGORY_KEY]
    text = str(env.get("text") or "")
    for row in truth:
        assert str(row["category"]) in text, text


@pytest.mark.parametrize("twin", sorted(TWINS))
def test_a_derived_dimension_twin_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, twin: str
) -> None:
    sql = TWINS[twin]
    env, db, executed = _ask(
        monkeypatch,
        tmp_path,
        asked=CATEGORY_Q,
        planted=sql,
        space_id=FINANCE,  # Ops grants no transactions: there a twin would stop at the grant
        prepare=_second_lot,
    )
    if twin in WRONG_ON_SECOND_LOT:
        wrong = {r["category"]: r["kg"] for r in _rows(db, sql)}
        true = {r["category"]: r["kg"] for r in _rows(db, BY_CATEGORY_KEY)}
        assert wrong["PACKAGING"] > true["PACKAGING"], (wrong, true)
        _no_figure(env, float(wrong["PACKAGING"]))
    assert env["abstained"] is True, (env.get("badge"), env.get("text"))
    assert env["rows"] == [] and env["values"] == []
    assert sql not in executed, executed
    said = str(env.get("abstain_reason") or "") + " " + str(env.get("text") or "")
    assert "unverified_join" in said, said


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
