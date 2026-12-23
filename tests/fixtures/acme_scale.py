# ruff: noqa: E501
"""Acme Scale Set - 29-file multi-format enterprise upload fixture and 11 ground-truth questions.

Generates 29 realistic files covering date-suffixed monthly CSVs and per-warehouse
Excel workbooks (`dms_core.xlsx_ooxml.xlsx_workbook_bytes`):
  - 6 monthly `sales_orders` CSVs (`2023_01`, `2023-02`, `202303`, `apr2023`, `2023_may`, `jun-2023`),
    40 orders/month = 240 orders total (>200 rows to verify zero row truncation)
  - 6 monthly `order_lines` CSVs (`2023_01` .. `2023_06`), 480 lines reconciling to order totals
  - 6 monthly `invoices` CSVs (`2023_01` .. `2023_06`), 240 invoices (`paid`, `unpaid`, `overdue`)
  - `customers.csv` (20 customers across `Enterprise`, `MidMarket`, `SMB`)
  - `products.xlsx` (12 products across 4 categories; `P11` and `P12` have 0 orders for LEFT JOIN test)
  - 8 warehouse stock workbooks (`inventory_wh1.xlsx` .. `inventory_wh8.xlsx`, 80 stock rows)
  - `warehouses.csv` (8 regional hubs across `Central`, `South`, `North`, `East`, `Borneo`)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import duckdb
from dms_core.xlsx_ooxml import xlsx_workbook_bytes

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

CUSTOMERS: tuple[tuple[str, str, str], ...] = (
    ("C001", "Apex Manufacturing", "Enterprise"),
    ("C002", "Borneo Logistics", "Enterprise"),
    ("C003", "Crest Retail", "MidMarket"),
    ("C004", "Delta Foods", "MidMarket"),
    ("C005", "Eastern Medica", "SMB"),
    ("C006", "Faraday Hardware", "SMB"),
    ("C007", "Genting Industrial", "Enterprise"),
    ("C008", "Harbour ColdChain", "Enterprise"),
    ("C009", "Iskandar Builders", "MidMarket"),
    ("C010", "Jaya Packaging", "MidMarket"),
    ("C011", "Kinabalu Timber", "Enterprise"),
    ("C012", "Langkawi Marine", "SMB"),
    ("C013", "Melaka Precision", "MidMarket"),
    ("C014", "Nusa Electronics", "Enterprise"),
    ("C015", "Orient Textiles", "SMB"),
    ("C016", "Penang Semicon", "Enterprise"),
    ("C017", "Quantum Cables", "MidMarket"),
    ("C018", "Rimbun Agro", "SMB"),
    ("C019", "Selangor Steel", "Enterprise"),
    ("C020", "Tebrau Plastics", "SMB"),
)

# P11 and P12 intentionally have zero order_lines so Q10 tests LEFT JOIN preservation.
PRODUCTS: tuple[tuple[str, str, str, int], ...] = (
    ("P01", "Industrial Valve", "Industrial", 250),
    ("P02", "Smart Sensor", "Electronics", 180),
    ("P03", "Ergonomic Desk", "Office", 400),
    ("P04", "Hydraulic Pump", "Industrial", 520),
    ("P05", "PLC Controller", "Electronics", 340),
    ("P06", "Cold Box 60L", "ColdChain", 290),
    ("P07", "Thermal Logger", "ColdChain", 150),
    ("P08", "Safety Cabinet", "Office", 460),
    ("P09", "Torque Wrench", "Industrial", 120),
    ("P10", "Barcode Scanner", "Electronics", 210),
    ("P11", "Cryo Gel Pack", "ColdChain", 95),
    ("P12", "Drafting Stool", "Office", 175),
)

WAREHOUSES: tuple[tuple[str, str, str], ...] = (
    ("WH1", "Port Klang Hub", "Central"),
    ("WH2", "Johor South Depot", "South"),
    ("WH3", "Penang North Terminal", "North"),
    ("WH4", "Kuantan East Store", "East"),
    ("WH5", "Ipoh Transit Center", "Central"),
    ("WH6", "Melaka Regional Hub", "South"),
    ("WH7", "Kuching Island Depot", "Borneo"),
    ("WH8", "Kota Kinabalu Store", "Borneo"),
)

ORDER_FILE_NAMES: dict[str, str] = {
    "01": "sales_orders_2023_01.csv",
    "02": "sales_orders_2023-02.csv",
    "03": "sales_orders_202303.csv",
    "04": "sales_orders_apr2023.csv",
    "05": "sales_orders_2023_may.csv",
    "06": "sales_orders_jun-2023.csv",
}


@dataclass(frozen=True)
class AcmeQuestion:
    qid: str
    question: str
    gold_sql: str
    scale: int | None = None
    ordered: bool = False
    min_rows: int = 1


def _csv_bytes(headers: list[str], rows: list[tuple[Any, ...]]) -> bytes:
    lines = [",".join(headers)]
    for row in rows:
        lines.append(",".join(str(cell) for cell in row))
    return ("\n".join(lines) + "\n").encode("utf-8")


def _xlsx_bytes(headers: list[str], rows: list[tuple[Any, ...]], sheet: str = "Sheet1") -> bytes:
    grid: list[list[object]] = [list(headers)]
    for row in rows:
        grid.append(list(row))
    return xlsx_workbook_bytes([(sheet, grid)])


def generate_acme_tables() -> dict[str, Any]:
    """Deterministically generate all 29 Acme scale-set data tables."""
    active_products = PRODUCTS[:10]  # P01..P10 have sales; P11..P12 have 0 sales
    monthly_orders: dict[str, list[tuple[str, str, str, str, int]]] = {}
    monthly_lines: dict[str, list[tuple[str, str, str, int, int]]] = {}
    monthly_invoices: dict[str, list[tuple[str, str, str, int, str]]] = {}

    order_seq = 0
    line_seq = 0
    inv_seq = 0
    statuses = ("paid", "paid", "unpaid", "paid", "overdue")

    for m_idx, mm in enumerate(("01", "02", "03", "04", "05", "06")):
        o_rows: list[tuple[str, str, str, str, int]] = []
        l_rows: list[tuple[str, str, str, int, int]] = []
        i_rows: list[tuple[str, str, str, int, str]] = []
        for idx in range(40):
            order_seq += 1
            oid = f"O{order_seq:04d}"
            cust_id = CUSTOMERS[(idx * 3 + m_idx) % len(CUSTOMERS)][0]
            wh_id = WAREHOUSES[(idx + m_idx) % len(WAREHOUSES)][0]
            day = (idx % 27) + 1
            odate = f"2023-{mm}-{day:02d}"

            p1 = active_products[(idx + m_idx) % len(active_products)]
            p2 = active_products[(idx * 2 + m_idx + 3) % len(active_products)]
            if p2[0] == p1[0]:
                p2 = active_products[(idx + 1) % len(active_products)]
            q1 = ((idx + m_idx) % 5) + 1
            q2 = ((idx * 2 + m_idx) % 4) + 1
            amt1 = q1 * p1[3]
            amt2 = q2 * p2[3]
            total_amt = amt1 + amt2

            line_seq += 1
            l_rows.append((f"L{line_seq:04d}", oid, p1[0], q1, amt1))
            line_seq += 1
            l_rows.append((f"L{line_seq:04d}", oid, p2[0], q2, amt2))

            o_rows.append((oid, cust_id, wh_id, odate, total_amt))

            inv_seq += 1
            st = statuses[(order_seq - 1) % len(statuses)]
            i_rows.append((f"INV{inv_seq:04d}", oid, cust_id, total_amt, st))

        monthly_orders[mm] = o_rows
        monthly_lines[mm] = l_rows
        monthly_invoices[mm] = i_rows

    warehouse_stock: dict[int, list[tuple[str, str, int]]] = {}
    for wh_num in range(1, 9):
        wh_id = f"WH{wh_num}"
        s_rows: list[tuple[str, str, int]] = []
        # Make WH1 (Port Klang Hub) clearly the highest-stock warehouse
        boost = 180 if wh_num == 1 else 0
        for p_idx in range(10):
            prod = PRODUCTS[(p_idx + wh_num - 1) % len(PRODUCTS)]
            qty = 45 + ((wh_num * 13 + p_idx * 17) % 140) + boost
            s_rows.append((wh_id, prod[0], qty))
        warehouse_stock[wh_num] = s_rows

    return {
        "customers": list(CUSTOMERS),
        "products": list(PRODUCTS),
        "warehouses": list(WAREHOUSES),
        "monthly_orders": monthly_orders,
        "monthly_lines": monthly_lines,
        "monthly_invoices": monthly_invoices,
        "warehouse_stock": warehouse_stock,
    }


def build_acme_29_upload_files() -> list[tuple[str, bytes, str]]:
    """Return `(filename, content_bytes, mime_type)` for all 29 Acme files."""
    data = generate_acme_tables()
    files: list[tuple[str, bytes, str]] = []

    for mm, rows in sorted(data["monthly_orders"].items()):
        files.append(
            (
                ORDER_FILE_NAMES[mm],
                _csv_bytes(
                    ["order_id", "customer_id", "warehouse_id", "order_date", "total_amount"],
                    rows,
                ),
                "text/csv",
            )
        )
    for mm, rows in sorted(data["monthly_lines"].items()):
        files.append(
            (
                f"order_lines_2023_{mm}.csv",
                _csv_bytes(["line_id", "order_id", "product_id", "qty", "line_amount"], rows),
                "text/csv",
            )
        )
    for mm, rows in sorted(data["monthly_invoices"].items()):
        files.append(
            (
                f"invoices_2023_{mm}.csv",
                _csv_bytes(["invoice_id", "order_id", "customer_id", "amount", "status"], rows),
                "text/csv",
            )
        )
    files.append(
        (
            "customers.csv",
            _csv_bytes(["customer_id", "company_name", "segment"], data["customers"]),
            "text/csv",
        )
    )
    files.append(
        (
            "products.xlsx",
            _xlsx_bytes(
                ["product_id", "product_name", "category", "unit_price"],
                data["products"],
            ),
            XLSX_MIME,
        )
    )
    for wh_num, rows in sorted(data["warehouse_stock"].items()):
        files.append(
            (
                f"inventory_wh{wh_num}.xlsx",
                _xlsx_bytes(["warehouse_id", "product_id", "qty_on_hand"], rows),
                XLSX_MIME,
            )
        )
    files.append(
        (
            "warehouses.csv",
            _csv_bytes(["warehouse_id", "warehouse_name", "region"], data["warehouses"]),
            "text/csv",
        )
    )
    assert len(files) == 29
    return files


ACME_QUESTIONS: tuple[AcmeQuestion, ...] = (
    AcmeQuestion(
        qid="acme_q01_total_sales",
        question="What is the total sales amount across all sales orders from January to June 2023?",
        gold_sql="SELECT SUM(total_amount) AS total_sales FROM bronze.sales_orders",
    ),
    AcmeQuestion(
        qid="acme_q02_top5_customers",
        question=(
            "Who are the top 5 customers by total sales revenue? "
            "Return company_name and total revenue ordered by revenue descending, "
            "then company_name ascending."
        ),
        gold_sql=(
            "SELECT c.company_name, SUM(o.total_amount) AS total_revenue "
            "FROM bronze.sales_orders o "
            "JOIN bronze.customers c ON o.customer_id = c.customer_id "
            "GROUP BY c.company_name "
            "ORDER BY total_revenue DESC, c.company_name ASC LIMIT 5"
        ),
        ordered=True,
        min_rows=5,
    ),
    AcmeQuestion(
        qid="acme_q03_sales_by_category",
        question=(
            "What is the total line_amount by product category? "
            "Return category and category_sales ordered highest to lowest."
        ),
        gold_sql=(
            "SELECT p.category, SUM(l.line_amount) AS category_sales "
            "FROM bronze.order_lines l "
            "JOIN bronze.products_Sheet1 p ON l.product_id = p.product_id "
            "GROUP BY p.category "
            "ORDER BY category_sales DESC"
        ),
        min_rows=4,
    ),
    AcmeQuestion(
        qid="acme_q04_unpaid_overdue_invoices",
        question=(
            "What is the total invoice amount and count of invoices where status is "
            "unpaid or overdue? Return both total_amount and invoice_count."
        ),
        gold_sql=(
            "SELECT SUM(amount) AS total_amount, COUNT(*) AS invoice_count "
            "FROM bronze.invoices WHERE status IN ('unpaid', 'overdue')"
        ),
    ),
    AcmeQuestion(
        qid="acme_q05_total_stock",
        question="What is the total qty_on_hand across all 8 warehouse inventory workbooks?",
        gold_sql="SELECT SUM(qty_on_hand) AS total_stock FROM bronze.inventory",
    ),
    AcmeQuestion(
        qid="acme_q06_busiest_warehouse",
        question=(
            "Which single warehouse has the highest total qty_on_hand? "
            "Return warehouse_name and total_qty."
        ),
        gold_sql=(
            "WITH wh_totals AS ("
            "  SELECT warehouse_id, SUM(qty_on_hand) AS total_qty "
            "  FROM bronze.inventory GROUP BY warehouse_id"
            ") "
            "SELECT w.warehouse_name, t.total_qty "
            "FROM wh_totals t JOIN bronze.warehouses w USING (warehouse_id) "
            "ORDER BY t.total_qty DESC LIMIT 1"
        ),
        ordered=True,
    ),
    AcmeQuestion(
        qid="acme_q07_monthly_sales",
        question=(
            "Show monthly sales from January to June 2023: return the year-month "
            "(YYYY-MM from order_date), order_count, and monthly_sales ordered by month."
        ),
        gold_sql=(
            "SELECT SUBSTR(CAST(order_date AS VARCHAR), 1, 7) AS order_month, "
            "COUNT(*) AS order_count, SUM(total_amount) AS monthly_sales "
            "FROM bronze.sales_orders "
            "GROUP BY 1 ORDER BY 1"
        ),
        min_rows=6,
    ),
    AcmeQuestion(
        qid="acme_q08_revenue_by_segment",
        question=(
            "What is total sales revenue by customer segment? "
            "Return segment and total_revenue ordered highest to lowest."
        ),
        gold_sql=(
            "SELECT c.segment, SUM(o.total_amount) AS total_revenue "
            "FROM bronze.sales_orders o "
            "JOIN bronze.customers c ON o.customer_id = c.customer_id "
            "GROUP BY c.segment ORDER BY total_revenue DESC"
        ),
        min_rows=3,
    ),
    AcmeQuestion(
        qid="acme_q09_stock_by_region",
        question=(
            "What is total inventory qty_on_hand by warehouse region? "
            "Return region and total_qty ordered highest to lowest."
        ),
        gold_sql=(
            "WITH wh_stock AS ("
            "  SELECT warehouse_id, SUM(qty_on_hand) AS wh_qty "
            "  FROM bronze.inventory GROUP BY warehouse_id"
            ") "
            "SELECT w.region, SUM(s.wh_qty) AS total_qty "
            "FROM wh_stock s JOIN bronze.warehouses w ON s.warehouse_id = w.warehouse_id "
            "GROUP BY w.region ORDER BY total_qty DESC"
        ),
        min_rows=5,
    ),
    AcmeQuestion(
        qid="acme_q10_reconcile_product_sold_vs_stock",
        question=(
            "Reconcile units sold vs stock on hand for every product in products "
            "(including products with zero units sold): return product_id, product_name, "
            "units_sold (0 if none), and stock_on_hand ordered by product_id."
        ),
        gold_sql=(
            "SELECT p.product_id, p.product_name, "
            "COALESCE(sold.units_sold, 0) AS units_sold, "
            "COALESCE(stk.stock_on_hand, 0) AS stock_on_hand "
            "FROM bronze.products_Sheet1 p "
            "LEFT JOIN ("
            "  SELECT product_id, SUM(qty) AS units_sold "
            "  FROM bronze.order_lines GROUP BY product_id"
            ") sold ON p.product_id = sold.product_id "
            "LEFT JOIN ("
            "  SELECT product_id, SUM(qty_on_hand) AS stock_on_hand "
            "  FROM bronze.inventory GROUP BY product_id"
            ") stk ON p.product_id = stk.product_id "
            "ORDER BY p.product_id"
        ),
        min_rows=12,
    ),
    AcmeQuestion(
        qid="acme_q11_all_orders_uncapped",
        question=(
            "List all 240 sales orders with order_id, customer_id, order_date, "
            "and total_amount ordered by order_id ascending."
        ),
        gold_sql=(
            "SELECT order_id, customer_id, CAST(order_date AS VARCHAR) AS order_date, total_amount "
            "FROM bronze.sales_orders ORDER BY order_id ASC"
        ),
        min_rows=240,
    ),
)


def compute_acme_ground_truth() -> dict[str, list[dict[str, Any]]]:
    """Compute exact ground-truth rows in an isolated in-memory DuckDB instance."""
    data = generate_acme_tables()
    con = duckdb.connect(":memory:")
    try:
        con.execute("CREATE SCHEMA bronze")
        con.execute(
            "CREATE TABLE bronze.customers (customer_id VARCHAR, company_name VARCHAR, segment VARCHAR)"
        )
        con.executemany("INSERT INTO bronze.customers VALUES (?, ?, ?)", data["customers"])

        con.execute(
            "CREATE TABLE bronze.products_Sheet1 ("
            "product_id VARCHAR, product_name VARCHAR, category VARCHAR, unit_price BIGINT)"
        )
        con.executemany("INSERT INTO bronze.products_Sheet1 VALUES (?, ?, ?, ?)", data["products"])

        con.execute(
            "CREATE TABLE bronze.warehouses (warehouse_id VARCHAR, warehouse_name VARCHAR, region VARCHAR)"
        )
        con.executemany("INSERT INTO bronze.warehouses VALUES (?, ?, ?)", data["warehouses"])

        con.execute(
            "CREATE TABLE bronze.sales_orders ("
            "order_id VARCHAR, customer_id VARCHAR, warehouse_id VARCHAR, "
            "order_date VARCHAR, total_amount BIGINT)"
        )
        for rows in data["monthly_orders"].values():
            con.executemany("INSERT INTO bronze.sales_orders VALUES (?, ?, ?, ?, ?)", rows)

        con.execute(
            "CREATE TABLE bronze.order_lines ("
            "line_id VARCHAR, order_id VARCHAR, product_id VARCHAR, qty BIGINT, line_amount BIGINT)"
        )
        for rows in data["monthly_lines"].values():
            con.executemany("INSERT INTO bronze.order_lines VALUES (?, ?, ?, ?, ?)", rows)

        con.execute(
            "CREATE TABLE bronze.invoices ("
            "invoice_id VARCHAR, order_id VARCHAR, customer_id VARCHAR, amount BIGINT, status VARCHAR)"
        )
        for rows in data["monthly_invoices"].values():
            con.executemany("INSERT INTO bronze.invoices VALUES (?, ?, ?, ?, ?)", rows)

        con.execute(
            "CREATE TABLE bronze.inventory (warehouse_id VARCHAR, product_id VARCHAR, qty_on_hand BIGINT)"
        )
        for rows in data["warehouse_stock"].values():
            con.executemany("INSERT INTO bronze.inventory VALUES (?, ?, ?)", rows)

        truth: dict[str, list[dict[str, Any]]] = {}
        for q in ACME_QUESTIONS:
            cur = con.execute(q.gold_sql)
            cols = [str(d[0]) for d in (cur.description or [])]
            truth[q.qid] = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
        return truth
    finally:
        con.close()
