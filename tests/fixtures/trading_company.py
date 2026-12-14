"""Straits & Nusantara Trading Pte Ltd - realistic 12-person distributed company fixture.

Models a regional trading company across Singapore, Johor, Bangkok, and Jakarta
with sales, warehouse, and finance teams:
- 12 people with roles, teams, locations, chat channels, and gather scopes
- A connected PostgreSQL-protocol Regional Sales DB (orders, order_lines, customers, products)
  queried in place with zero bronze copy and SQL pushdown tracking
- A connected DuckDB Finance Invoices DB (invoices, payments) queried in place
  and restricted to finance + regional leadership
- 4 per-warehouse Excel (.xlsx) workbooks (Singapore, Johor, Bangkok, Jakarta)
  plus 2 regional finance/rebate Excel (.xlsx) workbooks ingested via Studio
- 5 tracked data requests (2 overdue, 1 requested, 2 received)
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb
from dms_core.people_map import InplaceSourceConfig, space_map_store
from dms_core.xlsx_ooxml import xlsx_workbook_bytes
from fastapi.testclient import TestClient

AS_OF_DATE = "2026-10-15"

PEOPLE_SPEC: tuple[dict[str, Any], ...] = (
    {
        "person_id": "mei_sg",
        "name": "Mei Lin Tan",
        "job_role": "Head of Regional Operations",
        "team": "sales",
        "location": "Singapore",
        "chat_channel": "#ops-leadership",
        "can_gather": True,
        "gather_scope": ["*"],
    },
    {
        "person_id": "farah_sg",
        "name": "Farah Lim",
        "job_role": "Regional Finance Controller",
        "team": "finance",
        "location": "Singapore",
        "chat_channel": "#finance-hq",
        "can_gather": True,
        "gather_scope": ["*"],
    },
    {
        "person_id": "kevin_sg",
        "name": "Kevin Ong",
        "job_role": "AP/AR Analyst",
        "team": "finance",
        "location": "Singapore",
        "chat_channel": "#finance-hq",
        "can_gather": True,
        "gather_scope": ["warehouse", "sales"],
    },
    {
        "person_id": "arjun_sg",
        "name": "Arjun Nair",
        "job_role": "Singapore Sales Lead",
        "team": "sales",
        "location": "Singapore",
        "chat_channel": "#sales-sg",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "weiming_sg",
        "name": "Wei Ming Koh",
        "job_role": "Jurong Warehouse Supervisor",
        "team": "warehouse",
        "location": "Singapore",
        "chat_channel": "#wh-singapore",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "ali_johor",
        "name": "Ali Rahman",
        "job_role": "Johor Warehouse Lead",
        "team": "warehouse",
        "location": "Johor",
        "chat_channel": "#wh-johor",
        "can_gather": True,
        "gather_scope": ["warehouse"],
    },
    {
        "person_id": "nurul_johor",
        "name": "Nurul Aisyah",
        "job_role": "Cross-Border Sales Coordinator",
        "team": "sales",
        "location": "Johor",
        "chat_channel": "#sales-johor",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "azman_johor",
        "name": "Azman Ismail",
        "job_role": "Johor Billing Executive",
        "team": "finance",
        "location": "Johor",
        "chat_channel": "#finance-my",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "niran_bkk",
        "name": "Niran Srisai",
        "job_role": "Thailand Country Sales Manager",
        "team": "sales",
        "location": "Bangkok",
        "chat_channel": "#sales-bkk",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "somchai_bkk",
        "name": "Somchai Prasert",
        "job_role": "Laem Chabang Warehouse Lead",
        "team": "warehouse",
        "location": "Bangkok",
        "chat_channel": "#wh-bangkok",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "putri_jkt",
        "name": "Putri Wulandari",
        "job_role": "Indonesia Sales Lead",
        "team": "sales",
        "location": "Jakarta",
        "chat_channel": "#sales-jkt",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "dewi_jkt",
        "name": "Dewi Kusuma",
        "job_role": "Jakarta Finance & Tax Officer",
        "team": "finance",
        "location": "Jakarta",
        "chat_channel": "#finance-id",
        "can_gather": True,
        "gather_scope": ["Jakarta"],
    },
)

PRODUCTS_ROWS: tuple[tuple[str, str, str, float], ...] = (
    ("SKU-PALM-01", "RBD Palm Olein 20L", "Edible Oils", 28.0),
    ("SKU-RICE-02", "Thai Hom Mali 25kg", "Grains", 34.0),
    ("SKU-COFF-03", "Sumatra Mandheling 10kg", "Beverages", 65.0),
    ("SKU-RUBB-04", "TSR-20 Natural Rubber Bale", "Industrial", 52.0),
)

CUSTOMERS_ROWS: tuple[tuple[str, str, str], ...] = (
    ("CUST-SG-1", "Merlion Foodservice", "Singapore"),
    ("CUST-MY-1", "Southern Strait Grocer", "Johor"),
    ("CUST-TH-1", "Chao Phraya Wholesale", "Bangkok"),
    ("CUST-ID-1", "Nusantara Mart", "Jakarta"),
)

ORDERS_ROWS: tuple[tuple[str, str, str, str, float], ...] = (
    ("ORD-1001", "CUST-SG-1", "Singapore", "2026-07-14", 4200.0),
    ("ORD-1002", "CUST-MY-1", "Johor", "2026-08-03", 3160.0),
    ("ORD-1003", "CUST-TH-1", "Bangkok", "2026-08-19", 5100.0),
    ("ORD-1004", "CUST-ID-1", "Jakarta", "2026-09-08", 6500.0),
    ("ORD-1005", "CUST-MY-1", "Johor", "2026-09-22", 2600.0),
)

ORDER_LINES_ROWS: tuple[tuple[int, str, str, int, float], ...] = (
    (1, "ORD-1001", "SKU-PALM-01", 100, 28.0),
    (2, "ORD-1001", "SKU-RICE-02", 40, 35.0),
    (3, "ORD-1002", "SKU-PALM-01", 80, 28.0),
    (4, "ORD-1002", "SKU-COFF-03", 14, 65.7142857),  # line_amount column holds exact USD
    (5, "ORD-1003", "SKU-RICE-02", 150, 34.0),
    (6, "ORD-1004", "SKU-COFF-03", 100, 65.0),
    (7, "ORD-1005", "SKU-RUBB-04", 50, 52.0),
)

ORDER_LINE_AMOUNTS: tuple[tuple[int, str, str, int, float], ...] = (
    (1, "ORD-1001", "SKU-PALM-01", 100, 2800.0),
    (2, "ORD-1001", "SKU-RICE-02", 40, 1400.0),
    (3, "ORD-1002", "SKU-PALM-01", 80, 2240.0),
    (4, "ORD-1002", "SKU-COFF-03", 14, 920.0),
    (5, "ORD-1003", "SKU-RICE-02", 150, 5100.0),
    (6, "ORD-1004", "SKU-COFF-03", 100, 6500.0),
    (7, "ORD-1005", "SKU-RUBB-04", 50, 2600.0),
)

INVOICES_ROWS: tuple[tuple[str, str, str, float, float, str], ...] = (
    ("INV-9001", "ORD-1001", "Singapore", 4200.0, 4200.0, "PAID"),
    ("INV-9002", "ORD-1002", "Johor", 3160.0, 3160.0, "PAID"),
    ("INV-9003", "ORD-1003", "Bangkok", 5100.0, 2000.0, "PARTIAL"),
    ("INV-9004", "ORD-1004", "Jakarta", 6500.0, 0.0, "UNPAID"),
    ("INV-9005", "ORD-1005", "Johor", 2600.0, 2600.0, "PAID"),
)

WAREHOUSE_SHEETS: dict[str, tuple[str, str, list[list[object]]]] = {
    "src_wh_singapore": (
        "wh_singapore.xlsx",
        "weiming_sg",
        [
            ["sku_code", "warehouse_city", "on_hand_qty", "reorder_point"],
            ["SKU-PALM-01", "Singapore", 420, 150],
            ["SKU-RICE-02", "Singapore", 310, 120],
            ["SKU-COFF-03", "Singapore", 95, 80],
        ],
    ),
    "src_wh_johor": (
        "wh_johor.xlsx",
        "ali_johor",
        [
            ["sku_code", "warehouse_city", "on_hand_qty", "reorder_point"],
            ["SKU-PALM-01", "Johor", 640, 200],
            ["SKU-COFF-03", "Johor", 45, 60],
            ["SKU-RUBB-04", "Johor", 230, 100],
        ],
    ),
    "src_wh_bangkok": (
        "wh_bangkok.xlsx",
        "somchai_bkk",
        [
            ["sku_code", "warehouse_city", "on_hand_qty", "reorder_point"],
            ["SKU-RICE-02", "Bangkok", 880, 250],
            ["SKU-RUBB-04", "Bangkok", 190, 100],
        ],
    ),
    "src_wh_jakarta": (
        "wh_jakarta.xlsx",
        "dewi_jkt",
        [
            ["sku_code", "warehouse_city", "on_hand_qty", "reorder_point"],
            ["SKU-COFF-03", "Jakarta", 510, 150],
            ["SKU-PALM-01", "Jakarta", 275, 140],
        ],
    ),
}


@dataclass
class RecordedPgDriver:
    """Read-only DB-API harness recording every SQL statement pushed down to sales_db."""

    db_path: Path
    statements: list[str] = field(default_factory=list)
    readonly_locks: int = 0

    def open_connection(self) -> Any:
        raw = sqlite3.connect(
            f"file:{self.db_path}?mode=ro",
            uri=True,
            check_same_thread=False,
        )
        raw.execute("PRAGMA query_only = ON")
        return _TracedSqliteConn(raw, self)


class _TracedCursor:
    def __init__(self, inner: sqlite3.Cursor, tracker: RecordedPgDriver) -> None:
        self._inner = inner
        self._tracker = tracker

    def execute(self, sql: str, *args: Any) -> Any:
        self._tracker.statements.append(sql)
        return self._inner.execute(sql, *args)

    def fetchall(self) -> list[Any]:
        return self._inner.fetchall()

    def fetchmany(self, size: int = 200) -> list[Any]:
        return self._inner.fetchmany(size)

    def fetchone(self) -> Any:
        return self._inner.fetchone()

    @property
    def description(self) -> Any:
        return self._inner.description

    def close(self) -> None:
        self._inner.close()


class _TracedSqliteConn:
    def __init__(self, inner: sqlite3.Connection, tracker: RecordedPgDriver) -> None:
        self._inner = inner
        self._tracker = tracker

    def cursor(self) -> _TracedCursor:
        return _TracedCursor(self._inner.cursor(), self._tracker)

    def execute(self, sql: str, *args: Any) -> Any:
        up = sql.strip().upper()
        if up.startswith("SET SESSION") or up.startswith("SET TRANSACTION"):
            self._tracker.readonly_locks += 1
            return self._inner.cursor()
        self._tracker.statements.append(sql)
        return self._inner.execute(sql, *args)

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        self._inner.rollback()

    def close(self) -> None:
        self._inner.close()


@dataclass
class TradingCompanyFixture:
    space_id: str
    space_name: str
    sales_pg_tracker: RecordedPgDriver
    sales_db_path: Path
    finance_db_path: Path
    warehouse_tables: dict[str, str]


def seed_sales_database(path: Path) -> None:
    con = sqlite3.connect(str(path))
    con.execute("PRAGMA foreign_keys = ON")
    con.execute(
        "CREATE TABLE products ("
        "sku_code TEXT PRIMARY KEY, product_name TEXT, category TEXT, std_price_usd REAL)"
    )
    con.execute(
        "CREATE TABLE customers (customer_id TEXT PRIMARY KEY, customer_name TEXT, city TEXT)"
    )
    con.execute(
        "CREATE TABLE orders ("
        "order_id TEXT PRIMARY KEY, "
        "customer_id TEXT REFERENCES customers(customer_id), "
        "region TEXT, order_date TEXT, order_total_usd REAL)"
    )
    con.execute(
        "CREATE TABLE order_lines ("
        "line_id INTEGER PRIMARY KEY, "
        "order_id TEXT REFERENCES orders(order_id), "
        "sku_code TEXT REFERENCES products(sku_code), "
        "qty INTEGER, line_amount_usd REAL)"
    )
    con.executemany("INSERT INTO products VALUES (?, ?, ?, ?)", PRODUCTS_ROWS)
    con.executemany("INSERT INTO customers VALUES (?, ?, ?)", CUSTOMERS_ROWS)
    con.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", ORDERS_ROWS)
    con.executemany("INSERT INTO order_lines VALUES (?, ?, ?, ?, ?)", ORDER_LINE_AMOUNTS)
    con.commit()
    con.close()


def seed_finance_database(path: Path) -> None:
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE invoices ("
        "invoice_id VARCHAR PRIMARY KEY, "
        "order_id VARCHAR, "
        "billing_city VARCHAR, "
        "billed_usd DOUBLE, "
        "paid_usd DOUBLE, "
        "payment_status VARCHAR)"
    )
    con.executemany(
        "INSERT INTO invoices VALUES (?, ?, ?, ?, ?, ?)",
        list(INVOICES_ROWS),
    )
    con.close()


def build_trading_company_space(
    client: TestClient,
    tmp_path: Path,
    *,
    space_name: str = "Straits & Nusantara Trading",
) -> TradingCompanyFixture:
    """Provision the full 12-person trading company Space via DMS APIs and connectors."""
    created = client.post("/v1/spaces", json={"name": space_name})
    assert created.status_code == 201, created.text
    space_id = str(created.json()["space"]["id"])

    # 1. Register all 12 people across Singapore, Johor, Bangkok, Jakarta
    for person in PEOPLE_SPEC:
        res = client.post(f"/v1/spaces/{space_id}/people", json=person)
        assert res.status_code == 201, res.text

    # 2. Seed and register connected Regional Sales DB (PostgreSQL connector, in-place)
    sales_path = tmp_path / "trading_sales_pg.sqlite"
    seed_sales_database(sales_path)
    tracker = RecordedPgDriver(db_path=sales_path)
    sales_cfg = InplaceSourceConfig(
        source_id="src_sales_pg",
        space_id=space_id,
        alias="sales_db",
        name="Regional Sales Postgres DB",
        kind="postgresql",
        host="pg-sales.nusantara.internal",
        port=5432,
        database="trading_sales",
        opener=tracker.open_connection,
    )
    sales_query_allow = [
        "mei_sg",
        "farah_sg",
        "kevin_sg",
        "arjun_sg",
        "niran_bkk",
        "putri_jkt",
        "nurul_johor",
    ]
    space_map_store().register_inplace_source(
        sales_cfg,
        owner_person_id="mei_sg",
        query_person_ids=sales_query_allow,
        location="Singapore",
        description="Live PostgreSQL Q3 sales orders, order lines, customers, and SKU master.",
        exposed_tables=[
            "sales_db.products",
            "sales_db.customers",
            "sales_db.orders",
            "sales_db.order_lines",
        ],
    )

    # 3. Seed and register connected Finance Invoices DB via API (in-place DuckDB, restricted!)
    finance_path = tmp_path / "finance_invoices.duckdb"
    seed_finance_database(finance_path)
    fin_res = client.post(
        f"/v1/spaces/{space_id}/inplace-sources",
        json={
            "source_id": "src_finance_invoices",
            "alias": "finance_db",
            "name": "Finance Invoices & AR Ledger",
            "kind": "duckdb",
            "database": str(finance_path),
            "owner_person_id": "farah_sg",
            "query_person_ids": ["farah_sg", "kevin_sg", "dewi_jkt", "mei_sg"],
            "location": "Singapore",
            "description": "Restricted Q3 customer invoices and AR payment statuses.",
            "verify_connection": True,
        },
    )
    assert fin_res.status_code == 201, fin_res.text

    # 4. Ingest the 4 per-warehouse Excel (.xlsx) files and register their owners & permissions
    warehouse_tables: dict[str, str] = {}
    wh_query_allow = [
        "mei_sg",
        "farah_sg",
        "kevin_sg",
        "weiming_sg",
        "ali_johor",
        "somchai_bkk",
        "dewi_jkt",
    ]
    city_by_src = {
        "src_wh_singapore": ("Singapore Warehouse Inventory", "Singapore"),
        "src_wh_johor": ("Johor Warehouse Inventory", "Johor"),
        "src_wh_bangkok": ("Bangkok Warehouse Inventory", "Bangkok"),
        "src_wh_jakarta": ("Jakarta Warehouse Inventory", "Jakarta"),
    }
    for src_id, (filename, owner_id, grid) in WAREHOUSE_SHEETS.items():
        xlsx_bytes = xlsx_workbook_bytes([("Stock", grid)])
        ing = client.post(
            "/v1/studio/ingest",
            data={"space_id": space_id},
            files={
                "file": (
                    filename,
                    xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert ing.status_code == 200, ing.text
        landed_table = str(ing.json()["table"])
        warehouse_tables[src_id] = landed_table
        label, loc = city_by_src[src_id]
        map_res = client.post(
            f"/v1/spaces/{space_id}/data-sources",
            json={
                "source_id": src_id,
                "name": label,
                "kind": "xlsx",
                "owner_person_id": owner_id,
                "location": loc,
                "tables": [landed_table],
                "query_person_ids": wh_query_allow,
                "origin_uri": f"{filename}#Stock",
                "description": f"Q3 physical stock count workbook for {loc} warehouse.",
                "in_place": False,
            },
        )
        assert map_res.status_code == 201, map_res.text

    # 5. Seed 5 data requests (2 overdue, 1 requested, 2 received)
    smap = space_map_store()
    smap.create_data_request(
        space_id=space_id,
        request_id="req_bkk_q3_sales",
        title="Q3 Bangkok Offline Sales File",
        description="Offline Thai distributor sales adjustments for Q3 close.",
        requested_by_person_id="farah_sg",
        target_person_id="niran_bkk",
        due_date="2026-10-05",
        status="requested",
    )
    smap.create_data_request(
        space_id=space_id,
        request_id="req_jkt_q3_sales",
        title="Q3 Jakarta Distributor Sales File",
        description="Java & Sumatra distributor sell-through workbook for Q3.",
        requested_by_person_id="mei_sg",
        target_person_id="putri_jkt",
        due_date="2026-12-20",
        status="requested",
    )
    smap.create_data_request(
        space_id=space_id,
        request_id="req_jhr_q3_sales",
        title="Q3 Johor Cross-Border Sales File",
        description="Cross-border credit note & rebate sheet for Q3.",
        requested_by_person_id="mei_sg",
        target_person_id="nurul_johor",
        due_date="2026-10-10",
        status="requested",
    )
    smap.create_data_request(
        space_id=space_id,
        request_id="req_jhr_wh_q3",
        title="Q3 Johor Warehouse Inventory Workbook",
        description="Physical pallet count in Pasir Gudang warehouse.",
        requested_by_person_id="farah_sg",
        target_person_id="ali_johor",
        source_id="src_wh_johor",
        due_date="2026-10-03",
        status="received",
        received_at="2026-10-03T09:15:00Z",
    )
    smap.create_data_request(
        space_id=space_id,
        request_id="req_bkk_wh_q3",
        title="Q3 Bangkok Warehouse Inventory Workbook",
        description="Laem Chabang stock count.",
        requested_by_person_id="farah_sg",
        target_person_id="somchai_bkk",
        source_id="src_wh_bangkok",
        due_date="2026-10-04",
        status="received",
        received_at="2026-10-04T11:00:00Z",
    )

    tracker.statements.clear()
    return TradingCompanyFixture(
        space_id=space_id,
        space_name=space_name,
        sales_pg_tracker=tracker,
        sales_db_path=sales_path,
        finance_db_path=finance_path,
        warehouse_tables=warehouse_tables,
    )
