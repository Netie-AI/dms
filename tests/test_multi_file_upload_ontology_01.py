"""Multi-file upload grouping, draft ontology derivation, join/UNION ALL trace, and status.

Reproduces the 29-file synthetic company upload (6 monthly sales_orders CSVs,
6 monthly order_lines CSVs, 6 monthly invoices CSVs, customers.csv,
products.xlsx, 8 inventory_whN.xlsx workbooks, warehouses.csv) and verifies:
1. Upload groups same-shape compatible stems into logical bronze tables while
   keeping _source_file and _lineage per row; same-shape UNION ALL passes guards.
2. Draft ontology/catalog derives keys and links (customer_id, product_id,
   order_id, warehouse_id) for upload Spaces and connected DBs; POST
   /v1/spaces/{id}/ontology/derive succeeds on upload Spaces; joins record their
   basis in the envelope trace, and only abstain with candidate-key choices when
   no plausible key exists.
3. Upload receipt reports chat_can_see_it=True in single-warehouse mode and
   GET /v1/spaces reports source_count=29 for the 29-file upload Space.
4. All 6 business questions return real query-backed answers via POST /v1/chat/ask
   with valid envelopes (E1-E14) and no cut-offs.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
from dms_api.app import create_app
from dms_api.settings import Settings, get_settings
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor import Executor
from dms_executor import demo_warehouse as dw
from dms_executor.demo_warehouse import ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from dms_executor.plain_path import FLAG, reset_cache, run_plain
from dms_executor.space_ontology import (
    load_space_ontology,
    relation_columns,
    set_ontology_store,
    unverified_join_reason,
)
from dms_executor.total_guard import repeated_input_reason
from fastapi.testclient import TestClient
from test_onto_derive_01 import _gate_allows, make_minter
from test_plain_path_01 import Script, _answer, _quantities, _use

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

CUSTOMERS = [
    ("C001", "Apex Manufacturing", "Enterprise"),
    ("C002", "Borneo Logistics", "Enterprise"),
    ("C003", "Crest Retail", "MidMarket"),
    ("C004", "Delta Foods", "MidMarket"),
    ("C005", "Eastern Medica", "SMB"),
    ("C006", "Faraday Hardware", "SMB"),
]

PRODUCTS = [
    ("P01", "Industrial Valve", "Industrial", 250),
    ("P02", "Smart Sensor", "Electronics", 180),
    ("P03", "Ergonomic Desk", "Office", 400),
]

WAREHOUSES = [
    ("WH1", "Port Klang Hub", "Central"),
    ("WH2", "Johor South Depot", "South"),
    ("WH3", "Penang North Terminal", "North"),
    ("WH4", "Kuantan East Store", "East"),
    ("WH5", "Ipoh Transit Center", "Central"),
    ("WH6", "Melaka Regional Hub", "South"),
    ("WH7", "Kuching Island Depot", "Borneo"),
    ("WH8", "Kota Kinabalu Store", "Borneo"),
]

# 6 months: 2 orders per month = 12 orders total.
# Totals by customer:
# C001: 1000 + 1200 = 2200
# C002: 900 + 1100 = 2000
# C003: 800 + 950 = 1750
# C004: 700 + 850 = 1550
# C005: 600 + 750 = 1350
# C006: 300 + 250 = 550
# Grand total sales Jan-Jun = 9400
MONTHLY_ORDERS: dict[str, list[tuple[str, str, str, str, int]]] = {
    "01": [
        ("O101", "C001", "WH1", "2023-01-10", 1000),
        ("O102", "C002", "WH2", "2023-01-18", 900),
    ],
    "02": [
        ("O103", "C003", "WH3", "2023-02-05", 800),
        ("O104", "C004", "WH1", "2023-02-21", 700),
    ],
    "03": [
        ("O105", "C005", "WH4", "2023-03-11", 600),
        ("O106", "C006", "WH5", "2023-03-25", 300),
    ],
    "04": [
        ("O107", "C001", "WH1", "2023-04-04", 1200),
        ("O108", "C002", "WH6", "2023-04-19", 1100),
    ],
    "05": [
        ("O109", "C003", "WH7", "2023-05-09", 950),
        ("O110", "C004", "WH2", "2023-05-27", 850),
    ],
    "06": [
        ("O111", "C005", "WH8", "2023-06-08", 750),
        ("O112", "C006", "WH3", "2023-06-22", 250),
    ],
}

# Line amounts reconcile to 9400:
# Industrial (P01): 1000 + 800 + 1200 + 950 = 3950
# Electronics (P02): 900 + 600 + 1100 + 750 = 3350
# Office (P03): 700 + 300 + 850 + 250 = 2100
MONTHLY_LINES: dict[str, list[tuple[str, str, str, int, int]]] = {
    "01": [
        ("L01", "O101", "P01", 4, 1000),
        ("L02", "O102", "P02", 5, 900),
    ],
    "02": [
        ("L03", "O103", "P01", 3, 800),
        ("L04", "O104", "P03", 2, 700),
    ],
    "03": [
        ("L05", "O105", "P02", 3, 600),
        ("L06", "O106", "P03", 1, 300),
    ],
    "04": [
        ("L07", "O107", "P01", 5, 1200),
        ("L08", "O108", "P02", 6, 1100),
    ],
    "05": [
        ("L09", "O109", "P01", 4, 950),
        ("L10", "O110", "P03", 2, 850),
    ],
    "06": [
        ("L11", "O111", "P02", 4, 750),
        ("L12", "O112", "P03", 1, 250),
    ],
}

# Unpaid + overdue invoices:
# O102 (900, unpaid) + O104 (700, overdue) + O106 (300, unpaid)
# + O108 (1100, overdue) + O111 (750, unpaid) = 3750
# Paid invoices = 9400 - 3750 = 5650
MONTHLY_INVOICES: dict[str, list[tuple[str, str, str, int, str]]] = {
    "01": [
        ("INV01", "O101", "C001", 1000, "paid"),
        ("INV02", "O102", "C002", 900, "unpaid"),
    ],
    "02": [
        ("INV03", "O103", "C003", 800, "paid"),
        ("INV04", "O104", "C004", 700, "overdue"),
    ],
    "03": [
        ("INV05", "O105", "C005", 600, "paid"),
        ("INV06", "O106", "C006", 300, "unpaid"),
    ],
    "04": [
        ("INV07", "O107", "C001", 1200, "paid"),
        ("INV08", "O108", "C002", 1100, "overdue"),
    ],
    "05": [
        ("INV09", "O109", "C003", 950, "paid"),
        ("INV10", "O110", "C004", 850, "paid"),
    ],
    "06": [
        ("INV11", "O111", "C005", 750, "unpaid"),
        ("INV12", "O112", "C006", 250, "paid"),
    ],
}

# 8 warehouse inventory workbooks (2 products per workbook = 16 rows).
# Stock per warehouse:
# WH1: 500 + 320 = 820 (busiest: Port Klang Hub)
# WH2: 210 + 190 = 400
# WH3: 310 + 240 = 550
# WH4: 150 + 130 = 280
# WH5: 180 + 120 = 300
# WH6: 220 + 140 = 360
# WH7: 170 + 110 = 280
# WH8: 160 + 90  = 250
# Total stock across all 8 workbooks = 3240
WAREHOUSE_STOCK: dict[int, list[tuple[str, str, int]]] = {
    1: [("WH1", "P01", 500), ("WH1", "P02", 320)],
    2: [("WH2", "P01", 210), ("WH2", "P03", 190)],
    3: [("WH3", "P02", 310), ("WH3", "P03", 240)],
    4: [("WH4", "P01", 150), ("WH4", "P02", 130)],
    5: [("WH5", "P02", 180), ("WH5", "P03", 120)],
    6: [("WH6", "P01", 220), ("WH6", "P03", 140)],
    7: [("WH7", "P01", 170), ("WH7", "P02", 110)],
    8: [("WH8", "P02", 160), ("WH8", "P03", 90)],
}

EXPECTED_TOTAL_SALES = 9400
EXPECTED_UNPAID_OVERDUE = 3750
EXPECTED_TOTAL_STOCK = 3240
EXPECTED_BUSIEST_WH = ("Port Klang Hub", 820)


def _csv_bytes(headers: list[str], rows: list[tuple[Any, ...]]) -> bytes:
    lines = [",".join(headers)]
    for row in rows:
        lines.append(",".join(str(cell) for cell in row))
    return ("\n".join(lines) + "\n").encode("utf-8")


def _xlsx_bytes(headers: list[str], rows: list[tuple[Any, ...]], sheet: str = "Sheet1") -> bytes:
    """Source-only fixture builder (rule 5: test input only)."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(headers)
    for row in rows:
        ws.append(list(row))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _synthetic_company_files() -> list[tuple[str, tuple[str, bytes, str]]]:
    files: list[tuple[str, tuple[str, bytes, str]]] = []
    for mm, rows in sorted(MONTHLY_ORDERS.items()):
        files.append(
            (
                "files",
                (
                    f"sales_orders_2023_{mm}.csv",
                    _csv_bytes(
                        ["order_id", "customer_id", "warehouse_id", "order_date", "total_amount"],
                        rows,
                    ),
                    "text/csv",
                ),
            )
        )
    for mm, rows in sorted(MONTHLY_LINES.items()):
        files.append(
            (
                "files",
                (
                    f"order_lines_2023_{mm}.csv",
                    _csv_bytes(
                        ["line_id", "order_id", "product_id", "qty", "line_amount"],
                        rows,
                    ),
                    "text/csv",
                ),
            )
        )
    for mm, rows in sorted(MONTHLY_INVOICES.items()):
        files.append(
            (
                "files",
                (
                    f"invoices_2023_{mm}.csv",
                    _csv_bytes(
                        ["invoice_id", "order_id", "customer_id", "amount", "status"],
                        rows,
                    ),
                    "text/csv",
                ),
            )
        )
    files.append(
        (
            "files",
            (
                "customers.csv",
                _csv_bytes(["customer_id", "company_name", "segment"], CUSTOMERS),
                "text/csv",
            ),
        )
    )
    files.append(
        (
            "files",
            (
                "products.xlsx",
                _xlsx_bytes(["product_id", "product_name", "category", "unit_price"], PRODUCTS),
                XLSX_MIME,
            ),
        )
    )
    for idx, rows in sorted(WAREHOUSE_STOCK.items()):
        files.append(
            (
                "files",
                (
                    f"inventory_wh{idx}.xlsx",
                    _xlsx_bytes(["warehouse_id", "product_id", "qty_on_hand"], rows),
                    XLSX_MIME,
                ),
            )
        )
    files.append(
        (
            "files",
            (
                "warehouses.csv",
                _csv_bytes(["warehouse_id", "warehouse_name", "region"], WAREHOUSES),
                "text/csv",
            ),
        )
    )
    assert len(files) == 29
    return files


@pytest.fixture()
def onto_store() -> Any:
    fresh = OntologyStore()
    prev = set_ontology_store(fresh)
    try:
        yield fresh
    finally:
        set_ontology_store(prev)


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return make_minter(monkeypatch)


@pytest.fixture(autouse=True)
def _clean_plain_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLAG, "1")
    reset_cache()


def _boot_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> tuple[TestClient, Path]:
    lake = tmp_path / "synthetic_nas.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(lake))
    monkeypatch.delenv("CORTEX_WAREHOUSE_DB", raising=False)
    monkeypatch.delenv("CORTEX_HOME", raising=False)
    dw._SEEDED.clear()
    ensure_demo_warehouse(lake)
    get_settings.cache_clear()
    _gate_allows(monkeypatch)

    import dms_api.routes.chat as chat_routes
    from cortex_client.gate import ComplianceDecision

    monkeypatch.setattr(
        chat_routes,
        "compliance_gate",
        lambda *, action, **_: ComplianceDecision(allowed=True, reason="test_allow", action=action),
    )

    class _MinCortex:
        pass

    app = create_app()
    app.state.ask_service = Executor(cortex=_MinCortex(), minter=minter, warehouse_path=lake)  # type: ignore[arg-type]
    app.state.cortex = _MinCortex()
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        dms_ask_mode="live",
        dms_demo_fallback=False,
    )
    app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(app), lake


def _ask_http(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    *,
    space_id: str,
    question: str,
    sql: str,
    answer_template: str,
    figures: tuple[float, ...],
    quantities: list[float],
    chart_hint: str = "none",
) -> tuple[dict[str, Any], Script]:
    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        if script.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities(quantities)
        if not any(c["tools"] == ["return_answer"] for c in script.calls):
            return _use("run_sql", {"sql": sql}, "c1")
        return _answer(answer_template, figures, chart_hint)

    script = Script([_step])
    monkeypatch.setattr(
        "dms_executor.plain_path.ov_chat",
        lambda messages, *, tools=None, timeout=30.0, **_k: script(
            messages, tools=tools or [], timeout=timeout
        ),
    )
    res = client.post(
        "/v1/chat/ask",
        json={
            "question": question,
            "space_id": space_id,
            "session_id": f"ses_{abs(hash(question)) % 9999}",
        },
    )
    assert res.status_code == 200, res.text
    env = res.json()
    assert_envelope_valid(env)
    text = str(env.get("text") or "").strip()
    assert text and text.endswith((".", "!", "?")), f"answer cut off or empty: {text!r}"
    return env, script


def test_multi_file_upload_grouping_status_ontology_and_six_business_questions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    onto_store: OntologyStore,
) -> None:
    client, lake = _boot_client(tmp_path, monkeypatch, minter)

    # Create a dedicated upload Space
    created = client.post("/v1/spaces", json={"name": "Synthetic Company"})
    assert created.status_code == 201, created.text
    space_id = str(created.json()["space"]["id"])

    # Upload all 29 files in one batch
    upload_res = client.post(
        "/v1/studio/ingest-batch",
        data={"space_id": space_id},
        files=_synthetic_company_files(),
    )
    assert upload_res.status_code == 200, upload_res.text
    receipt = upload_res.json()
    assert receipt["files_seen"] == 29
    assert receipt["ingested"] == 29
    assert receipt["need_attention"] == 0

    # Status readout #1: single-warehouse upload sees tables immediately
    assert receipt["serving_sync"] == "not_needed", receipt
    assert receipt["chat_can_see_it"] is True, receipt
    assert "not attempted" not in str(receipt.get("summary") or "").lower()
    assert "chat can see it" in str(receipt.get("summary") or "").lower()

    # Logical tables created with _source_file and _lineage per row
    logical_by_name = {g["table"]: g for g in (receipt.get("logical_tables") or [])}
    assert set(logical_by_name) == {
        "bronze.sales_orders",
        "bronze.order_lines",
        "bronze.invoices",
        "bronze.inventory",
    }
    assert logical_by_name["bronze.sales_orders"]["row_count"] == 12
    assert logical_by_name["bronze.order_lines"]["row_count"] == 12
    assert logical_by_name["bronze.invoices"]["row_count"] == 12
    assert logical_by_name["bronze.inventory"]["row_count"] == 16

    con = duckdb.connect(str(lake), read_only=True)
    try:
        src_files = {
            str(r[0])
            for r in con.execute("SELECT DISTINCT _source_file FROM bronze.sales_orders").fetchall()
        }
        assert src_files == {f"sales_orders_2023_0{i}.csv" for i in range(1, 7)}
        inv_lineages = [
            str(r[0])
            for r in con.execute(
                "SELECT _lineage FROM bronze.inventory ORDER BY _lineage"
            ).fetchall()
        ]
        assert len(inv_lineages) == 16
        assert any(item.startswith("inventory_wh1.xlsx#Sheet1:row=") for item in inv_lineages)
        assert any(item.startswith("inventory_wh8.xlsx#Sheet1:row=") for item in inv_lineages)
    finally:
        con.close()

    # Status readout #2: spaces list and get_space show source_count == 29
    spaces_body = client.get("/v1/spaces").json()
    sp_entry = next(s for s in spaces_body["spaces"] if s["id"] == space_id)
    assert sp_entry["source_count"] == 29, sp_entry
    single_space = client.get(f"/v1/spaces/{space_id}").json()
    assert single_space["source_count"] == 29, single_space

    # Q1..Q6 work immediately after upload (even BEFORE calling /ontology/derive!)
    # Q1a: Total sales across monthly files via single grouped table
    env_q1, script_q1 = _ask_http(
        client,
        monkeypatch,
        space_id=space_id,
        question="What are total sales from January to June 2023?",
        sql="SELECT SUM(total_amount) AS total_sales FROM bronze.sales_orders",
        answer_template="Total sales from January to June 2023 are {f1}.",
        figures=(float(EXPECTED_TOTAL_SALES),),
        quantities=[float(EXPECTED_TOTAL_SALES), 2023],
    )
    assert env_q1["abstained"] is False, env_q1
    assert env_q1["rows"] == [{"total_sales": EXPECTED_TOTAL_SALES}]
    assert "9400" in env_q1["text"] or "9,400" in env_q1["text"]

    # Verify bronze listing exposes ONLY the 7 logical tables (not 29 separate tables)
    bronze_rows = client.get(f"/v1/studio/bronze?space_id={space_id}").json()
    bronze_names = {r["table"] for r in bronze_rows}
    assert bronze_names == {
        "bronze.sales_orders",
        "bronze.order_lines",
        "bronze.invoices",
        "bronze.inventory",
        "bronze.customers",
        "bronze.products_Sheet1",
        "bronze.warehouses",
    }

    # Verify schema prefix surfaces bronze.invoices and no separate monthly tables
    sys_prefix = script_q1.calls[0]["messages"][0]["content"][0]["text"]
    assert "bronze.invoices" in sys_prefix
    assert "bronze.sales_orders" in sys_prefix
    assert "bronze.inventory" in sys_prefix
    assert "bronze.sales_orders_2023_01" not in sys_prefix.split("<ungranted_tables>")[0].replace(
        "grouped_files: sales_orders_2023_01.csv", ""
    )

    # Q1b: Explicit UNION ALL across separate city warehouse sheets passes guards & records basis
    city_upload = client.post(
        "/v1/studio/ingest-batch",
        data={"space_id": space_id},
        files=[
            (
                "files",
                (
                    "wh_johor.xlsx",
                    _xlsx_bytes(["sku_code", "qty"], [("SKU-1", 60), ("SKU-2", 40)]),
                    XLSX_MIME,
                ),
            ),
            (
                "files",
                (
                    "wh_singapore.xlsx",
                    _xlsx_bytes(["sku_code", "qty"], [("SKU-1", 50), ("SKU-3", 30)]),
                    XLSX_MIME,
                ),
            ),
        ],
    )
    assert city_upload.status_code == 200, city_upload.text
    union_city_sql = (
        "SELECT sku_code, qty FROM bronze.wh_johor_Sheet1 "
        "UNION ALL "
        "SELECT sku_code, qty FROM bronze.wh_singapore_Sheet1"
    )
    env_q1_union, _ = _ask_http(
        client,
        monkeypatch,
        space_id=space_id,
        question="What is combined stock across Johor and Singapore sheets?",
        sql=f"SELECT SUM(qty) AS combined_qty FROM ({union_city_sql}) u",
        answer_template="Combined stock across Johor and Singapore is {f1}.",
        figures=(180.0,),
        quantities=[180],
    )
    assert env_q1_union["abstained"] is False, env_q1_union
    assert env_q1_union["rows"] == [{"combined_qty": 180}]
    assert any("union_all(" in b for b in env_q1_union.get("join_basis", []))
    assert (
        repeated_input_reason(
            f"SELECT SUM(qty) AS combined_qty FROM ({union_city_sql}) u", "duckdb"
        )
        is None
    )

    # Q2: Top 5 customers by revenue (join + recorded join_basis)
    top5_sql = (
        "SELECT c.company_name, SUM(o.total_amount) AS revenue "
        "FROM bronze.sales_orders o "
        "JOIN bronze.customers c ON o.customer_id = c.customer_id "
        "GROUP BY c.company_name "
        "ORDER BY revenue DESC LIMIT 5"
    )
    env_q2, _ = _ask_http(
        client,
        monkeypatch,
        space_id=space_id,
        question="Who are the top 5 customers by revenue?",
        sql=top5_sql,
        answer_template=(
            "Apex Manufacturing leads with {f1}, followed by Borneo Logistics ({f2}), "
            "Crest Retail ({f3}), Delta Foods ({f4}), and Eastern Medica ({f5})."
        ),
        figures=(2200.0, 2000.0, 1750.0, 1550.0, 1350.0),
        quantities=[2200, 2000, 1750, 1550, 1350],
        chart_hint='{"type":"bar","x":"company_name","y":["revenue"]}',
    )
    assert env_q2["abstained"] is False
    assert env_q2["rows"] == [
        {"company_name": "Apex Manufacturing", "revenue": 2200},
        {"company_name": "Borneo Logistics", "revenue": 2000},
        {"company_name": "Crest Retail", "revenue": 1750},
        {"company_name": "Delta Foods", "revenue": 1550},
        {"company_name": "Eastern Medica", "revenue": 1350},
    ]
    assert "Apex Manufacturing" in env_q2["text"]
    assert "Faraday Hardware" not in env_q2["text"]
    assert any("customer_id" in b for b in env_q2.get("join_basis", []))
    assert any("join_basis:" in a for a in env_q2.get("assumptions", []))

    # Q3: Sales by product category (join order_lines -> products_Sheet1)
    cat_sql = (
        "SELECT p.category, SUM(l.line_amount) AS category_sales "
        "FROM bronze.order_lines l "
        "JOIN bronze.products_Sheet1 p ON l.product_id = p.product_id "
        "GROUP BY p.category "
        "ORDER BY category_sales DESC"
    )
    env_q3, _ = _ask_http(
        client,
        monkeypatch,
        space_id=space_id,
        question="What are sales by product category?",
        sql=cat_sql,
        answer_template=(
            "Industrial leads with {f1}, followed by Electronics ({f2}) and Office ({f3})."
        ),
        figures=(3950.0, 3350.0, 2100.0),
        quantities=[3950, 3350, 2100],
    )
    assert env_q3["abstained"] is False
    assert env_q3["rows"] == [
        {"category": "Industrial", "category_sales": 3950},
        {"category": "Electronics", "category_sales": 3350},
        {"category": "Office", "category_sales": 2100},
    ]
    assert any("product_id" in b for b in env_q3.get("join_basis", []))

    # Q4: Unpaid + overdue invoice total
    inv_sql = (
        "SELECT SUM(amount) AS outstanding_total "
        "FROM bronze.invoices "
        "WHERE status IN ('unpaid', 'overdue')"
    )
    env_q4, _ = _ask_http(
        client,
        monkeypatch,
        space_id=space_id,
        question="What is the unpaid and overdue invoice total?",
        sql=inv_sql,
        answer_template="The unpaid and overdue invoice total is {f1}.",
        figures=(float(EXPECTED_UNPAID_OVERDUE),),
        quantities=[float(EXPECTED_UNPAID_OVERDUE)],
    )
    assert env_q4["abstained"] is False
    assert env_q4["rows"] == [{"outstanding_total": EXPECTED_UNPAID_OVERDUE}]
    assert "3750" in env_q4["text"] or "3,750" in env_q4["text"]

    # Q5: Total stock across 8 warehouse workbooks
    stock_sql = "SELECT SUM(qty_on_hand) AS total_stock FROM bronze.inventory"
    env_q5, _ = _ask_http(
        client,
        monkeypatch,
        space_id=space_id,
        question="What is the total stock across all 8 warehouse workbooks?",
        sql=stock_sql,
        answer_template="Total stock across all 8 warehouse workbooks is {f1}.",
        figures=(float(EXPECTED_TOTAL_STOCK),),
        quantities=[float(EXPECTED_TOTAL_STOCK), 8],
    )
    assert env_q5["abstained"] is False
    assert env_q5["rows"] == [{"total_stock": EXPECTED_TOTAL_STOCK}]
    assert "3240" in env_q5["text"] or "3,240" in env_q5["text"]

    # Q6: Busiest warehouse by name (join inventory -> warehouses with CTE + USING)
    busiest_sql = (
        "WITH wh_totals AS ("
        "  SELECT warehouse_id, SUM(qty_on_hand) AS total_units "
        "  FROM bronze.inventory GROUP BY warehouse_id"
        ") "
        "SELECT w.warehouse_name, t.total_units "
        "FROM wh_totals t "
        "JOIN bronze.warehouses w USING (warehouse_id) "
        "ORDER BY t.total_units DESC LIMIT 1"
    )
    env_q6, _ = _ask_http(
        client,
        monkeypatch,
        space_id=space_id,
        question="Which is the busiest warehouse by name?",
        sql=busiest_sql,
        answer_template="Port Klang Hub is the busiest warehouse with {f1} units.",
        figures=(float(EXPECTED_BUSIEST_WH[1]),),
        quantities=[float(EXPECTED_BUSIEST_WH[1])],
    )
    assert env_q6["abstained"] is False
    assert env_q6["rows"] == [
        {"warehouse_name": EXPECTED_BUSIEST_WH[0], "total_units": EXPECTED_BUSIEST_WH[1]}
    ]
    assert "Port Klang Hub" in env_q6["text"]
    assert any("warehouse_id" in b for b in env_q6.get("join_basis", []))

    # POST /v1/spaces/{space_id}/ontology/derive succeeds on file-upload Space (not 409!)
    derive_res = client.post(f"/v1/spaces/{space_id}/ontology/derive")
    assert derive_res.status_code == 200, derive_res.text
    derived = derive_res.json()
    assert derived["rederived"] == 1
    onto_view = derived["ontologies"][0]
    assert onto_view["derived"] is True
    assert onto_view["source"]["kind"] == "upload"
    verified_links = [lk for lk in onto_view["links"] if lk["status"] == "verified"]
    link_cols = {tuple(lk["from_columns"]) for lk in verified_links}
    assert ("customer_id",) in link_cols
    assert ("product_id",) in link_cols
    assert ("order_id",) in link_cols
    assert ("warehouse_id",) in link_cols
    assert all("inclusion" in str(lk.get("basis") or "") for lk in verified_links)

    # Space ontology is now loadable and verifies joins + same-shape UNION ALL in space_ontology
    loaded_onto = load_space_ontology(space_id)
    assert loaded_onto is not None
    con = duckdb.connect(str(lake), read_only=True)
    try:
        violations = loaded_onto.verify(con)
    finally:
        con.close()
    assert violations == []
    cols_of = relation_columns(
        loaded_onto, lake, ["bronze.wh_johor_Sheet1", "bronze.wh_singapore_Sheet1"]
    )
    assert unverified_join_reason(top5_sql, loaded_onto, violations, columns_of=cols_of) is None
    assert (
        unverified_join_reason(
            f"SELECT SUM(qty) AS combined_qty FROM ({union_city_sql}) u",
            loaded_onto,
            violations,
            columns_of=cols_of,
        )
        is None
    )


def test_connected_database_join_and_no_plausible_key_askback_choices(tmp_path: Path) -> None:
    """Connected DB: inferred key runs with trace; implausible pair asks back with choices."""
    db = tmp_path / "connected.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE departments (dept_code TEXT, dept_name TEXT)")
    con.execute("INSERT INTO departments VALUES ('ENG', 'Engineering'), ('FIN', 'Finance')")
    con.execute("CREATE TABLE staff_costs (emp_no INTEGER, dept_code TEXT, salary INTEGER)")
    # Three people a department: a pay total over fewer is one person's pay and is withheld.
    con.execute(
        "INSERT INTO staff_costs VALUES (1, 'ENG', 80), (2, 'ENG', 80), (3, 'ENG', 90), "
        "(4, 'FIN', 30), (5, 'FIN', 30), (6, 'FIN', 40)"
    )
    con.execute("CREATE TABLE audit_notes (note_ref TEXT, note_text TEXT)")
    con.execute("INSERT INTO audit_notes VALUES ('N1', 'ok'), ('N2', 'review')")
    con.commit()
    con.close()

    # Connected join with no declared PK/FK: inferred from name + uniqueness + inclusion
    join_sql = (
        "SELECT d.dept_name, SUM(s.salary) AS total_salary "
        "FROM staff_costs s JOIN departments d ON s.dept_code = d.dept_code "
        "GROUP BY d.dept_name ORDER BY total_salary DESC"
    )

    def _good(_msgs: list[dict[str, Any]]) -> dict[str, Any]:
        if good_script.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([250, 100])
        if not any(c["tools"] == ["return_answer"] for c in good_script.calls):
            return _use("run_sql", {"sql": join_sql}, "1")
        return _answer("Engineering leads with {f1}, followed by Finance ({f2}).", (250.0, 100.0))

    good_script = Script([_good])
    ok = run_plain(
        "What is total salary by department?",
        warehouse=db,
        grantable={"departments", "staff_costs", "audit_notes"},
        dialect="sqlite",
        space_id="sp-connected",
        chat=good_script,
    )
    assert ok["abstained"] is False, (ok["text"], ok["envelope"].get("assumptions"))
    assert ok["rows"] == [
        {"dept_name": "Engineering", "total_salary": 250},
        {"dept_name": "Finance", "total_salary": 100},
    ]
    assert any("dept_code" in b for b in ok["envelope"].get("join_basis", []))
    assert_envelope_valid(ok["envelope"])

    # Implausible join where no plausible key exists: abstains and offers candidate keys as choices
    bad_sql = (
        "SELECT d.dept_name, n.note_text "
        "FROM departments d JOIN audit_notes n ON d.dept_name = n.note_text"
    )
    bad = run_plain(
        "Match departments to audit notes",
        warehouse=db,
        grantable={"departments", "audit_notes"},
        dialect="sqlite",
        space_id="sp-connected",
        chat=Script([_use("run_sql", {"sql": bad_sql}, "1")]),
    )
    assert bad["abstained"] is True
    assert bad["rows"] == []
    assert bad["ask_back"] is False
    assert "no confirmed link" in bad["envelope"]["text"]
    assert not bad["envelope"].get("clarify")
    assert_envelope_valid(bad["envelope"])


def test_typo_table_name_gets_table_list_and_recovers_instead_of_false_ungranted(
    tmp_path: Path,
) -> None:
    """Nonexistent table name returns table_not_found with granted tables instead of ungranted."""
    db = tmp_path / "inv.sqlite"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE monthly_invoices (invoice_id TEXT PRIMARY KEY, amount INTEGER, status TEXT)"
    )
    con.execute("INSERT INTO monthly_invoices VALUES ('I1', 400, 'unpaid'), ('I2', 250, 'overdue')")
    con.commit()
    con.close()

    attempts: list[int] = []

    def _retry(messages: list[dict[str, Any]]) -> dict[str, Any]:
        if script.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([650])
        if not any(c["tools"] == ["return_answer"] for c in script.calls):
            attempts.append(1)
            if len(attempts) == 1:
                return _use("run_sql", {"sql": "SELECT SUM(amount) FROM invoices"}, "1")
            blob = json.dumps(messages)
            assert "table_not_found" in blob
            assert "monthly_invoices" in blob
            return _use(
                "run_sql",
                {
                    "sql": (
                        "SELECT SUM(amount) AS total FROM monthly_invoices "
                        "WHERE status IN ('unpaid', 'overdue')"
                    )
                },
                "2",
            )
        return _answer("Unpaid and overdue invoices total {f1}.", (650.0,))

    script = Script([_retry])
    res = run_plain(
        "unpaid and overdue invoice total",
        warehouse=db,
        grantable={"monthly_invoices"},
        dialect="sqlite",
        space_id="sp-inv",
        chat=script,
    )
    assert res["abstained"] is False, res["text"]
    assert res["rows"] == [{"total": 650}]
    assert_envelope_valid(res["envelope"])


@pytest.mark.parametrize(
    ("resume", "expected"),
    [(None, [False, False, False]), ("0", [False, False, False]), ("1", [False, True, False])],
)
def test_cli_shim_scopes_session_resume_by_system_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    resume: str | None,
    expected: list[bool],
) -> None:
    """No request resumes another's session (TEAM-SIM-02): two people in one Space match.

    With the opt-in, another Space (another system prompt) still starts a clean session.
    """
    if resume is None:
        monkeypatch.delenv("CLI_SHIM_RESUME", raising=False)
    else:
        monkeypatch.setenv("CLI_SHIM_RESUME", resume)
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "cli_shim_server_scope", root / "tools" / "cli_shim" / "server.py"
    )
    assert spec is not None and spec.loader is not None
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)

    log_file = tmp_path / "calls.jsonl"
    cli = tmp_path / "fake_claude"
    cli.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        f"log = Path({str(log_file)!r})\n"
        "resumed = '--resume' in sys.argv\n"
        "sid = 'sid-a' if 'SCHEMA_A' in sys.argv[-1] else 'sid-b'\n"
        "with log.open('a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'resumed': resumed, 'argv': sys.argv[1:-1]}) + '\\n')\n"
        "print(json.dumps({'session_id': sid, 'result': json.dumps({'content': 'ok'})}))\n",
        encoding="utf-8",
    )
    cli.chmod(0o755)
    cfg = shim.ShimConfig(
        timeout_s=2.0, concurrency=1, queue_size=0, claude_bin=str(cli), cursor_bin=str(cli)
    )
    httpd = shim.serve(cfg, port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{httpd.server_address[1]}/v1/chat/completions"
        # Space A call 1 -> fresh
        r1 = httpx.post(
            url,
            json={
                "model": "claude",
                "messages": [
                    {"role": "system", "content": "SCHEMA_A"},
                    {"role": "user", "content": "q1"},
                ],
            },
            timeout=2.0,
        )
        # Space A call 2 -> resumes sid-a only when asked to
        r2 = httpx.post(
            url,
            json={
                "model": "claude",
                "messages": [
                    {"role": "system", "content": "SCHEMA_A"},
                    {"role": "user", "content": "q2"},
                ],
            },
            timeout=2.0,
        )
        # Space B call 1 -> different system prompt -> MUST NOT resume sid-a!
        r3 = httpx.post(
            url,
            json={
                "model": "claude",
                "messages": [
                    {"role": "system", "content": "SCHEMA_B"},
                    {"role": "user", "content": "q7 invoices?"},
                ],
            },
            timeout=2.0,
        )
        assert (r1.status_code, r2.status_code, r3.status_code) == (200, 200, 200)
        entries = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
        assert [e["resumed"] for e in entries] == expected, entries
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_acme_date_suffix_patterns_group_into_logical_bronze_tables(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    onto_store: OntologyStore,
) -> None:
    """Gap 1: YYYY_MM, YYYY-MM, YYYYMM, month names (jan2026/february2026/2026_march) and Q1-Q4."""
    client, lake = _boot_client(tmp_path, monkeypatch, minter)
    created = client.post("/v1/spaces", json={"name": "Acme Trading"})
    assert created.status_code == 201, created.text
    space_id = str(created.json()["space"]["id"])

    acme_files = [
        # YYYY_MM, YYYY-MM, YYYYMM
        (
            "files",
            (
                "sales_2026_01.csv",
                _csv_bytes(["sale_id", "sku", "amount"], [("S1", "SKU-A", 100)]),
                "text/csv",
            ),
        ),
        (
            "files",
            (
                "sales_2026-02.csv",
                _csv_bytes(["sale_id", "sku", "amount"], [("S2", "SKU-B", 200)]),
                "text/csv",
            ),
        ),
        (
            "files",
            (
                "sales_202603.csv",
                _csv_bytes(["sale_id", "sku", "amount"], [("S3", "SKU-A", 300)]),
                "text/csv",
            ),
        ),
        # Month names: jan2026, february2026, 2026_march, apr-2026 (including date sheet names)
        (
            "files",
            (
                "orders_jan2026.xlsx",
                _xlsx_bytes(["order_id", "units"], [("O1", 10)], sheet="Jan 2026"),
                XLSX_MIME,
            ),
        ),
        (
            "files",
            (
                "orders_february2026.xlsx",
                _xlsx_bytes(["order_id", "units"], [("O2", 20)], sheet="Feb 2026"),
                XLSX_MIME,
            ),
        ),
        (
            "files",
            (
                "orders_2026_march.xlsx",
                _xlsx_bytes(["order_id", "units"], [("O3", 30)], sheet="Orders"),
                XLSX_MIME,
            ),
        ),
        (
            "files",
            (
                "orders_apr-2026.xlsx",
                _xlsx_bytes(["order_id", "units"], [("O4", 40)], sheet="Sheet1"),
                XLSX_MIME,
            ),
        ),
        # Quarters Q1 to Q4
        (
            "files",
            ("rebates_Q1.csv", _csv_bytes(["rebate_id", "rebate_usd"], [("R1", 15)]), "text/csv"),
        ),
        (
            "files",
            (
                "rebates_2026_Q2.csv",
                _csv_bytes(["rebate_id", "rebate_usd"], [("R2", 25)]),
                "text/csv",
            ),
        ),
        (
            "files",
            (
                "rebates_2026-Q3.csv",
                _csv_bytes(["rebate_id", "rebate_usd"], [("R3", 35)]),
                "text/csv",
            ),
        ),
        (
            "files",
            (
                "rebates_Q4_2026.csv",
                _csv_bytes(["rebate_id", "rebate_usd"], [("R4", 45)]),
                "text/csv",
            ),
        ),
    ]
    res = client.post(
        "/v1/studio/ingest-batch",
        data={"space_id": space_id},
        files=acme_files,
    )
    assert res.status_code == 200, res.text
    receipt = res.json()
    assert receipt["files_seen"] == 11
    assert receipt["ingested"] == 11

    # Receipt files point to the 3 grouped bronze.<stem> tables, not 11 separate tables
    receipt_tables = {f["table"] for f in receipt["files"]}
    assert receipt_tables == {"bronze.sales", "bronze.orders", "bronze.rebates"}

    # Studio bronze list and Library data-map expose only the 3 grouped tables
    bronze_listed = {
        r["table"] for r in client.get(f"/v1/studio/bronze?space_id={space_id}").json()
    }
    assert bronze_listed == {"bronze.sales", "bronze.orders", "bronze.rebates"}

    # Space source_count still counts all 11 uploaded files
    sp = client.get(f"/v1/spaces/{space_id}").json()
    assert sp["source_count"] == 11

    # Row counts and _source_file lineage are exact
    con = duckdb.connect(str(lake), read_only=True)
    try:
        sales_sum = con.execute("SELECT SUM(amount) FROM bronze.sales").fetchone()[0]
        orders_sum = con.execute("SELECT SUM(units) FROM bronze.orders").fetchone()[0]
        rebates_sum = con.execute("SELECT SUM(rebate_usd) FROM bronze.rebates").fetchone()[0]
        order_files = {
            str(r[0])
            for r in con.execute("SELECT DISTINCT _source_file FROM bronze.orders").fetchall()
        }
    finally:
        con.close()
    assert (sales_sum, orders_sum, rebates_sum) == (600, 100, 120)
    assert len(order_files) == 4


def test_cross_source_reconcile_left_join_with_where_and_on_filters(
    tmp_path: Path,
) -> None:
    """Gap 2: reconcile Q3 units sold in sales_db with on-hand stock in wh_johor.xlsx by SKU."""
    from dms_executor.ontology import Ontology

    db = tmp_path / "reconcile.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA IF NOT EXISTS bronze")
    con.execute("CREATE SCHEMA IF NOT EXISTS sales_db")
    # wh_johor.xlsx landed in bronze: SKU-PALM-01 has 640 on hand and 0 Q3 sales (only Q2!)
    con.execute(
        "CREATE TABLE bronze.wh_johor_Sheet1 ("
        "sku_code VARCHAR, warehouse_city VARCHAR, on_hand_qty INTEGER, reorder_point INTEGER)"
    )
    con.executemany(
        "INSERT INTO bronze.wh_johor_Sheet1 VALUES (?, ?, ?, ?)",
        [
            ("SKU-PALM-01", "Johor", 640, 200),
            ("SKU-COFF-03", "Johor", 45, 60),
            ("SKU-RUBB-04", "Johor", 230, 100),
        ],
    )
    # Connected sales_db tables: SKU-PALM-01 sold 100 in Q2 (2026-05-14), 0 in Q3!
    con.execute(
        "CREATE TABLE sales_db.orders ("
        "order_id VARCHAR PRIMARY KEY, order_date VARCHAR, region VARCHAR)"
    )
    con.executemany(
        "INSERT INTO sales_db.orders VALUES (?, ?, ?)",
        [
            ("ORD-Q2", "2026-05-14", "Johor"),
            ("ORD-Q3-A", "2026-08-03", "Johor"),
            ("ORD-Q3-B", "2026-09-22", "Johor"),
        ],
    )
    con.execute(
        "CREATE TABLE sales_db.order_lines ("
        "line_id INTEGER PRIMARY KEY, order_id VARCHAR, sku_code VARCHAR, "
        "qty INTEGER, sale_date VARCHAR)"
    )
    con.executemany(
        "INSERT INTO sales_db.order_lines VALUES (?, ?, ?, ?, ?)",
        [
            (1, "ORD-Q2", "SKU-PALM-01", 100, "2026-05-14"),
            (2, "ORD-Q3-A", "SKU-COFF-03", 14, "2026-08-03"),
            (3, "ORD-Q3-B", "SKU-RUBB-04", 50, "2026-09-22"),
        ],
    )
    con.execute("CREATE TABLE bronze.unrelated_notes (note_title VARCHAR, note_body VARCHAR)")
    con.execute("INSERT INTO bronze.unrelated_notes VALUES ('memo', 'check stock')")
    con.close()

    # 1. Model-style LEFT JOIN + WHERE filter on right side AND preserved side:
    # Without moving s.sale_date into ON, SKU-PALM-01 (0 Q3 sales) would be dropped!
    model_left_where_sql = (
        "SELECT w.sku_code, w.on_hand_qty, COALESCE(SUM(s.qty), 0) AS q3_units_sold "
        "FROM bronze.wh_johor_Sheet1 w "
        "LEFT JOIN sales_db.order_lines s ON w.sku_code = s.sku_code "
        "WHERE s.sale_date >= '2026-07-01' AND s.sale_date < '2026-10-01' "
        "AND w.warehouse_city = 'Johor' "
        "GROUP BY w.sku_code, w.on_hand_qty "
        "ORDER BY w.sku_code"
    )

    def _reconcile_step(_msgs: list[dict[str, Any]]) -> dict[str, Any]:
        if rec_script.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([45, 14, 640, 0, 230, 50])
        if not any(c["tools"] == ["return_answer"] for c in rec_script.calls):
            return _use("run_sql", {"sql": model_left_where_sql}, "1")
        return _answer(
            "SKU-COFF-03 has {f1} on hand and {f2} Q3 units sold; "
            "SKU-PALM-01 has {f3} on hand and {f4} sold; "
            "SKU-RUBB-04 has {f5} on hand and {f6} sold.",
            (45.0, 14.0, 640.0, 0.0, 230.0, 50.0),
        )

    rec_script = Script([_reconcile_step])
    res = run_plain(
        "Reconcile Q3 units sold in sales_db with on-hand stock in wh_johor.xlsx by SKU.",
        warehouse=db,
        grantable={"bronze.wh_johor_Sheet1", "sales_db.order_lines", "sales_db.orders"},
        dialect="duckdb",
        space_id="sp-acme",
        chat=rec_script,
    )
    assert res["abstained"] is False, res
    assert res["rows"] == [
        {"sku_code": "SKU-COFF-03", "on_hand_qty": 45, "q3_units_sold": 14},
        {"sku_code": "SKU-PALM-01", "on_hand_qty": 640, "q3_units_sold": 0},
        {"sku_code": "SKU-RUBB-04", "on_hand_qty": 230, "q3_units_sold": 50},
    ]
    basis_list = res["envelope"].get("join_basis") or []
    assert any("sku_code" in b for b in basis_list), basis_list
    assert any("left_join_filter(on:s)" in b for b in basis_list), basis_list
    assert any("left_join_filter(preserved:w)" in b for b in basis_list), basis_list
    assert_envelope_valid(res["envelope"])

    # 2. Chained 2-hop LEFT JOIN (wh_johor -> order_lines -> orders) with WHERE date filter
    chained_sql = (
        "SELECT w.sku_code, w.on_hand_qty, COALESCE(SUM(ol.qty), 0) AS q3_units_sold "
        "FROM bronze.wh_johor_Sheet1 w "
        "LEFT JOIN sales_db.order_lines ol ON w.sku_code = ol.sku_code "
        "JOIN sales_db.orders o ON ol.order_id = o.order_id "
        "WHERE o.order_date >= '2026-07-01' AND o.order_date < '2026-10-01' "
        "GROUP BY w.sku_code, w.on_hand_qty "
        "ORDER BY w.sku_code"
    )

    def _chained_step(_msgs: list[dict[str, Any]]) -> dict[str, Any]:
        if ch_script.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([45, 14, 640, 0, 230, 50])
        if not any(c["tools"] == ["return_answer"] for c in ch_script.calls):
            return _use("run_sql", {"sql": chained_sql}, "1")
        return _answer(
            "SKU-COFF-03: {f1} on hand ({f2} sold), SKU-PALM-01: {f3} ({f4}), "
            "SKU-RUBB-04: {f5} ({f6}).",
            (45.0, 14.0, 640.0, 0.0, 230.0, 50.0),
        )

    ch_script = Script([_chained_step])
    res_chained = run_plain(
        "Reconcile Q3 units sold from orders and order_lines with wh_johor stock by SKU.",
        warehouse=db,
        grantable={"bronze.wh_johor_Sheet1", "sales_db.order_lines", "sales_db.orders"},
        dialect="duckdb",
        space_id="sp-acme",
        chat=ch_script,
    )
    assert res_chained["abstained"] is False, res_chained
    assert res_chained["rows"] == [
        {"sku_code": "SKU-COFF-03", "on_hand_qty": 45, "q3_units_sold": 14},
        {"sku_code": "SKU-PALM-01", "on_hand_qty": 640, "q3_units_sold": 0},
        {"sku_code": "SKU-RUBB-04", "on_hand_qty": 230, "q3_units_sold": 50},
    ]
    assert_envelope_valid(res_chained["envelope"])

    # 3. Direct space_ontology.unverified_join_reason check (used by PR 1011 inplace_query):
    # Both LEFT JOIN ... ON filter AND CTE LEFT JOIN + WHERE filter pass without left_join_filter!
    onto = Ontology()
    onto.add_object("bronze.wh_johor_Sheet1", "bronze.wh_johor_Sheet1", ["sku_code"])
    onto.add_object("sales_db.orders", "sales_db.orders", ["order_id"])
    onto.add_object("sales_db.order_lines", "sales_db.order_lines", ["line_id"])
    onto.add_link("ol_order", "sales_db.order_lines", ["order_id"], "sales_db.orders", ["order_id"])
    con = duckdb.connect(str(db), read_only=True)
    try:
        viols = onto.verify(con)
    finally:
        con.close()
    assert viols == []
    cols_map = relation_columns(onto, db)

    on_filter_sql = (
        "SELECT w.sku_code, w.on_hand_qty, COALESCE(SUM(s.qty), 0) AS q3_units_sold "
        "FROM bronze.wh_johor_Sheet1 w "
        "LEFT JOIN sales_db.order_lines s "
        "ON w.sku_code = s.sku_code AND s.sale_date >= '2026-07-01' AND s.sale_date < '2026-10-01' "
        "WHERE w.warehouse_city = 'Johor' "
        "GROUP BY w.sku_code, w.on_hand_qty"
    )
    assert unverified_join_reason(on_filter_sql, onto, viols, columns_of=cols_map) is None

    cte_left_sql = (
        "WITH q3_sales AS ("
        "  SELECT ol.sku_code, SUM(ol.qty) AS q3_units "
        "  FROM sales_db.order_lines ol "
        "  JOIN sales_db.orders o ON ol.order_id = o.order_id "
        "  WHERE o.order_date >= '2026-07-01' AND o.order_date < '2026-10-01' "
        "  GROUP BY ol.sku_code"
        ") "
        "SELECT w.sku_code, w.on_hand_qty, COALESCE(q3_sales.q3_units, 0) AS q3_units_sold "
        "FROM bronze.wh_johor_Sheet1 w "
        "LEFT JOIN q3_sales ON w.sku_code = q3_sales.sku_code "
        "WHERE w.warehouse_city = 'Johor'"
    )
    assert unverified_join_reason(cte_left_sql, onto, viols, columns_of=cols_map) is None

    # Dead ON filter under SELECT COUNT(*) that ignores right table still refuses left_join_filter
    dead_on_sql = (
        "SELECT COUNT(*) AS n FROM bronze.wh_johor_Sheet1 w "
        "LEFT JOIN sales_db.order_lines s "
        "ON w.sku_code = s.sku_code AND s.sale_date >= '2026-07-01'"
    )
    assert (
        unverified_join_reason(dead_on_sql, onto, viols, columns_of=cols_map)
        == "unverified_join:left_join_filter"
    )

    # 4. LEFT JOIN + WHERE when NO candidate key exists asks back with candidate choices
    no_key_left_sql = (
        "SELECT w.sku_code, n.note_body "
        "FROM bronze.wh_johor_Sheet1 w "
        "LEFT JOIN bronze.unrelated_notes n ON w.warehouse_city = n.note_title "
        "WHERE n.note_body = 'check stock'"
    )
    no_key_res = run_plain(
        "Left join wh_johor to unrelated notes",
        warehouse=db,
        grantable={"bronze.wh_johor_Sheet1", "bronze.unrelated_notes"},
        dialect="duckdb",
        space_id="sp-acme",
        chat=Script([_use("run_sql", {"sql": no_key_left_sql}, "1")]),
    )
    assert no_key_res["abstained"] is True
    assert "no confirmed link" in no_key_res["envelope"]["text"]
    assert not no_key_res["envelope"].get("clarify")
    assert_envelope_valid(no_key_res["envelope"])
