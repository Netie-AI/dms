"""ONE-ROW-01 (F-TBD-139, refs #531): a top-1 CTE joined back to its own table is one read.

Found by the real-inference proof run 2026-12-04. "Total shipping cost of the supplier
with the most shipments" (T041, SUP-028, 219,854.01) and "average cost per shipment of
the carrier with the most delays" (T076, DHL MY, 2546.70) were both written right by
the model and refused by the total guard as ``self_join_under_aggregate``: the CTE
reads ``shipments`` to pick the top one, the outer query reads it again to total.

A relation that returns at most one row (``LIMIT 1``, or an aggregate with no GROUP BY)
repeats no row of what it meets. Its reads no longer count toward a self-join; its
columns beside another source are scalar values (listed, filtered, grouped, never
aggregated). Two-way: the T041/T076 shapes serve, and every way of repeating a row
still refuses. Asserted on the POST /v1/chat/ask envelope (rules 10, 10a). No model:
the SQL is planted and a stand-in Cortex runs exactly what DMS submits.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest

#: Grants locations, inventory and shipments.
OPS_SPACE = "dddddddd-dddd-dddd-dddd-dddddddddddd"


def _lake(path: Path) -> Path:
    """SUP-1 has 3 shipments (cost 10 + 20 + 30), SUP-2 has 1 (cost 100)."""
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE shipments (shipment_id VARCHAR, supplier_id VARCHAR, "
        "carrier VARCHAR, status VARCHAR, cost_myr DECIMAL(12,2))"
    )
    con.executemany(
        "INSERT INTO shipments VALUES (?, ?, ?, ?, ?)",
        [
            ("S-1", "SUP-1", "DHL MY", "DELAYED", 10),
            ("S-2", "SUP-1", "DHL MY", "DELAYED", 20),
            ("S-3", "SUP-1", "GDEX", "DELIVERED", 30),
            ("S-4", "SUP-2", "GDEX", "DELAYED", 100),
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
            json={"question": question, "session_id": "ses_onerow01", "space_id": space_id},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    body = response.json()
    assert_envelope_valid(body)
    return body, submitted



T041_SQL = (
    "WITH top_supplier AS (SELECT supplier_id, COUNT(*) AS shipment_count FROM shipments "
    "GROUP BY supplier_id ORDER BY shipment_count DESC, supplier_id LIMIT 1) "
    "SELECT t.supplier_id, t.shipment_count, SUM(s.cost_myr) AS total_shipping_cost_myr "
    "FROM top_supplier t JOIN shipments s ON s.supplier_id = t.supplier_id "
    "GROUP BY t.supplier_id, t.shipment_count"
)
T076_SQL = (
    "WITH top_carrier AS (SELECT carrier FROM shipments WHERE status = 'DELAYED' "
    "GROUP BY carrier ORDER BY COUNT(*) DESC LIMIT 1) "
    "SELECT s.carrier, AVG(s.cost_myr) AS avg_cost_per_shipment "
    "FROM shipments s JOIN top_carrier t ON s.carrier = t.carrier GROUP BY s.carrier"
)


def test_the_top_supplier_total_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Red on main: refused as repeated_input:self_join_under_aggregate (T041 shape)."""
    body, submitted = _ask(
        monkeypatch, tmp_path,
        question="total shipping cost for the supplier with the most shipments",
        space_id=OPS_SPACE, sql=T041_SQL,
    )
    assert submitted, body["text"]
    assert body["abstained"] is False, body["text"]
    assert body["badge"] != "ABSTAIN"
    assert [
        (r["supplier_id"], r["shipment_count"], float(r["total_shipping_cost_myr"]))
        for r in body["rows"]
    ] == [("SUP-1", 3, 60.0)]
    assert "60" in body["text"], body["text"]


def test_the_most_delayed_carrier_average_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Red on main (T076 shape). DHL MY: 2 delays, average cost (10 + 20) / 2 = 15."""
    body, submitted = _ask(
        monkeypatch, tmp_path,
        question="average cost per shipment for the carrier with the most delays",
        space_id=OPS_SPACE, sql=T076_SQL,
    )
    assert submitted, body["text"]
    assert body["abstained"] is False, body["text"]
    assert [(r["carrier"], float(r["avg_cost_per_shipment"])) for r in body["rows"]] == [
        ("DHL MY", 15.0)
    ]
    assert "15" in body["text"], body["text"]


def test_summing_the_one_row_value_still_refuses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The top total added once per shipment it meets: 4 x 160 would be served as 640."""
    body, _ = _ask(
        monkeypatch, tmp_path, question="total shipping cost",
        space_id=OPS_SPACE,
        sql="WITH m AS (SELECT SUM(cost_myr) AS total FROM shipments) "
        "SELECT SUM(m.total) AS x FROM shipments s JOIN m ON TRUE",
    )
    assert body["abstained"] is True
    assert body["values"] == []
    assert "640" not in body["text"]


_SERVED = (
    (
        'T041',
        'WITH top_supplier AS (SELECT supplier_id, COUNT(*) AS shipment_count FROM '
        'shipments GROUP BY supplier_id ORDER BY shipment_count DESC, supplier_id LIMIT '
        '1) SELECT t.supplier_id, t.shipment_count, SUM(s.cost_myr) AS '
        'total_shipping_cost_myr FROM top_supplier t JOIN shipments s ON s.supplier_id '
        '= t.supplier_id GROUP BY t.supplier_id, t.shipment_count',
    ),
    (
        'T076',
        "WITH top_carrier AS (SELECT carrier FROM shipments WHERE status = 'DELAYED' "
        'GROUP BY carrier ORDER BY COUNT(*) DESC LIMIT 1) SELECT s.carrier, '
        'AVG(s.cost_myr) AS avg_cost_per_shipment FROM shipments s JOIN top_carrier t '
        'ON s.carrier = t.carrier GROUP BY s.carrier',
    ),
    (
        'subquery',
        'SELECT SUM(s.cost_myr) AS c FROM shipments s JOIN (SELECT carrier FROM '
        'shipments GROUP BY carrier ORDER BY COUNT(*) DESC LIMIT 1) t ON s.carrier = '
        't.carrier',
    ),
    (
        'scalar_agg_filter',
        'WITH m AS (SELECT MAX(cost_myr) AS top FROM shipments) SELECT COUNT(*) AS n '
        'FROM shipments s JOIN m ON s.cost_myr = m.top',
    ),
    (
        'listed',
        'WITH m AS (SELECT MAX(cost_myr) AS top FROM shipments) SELECT s.shipment_id, '
        'm.top FROM shipments s JOIN m ON TRUE',
    ),
)
#: Every way the join can still repeat a value into an aggregate.
_REFUSED = (
    (
        'agg_of_one_row_value',
        'WITH m AS (SELECT SUM(cost_myr) AS total FROM shipments) SELECT SUM(m.total) '
        'AS x FROM shipments s JOIN m ON TRUE',
    ),
    (
        'agg_of_one_row_value_keyed',
        'WITH top AS (SELECT carrier, SUM(cost_myr) AS total FROM shipments GROUP BY '
        'carrier ORDER BY 2 DESC LIMIT 1) SELECT SUM(t.total) AS x FROM shipments s '
        'JOIN top t ON s.carrier = t.carrier',
    ),
    (
        'limit_2',
        'WITH top AS (SELECT carrier FROM shipments GROUP BY carrier ORDER BY COUNT(*) '
        'DESC LIMIT 2) SELECT SUM(s.cost_myr) FROM shipments s JOIN top t ON s.carrier '
        '= t.carrier',
    ),
    (
        'limit_pct',
        'WITH top AS (SELECT carrier FROM shipments GROUP BY carrier ORDER BY COUNT(*) '
        'DESC LIMIT 1%) SELECT SUM(s.cost_myr) FROM shipments s JOIN top t ON s.carrier '
        '= t.carrier',
    ),
    (
        'limit_expr',
        'WITH top AS (SELECT carrier FROM shipments GROUP BY carrier ORDER BY COUNT(*) '
        'DESC LIMIT (SELECT 1)) SELECT SUM(s.cost_myr) FROM shipments s JOIN top t ON '
        's.carrier = t.carrier',
    ),
    (
        'grouped_no_limit',
        'WITH top AS (SELECT carrier, COUNT(*) c FROM shipments GROUP BY carrier) '
        'SELECT SUM(s.cost_myr) FROM shipments s JOIN top t ON s.carrier = t.carrier',
    ),
    (
        'agg_unnest',
        'WITH m AS (SELECT unnest(list(carrier)) AS carrier FROM shipments) SELECT '
        'SUM(s.cost_myr) FROM shipments s JOIN m ON s.carrier = m.carrier',
    ),
    (
        'agg_window',
        'WITH m AS (SELECT carrier, COUNT(*) OVER () AS n FROM shipments) SELECT '
        'SUM(s.cost_myr) FROM shipments s JOIN m ON s.carrier = m.carrier',
    ),
    (
        'set_op_limit',
        'WITH top AS (SELECT carrier FROM shipments UNION ALL SELECT carrier FROM '
        'shipments LIMIT 1) SELECT SUM(s.cost_myr) FROM shipments s JOIN top t ON '
        's.carrier = t.carrier',
    ),
    (
        'self_join_plain',
        'SELECT SUM(a.cost_myr) FROM shipments a JOIN shipments b ON a.carrier = '
        'b.carrier',
    ),
    (
        'limit1_reads_twice_inside',
        'WITH top AS (SELECT a.carrier FROM shipments a JOIN shipments b ON '
        'a.carrier=b.carrier GROUP BY 1 ORDER BY SUM(a.cost_myr) DESC LIMIT 1) SELECT '
        'SUM(s.cost_myr) FROM shipments s JOIN top t ON s.carrier = t.carrier',
    ),
    (
        'two_reads_plus_one_row',
        'WITH top AS (SELECT carrier FROM shipments GROUP BY 1 ORDER BY COUNT(*) DESC '
        'LIMIT 1) SELECT SUM(a.cost_myr) FROM shipments a JOIN shipments b ON a.carrier '
        '= b.carrier JOIN top t ON t.carrier = a.carrier',
    ),
    (
        'count_star_cross',
        'WITH m AS (SELECT MAX(cost_myr) AS top FROM shipments) SELECT SUM(m.top) FROM '
        'm, shipments',
    ),
    (
        'lateral_agg_value',
        'SELECT SUM(l.cost_myr) FROM shipments s, LATERAL (SELECT cost_myr FROM '
        'shipments x WHERE x.carrier = s.carrier LIMIT 1) l',
    ),
    (
        'lateral_reads_twice_agg_outer',
        'SELECT SUM(s.cost_myr) FROM shipments s JOIN LATERAL (SELECT a.carrier FROM '
        'shipments a JOIN shipments b ON a.carrier = b.carrier WHERE a.carrier = '
        's.carrier LIMIT 1) l ON TRUE',
    ),
)


@pytest.mark.parametrize(("name", "sql"), _SERVED)
def test_a_one_row_relation_repeats_no_row(name: str, sql: str) -> None:
    from dms_executor.total_guard import repeated_input_reason

    assert repeated_input_reason(sql) is None, name


@pytest.mark.parametrize(("name", "sql"), _REFUSED)
def test_every_repeating_shape_still_refuses(name: str, sql: str) -> None:
    from dms_executor.total_guard import repeated_input_reason

    why = repeated_input_reason(sql)
    assert why and why.startswith("repeated_input:"), (name, why)


@pytest.mark.parametrize(
    "sql",
    [
        # Two rows: each shipment of either carrier meets its own row; the join
        # gate (rule 16) and the total guard both still see a self-join.
        "WITH top AS (SELECT carrier FROM shipments GROUP BY carrier "
        "ORDER BY COUNT(*) DESC LIMIT 2) SELECT SUM(s.cost_myr) AS c "
        "FROM shipments s JOIN top t ON s.carrier = t.carrier",
        # A multi-row CTE joined back to its table.
        "WITH c AS (SELECT carrier, cost_myr FROM shipments) "
        "SELECT SUM(s.cost_myr) AS c FROM shipments s JOIN c ON s.carrier = c.carrier",
    ],
)
def test_a_multi_row_reread_is_still_refused_over_http(
    sql: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    body, _ = _ask(
        monkeypatch, tmp_path, question="total shipping cost of the busiest carriers",
        space_id=OPS_SPACE, sql=sql,
    )
    assert body["abstained"] is True, body["text"]
    assert body["values"] == []
    assert body["rows"] == []
