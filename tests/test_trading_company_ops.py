"""End-to-end tests for Query-in-Place and People-Aware Data Map on the 12-person trading company.

Exercises:
1. Query-in-place totals on connected PostgreSQL/SQLite/DuckDB sources with zero bronze ingest,
   read-only locks, large-table aggregation pushdown, uncapped >200-row results, and lineage.
2. Cross-source joins in place (Postgres sales_db + Johor Excel bronze + DuckDB finance_db).
3. Source query permission denied (both model report_access_denied and hard SQL guard) and
   can_gather permission enforcement on data requests.
4. Natural-language asks over DMS_LLM_DIRECT=1 loopback CLI-shim HTTP server (no Claude API keys):
   - "Who hasn't sent their Q3 sales file?"
   - "Who owns the inventory data in Johor?"
   - "Which data can I query?" (per-person view)
5. Durable persistence across dms-api restarts + Alembic migration 0017_space_people_map.
6. Safe dev/demo persona header (X-DMS-Act-As) + real DMS_SSO per-user auth + production refusal.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from cortex_client.gate import ComplianceDecision
from dms_api.app import create_app
from dms_api.settings import Settings, get_settings
from dms_core.people_map import (
    MIGRATION_REVISION,
    InplaceSourceConfig,
    reset_space_maps,
    space_map_store,
)
from dms_executor import Executor
from dms_executor import demo_warehouse as dw
from dms_executor.bronze import list_bronze_tables
from dms_executor.demo_warehouse import ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.inplace_query import reset_inplace_cache
from fastapi.testclient import TestClient
from fixtures.trading_company import (
    AS_OF_DATE,
    PEOPLE_SPEC,
    RecordedPgDriver,
    TradingCompanyFixture,
    build_trading_company_space,
)

DEMO_TENANT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


def _allow_gate(*, action: str, **_: Any) -> ComplianceDecision:
    return ComplianceDecision(allowed=True, reason="test_allow", action=action)


def _tool_call_reply(name: str, args: dict[str, Any], call_id: str = "call_1") -> dict[str, Any]:
    return {
        "id": "chatcmpl-shim",
        "object": "chat.completion",
        "model": "claude-code/claude",
        "served_provider": "claude-code",
        "served_model": "claude",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(args),
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
    }


def _return_answer_reply(
    text: str,
    figures: list[float] | tuple[float, ...] = (),
    chart_hint: str = "none",
) -> dict[str, Any]:
    return _tool_call_reply(
        "return_answer",
        {
            "direct_answer": text,
            "explanation": "none",
            "chart_hint": chart_hint,
            "caveats": "none",
            "figures": list(figures),
        },
        call_id="call_ans",
    )


def _list_quantities_reply(quantities: list[float] | tuple[float, ...] = ()) -> dict[str, Any]:
    return _tool_call_reply(
        "list_quantities",
        {"quantities": list(quantities)},
        call_id="call_qty",
    )


class _LoopbackShim:
    """Local OpenAI-compatible shim server exercised via DMS_LLM_DIRECT=1 (no API keys)."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.responder: Callable[[dict[str, Any], int], dict[str, Any]] | None = None
        self._turn = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                outer.requests.append(body)
                idx = outer._turn
                outer._turn += 1
                assert outer.responder is not None, "shim responder not configured"
                payload = outer.responder(body, idx)
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def set_script(
        self, steps: list[Callable[[dict[str, Any]], dict[str, Any]] | dict[str, Any]]
    ) -> None:
        self._turn = 0

        def _run(body: dict[str, Any], idx: int) -> dict[str, Any]:
            item = steps[min(idx, len(steps) - 1)]
            return item(body) if callable(item) else item

        self.responder = _run

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    reset_space_maps()
    reset_inplace_cache()
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENVAULT_API_KEY", raising=False)
    monkeypatch.delenv("CORTEX_API_KEY", raising=False)
    yield
    reset_space_maps()
    reset_inplace_cache()


@pytest.fixture()
def shim(monkeypatch: pytest.MonkeyPatch) -> Iterator[_LoopbackShim]:
    srv = _LoopbackShim()
    monkeypatch.setenv("DMS_PLAIN_PATH", "1")
    monkeypatch.setenv("DMS_LLM_DIRECT", "1")
    monkeypatch.setenv("DMS_TENANT_ID", DEMO_TENANT)
    monkeypatch.setenv("DMS_LLM_DIRECT_HOPS", f"{srv.base_url}|claude")
    monkeypatch.setenv("DMS_PLAIN_FIRST_CALL_S", "10")
    yield srv
    srv.close()


class _AppRig:
    def __init__(self, client: TestClient, lake: Path, actor_ref: dict[str, str]) -> None:
        self.client = client
        self.lake = lake
        self._actor_ref = actor_ref

    def as_person(self, person_id: str) -> None:
        self._actor_ref["actor"] = person_id

    def ask(self, space_id: str, question: str) -> dict[str, Any]:
        res = self.client.post(
            "/v1/chat/ask",
            json={
                "question": question,
                "space_id": space_id,
                "session_id": f"ses_{self._actor_ref['actor']}",
            },
        )
        assert res.status_code == 200, res.text
        env = res.json()
        assert_envelope_valid(env)
        return env


@pytest.fixture()
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shim: _LoopbackShim) -> _AppRig:
    lake = tmp_path / "space_lake.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(lake))
    dw._SEEDED.clear()
    ensure_demo_warehouse(lake)
    get_settings.cache_clear()

    import dms_api.routes.chat as chat_routes
    import dms_api.routes.space_ops as space_ops_routes
    import dms_api.routes.spaces as spaces_routes
    import dms_api.routes.studio as studio_routes

    for mod in (chat_routes, space_ops_routes, spaces_routes, studio_routes):
        monkeypatch.setattr(mod, "compliance_gate", _allow_gate)

    actor_ref = {"actor": "farah_sg"}

    def _settings() -> Settings:
        return Settings(
            _env_file=None,  # type: ignore[call-arg]
            dms_ask_mode="live",
            dms_demo_fallback=False,
            dms_tenant_id=DEMO_TENANT,
            dms_actor_user_id=actor_ref["actor"],
            dms_actor_role="steward",
        )

    app = create_app()
    exe = Executor(cortex=None, warehouse_path=lake)
    app.state.ask_service = exe
    app.state.cortex = None
    app.dependency_overrides[get_settings] = _settings
    return _AppRig(TestClient(app), lake, actor_ref)


def test_trading_company_people_map_snapshot_and_api(rig: _AppRig, tmp_path: Path) -> None:
    fx: TradingCompanyFixture = build_trading_company_space(rig.client, tmp_path)
    res = rig.client.get(
        f"/v1/spaces/{fx.space_id}/people-map",
        params={"as_of_date": AS_OF_DATE},
    )
    assert res.status_code == 200, res.text
    snap = res.json()
    assert snap["counts"]["people"] == len(PEOPLE_SPEC) == 12
    assert snap["counts"]["sources"] == 6
    assert snap["counts"]["inplace_sources"] == 2
    assert snap["counts"]["requests_total"] == 5
    assert snap["counts"]["requests_pending"] == 3
    assert snap["counts"]["requests_overdue"] == 2

    locations = {p["location"] for p in snap["people"]}
    assert locations == {"Singapore", "Johor", "Bangkok", "Jakarta"}
    teams = {p["team"] for p in snap["people"]}
    assert teams == {"sales", "warehouse", "finance"}

    pending_ids = {r["responsible_person_id"]: r["status"] for r in snap["pending_senders"]}
    assert pending_ids == {
        "niran_bkk": "overdue",
        "nurul_johor": "overdue",
        "putri_jkt": "requested",
    }


def test_query_in_place_totals_and_lineage_no_bronze_copy(
    rig: _AppRig,
    shim: _LoopbackShim,
    tmp_path: Path,
) -> None:
    fx = build_trading_company_space(rig.client, tmp_path)

    # Verify connected sales_db tables were NOT copied into bronze!
    bronze_names = {
        b["table"].lower() for b in list_bronze_tables(path=rig.lake, space_id=fx.space_id)
    }
    for tbl in ("orders", "order_lines", "customers", "products"):
        assert not any(tbl in bn for bn in bronze_names), f"{tbl} should not be copied into bronze"

    fx.sales_pg_tracker.statements.clear()
    shim.set_script(
        [
            _tool_call_reply(
                "run_sql",
                {
                    "sql": (
                        "SELECT region, SUM(order_total_usd) AS total_sales_usd "
                        "FROM sales_db.orders GROUP BY region ORDER BY total_sales_usd DESC"
                    )
                },
            ),
            _return_answer_reply(
                "Jakarta leads Q3 sales with {f1} USD, followed by Johor ({f2} USD), "
                "Bangkok ({f3} USD), and Singapore ({f4} USD).",
                figures=[6500.0, 5760.0, 5100.0, 4200.0],
            ),
            _list_quantities_reply([6500.0, 5760.0, 5100.0, 4200.0]),
        ]
    )

    rig.as_person("farah_sg")
    env = rig.ask(fx.space_id, "What is total Q3 sales by region in the sales database?")

    assert env["badge"] == "AI_SQL_RAN"
    assert env["abstained"] is False, env
    assert env["served_provider"] == "claude-code"
    assert env["rows"] == [
        {"region": "Jakarta", "total_sales_usd": 6500.0},
        {"region": "Johor", "total_sales_usd": 5760.0},
        {"region": "Bangkok", "total_sales_usd": 5100.0},
        {"region": "Singapore", "total_sales_usd": 4200.0},
    ]
    assert ("6500" in env["text"] or "6,500" in env["text"]) and (
        "5760" in env["text"] or "5,760" in env["text"]
    )

    # Verify pushdown: SUM + GROUP BY ran directly on sales_db; no SELECT * pull
    executed_on_pg = [
        s for s in fx.sales_pg_tracker.statements if '"orders"' in s and "SUM" in s.upper()
    ]
    assert len(executed_on_pg) == 1, fx.sales_pg_tracker.statements
    assert "GROUP BY" in executed_on_pg[0].upper()
    assert not any(
        s.strip().upper().startswith('SELECT * FROM "ORDERS"')
        for s in fx.sales_pg_tracker.statements
    )
    assert fx.sales_pg_tracker.readonly_locks >= 1

    # Verify source and query lineage on both the envelope and each figure value
    lineage = env["source_lineage"]
    assert lineage["in_place"] is True
    assert lineage["truncated"] is False
    assert lineage["pushed_queries"][0]["source_id"] == "src_sales_pg"
    assert "SUM" in lineage["pushed_queries"][0]["pushed_sql"].upper()
    assert (
        lineage["sources"][0]["origin_uri"]
        == "postgresql://pg-sales.nusantara.internal:5432/trading_sales"
    )
    assert lineage["sources"][0]["owner_name"] == "Mei Lin Tan"
    for val in env["values"]:
        assert val["query"] == env["sql_used"]
        assert val["sources"][0]["source_id"] == "src_sales_pg"
        assert val["sources"][0]["owner_name"] == "Mei Lin Tan"

    # Verify drillthrough token resolves the in-place rows and pushed queries
    dt_res = rig.client.post("/v1/chat/drillthrough", json={"token": env["drillthrough_token"]})
    assert dt_res.status_code == 200, dt_res.text
    dt_body = dt_res.json()
    assert dt_body["row_count"] == 4
    assert dt_body["pushed_queries"][0]["source_id"] == "src_sales_pg"


def test_large_table_aggregation_pushdown_and_full_uncapped_results(
    rig: _AppRig,
    shim: _LoopbackShim,
    tmp_path: Path,
) -> None:
    """24,000 rows across 320 SKUs: pushes GROUP BY down, returns all 320 rows with zero cut-off."""
    fx = build_trading_company_space(rig.client, tmp_path)
    big_path = tmp_path / "big_telemetry.sqlite"
    con = sqlite3.connect(str(big_path))
    con.execute(
        "CREATE TABLE shipment_events (event_id INTEGER PRIMARY KEY, sku_slot TEXT, units INTEGER)"
    )
    # 320 distinct SKUs x 75 events each = 24,000 rows; SKU-000 has 75*10 = 750 units
    batch = [(idx, f"SKU-{idx % 320:03d}", (idx % 320) + 1) for idx in range(24_000)]
    con.executemany("INSERT INTO shipment_events VALUES (?, ?, ?)", batch)
    con.commit()
    con.close()

    big_tracker = RecordedPgDriver(db_path=big_path)
    space_map_store().register_inplace_source(
        InplaceSourceConfig(
            source_id="src_big_events",
            space_id=fx.space_id,
            alias="ops_events",
            name="Large Shipment Events DB",
            kind="postgresql",
            host="pg-events.nusantara.internal",
            port=5432,
            database="ops_events",
            opener=big_tracker.open_connection,
        ),
        owner_person_id="mei_sg",
        query_person_ids=["farah_sg", "mei_sg"],
        location="Singapore",
        exposed_tables=["ops_events.shipment_events"],
    )
    big_tracker.statements.clear()

    shim.set_script(
        [
            _tool_call_reply(
                "run_sql",
                {
                    "sql": (
                        "SELECT sku_slot, SUM(units) AS total_units "
                        "FROM ops_events.shipment_events "
                        "GROUP BY sku_slot ORDER BY total_units DESC"
                    )
                },
            ),
            _return_answer_reply(
                "Across all SKUs, SKU-319 leads with {f1} total units and SKU-000 has {f2} units.",
                figures=[24000.0, 75.0],
            ),
            _list_quantities_reply([24000.0, 75.0]),
        ]
    )

    rig.as_person("farah_sg")
    env = rig.ask(fx.space_id, "What is total shipped units by SKU slot?")

    assert env["abstained"] is False, env
    # 320 > 200: proves no 200-row cut-off!
    assert len(env["rows"]) == 320
    assert env["truncated"] is False
    assert env["rows"][0] == {"sku_slot": "SKU-319", "total_units": 320 * 75}
    assert env["rows"][-1] == {"sku_slot": "SKU-000", "total_units": 1 * 75}
    assert not any("SELECT *" in s.upper() for s in big_tracker.statements)
    pushed = env["source_lineage"]["pushed_queries"]
    assert len(pushed) == 1
    assert pushed[0]["row_count"] == 320


def test_query_in_place_respects_readonly(rig: _AppRig, tmp_path: Path) -> None:
    fx = build_trading_company_space(rig.client, tmp_path)
    rig.as_person("farah_sg")
    for hostile in (
        "DELETE FROM sales_db.orders",
        "UPDATE sales_db.orders SET order_total_usd = 0",
        "DROP TABLE sales_db.orders",
        "INSERT INTO sales_db.orders VALUES ('X', 'C', 'SG', '2026-10-01', 1)",
        "SELECT * FROM sales_db.orders; DELETE FROM sales_db.orders",
        "CREATE TABLE sales_db.hacked AS SELECT 1",
    ):
        res = rig.client.post(
            f"/v1/spaces/{fx.space_id}/inplace-query",
            json={"sql": hostile},
        )
        assert res.status_code == 400, (hostile, res.text)

    # Confirm all 5 orders remain intact
    ok = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-query",
        json={"sql": "SELECT COUNT(*) AS n FROM sales_db.orders"},
    )
    assert ok.status_code == 200
    assert ok.json()["rows"] == [{"n": 5}]


def test_cross_source_joins_across_postgres_excel_and_finance_duckdb(
    rig: _AppRig,
    shim: _LoopbackShim,
    tmp_path: Path,
) -> None:
    fx = build_trading_company_space(rig.client, tmp_path)
    johor_tbl = fx.warehouse_tables["src_wh_johor"]
    fx.sales_pg_tracker.statements.clear()

    # 1. Cross-source join: Johor Warehouse Excel (bronze) + connected Postgres sales_db.order_lines
    join_excel_pg_sql = (
        f"SELECT w.sku_code, CAST(w.on_hand_qty AS BIGINT) AS on_hand_qty, "
        f"s.sold_qty "
        f"FROM {johor_tbl} w "
        f"JOIN ("
        f"  SELECT sku_code, SUM(qty) AS sold_qty "
        f"  FROM sales_db.order_lines GROUP BY sku_code"
        f") s ON w.sku_code = s.sku_code "
        f"ORDER BY s.sold_qty DESC"
    )
    shim.set_script(
        [
            _tool_call_reply("run_sql", {"sql": join_excel_pg_sql}),
            _return_answer_reply(
                "In Johor, SKU-PALM-01 has {f1} units sold against {f2} on hand, "
                "SKU-COFF-03 has {f3} sold against {f4} on hand, and SKU-RUBB-04 "
                "has {f5} sold against {f6} on hand.",
                figures=[180.0, 640.0, 114.0, 45.0, 50.0, 230.0],
            ),
            _list_quantities_reply([180.0, 640.0, 114.0, 45.0, 50.0, 230.0]),
        ]
    )
    rig.as_person("farah_sg")
    env1 = rig.ask(
        fx.space_id,
        "Compare Johor warehouse on-hand stock against Q3 units sold by SKU in the sales DB.",
    )
    assert env1["abstained"] is False, env1
    assert env1["rows"] == [
        {"sku_code": "SKU-PALM-01", "on_hand_qty": 640, "sold_qty": 180},
        {"sku_code": "SKU-COFF-03", "on_hand_qty": 45, "sold_qty": 114},
        {"sku_code": "SKU-RUBB-04", "on_hand_qty": 230, "sold_qty": 50},
    ]
    # Verify derived subquery aggregation ran inside sales_db (never SELECT * FROM order_lines)
    assert any(
        '"order_lines"' in s and "GROUP BY" in s.upper() for s in fx.sales_pg_tracker.statements
    ), fx.sales_pg_tracker.statements
    assert not any(
        s.strip().upper().startswith('SELECT * FROM "ORDER_LINES"')
        for s in fx.sales_pg_tracker.statements
    )
    src_ids_1 = {s["source_id"] for s in env1["source_lineage"]["sources"]}
    assert src_ids_1 == {"src_sales_pg", "src_wh_johor"}
    owners_1 = {s["owner_name"] for s in env1["source_lineage"]["sources"]}
    assert owners_1 == {"Mei Lin Tan", "Ali Rahman"}

    # 2. Cross-source join: Postgres sales_db.orders + DuckDB finance_db.invoices
    join_pg_duck_sql = (
        "SELECT o.region, SUM(i.billed_usd) AS billed_usd, SUM(i.paid_usd) AS paid_usd "
        "FROM finance_db.invoices i "
        "JOIN sales_db.orders o ON i.order_id = o.order_id "
        "GROUP BY o.region ORDER BY billed_usd DESC"
    )
    shim.set_script(
        [
            _tool_call_reply("run_sql", {"sql": join_pg_duck_sql}),
            _return_answer_reply(
                "Jakarta has {f1} USD billed with {f2} USD paid, Johor has {f3} USD billed "
                "and {f4} USD paid, Bangkok has {f5} USD billed and {f6} USD paid, and "
                "Singapore has {f7} USD billed and {f8} USD paid.",
                figures=[6500.0, 0.0, 5760.0, 5760.0, 5100.0, 2000.0, 4200.0, 4200.0],
            ),
            _list_quantities_reply([6500.0, 0.0, 5760.0, 5760.0, 5100.0, 2000.0, 4200.0, 4200.0]),
        ]
    )
    env2 = rig.ask(fx.space_id, "Reconcile Q3 sales orders and finance invoices by region.")
    assert env2["abstained"] is False, env2
    assert env2["rows"] == [
        {"region": "Jakarta", "billed_usd": 6500.0, "paid_usd": 0.0},
        {"region": "Johor", "billed_usd": 5760.0, "paid_usd": 5760.0},
        {"region": "Bangkok", "billed_usd": 5100.0, "paid_usd": 2000.0},
        {"region": "Singapore", "billed_usd": 4200.0, "paid_usd": 4200.0},
    ]
    src_ids_2 = {s["source_id"] for s in env2["source_lineage"]["sources"]}
    assert src_ids_2 == {"src_sales_pg", "src_finance_invoices"}


def test_permission_denied_for_user_lacking_access(
    rig: _AppRig,
    shim: _LoopbackShim,
    tmp_path: Path,
) -> None:
    fx = build_trading_company_space(rig.client, tmp_path)

    # Switch to Somchai Prasert (Bangkok Warehouse Lead - warehouse access only, no finance/sales)
    rig.as_person("somchai_bkk")

    # Path A: Model sees <restricted_sources> and calls report_access_denied
    shim.set_script(
        [
            _tool_call_reply("report_access_denied", {"source_id": "src_finance_invoices"}),
        ]
    )
    env_a = rig.ask(fx.space_id, "What are the unpaid customer invoices in Finance Invoices?")
    assert env_a["badge"] == "ABSTAIN"
    assert env_a["abstained"] is True
    assert env_a["abstain_reason"] == "source_permission_denied"
    assert env_a["rows"] == []
    assert env_a["values"] == []
    assert env_a["permission_denied"]["source_id"] == "src_finance_invoices"
    assert env_a["permission_denied"]["owner_name"] == "Farah Lim"
    assert "Farah Lim" in env_a["text"]
    assert "#finance-hq" in env_a["text"]
    assert "6500" not in env_a["text"] and "6,500" not in env_a["text"]

    # Path B: Even if the model ignores <restricted_sources> and calls run_sql on finance_db,
    # the hard SQL permission guard blocks execution and leaks zero figures!
    shim.set_script(
        [
            _tool_call_reply(
                "run_sql",
                {"sql": "SELECT SUM(billed_usd) AS total FROM finance_db.invoices"},
            ),
        ]
    )
    env_b = rig.ask(fx.space_id, "Sum billed_usd from finance_db.invoices")
    assert env_b["badge"] == "ABSTAIN"
    assert env_b["abstained"] is True
    assert env_b["abstain_reason"] == "source_permission_denied"
    assert env_b["rows"] == []
    assert env_b["values"] == []

    # Path C: Direct /inplace-query enforces permissions (403 for somchai, 200 for farah)
    denied_http = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-query",
        json={"sql": "SELECT SUM(billed_usd) AS total FROM finance_db.invoices"},
    )
    assert denied_http.status_code == 403

    rig.as_person("farah_sg")
    allowed_http = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-query",
        json={"sql": "SELECT SUM(billed_usd) AS total FROM finance_db.invoices"},
    )
    assert allowed_http.status_code == 200
    assert allowed_http.json()["rows"] == [{"total": 21560.0}]


def test_data_requests_asks_and_gather_permissions(
    rig: _AppRig,
    shim: _LoopbackShim,
    tmp_path: Path,
) -> None:
    fx = build_trading_company_space(rig.client, tmp_path)

    # 1. Ask: "Who hasn't sent their Q3 sales file?"
    shim.set_script(
        [
            _tool_call_reply(
                "run_sql",
                {
                    "sql": (
                        "SELECT request_label, status, due_date, responsible_name, "
                        "responsible_location, responsible_chat_channel "
                        "FROM space_data_requests "
                        "WHERE is_pending = TRUE "
                        "ORDER BY due_date ASC"
                    )
                },
            ),
            _return_answer_reply(
                "Niran Srisai in Bangkok (#sales-bkk, overdue), Nurul Aisyah in Johor "
                "(#sales-johor, overdue), and Putri Wulandari in Jakarta (#sales-jkt, requested) "
                "have not yet sent their Q3 sales files.",
                figures=[],
            ),
            _list_quantities_reply([]),
        ]
    )
    rig.as_person("farah_sg")
    env = rig.ask(fx.space_id, "Who hasn't sent their Q3 sales file?")
    assert env["abstained"] is False, env
    assert env["badge"] == "AI_SQL_RAN"
    names = [r["responsible_name"] for r in env["rows"]]
    assert names == ["Niran Srisai", "Nurul Aisyah", "Putri Wulandari"]
    assert "Niran Srisai" in env["text"]
    assert "Putri Wulandari" in env["text"]
    assert "Nurul Aisyah" in env["text"]
    assert "Ali Rahman" not in env["text"]

    # 2. Gather permission enforcement on creating new data requests
    rig.as_person("somchai_bkk")
    no_gather = rig.client.post(
        f"/v1/spaces/{fx.space_id}/data-requests",
        json={"title": "Extra Pallet Sheet", "target_person_id": "ali_johor"},
    )
    assert no_gather.status_code == 403
    assert no_gather.json()["detail"] == "gather_permission_denied"

    # Dewi Kusuma can gather only within Jakarta
    rig.as_person("dewi_jkt")
    wrong_scope = rig.client.post(
        f"/v1/spaces/{fx.space_id}/data-requests",
        json={"title": "Johor Tax Sheet", "target_person_id": "ali_johor"},
    )
    assert wrong_scope.status_code == 403
    jkt_ok = rig.client.post(
        f"/v1/spaces/{fx.space_id}/data-requests",
        json={
            "request_id": "req_jkt_tax",
            "title": "Jakarta VAT Schedule",
            "target_person_id": "putri_jkt",
        },
    )
    assert jkt_ok.status_code == 201

    # 3. Mark Jakarta Q3 sales file received and verify pending count updates
    patched = rig.client.patch(
        f"/v1/spaces/{fx.space_id}/data-requests/req_jkt_q3_sales",
        json={"status": "received"},
    )
    assert patched.status_code == 200
    assert patched.json()["data_request"]["status"] == "received"
    assert patched.json()["data_request"]["received_at"] is not None


def test_who_owns_and_which_data_can_i_query_asks(
    rig: _AppRig,
    shim: _LoopbackShim,
    tmp_path: Path,
) -> None:
    fx = build_trading_company_space(rig.client, tmp_path)

    # 1. Ask: "Who owns the inventory data in Johor?"
    shim.set_script(
        [
            _tool_call_reply(
                "run_sql",
                {
                    "sql": (
                        "SELECT source_name, owner_name, owner_role, owner_team, "
                        "owner_chat_channel FROM space_data_sources "
                        "WHERE location = 'Johor'"
                    )
                },
            ),
            _return_answer_reply(
                "Ali Rahman (Johor Warehouse Lead, warehouse team, #wh-johor) owns the "
                "Johor Warehouse Inventory workbook.",
                figures=[],
            ),
            _list_quantities_reply([]),
        ]
    )
    rig.as_person("farah_sg")
    env_owner = rig.ask(fx.space_id, "Who owns the inventory data in Johor?")
    assert env_owner["abstained"] is False
    assert env_owner["rows"] == [
        {
            "source_name": "Johor Warehouse Inventory",
            "owner_name": "Ali Rahman",
            "owner_role": "Johor Warehouse Lead",
            "owner_team": "warehouse",
            "owner_chat_channel": "#wh-johor",
        }
    ]
    assert "Ali Rahman" in env_owner["text"]
    assert "#wh-johor" in env_owner["text"]

    # 2. Ask: "Which data can I query?" as Somchai (warehouse) vs Farah (finance controller)
    queryable_sql = (
        "SELECT source_id, source_name, kind, owner_name "
        "FROM space_data_sources WHERE can_caller_query = TRUE ORDER BY source_id"
    )
    shim.set_script(
        [
            _tool_call_reply("run_sql", {"sql": queryable_sql}),
            _return_answer_reply(
                "You can query the Bangkok, Jakarta, Johor, and Singapore warehouse workbooks.",
                figures=[],
            ),
            _list_quantities_reply([]),
        ]
    )
    rig.as_person("somchai_bkk")
    env_somchai = rig.ask(fx.space_id, "Which data can I query?")
    assert env_somchai["abstained"] is False
    assert [r["source_id"] for r in env_somchai["rows"]] == [
        "src_wh_bangkok",
        "src_wh_jakarta",
        "src_wh_johor",
        "src_wh_singapore",
    ]

    shim.set_script(
        [
            _tool_call_reply("run_sql", {"sql": queryable_sql}),
            _return_answer_reply(
                "You can query the Finance Invoices ledger, Regional Sales Postgres DB, "
                "and all warehouse inventory workbooks.",
                figures=[],
            ),
            _list_quantities_reply([]),
        ]
    )
    rig.as_person("farah_sg")
    env_farah = rig.ask(fx.space_id, "Which data can I query?")
    assert env_farah["abstained"] is False
    assert [r["source_id"] for r in env_farah["rows"]] == [
        "src_finance_invoices",
        "src_sales_pg",
        "src_wh_bangkok",
        "src_wh_jakarta",
        "src_wh_johor",
        "src_wh_singapore",
    ]


def test_sqlite_connector_and_cte_and_flat_preagg_pushdown(
    rig: _AppRig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Connects a SQLite source via API and checks CTE + flat-join pre-aggregation."""
    fx = build_trading_company_space(rig.client, tmp_path)

    sqlite_dir = tmp_path / "sqlite_sources"
    sqlite_dir.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(sqlite_dir))
    logistics_db = sqlite_dir / "logistics.sqlite"
    con = sqlite3.connect(str(logistics_db))
    con.execute("CREATE TABLE freight_rates (region TEXT PRIMARY KEY, rate_per_order_usd REAL)")
    con.executemany(
        "INSERT INTO freight_rates VALUES (?, ?)",
        [
            ("Singapore", 50.0),
            ("Johor", 85.0),
            ("Bangkok", 140.0),
            ("Jakarta", 175.0),
        ],
    )
    con.execute("CREATE TABLE sku_tariffs (sku_code TEXT PRIMARY KEY, tariff_band TEXT)")
    con.executemany(
        "INSERT INTO sku_tariffs VALUES (?, ?)",
        [
            ("SKU-PALM-01", "ASEAN-ZERO"),
            ("SKU-RICE-02", "STAPLE-REDUCED"),
            ("SKU-COFF-03", "BEVERAGE-STD"),
            ("SKU-RUBB-04", "ASEAN-ZERO"),
        ],
    )
    con.commit()
    con.close()

    rig.as_person("mei_sg")
    reg = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-sources",
        json={
            "source_id": "src_logistics_sqlite",
            "alias": "logistics_db",
            "name": "Regional Freight Rates SQLite",
            "kind": "sqlite",
            "database": "logistics.sqlite",
            "owner_person_id": "mei_sg",
            "query_person_ids": ["mei_sg", "farah_sg"],
            "location": "Singapore",
            "verify_connection": True,
        },
    )
    assert reg.status_code == 201, reg.text
    assert reg.json()["exposed_tables"] == [
        "logistics_db.freight_rates",
        "logistics_db.sku_tariffs",
    ]

    # 1. CTE pushdown across connected Postgres sales_db + connected SQLite logistics_db
    fx.sales_pg_tracker.statements.clear()
    cte_sql = (
        "WITH regional_orders AS ("
        "  SELECT region, COUNT(order_id) AS order_count, SUM(order_total_usd) AS sales_usd "
        "  FROM sales_db.orders GROUP BY region"
        ") "
        "SELECT f.region, r.order_count, r.sales_usd, f.rate_per_order_usd "
        "FROM logistics_db.freight_rates f "
        "JOIN regional_orders r ON f.region = r.region "
        "ORDER BY r.sales_usd DESC"
    )
    rig.as_person("farah_sg")
    res = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-query",
        json={"sql": cte_sql},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["rows"] == [
        {"region": "Jakarta", "order_count": 1, "sales_usd": 6500.0, "rate_per_order_usd": 175.0},
        {"region": "Johor", "order_count": 2, "sales_usd": 5760.0, "rate_per_order_usd": 85.0},
        {"region": "Bangkok", "order_count": 1, "sales_usd": 5100.0, "rate_per_order_usd": 140.0},
        {"region": "Singapore", "order_count": 1, "sales_usd": 4200.0, "rate_per_order_usd": 50.0},
    ]
    assert any('"orders"' in s and "GROUP BY" in s.upper() for s in fx.sales_pg_tracker.statements)
    pushed_ids = {pq["source_id"] for pq in body["pushed_queries"]}
    assert pushed_ids == {"src_sales_pg", "src_logistics_sqlite"}

    # 2. Flat cross-source join (no CTE): distributive pre-aggregation pushed down to sales_db!
    fx.sales_pg_tracker.statements.clear()
    flat_join_sql = (
        "SELECT st.tariff_band, SUM(ol.qty) AS total_qty, COUNT(ol.line_id) AS line_count "
        "FROM sales_db.order_lines ol "
        "JOIN logistics_db.sku_tariffs st ON ol.sku_code = st.sku_code "
        "GROUP BY st.tariff_band "
        "ORDER BY total_qty DESC"
    )
    res_flat = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-query",
        json={"sql": flat_join_sql},
    )
    assert res_flat.status_code == 200, res_flat.text
    flat_body = res_flat.json()
    assert flat_body["rows"] == [
        {"tariff_band": "ASEAN-ZERO", "total_qty": 230.0, "line_count": 3},
        {"tariff_band": "STAPLE-REDUCED", "total_qty": 190.0, "line_count": 2},
        {"tariff_band": "BEVERAGE-STD", "total_qty": 114.0, "line_count": 2},
    ]
    assert any(
        '"order_lines"' in s and "GROUP BY" in s.upper() and "_preagg_0" in s
        for s in fx.sales_pg_tracker.statements
    ), fx.sales_pg_tracker.statements


def test_people_map_and_requests_survive_dms_api_restart_and_migration(
    rig: _AppRig,
    shim: _LoopbackShim,
    tmp_path: Path,
) -> None:
    """Checks migration 0017 and that people, sources, permissions, and requests survive restart."""
    root = Path(__file__).resolve().parents[1]
    mig_path = root / "alembic" / "versions" / "0017_space_people_map.py"
    assert mig_path.is_file()
    spec = importlib.util.spec_from_file_location("mig_0017", mig_path)
    assert spec is not None and spec.loader is not None
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    assert mig.revision == MIGRATION_REVISION == "0017_space_people_map"
    assert mig.down_revision == "0016_onto_tag"

    fx = build_trading_company_space(rig.client, tmp_path)
    rig.as_person("farah_sg")
    patched = rig.client.patch(
        f"/v1/spaces/{fx.space_id}/data-requests/req_jkt_q3_sales",
        json={"status": "received"},
    )
    assert patched.status_code == 200

    # Simulate a complete dms-api process restart: drop all in-memory caches and build a fresh app
    space_map_store().clear_memory_cache()
    reset_inplace_cache()

    restarted_actor = {"actor": "farah_sg"}

    def _restarted_settings() -> Settings:
        return Settings(
            _env_file=None,  # type: ignore[call-arg]
            dms_ask_mode="live",
            dms_demo_fallback=False,
            dms_tenant_id=DEMO_TENANT,
            dms_actor_user_id=restarted_actor["actor"],
            dms_actor_role="steward",
        )

    restarted_app = create_app()
    restarted_app.state.ask_service = Executor(cortex=None, warehouse_path=rig.lake)
    restarted_app.state.cortex = None
    restarted_app.dependency_overrides[get_settings] = _restarted_settings
    restarted_client = TestClient(restarted_app)

    # 1. Custom Space + full people map + updated request statuses survived the restart
    space_res = restarted_client.get(f"/v1/spaces/{fx.space_id}")
    assert space_res.status_code == 200, space_res.text

    map_res = restarted_client.get(
        f"/v1/spaces/{fx.space_id}/people-map",
        params={"as_of_date": AS_OF_DATE},
    )
    assert map_res.status_code == 200, map_res.text
    snap = map_res.json()
    assert snap["counts"]["people"] == 12
    assert snap["counts"]["sources"] == 6
    assert snap["counts"]["requests_total"] == 5
    # Putri's Jakarta request was marked received before the restart, so only 2 remain pending
    assert snap["counts"]["requests_pending"] == 2
    assert {r["responsible_person_id"] for r in snap["pending_senders"]} == {
        "niran_bkk",
        "nurul_johor",
    }

    # 2. Connected DuckDB finance_db source and query permissions survived the restart
    fin_q = restarted_client.post(
        f"/v1/spaces/{fx.space_id}/inplace-query",
        json={"sql": "SELECT SUM(billed_usd) AS total FROM finance_db.invoices"},
    )
    assert fin_q.status_code == 200, fin_q.text
    assert fin_q.json()["rows"] == [{"total": 21560.0}]

    # 3. Somchai's permission denial on finance_db also survived the restart
    restarted_actor["actor"] = "somchai_bkk"
    shim.set_script(
        [
            _tool_call_reply("report_access_denied", {"source_id": "src_finance_invoices"}),
        ]
    )
    ask_res = restarted_client.post(
        "/v1/chat/ask",
        json={"question": "Show unpaid finance invoices", "space_id": fx.space_id},
    )
    assert ask_res.status_code == 200
    ask_env = ask_res.json()
    assert_envelope_valid(ask_env)
    assert ask_env["abstained"] is True
    assert ask_env["abstain_reason"] == "source_permission_denied"
    assert "Farah Lim" in ask_env["text"] and "#finance-hq" in ask_env["text"]


def test_dev_demo_persona_switching_header_and_production_refusal(
    rig: _AppRig,
    shim: _LoopbackShim,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """X-DMS-Act-As works in dev/demo modes and fails closed (403) in production."""
    fx = build_trading_company_space(rig.client, tmp_path)

    # 1. Default live mode WITHOUT DMS_DEMO_PERSONA=1 -> X-DMS-Act-As is refused with 403!
    forbidden_live = rig.client.get(
        f"/v1/spaces/{fx.space_id}/people-map",
        headers={"X-DMS-Act-As": "somchai_bkk"},
    )
    assert forbidden_live.status_code == 403
    assert forbidden_live.json()["detail"]["code"] == "persona_switch_forbidden"

    forbidden_ask = rig.client.post(
        "/v1/chat/ask",
        headers={"X-DMS-Act-As": "somchai_bkk"},
        json={"question": "Who owns Johor inventory?", "space_id": fx.space_id},
    )
    assert forbidden_ask.status_code == 403
    assert forbidden_ask.json()["detail"]["code"] == "persona_switch_forbidden"

    # 2. DMS_LLM_DIRECT=1 + DMS_DEMO_PERSONA=1 on demo tenant -> X-DMS-Act-As works per request!
    monkeypatch.setenv("DMS_DEMO_PERSONA", "1")
    map_somchai = rig.client.get(
        f"/v1/spaces/{fx.space_id}/people-map",
        headers={"X-DMS-Act-As": "somchai_bkk"},
    )
    assert map_somchai.status_code == 200
    assert map_somchai.json()["persona_switch_allowed"] is True
    assert map_somchai.json()["caller"]["person_id"] == "somchai_bkk"
    assert "src_finance_invoices" not in map_somchai.json()["caller"]["queryable_source_ids"]

    map_farah = rig.client.get(
        f"/v1/spaces/{fx.space_id}/people-map",
        headers={"X-DMS-Act-As": "farah_sg"},
    )
    assert map_farah.status_code == 200
    assert "src_finance_invoices" in map_farah.json()["caller"]["queryable_source_ids"]

    # Chat ask with X-DMS-Act-As: somchai_bkk is denied finance_db
    shim.set_script(
        [
            _tool_call_reply("report_access_denied", {"source_id": "src_finance_invoices"}),
        ]
    )
    ask_somchai = rig.client.post(
        "/v1/chat/ask",
        headers={"X-DMS-Act-As": "somchai_bkk"},
        json={"question": "Show finance_db invoices", "space_id": fx.space_id},
    )
    assert ask_somchai.status_code == 200
    assert ask_somchai.json()["abstain_reason"] == "source_permission_denied"

    # 3. DMS_ASK_MODE=demo and DMS_ASK_MODE=test also allow X-DMS-Act-As on demo tenant
    monkeypatch.delenv("DMS_DEMO_PERSONA", raising=False)
    for dev_mode in ("demo", "test"):
        monkeypatch.setenv("DMS_ASK_MODE", dev_mode)
        ok_dev = rig.client.get(
            f"/v1/spaces/{fx.space_id}/people-map",
            headers={"X-DMS-Act-As": "ali_johor"},
        )
        assert ok_dev.status_code == 200, (dev_mode, ok_dev.text)
        assert ok_dev.json()["caller"]["person_id"] == "ali_johor"

    # 4. NEVER allow switching in production: customer tenant, DMS_HARNESS_SEC=1, DMS_ENV=production
    monkeypatch.setenv("DMS_ASK_MODE", "demo")
    monkeypatch.setenv("DMS_DEMO_PERSONA", "1")
    monkeypatch.setenv("DMS_TENANT_ID", "11111111-2222-3333-4444-555555555555")
    prod_tenant = rig.client.get(
        f"/v1/spaces/{fx.space_id}/people-map",
        headers={"X-DMS-Act-As": "somchai_bkk"},
    )
    assert prod_tenant.status_code == 403
    assert prod_tenant.json()["detail"]["code"] == "persona_switch_forbidden"

    monkeypatch.setenv("DMS_TENANT_ID", DEMO_TENANT)
    monkeypatch.setenv("DMS_HARNESS_SEC", "1")
    sec_on = rig.client.get(
        f"/v1/spaces/{fx.space_id}/people-map",
        headers={"X-DMS-Act-As": "somchai_bkk"},
    )
    assert sec_on.status_code == 403

    monkeypatch.delenv("DMS_HARNESS_SEC", raising=False)
    monkeypatch.setenv("DMS_ENV", "production")
    prod_env = rig.client.get(
        f"/v1/spaces/{fx.space_id}/people-map",
        headers={"X-DMS-Act-As": "somchai_bkk"},
    )
    assert prod_env.status_code == 403


def test_real_per_user_identity_from_sso_auth_and_blocks_header_switch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shim: _LoopbackShim,
) -> None:
    """Real DMS_SSO=1 user tokens resolve per-person Space access and reject X-DMS-Act-As."""
    import dms_api.auth_sso as auth_sso
    import dms_api.routes.auth_sso as auth_routes
    import dms_api.routes.chat as chat_routes
    import dms_api.routes.space_ops as space_ops_routes
    import dms_api.routes.spaces as spaces_routes
    import dms_api.routes.studio as studio_routes
    from dms_api.tenant_scope import clear_for_tests

    lake = tmp_path / "sso_lake.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(lake))
    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", "sso-test-service-token")
    # SPACE-ACCESS-01: a signed-in person connects files from the operator's folder.
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(tmp_path))
    dw._SEEDED.clear()
    ensure_demo_warehouse(lake)
    auth_sso.reset_for_tests()
    clear_for_tests()
    get_settings.cache_clear()

    for mod in (auth_routes, chat_routes, space_ops_routes, spaces_routes, studio_routes):
        monkeypatch.setattr(mod, "compliance_gate", _allow_gate)

    try:
        auth_sso.provision_tenant(DEMO_TENANT, "Nusantara Trading")
        pw = "correct-horse-battery-99"
        auth_sso.provision_user(
            email="farah_sg@nusantara.example",
            password=pw,
            role="steward",
            tenant_id=DEMO_TENANT,
        )
        auth_sso.provision_user(
            email="somchai_bkk@nusantara.example",
            password=pw,
            role="analyst",
            tenant_id=DEMO_TENANT,
        )

        app = create_app()
        app.state.ask_service = Executor(cortex=None, warehouse_path=lake)
        app.state.cortex = None

        with TestClient(app) as client:
            farah_tok = client.post(
                "/v1/auth/login",
                json={"email": "farah_sg@nusantara.example", "password": pw},
            ).json()["token"]
            somchai_tok = client.post(
                "/v1/auth/login",
                json={"email": "somchai_bkk@nusantara.example", "password": pw},
            ).json()["token"]

            # Provision Space as Farah (steward)
            client.headers.update({"Authorization": f"Bearer {farah_tok}"})
            fx = build_trading_company_space(client, tmp_path)
            client.headers.pop("Authorization", None)
            # SPACE-ACCESS-01: Farah made the Space, so she is in it. Somchai is let in.
            app.state.space_store.set_member(fx.space_id, "somchai_bkk@nusantara.example", True)

            # Farah's SSO token resolves to farah_sg and can query finance_db
            farah_q = client.post(
                f"/v1/spaces/{fx.space_id}/inplace-query",
                headers={"Authorization": f"Bearer {farah_tok}"},
                json={"sql": "SELECT SUM(billed_usd) AS total FROM finance_db.invoices"},
            )
            assert farah_q.status_code == 200, farah_q.text
            assert farah_q.json()["rows"] == [{"total": 21560.0}]

            # Somchai's SSO token resolves to somchai_bkk and is denied finance_db on /chat/ask
            shim.set_script(
                [
                    _tool_call_reply("report_access_denied", {"source_id": "src_finance_invoices"}),
                ]
            )
            somchai_ask = client.post(
                "/v1/chat/ask",
                headers={"Authorization": f"Bearer {somchai_tok}"},
                json={"question": "Show finance invoices", "space_id": fx.space_id},
            )
            assert somchai_ask.status_code == 200, somchai_ask.text
            assert somchai_ask.json()["abstain_reason"] == "source_permission_denied"
            assert "Farah Lim" in somchai_ask.json()["text"]

            # Somchai cannot escalate to Farah via X-DMS-Act-As under DMS_SSO=1!
            escalate = client.post(
                "/v1/chat/ask",
                headers={
                    "Authorization": f"Bearer {somchai_tok}",
                    "X-DMS-Act-As": "farah_sg",
                },
                json={"question": "Show finance invoices", "space_id": fx.space_id},
            )
            assert escalate.status_code == 403
            assert escalate.json()["detail"]["code"] == "persona_switch_forbidden"
    finally:
        clear_for_tests()
        auth_sso.reset_for_tests()
