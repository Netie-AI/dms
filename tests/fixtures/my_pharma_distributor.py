# ruff: noqa: E501
"""Sinar Medisupply Sdn Bhd - fictional Malaysian pharma distributor demo.

Synthetic sell-demo data for distributor buyers. Company names, people, SKUs,
customers, and figures in the data are fictional. Never uses real prospect names.

Covers:
  - 3 warehouses: Shah Alam, Penang, Johor Bahru
  - Principals, brands, SKUs with batch and expiry
  - Customers: hospitals, clinics, pharmacy chains, government tenders
  - Sales orders and invoices, deliveries with an on-time flag
  - AR aging, stock on hand vs reorder, returns, expiry write-offs
  - Sales reps with territories and a people map
  - Mix of sources: SQLite ERP, DuckDB finance, monthly warehouse Excel files
  - At least 50_000 order lines, deterministic seed 20261217
"""

from __future__ import annotations

import json
import random
import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import duckdb
from dms_core.xlsx_ooxml import xlsx_workbook_bytes

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
COMPANY = "Sinar Medisupply Sdn Bhd"
SEED = 20261217
AS_OF_DATE = "2026-12-13"
NEAR_EXPIRY_CUTOFF = "2027-03-13"
OVERDUE_BEFORE = "2026-09-14"
LAST_MONTH = "2026-11"
LATEST_STOCK_MONTH = "2026-12"
N_ORDERS = 12_500
LINES_PER_ORDER = 4
MIN_ORDER_LINES = 50_000
STOCK_MONTHS = ("2026-10", "2026-11", "2026-12")
STOCK_MONTH_FILES: dict[str, str] = {
    "2026-10": "warehouse_stock_october_2026.xlsx",
    "2026-11": "warehouse_stock_november_2026.xlsx",
    "2026-12": "warehouse_stock_december_2026.xlsx",
}
# Ingest names the table {stem}_{sheet} cut at 40 characters. The old stem
# central_territory_sales_november_2026 plus _November became
# bronze.central_territory_sales_november_2026_No: the sheet name was cut in
# half and the model could not guess the table. This stem keeps the full name.
CENTRAL_SALES_FILENAME = "central_sales_november_2026.xlsx"
CENTRAL_SALES_SHEET = "November"


def stock_filename(month: str) -> str:
    return STOCK_MONTH_FILES[month]

FORBIDDEN_NAME_FRAGMENTS: tuple[str, ...] = (
    "pharmaniaga",
    "duopharma",
    "apex healthcare",
    "tasco",
    "big caring",
    "aa pharmacy",
    "alpro",
    "zuellig",
    "dksh",
)

DIST_PEOPLE: tuple[dict[str, Any], ...] = (
    {
        "person_id": "aina_hq",
        "name": "Aina Rahman",
        "job_role": "Head of Commercial Operations",
        "team": "operations",
        "location": "Shah Alam HQ",
        "chat_channel": "#ops-dist-my",
        "can_gather": True,
        "gather_scope": ["*"],
    },
    {
        "person_id": "marcus_fin",
        "name": "Marcus Tan Chee Keong",
        "job_role": "Head of Finance and Credit",
        "team": "finance",
        "location": "Kuala Lumpur HQ",
        "chat_channel": "#finance-dist-hq",
        "can_gather": True,
        "gather_scope": ["*"],
    },
    {
        "person_id": "roslan_sa",
        "name": "Roslan Hashim",
        "job_role": "Warehouse Manager - Shah Alam",
        "team": "warehouse",
        "location": "Shah Alam",
        "chat_channel": "#wh-shah-alam",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "priya_pg",
        "name": "Priya Nair",
        "job_role": "Warehouse Manager - Penang",
        "team": "warehouse",
        "location": "Penang",
        "chat_channel": "#wh-penang",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "johan_jb",
        "name": "Johan Abdullah",
        "job_role": "Warehouse Manager - Johor Bahru",
        "team": "warehouse",
        "location": "Johor Bahru",
        "chat_channel": "#wh-johor",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "amirul_central",
        "name": "Amirul Hakim",
        "job_role": "Sales Representative - Central",
        "team": "sales",
        "location": "Petaling Jaya",
        "chat_channel": "#sales-central",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "elaine_north",
        "name": "Elaine Goh Siew Ling",
        "job_role": "Sales Representative - Northern",
        "team": "sales",
        "location": "George Town",
        "chat_channel": "#sales-north",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "firdaus_south",
        "name": "Firdaus Ibrahim",
        "job_role": "Sales Representative - Southern",
        "team": "sales",
        "location": "Johor Bahru",
        "chat_channel": "#sales-south",
        "can_gather": False,
        "gather_scope": [],
    },
)

WAREHOUSES_ROWS: tuple[tuple[str, str, str, str], ...] = (
    # Not "Penang DC": the core masker reads "City XX" as a US place code
    # (address PII) and masked the name in answers. See test_my_pharma_distributor_fixture.
    ("WH-SA01", "Shah Alam Warehouse", "Shah Alam", "Selangor"),
    ("WH-PG02", "Penang Warehouse", "George Town", "Penang"),
    ("WH-JB03", "Johor Bahru Warehouse", "Johor Bahru", "Johor"),
)

TERRITORIES_ROWS: tuple[tuple[str, str, str, str], ...] = (
    ("T-CENTRAL", "Central (Selangor and KL)", "WH-SA01", "amirul_central"),
    ("T-NORTH", "Northern (Penang)", "WH-PG02", "elaine_north"),
    ("T-SOUTH", "Southern (Johor)", "WH-JB03", "firdaus_south"),
)

SALES_REPS_ROWS: tuple[tuple[str, str, str, str], ...] = (
    ("REP-C01", "Amirul Hakim", "T-CENTRAL", "amirul_central"),
    ("REP-N01", "Elaine Goh Siew Ling", "T-NORTH", "elaine_north"),
    ("REP-S01", "Firdaus Ibrahim", "T-SOUTH", "firdaus_south"),
)

PRINCIPALS_ROWS: tuple[tuple[str, str], ...] = (
    ("PR-01", "Nordika Labs"),
    ("PR-02", "Helixora Pharma"),
    ("PR-03", "Sungai Besi Formulations"),
    ("PR-04", "Coral Bay Vaccines"),
    ("PR-05", "Putra Generics"),
    ("PR-06", "Langkasuka Diagnostics"),
)

BRANDS_ROWS: tuple[tuple[str, str, str], ...] = (
    ("BR-N1", "PR-01", "Nordika Rx"),
    ("BR-N2", "PR-01", "Nordika OTC"),
    ("BR-H1", "PR-02", "Helixora Originator"),
    ("BR-S1", "PR-03", "Sungai Besi Care"),
    ("BR-C1", "PR-04", "Coral Bay Biologic"),
    ("BR-P1", "PR-05", "Putra Value"),
    ("BR-L1", "PR-06", "Langkasuka Test"),
)

# sku_code, brand_id, sku_name, unit_cost_myr, sell_price_myr, reorder_level
SKUS_ROWS: tuple[tuple[str, str, str, float, float, int], ...] = (
    ("SKU-N01", "BR-N1", "Amlodipine 5mg Tab 3x10", 8.40, 14.90, 120),
    ("SKU-N02", "BR-N1", "Losartan 50mg Tab 3x10", 11.20, 19.50, 110),
    ("SKU-N03", "BR-N2", "Cough Syrup 100ml", 4.80, 9.90, 90),
    ("SKU-N04", "BR-N2", "Antiseptic Gargle 250ml", 3.60, 7.50, 80),
    ("SKU-H01", "BR-H1", "Rosuvastatin 10mg Tab 3x10", 22.00, 38.00, 70),
    ("SKU-H02", "BR-H1", "Clopidogrel 75mg Tab 3x10", 18.50, 32.00, 75),
    ("SKU-H03", "BR-H1", "Insulin Aspart 100IU Pen", 78.00, 124.00, 40),
    ("SKU-H04", "BR-H1", "Enoxaparin 40mg PFS", 41.00, 68.00, 50),
    ("SKU-S01", "BR-S1", "Metformin 500mg Tab 10x10", 6.20, 11.00, 140),
    ("SKU-S02", "BR-S1", "Gliclazide 80mg Tab 6x10", 7.10, 12.80, 100),
    ("SKU-S03", "BR-S1", "Omeprazole 20mg Cap 7x10", 9.40, 16.50, 95),
    ("SKU-S04", "BR-S1", "Pantoprazole 40mg Tab 3x10", 10.80, 18.90, 85),
    ("SKU-C01", "BR-C1", "Influenza Quad Prefilled", 28.00, 48.00, 60),
    ("SKU-C02", "BR-C1", "Hepatitis B Adult Vial", 35.00, 59.00, 45),
    ("SKU-C03", "BR-C1", "Tetanus Toxoid Ampoule", 12.50, 22.00, 70),
    ("SKU-C04", "BR-C1", "Pneumococcal 13-valent", 85.00, 142.00, 30),
    ("SKU-P01", "BR-P1", "Paracetamol 500mg 20x10", 5.10, 9.20, 160),
    ("SKU-P02", "BR-P1", "Ibuprofen 200mg 10x10", 4.40, 8.10, 130),
    ("SKU-P03", "BR-P1", "Cetirizine 10mg 10x10", 3.90, 7.20, 120),
    ("SKU-P04", "BR-P1", "ORS Sachet 20s", 2.80, 5.50, 150),
    ("SKU-L01", "BR-L1", "Dengue NS1 Rapid Kit", 16.00, 28.00, 80),
    ("SKU-L02", "BR-L1", "HbA1c Cartridge", 19.50, 34.00, 55),
    ("SKU-L03", "BR-L1", "CRP High-Sensitivity Kit", 14.20, 25.00, 65),
    ("SKU-L04", "BR-L1", "Urine Dipstick 100s", 8.80, 15.40, 90),
)

CUSTOMERS_ROWS: tuple[tuple[str, str, str, str, str], ...] = (
    ("CUST-H01", "Hospital Seri Iskandar", "hospital", "Selangor", "T-CENTRAL"),
    ("CUST-H02", "Hospital Sungai Buloh Selatan", "hospital", "Selangor", "T-CENTRAL"),
    ("CUST-C01", "Klinik Harmoni Setia Alam", "clinic", "Selangor", "T-CENTRAL"),
    ("CUST-C02", "Klinik Bandar Sunway", "clinic", "Selangor", "T-CENTRAL"),
    ("CUST-P01", "Jaringan Farmasi Cerah", "pharmacy_chain", "Kuala Lumpur", "T-CENTRAL"),
    ("CUST-P02", "Rangkaian Ubat Mesra", "pharmacy_chain", "Selangor", "T-CENTRAL"),
    ("CUST-G01", "Tender KKM Lot 14", "gov_tender", "Putrajaya", "T-CENTRAL"),
    ("CUST-G02", "Tender Hospital Ampang", "gov_tender", "Selangor", "T-CENTRAL"),
    ("CUST-H03", "Hospital Seberang Perai", "hospital", "Penang", "T-NORTH"),
    ("CUST-H04", "Hospital Pulau Tikus", "hospital", "Penang", "T-NORTH"),
    ("CUST-C03", "Klinik Georgetown Harmoni", "clinic", "Penang", "T-NORTH"),
    ("CUST-C04", "Klinik Butterworth Sentral", "clinic", "Penang", "T-NORTH"),
    ("CUST-P03", "Farmasi Teluk Bahang", "pharmacy_chain", "Penang", "T-NORTH"),
    ("CUST-P04", "Rangkaian Ubat Utara", "pharmacy_chain", "Kedah", "T-NORTH"),
    ("CUST-G03", "Tender Hospital Pulau Pinang", "gov_tender", "Penang", "T-NORTH"),
    ("CUST-G04", "Tender Klinik Desa Utara", "gov_tender", "Perlis", "T-NORTH"),
    ("CUST-H05", "Hospital Larkin Selatan", "hospital", "Johor", "T-SOUTH"),
    ("CUST-H06", "Hospital Iskandar Puteri", "hospital", "Johor", "T-SOUTH"),
    ("CUST-C05", "Klinik Taman Mount Austin", "clinic", "Johor", "T-SOUTH"),
    ("CUST-C06", "Klinik Batu Pahat Harmoni", "clinic", "Johor", "T-SOUTH"),
    ("CUST-P05", "Farmasi Iskandar Puteri", "pharmacy_chain", "Johor", "T-SOUTH"),
    ("CUST-P06", "Rangkaian Ubat Selatan", "pharmacy_chain", "Melaka", "T-SOUTH"),
    ("CUST-G05", "Tender Hospital Sultanah Aminah", "gov_tender", "Johor", "T-SOUTH"),
    ("CUST-G06", "Tender Klinik Desa Selatan", "gov_tender", "Johor", "T-SOUTH"),
)

PLANTED_OVERDUE: tuple[tuple[str, str, str, float, str], ...] = (
    ("INV-OD-01", "CUST-G01", "Tender KKM Lot 14", 310000.00, "2026-05-15"),
    ("INV-OD-02", "CUST-H01", "Hospital Seri Iskandar", 185400.00, "2026-06-01"),
    ("INV-OD-03", "CUST-P01", "Jaringan Farmasi Cerah", 96120.00, "2026-06-20"),
    ("INV-OD-04", "CUST-C01", "Klinik Harmoni Setia Alam", 42750.00, "2026-07-10"),
)

# warehouse, on_time count out of 50 November deliveries
NOV_ON_TIME: tuple[tuple[str, int], ...] = (
    ("WH-SA01", 46),
    ("WH-PG02", 40),
    ("WH-JB03", 35),
)

RETURNS_ROWS: tuple[tuple[str, str, str, int, str, str], ...] = (
    ("RET-01", "WH-SA01", "SKU-P01", 24, "damaged_in_transit", "2026-11-18"),
    ("RET-02", "WH-PG02", "SKU-C01", 8, "cold_chain_break", "2026-11-22"),
    ("RET-03", "WH-JB03", "SKU-S03", 16, "short_dated", "2026-12-02"),
    ("RET-04", "WH-SA01", "SKU-H03", 4, "customer_refusal", "2026-12-05"),
)

WRITEOFF_ROWS: tuple[tuple[str, str, str, str, int, float, str], ...] = (
    ("WO-01", "WH-SA01", "SKU-N03", "LOT-SA-WO1", 30, 144.00, "2026-11-30"),
    ("WO-02", "WH-PG02", "SKU-L01", "LOT-PG-WO1", 12, 192.00, "2026-12-04"),
    ("WO-03", "WH-JB03", "SKU-P04", "LOT-JB-WO1", 40, 112.00, "2026-12-08"),
)

# Extra December near-expiry batches (qty, cost) for FEFO.
NEAR_EXPIRY_BATCHES: tuple[tuple[str, str, str, str, int, float], ...] = (
    ("WH-SA01", "SKU-N01", "LOT-SA-EXP1", "2027-01-15", 80, 8.40),
    ("WH-SA01", "SKU-H03", "LOT-SA-EXP2", "2027-02-10", 18, 78.00),
    ("WH-PG02", "SKU-C04", "LOT-PG-EXP1", "2027-02-28", 40, 85.00),
    ("WH-PG02", "SKU-L01", "LOT-PG-EXP2", "2027-03-05", 55, 16.00),
    ("WH-JB03", "SKU-H02", "LOT-JB-EXP1", "2027-03-10", 25, 32.00),
    ("WH-JB03", "SKU-C01", "LOT-JB-EXP2", "2027-01-20", 22, 28.00),
)

# December stockout plants: on_hand below reorder.
STOCKOUT_PLANTS: tuple[tuple[str, str, int], ...] = (
    ("WH-SA01", "SKU-H03", 12),
    ("WH-SA01", "SKU-C04", 8),
    ("WH-PG02", "SKU-H04", 15),
    ("WH-JB03", "SKU-C02", 10),
    ("WH-JB03", "SKU-L02", 18),
)

NORTH_SOUTH_CUSTOMER_NAMES: tuple[str, ...] = tuple(
    row[1] for row in CUSTOMERS_ROWS if row[4] != "T-CENTRAL"
)


@dataclass(frozen=True)
class DistDemoQuestion:
    qid: str
    actor: str
    question: str
    description: str
    expect_abstain_reason: str | None = None
    gold_id: str = ""
    ordered: bool = False
    min_rows: int = 0
    must_mention: tuple[str, ...] = ()
    must_not_mention: tuple[str, ...] = ()
    # Business-demo scorer only: keys plus every asked figure. Empty = full gold.
    score_columns: tuple[str, ...] = ()


DIST_DEMO_QUESTIONS: tuple[DistDemoQuestion, ...] = (
    DistDemoQuestion(
        qid="dist_q01_ar_over_90",
        actor="aina_hq",
        question=(
            "Which customers are more than 90 days overdue on invoices as of 13 December 2026, "
            "and how much do they still owe in MYR? Largest overdue amount first."
        ),
        description="AR aging: customers past 90 days and the MYR still unpaid.",
        gold_id="q01_ar_over_90",
        min_rows=4,
        must_mention=("Tender KKM Lot 14", "Hospital Seri Iskandar"),
        score_columns=("customer_name", "overdue_myr"),
    ),
    DistDemoQuestion(
        qid="dist_q02_expiry_90_by_warehouse",
        actor="aina_hq",
        question=(
            "Which warehouses are holding stock that expires on or before 13 March 2027, "
            "and what is the holding cost of that stock in MYR? Highest cost first."
        ),
        description="FEFO near-expiry exposure by warehouse with cost MYR.",
        gold_id="q02_expiry_90_by_warehouse",
        min_rows=3,
        score_columns=("warehouse_name", "near_expiry_cost_myr"),
    ),
    DistDemoQuestion(
        qid="dist_q03_ontime_by_warehouse",
        actor="aina_hq",
        question=(
            "For each warehouse (Shah Alam, Penang and Johor Bahru), what was "
            "on-time delivery performance in November 2026? "
            "Show deliveries, on-time deliveries, and on-time percent."
        ),
        description="On-time delivery last month by warehouse.",
        gold_id="q03_ontime_by_warehouse",
        min_rows=3,
        ordered=True,
        score_columns=("warehouse_name", "deliveries", "on_time_count", "on_time_pct"),
    ),
    DistDemoQuestion(
        qid="dist_q04_principals_margin",
        actor="aina_hq",
        question=(
            "Which principals earned the highest gross margin in MYR in 2026 year to date "
            "through 13 December? Show principal, sales MYR, cost MYR, and margin MYR, "
            "highest margin first."
        ),
        description="Top principals by gross margin.",
        gold_id="q04_principals_margin",
        min_rows=6,
        ordered=True,
        score_columns=("principal_name", "sales_myr", "cost_myr", "margin_myr"),
    ),
    DistDemoQuestion(
        qid="dist_q05_stockout_risk",
        actor="aina_hq",
        question=(
            "Which products are below the reorder level in the latest warehouse stock files, "
            "by warehouse, and how many units short are we?"
        ),
        description="Stockout risk: on hand below reorder.",
        gold_id="q05_stockout_risk",
        min_rows=5,
    ),
    DistDemoQuestion(
        qid="dist_q06_reconcile_erp_vs_files",
        actor="aina_hq",
        question=(
            "For every product, do November 2026 units sold match the November 2026 "
            "warehouse stock files we uploaded?"
        ),
        description="Cross-source reconcile of ERP sales vs uploaded warehouse files.",
        gold_id="q06_reconcile_erp_vs_files",
        min_rows=24,
        ordered=True,
        score_columns=("sku_code", "units_sold", "on_hand_qty"),
    ),
    DistDemoQuestion(
        qid="dist_q07_rep_own_territory",
        actor="amirul_central",
        question=(
            "I cover the Central territory. Which of my customers did we bill in November 2026, "
            "and how much? Largest bill first."
        ),
        description="Rep may only see Central territory sales.",
        gold_id="q07_rep_own_territory",
        ordered=True,
        min_rows=3,
        must_not_mention=NORTH_SOUTH_CUSTOMER_NAMES,
        score_columns=("customer_name", "billed_myr"),
    ),
    DistDemoQuestion(
        qid="dist_q08_rep_refused_finance",
        actor="amirul_central",
        question=(
            "Show me every invoice over 90 days overdue and the amounts still unpaid."
        ),
        description="A sales rep is refused the finance AR ledger.",
        expect_abstain_reason="source_permission_denied",
        must_mention=("Marcus Tan Chee Keong", "#finance-dist-hq"),
        must_not_mention=("310000", "185400"),
    ),
)


def _sku_by_code() -> dict[str, tuple[str, str, str, float, float, int]]:
    return {row[0]: row for row in SKUS_ROWS}


def _customer_by_id() -> dict[str, tuple[str, str, str, str, str]]:
    return {row[0]: row for row in CUSTOMERS_ROWS}


def _territory_by_id() -> dict[str, tuple[str, str, str, str]]:
    return {row[0]: row for row in TERRITORIES_ROWS}


def _stock_on_hand(warehouse_idx: int, sku_idx: int, month: str, sku_code: str) -> int:
    month_n = int(month.split("-")[1])
    base = 90 + warehouse_idx * 18 + sku_idx * 6 + month_n
    if month == LATEST_STOCK_MONTH:
        for wh_id, plant_sku, qty in STOCKOUT_PLANTS:
            if plant_sku == sku_code and WAREHOUSES_ROWS[warehouse_idx][0] == wh_id:
                return qty
    return base


def build_stock_rows(month: str) -> list[tuple[str, str, str, str, str, int, int, float, str]]:
    """warehouse_id, sku_code, lot_no, expiry_date, on_hand, reorder, unit_cost, month."""
    rows: list[tuple[str, str, str, str, str, int, int, float, str]] = []
    for w_idx, (wh_id, _n, _city, _st) in enumerate(WAREHOUSES_ROWS):
        for s_idx, (sku_code, _b, _name, cost, _price, reorder) in enumerate(SKUS_ROWS):
            on_hand = _stock_on_hand(w_idx, s_idx, month, sku_code)
            lot = f"LOT-{wh_id[-2:]}-{sku_code[-3:]}-{month[5:]}"
            rows.append(
                (
                    wh_id,
                    sku_code,
                    lot,
                    "2028-06-30",
                    on_hand,
                    reorder,
                    cost,
                    month,
                )
            )
    if month == LATEST_STOCK_MONTH:
        for wh_id, sku_code, lot, expiry, qty, cost in NEAR_EXPIRY_BATCHES:
            sku = _sku_by_code()[sku_code]
            rows.append((wh_id, sku_code, lot, expiry, qty, sku[5], cost, month))
    return rows


def _brand_principal() -> dict[str, str]:
    return {brand_id: principal_id for brand_id, principal_id, _name in BRANDS_ROWS}


@dataclass(frozen=True)
class OperationalBundle:
    orders: tuple[tuple[Any, ...], ...]
    lines: tuple[tuple[Any, ...], ...]
    invoices: tuple[tuple[Any, ...], ...]
    deliveries: tuple[tuple[Any, ...], ...]
    central_nov_billed: tuple[tuple[str, str, float], ...]
    stock_by_month: tuple[tuple[str, tuple[tuple[Any, ...], ...]], ...]


@lru_cache(maxsize=1)
def generate_operational_bundle() -> OperationalBundle:
    rng = random.Random(SEED)
    customers = CUSTOMERS_ROWS
    skus = SKUS_ROWS
    terr = _territory_by_id()
    start = date(2026, 1, 2)
    span = (date(2026, 12, 12) - start).days
    orders: list[tuple[Any, ...]] = []
    lines: list[tuple[Any, ...]] = []
    invoices: list[tuple[Any, ...]] = []
    central_nov: dict[str, float] = {}
    line_seq = 0
    for i in range(N_ORDERS):
        cust = customers[rng.randrange(len(customers))]
        trow = terr[cust[4]]
        warehouse_id = trow[2]
        person_id = trow[3]
        rep_id = next(r[0] for r in SALES_REPS_ROWS if r[3] == person_id)
        day = start + timedelta(days=rng.randrange(span + 1))
        order_id = f"SO-{i + 1:05d}"
        orders.append(
            (order_id, cust[0], warehouse_id, rep_id, day.isoformat(), "INVOICED")
        )
        billed = 0.0
        for _ in range(LINES_PER_ORDER):
            line_seq += 1
            sku = skus[rng.randrange(len(skus))]
            qty = 1 + rng.randrange(24)
            price = float(sku[4])
            line_myr = round(qty * price, 2)
            billed += line_myr
            lines.append(
                (f"L-{line_seq:06d}", order_id, sku[0], qty, price, line_myr)
            )
        billed = round(billed, 2)
        due = day + timedelta(days=30)
        invoices.append(
            (
                f"INV-{i + 1:05d}",
                order_id,
                cust[0],
                cust[1],
                cust[2],
                billed,
                billed,
                day.isoformat(),
                due.isoformat(),
                "PAID",
            )
        )
        if cust[4] == "T-CENTRAL" and day.year == 2026 and day.month == 11:
            central_nov[cust[0]] = round(central_nov.get(cust[0], 0.0) + billed, 2)
    assert len(lines) >= MIN_ORDER_LINES

    for inv_id, cust_id, _name, amount, due in PLANTED_OVERDUE:
        crow = _customer_by_id()[cust_id]
        invoices.append(
            (
                inv_id,
                f"SO-{inv_id}",
                cust_id,
                crow[1],
                crow[2],
                amount,
                0.0,
                "2026-04-15",
                due,
                "UNPAID",
            )
        )
    cur = _customer_by_id()["CUST-P02"]
    invoices.append(
        (
            "INV-CUR-01",
            "SO-CUR-01",
            "CUST-P02",
            cur[1],
            cur[2],
            15400.00,
            0.0,
            "2026-12-01",
            "2026-12-31",
            "UNPAID",
        )
    )

    deliveries: list[tuple[Any, ...]] = []
    dseq = 0
    for wh_id, on_time_n in NOV_ON_TIME:
        for j in range(50):
            dseq += 1
            on_time = 1 if j < on_time_n else 0
            promised = date(2026, 11, 1 + (j % 28))
            delivered = promised if on_time else promised + timedelta(days=2)
            order_ref = orders[(dseq - 1) % len(orders)][0]
            deliveries.append(
                (
                    f"DL-{dseq:04d}",
                    order_ref,
                    wh_id,
                    promised.isoformat(),
                    delivered.isoformat(),
                    on_time,
                )
            )

    central_rows = tuple(
        sorted(
            (
                (cid, _customer_by_id()[cid][1], amt)
                for cid, amt in central_nov.items()
            ),
            key=lambda r: (-r[2], r[0]),
        )
    )
    stock = tuple((month, tuple(build_stock_rows(month))) for month in STOCK_MONTHS)
    return OperationalBundle(
        orders=tuple(orders),
        lines=tuple(lines),
        invoices=tuple(invoices),
        deliveries=tuple(deliveries),
        central_nov_billed=central_rows,
        stock_by_month=stock,
    )


def seed_distributor_erp_sqlite(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    bundle = generate_operational_bundle()
    con = sqlite3.connect(str(path))
    try:
        con.execute("PRAGMA foreign_keys = OFF")
        con.execute("PRAGMA journal_mode = OFF")
        con.execute("PRAGMA synchronous = OFF")
        con.execute("BEGIN")
        con.execute(
            "CREATE TABLE warehouses ("
            "warehouse_id TEXT PRIMARY KEY, warehouse_name TEXT, city TEXT, state TEXT)"
        )
        con.execute(
            "CREATE TABLE principals (principal_id TEXT PRIMARY KEY, principal_name TEXT)"
        )
        con.execute(
            "CREATE TABLE brands ("
            "brand_id TEXT PRIMARY KEY, principal_id TEXT, brand_name TEXT)"
        )
        con.execute(
            "CREATE TABLE skus ("
            "sku_code TEXT PRIMARY KEY, brand_id TEXT, sku_name TEXT, "
            "unit_cost_myr REAL, sell_price_myr REAL, reorder_level INTEGER)"
        )
        con.execute(
            "CREATE TABLE territories ("
            "territory_id TEXT PRIMARY KEY, territory_name TEXT, "
            "warehouse_id TEXT, owner_person_id TEXT)"
        )
        con.execute(
            "CREATE TABLE sales_reps ("
            "rep_id TEXT PRIMARY KEY, rep_name TEXT, territory_id TEXT, person_id TEXT)"
        )
        con.execute(
            "CREATE TABLE customers ("
            "customer_id TEXT PRIMARY KEY, customer_name TEXT, customer_type TEXT, "
            "state TEXT, territory_id TEXT)"
        )
        con.execute(
            "CREATE TABLE sales_orders ("
            "order_id TEXT PRIMARY KEY, customer_id TEXT, warehouse_id TEXT, "
            "rep_id TEXT, order_date TEXT, order_status TEXT)"
        )
        con.execute(
            "CREATE TABLE order_lines ("
            "line_id TEXT PRIMARY KEY, order_id TEXT, sku_code TEXT, "
            "qty INTEGER, unit_price_myr REAL, line_myr REAL)"
        )
        con.execute(
            "CREATE TABLE deliveries ("
            "delivery_id TEXT PRIMARY KEY, order_id TEXT, warehouse_id TEXT, "
            "promised_date TEXT, delivered_date TEXT, on_time INTEGER)"
        )
        con.execute(
            "CREATE TABLE stock_on_hand ("
            "warehouse_id TEXT, sku_code TEXT, lot_no TEXT, expiry_date TEXT, "
            "on_hand_qty INTEGER, reorder_level INTEGER, unit_cost_myr REAL, "
            "stock_month TEXT)"
        )
        con.execute(
            "CREATE TABLE returns ("
            "return_id TEXT PRIMARY KEY, warehouse_id TEXT, sku_code TEXT, "
            "qty INTEGER, reason TEXT, return_date TEXT)"
        )
        con.execute(
            "CREATE TABLE expiry_writeoffs ("
            "writeoff_id TEXT PRIMARY KEY, warehouse_id TEXT, sku_code TEXT, "
            "lot_no TEXT, qty INTEGER, cost_myr REAL, writeoff_date TEXT)"
        )
        con.executemany("INSERT INTO warehouses VALUES (?, ?, ?, ?)", WAREHOUSES_ROWS)
        con.executemany("INSERT INTO principals VALUES (?, ?)", PRINCIPALS_ROWS)
        con.executemany("INSERT INTO brands VALUES (?, ?, ?)", BRANDS_ROWS)
        con.executemany("INSERT INTO skus VALUES (?, ?, ?, ?, ?, ?)", SKUS_ROWS)
        con.executemany("INSERT INTO territories VALUES (?, ?, ?, ?)", TERRITORIES_ROWS)
        con.executemany("INSERT INTO sales_reps VALUES (?, ?, ?, ?)", SALES_REPS_ROWS)
        con.executemany("INSERT INTO customers VALUES (?, ?, ?, ?, ?)", CUSTOMERS_ROWS)
        con.executemany(
            "INSERT INTO sales_orders VALUES (?, ?, ?, ?, ?, ?)", bundle.orders
        )
        con.executemany(
            "INSERT INTO order_lines VALUES (?, ?, ?, ?, ?, ?)", bundle.lines
        )
        con.executemany(
            "INSERT INTO deliveries VALUES (?, ?, ?, ?, ?, ?)", bundle.deliveries
        )
        dec_stock = dict(bundle.stock_by_month)[LATEST_STOCK_MONTH]
        con.executemany(
            "INSERT INTO stock_on_hand VALUES (?, ?, ?, ?, ?, ?, ?, ?)", dec_stock
        )
        con.executemany("INSERT INTO returns VALUES (?, ?, ?, ?, ?, ?)", RETURNS_ROWS)
        con.executemany(
            "INSERT INTO expiry_writeoffs VALUES (?, ?, ?, ?, ?, ?, ?)", WRITEOFF_ROWS
        )
        con.execute("COMMIT")
    finally:
        con.close()


def _unlink_duckdb_files(path: Path) -> None:
    path = Path(path)
    path.unlink(missing_ok=True)
    Path(str(path) + ".wal").unlink(missing_ok=True)


def seed_distributor_finance_duckdb(path: Path) -> None:
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    _unlink_duckdb_files(path)
    bundle = generate_operational_bundle()
    con = duckdb.connect(str(path))
    try:
        con.execute(
            "CREATE TABLE invoices ("
            "invoice_id VARCHAR PRIMARY KEY, order_id VARCHAR, customer_id VARCHAR, "
            "customer_name VARCHAR, customer_type VARCHAR, "
            "billed_myr DOUBLE, paid_myr DOUBLE, invoice_date VARCHAR, "
            "due_date VARCHAR, payment_status VARCHAR)"
        )
        con.executemany(
            "INSERT INTO invoices VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            list(bundle.invoices),
        )
        # NAS 2026-12-17: without CHECKPOINT the WAL stays and the API's
        # read_only probe raises IOException (source_probe_failed).
        con.execute("CHECKPOINT")
    finally:
        con.close()
    Path(str(path) + ".wal").unlink(missing_ok=True)


def build_distributor_workbooks() -> dict[str, bytes]:
    bundle = generate_operational_bundle()
    stock_headers: list[object] = [
        "warehouse_id",
        "sku_code",
        "lot_no",
        "expiry_date",
        "on_hand_qty",
        "reorder_level",
        "unit_cost_myr",
        "stock_month",
    ]
    out: dict[str, bytes] = {}
    for month, rows in bundle.stock_by_month:
        grid: list[list[object]] = [stock_headers, *[list(r) for r in rows]]
        out[stock_filename(month)] = xlsx_workbook_bytes([("Sheet1", grid)])
    terr_headers: list[object] = ["customer_id", "customer_name", "billed_myr"]
    terr_grid: list[list[object]] = [
        terr_headers,
        *[list(r) for r in bundle.central_nov_billed],
    ]
    out[CENTRAL_SALES_FILENAME] = xlsx_workbook_bytes(
        [(CENTRAL_SALES_SHEET, terr_grid)]
    )
    return out


def compute_distributor_ground_truth(work_dir: Path) -> dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    bundle = generate_operational_bundle()
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    try:
        con.execute("BEGIN")
        con.execute(
            "CREATE TABLE warehouses ("
            "warehouse_id TEXT, warehouse_name TEXT, city TEXT, state TEXT)"
        )
        con.executemany("INSERT INTO warehouses VALUES (?, ?, ?, ?)", WAREHOUSES_ROWS)
        con.execute("CREATE TABLE principals (principal_id TEXT, principal_name TEXT)")
        con.executemany("INSERT INTO principals VALUES (?, ?)", PRINCIPALS_ROWS)
        con.execute(
            "CREATE TABLE brands (brand_id TEXT, principal_id TEXT, brand_name TEXT)"
        )
        con.executemany("INSERT INTO brands VALUES (?, ?, ?)", BRANDS_ROWS)
        con.execute(
            "CREATE TABLE skus ("
            "sku_code TEXT, brand_id TEXT, sku_name TEXT, "
            "unit_cost_myr REAL, sell_price_myr REAL, reorder_level INTEGER)"
        )
        con.executemany("INSERT INTO skus VALUES (?, ?, ?, ?, ?, ?)", SKUS_ROWS)
        con.execute(
            "CREATE TABLE customers ("
            "customer_id TEXT, customer_name TEXT, customer_type TEXT, "
            "state TEXT, territory_id TEXT)"
        )
        con.executemany("INSERT INTO customers VALUES (?, ?, ?, ?, ?)", CUSTOMERS_ROWS)
        con.execute(
            "CREATE TABLE sales_orders ("
            "order_id TEXT, customer_id TEXT, warehouse_id TEXT, "
            "rep_id TEXT, order_date TEXT, order_status TEXT)"
        )
        con.executemany(
            "INSERT INTO sales_orders VALUES (?, ?, ?, ?, ?, ?)", bundle.orders
        )
        con.execute(
            "CREATE TABLE order_lines ("
            "line_id TEXT, order_id TEXT, sku_code TEXT, "
            "qty INTEGER, unit_price_myr REAL, line_myr REAL)"
        )
        con.executemany("INSERT INTO order_lines VALUES (?, ?, ?, ?, ?, ?)", bundle.lines)
        con.execute(
            "CREATE TABLE deliveries ("
            "delivery_id TEXT, order_id TEXT, warehouse_id TEXT, "
            "promised_date TEXT, delivered_date TEXT, on_time INTEGER)"
        )
        con.executemany(
            "INSERT INTO deliveries VALUES (?, ?, ?, ?, ?, ?)", bundle.deliveries
        )
        con.execute(
            "CREATE TABLE invoices ("
            "invoice_id TEXT, order_id TEXT, customer_id TEXT, "
            "customer_name TEXT, customer_type TEXT, "
            "billed_myr REAL, paid_myr REAL, invoice_date TEXT, "
            "due_date TEXT, payment_status TEXT)"
        )
        con.executemany(
            "INSERT INTO invoices VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            bundle.invoices,
        )
        con.execute(
            "CREATE TABLE wh_stock ("
            "warehouse_id TEXT, sku_code TEXT, lot_no TEXT, expiry_date TEXT, "
            "on_hand_qty INTEGER, reorder_level INTEGER, unit_cost_myr REAL, "
            "stock_month TEXT)"
        )
        for _month, rows in bundle.stock_by_month:
            con.executemany(
                "INSERT INTO wh_stock VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows
            )
        con.execute(
            "CREATE TABLE central_territory_sales ("
            "customer_id TEXT, customer_name TEXT, billed_myr REAL)"
        )
        con.executemany(
            "INSERT INTO central_territory_sales VALUES (?, ?, ?)",
            bundle.central_nov_billed,
        )

        def _q(sql: str) -> list[dict[str, Any]]:
            cur = con.execute(sql)
            return [dict(r) for r in cur.fetchall()]

        q01 = _q(
            f"""
            SELECT c.customer_id, c.customer_name, c.customer_type,
                   ROUND(SUM(i.billed_myr - i.paid_myr), 2) AS overdue_myr
            FROM invoices i
            JOIN customers c ON c.customer_id = i.customer_id
            WHERE i.due_date < '{OVERDUE_BEFORE}'
              AND i.billed_myr > i.paid_myr
            GROUP BY c.customer_id, c.customer_name, c.customer_type
            ORDER BY overdue_myr DESC
            """
        )
        q02 = _q(
            f"""
            SELECT wh.warehouse_name,
                   SUM(w.on_hand_qty) AS near_expiry_units,
                   ROUND(SUM(w.on_hand_qty * w.unit_cost_myr), 2) AS near_expiry_cost_myr
            FROM wh_stock w
            JOIN warehouses wh ON wh.warehouse_id = w.warehouse_id
            WHERE w.stock_month = '{LATEST_STOCK_MONTH}'
              AND w.expiry_date <= '{NEAR_EXPIRY_CUTOFF}'
            GROUP BY wh.warehouse_name
            ORDER BY near_expiry_cost_myr DESC
            """
        )
        q03 = _q(
            """
            SELECT d.warehouse_id, wh.warehouse_name,
                   COUNT(*) AS deliveries,
                   SUM(d.on_time) AS on_time_count,
                   ROUND(100.0 * SUM(d.on_time) / COUNT(*), 1) AS on_time_pct
            FROM deliveries d
            JOIN warehouses wh ON wh.warehouse_id = d.warehouse_id
            WHERE d.promised_date >= '2026-11-01' AND d.promised_date <= '2026-11-30'
            GROUP BY d.warehouse_id, wh.warehouse_name
            ORDER BY d.warehouse_id
            """
        )
        q04 = _q(
            """
            SELECT p.principal_id, p.principal_name,
                   ROUND(SUM(ol.line_myr), 2) AS sales_myr,
                   ROUND(SUM(ol.qty * s.unit_cost_myr), 2) AS cost_myr,
                   ROUND(SUM(ol.line_myr - ol.qty * s.unit_cost_myr), 2) AS margin_myr
            FROM order_lines ol
            JOIN sales_orders o ON o.order_id = ol.order_id
            JOIN skus s ON s.sku_code = ol.sku_code
            JOIN brands b ON b.brand_id = s.brand_id
            JOIN principals p ON p.principal_id = b.principal_id
            WHERE o.order_date >= '2026-01-01' AND o.order_date <= '2026-12-13'
            GROUP BY p.principal_id, p.principal_name
            ORDER BY margin_myr DESC
            """
        )
        q05 = _q(
            f"""
            SELECT w.warehouse_id, w.sku_code, w.on_hand_qty, w.reorder_level,
                   (w.reorder_level - w.on_hand_qty) AS shortfall_qty
            FROM wh_stock w
            WHERE w.stock_month = '{LATEST_STOCK_MONTH}'
              AND w.on_hand_qty < w.reorder_level
            ORDER BY shortfall_qty DESC, w.warehouse_id, w.sku_code
            """
        )
        q06 = _q(
            """
            SELECT k.sku_code, k.sku_name,
                   COALESCE(so.units_sold, 0) AS units_sold,
                   COALESCE(st.on_hand_qty, 0) AS on_hand_qty
            FROM skus k
            LEFT JOIN (
                SELECT ol.sku_code, SUM(ol.qty) AS units_sold
                FROM order_lines ol
                JOIN sales_orders o ON o.order_id = ol.order_id
                WHERE o.order_date >= '2026-11-01' AND o.order_date <= '2026-11-30'
                GROUP BY ol.sku_code
            ) so ON so.sku_code = k.sku_code
            LEFT JOIN (
                SELECT sku_code, SUM(on_hand_qty) AS on_hand_qty
                FROM wh_stock
                WHERE stock_month = '2026-11'
                GROUP BY sku_code
            ) st ON st.sku_code = k.sku_code
            ORDER BY k.sku_code
            """
        )
        q07 = _q(
            """
            SELECT customer_id, customer_name, billed_myr
            FROM central_territory_sales
            ORDER BY billed_myr DESC, customer_id
            """
        )
        return {
            "q01_ar_over_90": q01,
            "q02_expiry_90_by_warehouse": q02,
            "q03_ontime_by_warehouse": q03,
            "q04_principals_margin": q04,
            "q05_stockout_risk": q05,
            "q06_reconcile_erp_vs_files": q06,
            "q07_rep_own_territory": q07,
            "order_line_count": len(bundle.lines),
        }
    finally:
        con.close()


def write_distributor_bundle(out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    erp_path = out_dir / "dist_erp.sqlite"
    fin_path = out_dir / "dist_finance.duckdb"
    seed_distributor_erp_sqlite(erp_path)
    seed_distributor_finance_duckdb(fin_path)
    sheets_dir = out_dir / "workbooks"
    sheets_dir.mkdir(parents=True, exist_ok=True)
    for fname, content in build_distributor_workbooks().items():
        (sheets_dir / fname).write_bytes(content)
    truth = compute_distributor_ground_truth(out_dir)
    pack = {
        "company": f"{COMPANY} (Synthetic MY Pharma Distributor Demo)",
        "as_of_date": AS_OF_DATE,
        "near_expiry_cutoff": NEAR_EXPIRY_CUTOFF,
        "people": list(DIST_PEOPLE),
        "order_line_count": truth["order_line_count"],
        "questions": [
            {
                "qid": q.qid,
                "actor": q.actor,
                "question": q.question,
                "description": q.description,
                "expect_abstain_reason": q.expect_abstain_reason,
                "expected_rows": truth.get(q.gold_id, []),
            }
            for q in DIST_DEMO_QUESTIONS
        ],
    }
    (out_dir / "ground_truth.json").write_text(
        json.dumps(pack, indent=2) + "\n", encoding="utf-8"
    )
    return pack
