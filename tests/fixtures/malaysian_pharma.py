# ruff: noqa: E501
"""Malaysian Pharmacy chain demo - Seri Medika Pharma & Wellness Sdn Bhd.

Synthetic sales-demo scenario for Malaysian retail pharmacy chains.
All company names, people, and figures in the data are fictional.

Covers:
  - 8 branches across 7 Malaysian states (Selangor, Kuala Lumpur, Penang, Johor,
    Sabah, Sarawak, Perak, Pahang)
  - 10 people: 8 branch pharmacist-managers, 1 regional ops lead (Nur Aisyah Razak),
    and 1 commercial finance & rebates owner (Jason Lim Wei Jie), with chat channels
  - 2 branches (Ipoh Greentown BR-IP07 and Kuantan Indera Mahkota BR-KT08) that have
    NOT submitted Week 50's physical stock report (overdue as of 2026-12-13)
  - In-place ERP/POS SQLite database (`pharma_erp`: `branches`, `skus`, `sell_out_weekly`,
    `purchase_orders`, including >200 sell-out rows so uncapped row delivery is verified)
  - In-place Finance Distributor AP & Rebates DuckDB (`pharma_finance`: `distributor_invoices`)
  - 6 HQ-grouped weekly branch batch-stock Excel workbooks (`branch_stock_wh1.xlsx` ..
    `branch_stock_wh6.xlsx` -> `bronze.branch_stock` with SKU, batch_no, expiry_date,
    on_hand_qty, reorder_level)
  - Per-branch local batch register Excel workbooks (`pj_ss2_register.xlsx`,
    `pg_georgetown_register.xlsx`) scoped so each branch manager sees ONLY their own branch
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
from dms_core.xlsx_ooxml import xlsx_workbook_bytes

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
AS_OF_DATE = "2026-12-13"
NEAR_EXPIRY_CUTOFF = "2027-03-13"  # 90-day FEFO window from 2026-12-13

PHARMA_PEOPLE: tuple[dict[str, Any], ...] = (
    {
        "person_id": "nur_aisyah_hq",
        "name": "Nur Aisyah Razak",
        "job_role": "Regional Pharmacy Operations Lead",
        "team": "operations",
        "location": "Shah Alam HQ",
        "chat_channel": "#ops-pharma-my",
        "can_gather": True,
        "gather_scope": ["*"],
    },
    {
        "person_id": "jason_lim_fin",
        "name": "Jason Lim Wei Jie",
        "job_role": "Head of Commercial Finance & Rebates",
        "team": "finance",
        "location": "Kuala Lumpur HQ",
        "chat_channel": "#finance-pharma-hq",
        "can_gather": True,
        "gather_scope": ["*"],
    },
    {
        "person_id": "siti_pj",
        "name": "Siti Hajar Mohd",
        "job_role": "Branch Pharmacist Manager - PJ SS2",
        "team": "retail_branch",
        "location": "Petaling Jaya",
        "chat_channel": "#branch-pj-ss2",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "meiling_kl",
        "name": "Tan Mei Ling",
        "job_role": "Branch Pharmacist Manager - Bangsar",
        "team": "retail_branch",
        "location": "Kuala Lumpur",
        "chat_channel": "#branch-kl-bangsar",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "kavitha_pg",
        "name": "Kavitha Murugan",
        "job_role": "Branch Pharmacist Manager - George Town",
        "team": "retail_branch",
        "location": "Penang",
        "chat_channel": "#branch-pg-georgetown",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "hafiz_jb",
        "name": "Hafizuddin Ismail",
        "job_role": "Branch Pharmacist Manager - JB Mount Austin",
        "team": "retail_branch",
        "location": "Johor Bahru",
        "chat_channel": "#branch-jb-austin",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "agnes_kk",
        "name": "Agnes Wong Mei Yee",
        "job_role": "Branch Pharmacist Manager - KK Lintas",
        "team": "retail_branch",
        "location": "Kota Kinabalu",
        "chat_channel": "#branch-kk-lintas",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "daniel_kch",
        "name": "Daniel Anak Banting",
        "job_role": "Branch Pharmacist Manager - Kuching Song",
        "team": "retail_branch",
        "location": "Kuching",
        "chat_channel": "#branch-kch-song",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "rajesh_ipoh",
        "name": "Rajesh Krishnan",
        "job_role": "Branch Pharmacist Manager - Ipoh Greentown",
        "team": "retail_branch",
        "location": "Ipoh",
        "chat_channel": "#branch-ipoh-greentown",
        "can_gather": False,
        "gather_scope": [],
    },
    {
        "person_id": "farhana_ktn",
        "name": "Nurul Farhana Zulkifli",
        "job_role": "Branch Pharmacist Manager - Kuantan IM",
        "team": "retail_branch",
        "location": "Kuantan",
        "chat_channel": "#branch-kuantan-im",
        "can_gather": False,
        "gather_scope": [],
    },
)

BRANCHES_ROWS: tuple[tuple[str, str, str, str, str], ...] = (
    ("BR-PJ01", "PJ SS2 Flagship", "Selangor", "Siti Hajar Mohd", "reported"),
    ("BR-KL02", "Bangsar Telawi", "Kuala Lumpur", "Tan Mei Ling", "reported"),
    ("BR-PG03", "George Town Pulau Tikus", "Penang", "Kavitha Murugan", "reported"),
    ("BR-JB04", "JB Mount Austin", "Johor", "Hafizuddin Ismail", "reported"),
    ("BR-SB05", "KK Lintas Plaza", "Sabah", "Agnes Wong Mei Yee", "reported"),
    ("BR-SW06", "Kuching Jalan Song", "Sarawak", "Daniel Anak Banting", "reported"),
    ("BR-IP07", "Ipoh Greentown", "Perak", "Rajesh Krishnan", "overdue"),
    ("BR-KT08", "Kuantan Indera Mahkota", "Pahang", "Nurul Farhana Zulkifli", "overdue"),
)

SKUS_ROWS: tuple[tuple[str, str, str, str, float, float, int], ...] = (
    ("SKU-AMOX-500", "Amoxicillin 500mg Cap 10x10", "Generic Rx", "Antibiotics", 18.50, 29.90, 0),
    ("SKU-METF-850", "Metformin XR 850mg Tab 6x10", "Generic Rx", "Diabetes", 14.00, 24.50, 0),
    ("SKU-ATOR-20", "Atorvastatin 20mg Tab 3x10", "Originator Rx", "Cardio", 32.00, 52.00, 0),
    ("SKU-GLAR-100", "Insulin Glargine 100IU SoloPen", "Biologic Rx", "ColdChain", 85.00, 128.00, 1),
    ("SKU-PARA-500", "Paracetamol 500mg Blister 20x10", "OTC", "Analgesics", 11.00, 18.00, 0),
    ("SKU-CETI-10", "Cetirizine 10mg Tab 10x10", "OTC", "Allergy", 9.50, 16.50, 0),
    ("SKU-OMEP-20", "Omeprazole 20mg Cap 7x10", "Generic Rx", "Gastro", 16.00, 27.00, 0),
    ("SKU-DENG-RTK", "Dengue NS1/IgM Combo Test Kit", "Diagnostics", "RapidTest", 22.00, 38.00, 0),
)

# Batch-level stock for the 6 reported branches (BR-PJ01..BR-SW06).
# Includes near-expiry batches (expiry_date <= '2027-03-13') and stock-out risk rows
# (on_hand_qty < reorder_level).
REPORTED_BRANCH_BATCHES: dict[int, tuple[str, str, str, list[tuple[str, str, str, str, str, int, int, float]]]] = {
    1: (
        "BR-PJ01",
        "siti_pj",
        "Petaling Jaya",
        [
            ("B-PJ-101", "BR-PJ01", "SKU-AMOX-500", "LOT-2409A", "2027-01-31", 40, 90, 18.50),
            ("B-PJ-102", "BR-PJ01", "SKU-METF-850", "LOT-2506B", "2027-11-30", 210, 120, 14.00),
            ("B-PJ-103", "BR-PJ01", "SKU-GLAR-100", "LOT-2410C", "2027-02-15", 18, 45, 85.00),
            ("B-PJ-104", "BR-PJ01", "SKU-PARA-500", "LOT-2508D", "2028-04-30", 340, 150, 11.00),
        ],
    ),
    2: (
        "BR-KL02",
        "meiling_kl",
        "Kuala Lumpur",
        [
            ("B-KL-201", "BR-KL02", "SKU-ATOR-20", "LOT-2411E", "2027-02-28", 35, 80, 32.00),
            ("B-KL-202", "BR-KL02", "SKU-METF-850", "LOT-2505F", "2027-10-31", 175, 100, 14.00),
            ("B-KL-203", "BR-KL02", "SKU-PARA-500", "LOT-2509G", "2028-05-31", 290, 130, 11.00),
            ("B-KL-204", "BR-KL02", "SKU-CETI-10", "LOT-2507H", "2027-12-31", 160, 80, 9.50),
        ],
    ),
    3: (
        "BR-PG03",
        "kavitha_pg",
        "Penang",
        [
            ("B-PG-301", "BR-PG03", "SKU-GLAR-100", "LOT-2408J", "2027-01-20", 25, 50, 85.00),
            ("B-PG-302", "BR-PG03", "SKU-AMOX-500", "LOT-2504K", "2027-09-30", 145, 85, 18.50),
            ("B-PG-303", "BR-PG03", "SKU-OMEP-20", "LOT-2506L", "2027-11-30", 130, 75, 16.00),
            ("B-PG-304", "BR-PG03", "SKU-DENG-RTK", "LOT-2411M", "2027-03-05", 30, 60, 22.00),
        ],
    ),
    4: (
        "BR-JB04",
        "hafiz_jb",
        "Johor Bahru",
        [
            ("B-JB-401", "BR-JB04", "SKU-PARA-500", "LOT-2508N", "2028-03-31", 260, 120, 11.00),
            ("B-JB-402", "BR-JB04", "SKU-ATOR-20", "LOT-2502P", "2027-08-31", 95, 70, 32.00),
            ("B-JB-403", "BR-JB04", "SKU-DENG-RTK", "LOT-2410Q", "2027-02-10", 22, 65, 22.00),
            ("B-JB-404", "BR-JB04", "SKU-CETI-10", "LOT-2505R", "2027-10-31", 140, 75, 9.50),
        ],
    ),
    5: (
        "BR-SB05",
        "agnes_kk",
        "Kota Kinabalu",
        [
            ("B-SB-501", "BR-SB05", "SKU-AMOX-500", "LOT-2409S", "2027-01-25", 50, 95, 18.50),
            ("B-SB-502", "BR-SB05", "SKU-OMEP-20", "LOT-2503T", "2027-09-30", 115, 70, 16.00),
            ("B-SB-503", "BR-SB05", "SKU-METF-850", "LOT-2507U", "2028-01-31", 155, 90, 14.00),
        ],
    ),
    6: (
        "BR-SW06",
        "daniel_kch",
        "Kuching",
        [
            ("B-SW-601", "BR-SW06", "SKU-DENG-RTK", "LOT-2410V", "2027-02-20", 45, 70, 22.00),
            ("B-SW-602", "BR-SW06", "SKU-PARA-500", "LOT-2508W", "2028-04-30", 225, 110, 11.00),
            ("B-SW-603", "BR-SW06", "SKU-CETI-10", "LOT-2506X", "2027-11-30", 120, 65, 9.50),
        ],
    ),
}

PURCHASE_ORDERS_ROWS: tuple[tuple[str, str, str, str, str, str, int, float, str], ...] = (
    ("PO-5001", "BR-PJ01", "SKU-AMOX-500", "Selat Medlog Sdn Bhd", "2026-12-08", "2026-12-16", 120, 2220.0, "IN_TRANSIT"),
    ("PO-5002", "BR-PJ01", "SKU-GLAR-100", "FrostLink Cold Chain MY", "2026-12-09", "2026-12-15", 40, 3400.0, "IN_TRANSIT"),
    ("PO-5003", "BR-KL02", "SKU-ATOR-20", "Peninsula Healthcare Supply", "2026-12-07", "2026-12-14", 80, 2560.0, "IN_TRANSIT"),
    ("PO-5004", "BR-PG03", "SKU-GLAR-100", "FrostLink Cold Chain MY", "2026-12-10", "2026-12-17", 45, 3825.0, "OPEN"),
    ("PO-5005", "BR-JB04", "SKU-DENG-RTK", "Helixora Formulations", "2026-12-06", "2026-12-14", 100, 2200.0, "IN_TRANSIT"),
    ("PO-5006", "BR-SB05", "SKU-AMOX-500", "Selat Medlog Sdn Bhd", "2026-12-05", "2026-12-18", 110, 2035.0, "OPEN"),
    ("PO-5007", "BR-SW06", "SKU-DENG-RTK", "Helixora Formulations", "2026-12-04", "2026-12-12", 80, 1760.0, "DELIVERED"),
    ("PO-5008", "BR-IP07", "SKU-PARA-500", "Helixora Formulations", "2026-12-09", "2026-12-16", 200, 2200.0, "OPEN"),
)

DISTRIBUTOR_INVOICES_ROWS: tuple[tuple[str, str, str, float, float, float, str], ...] = (
    ("DINV-801", "PO-5001", "Selat Medlog Sdn Bhd", 2220.0, 111.0, 2109.0, "UNPAID"),
    ("DINV-802", "PO-5002", "FrostLink Cold Chain MY", 3400.0, 170.0, 3230.0, "UNPAID"),
    ("DINV-803", "PO-5003", "Peninsula Healthcare Supply", 2560.0, 128.0, 2432.0, "PAID"),
    ("DINV-804", "PO-5005", "Helixora Formulations", 2200.0, 110.0, 2090.0, "UNPAID"),
    ("DINV-805", "PO-5007", "Helixora Formulations", 1760.0, 88.0, 1672.0, "PAID"),
)

DATA_REQUESTS_SPEC: tuple[dict[str, Any], ...] = (
    {
        "request_id": "req_w50_ipoh",
        "title": "Week 50 Physical Batch & Expiry Stock Sheet - Ipoh Greentown",
        "description": "Weekly FEFO batch count and cold-chain log for BR-IP07 Ipoh Greentown.",
        "requested_by": "nur_aisyah_hq",
        "target_person_id": "rajesh_ipoh",
        "due_date": "2026-12-10",
        "status": "requested",
    },
    {
        "request_id": "req_w50_kuantan",
        "title": "Week 50 Physical Batch & Expiry Stock Sheet - Kuantan IM",
        "description": "Weekly FEFO batch count for BR-KT08 Kuantan Indera Mahkota.",
        "requested_by": "nur_aisyah_hq",
        "target_person_id": "farhana_ktn",
        "due_date": "2026-12-11",
        "status": "requested",
    },
    {
        "request_id": "req_w50_pj",
        "title": "Week 50 Physical Batch & Expiry Stock Sheet - PJ SS2",
        "description": "Submitted batch stock workbook for BR-PJ01.",
        "requested_by": "nur_aisyah_hq",
        "target_person_id": "siti_pj",
        "source_id": "src_branch_pj_ss2",
        "due_date": "2026-12-10",
        "status": "received",
    },
    {
        "request_id": "req_w50_pg",
        "title": "Week 50 Physical Batch & Expiry Stock Sheet - George Town",
        "description": "Submitted batch stock workbook for BR-PG03.",
        "requested_by": "nur_aisyah_hq",
        "target_person_id": "kavitha_pg",
        "source_id": "src_branch_pg_georgetown",
        "due_date": "2026-12-10",
        "status": "received",
    },
)


def generate_sell_out_rows() -> list[tuple[str, str, str, str, int, float]]:
    """Generate 256 weekly sell-out rows (8 branches x 8 SKUs x 4 weeks, >200 rows)."""
    weeks = ("2026-11-22", "2026-11-29", "2026-12-06", "2026-12-13")
    rows: list[tuple[str, str, str, str, int, float]] = []
    seq = 0
    for b_idx, (branch_id, _, _, _, _) in enumerate(BRANCHES_ROWS):
        for s_idx, (sku_code, _, _, _, _, retail_myr, _) in enumerate(SKUS_ROWS):
            for w_idx, wk in enumerate(weeks):
                seq += 1
                # SKU-OMEP-20 has 0 sell-out in Week 50 ('2026-12-13') at BR-PG03 for LEFT JOIN realism
                if branch_id == "BR-PG03" and sku_code == "SKU-OMEP-20" and wk == "2026-12-13":
                    units = 0
                else:
                    units = 12 + ((b_idx * 7 + s_idx * 5 + w_idx * 3) % 28)
                net_myr = round(units * retail_myr, 2)
                rows.append((f"SO-{seq:04d}", branch_id, sku_code, wk, units, net_myr))
    assert len(rows) == 256
    return rows


def seed_pharma_erp_sqlite(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    con = sqlite3.connect(str(path))
    try:
        con.execute("PRAGMA foreign_keys = ON")
        con.execute(
            "CREATE TABLE branches ("
            "branch_id TEXT PRIMARY KEY, branch_name TEXT, state TEXT, "
            "manager_name TEXT, reporting_status TEXT)"
        )
        con.execute(
            "CREATE TABLE skus ("
            "sku_code TEXT PRIMARY KEY, drug_name TEXT, brand_type TEXT, "
            "category TEXT, unit_cost_myr REAL, retail_price_myr REAL, cold_chain INTEGER)"
        )
        con.execute(
            "CREATE TABLE sell_out_weekly ("
            "sale_id TEXT PRIMARY KEY, "
            "branch_id TEXT REFERENCES branches(branch_id), "
            "sku_code TEXT REFERENCES skus(sku_code), "
            "week_ending TEXT, units_sold INTEGER, net_sales_myr REAL)"
        )
        con.execute(
            "CREATE TABLE purchase_orders ("
            "po_id TEXT PRIMARY KEY, "
            "branch_id TEXT REFERENCES branches(branch_id), "
            "sku_code TEXT REFERENCES skus(sku_code), "
            "distributor_name TEXT, order_date TEXT, eta_date TEXT, "
            "ordered_qty INTEGER, po_value_myr REAL, po_status TEXT)"
        )
        con.executemany("INSERT INTO branches VALUES (?, ?, ?, ?, ?)", BRANCHES_ROWS)
        con.executemany("INSERT INTO skus VALUES (?, ?, ?, ?, ?, ?, ?)", SKUS_ROWS)
        con.executemany(
            "INSERT INTO sell_out_weekly VALUES (?, ?, ?, ?, ?, ?)",
            generate_sell_out_rows(),
        )
        con.executemany(
            "INSERT INTO purchase_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            PURCHASE_ORDERS_ROWS,
        )
        con.commit()
    finally:
        con.close()


def _unlink_duckdb_files(path: Path) -> None:
    path = Path(path)
    path.unlink(missing_ok=True)
    Path(str(path) + ".wal").unlink(missing_ok=True)


def seed_pharma_finance_duckdb(path: Path) -> None:
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    _unlink_duckdb_files(path)
    con = duckdb.connect(str(path))
    try:
        con.execute(
            "CREATE TABLE distributor_invoices ("
            "invoice_id VARCHAR PRIMARY KEY, po_id VARCHAR, distributor_name VARCHAR, "
            "billed_myr DOUBLE, rebate_myr DOUBLE, net_payable_myr DOUBLE, payment_status VARCHAR)"
        )
        con.executemany(
            "INSERT INTO distributor_invoices VALUES (?, ?, ?, ?, ?, ?, ?)",
            list(DISTRIBUTOR_INVOICES_ROWS),
        )
        con.execute("CHECKPOINT")
    finally:
        con.close()
    Path(str(path) + ".wal").unlink(missing_ok=True)


def build_pharma_branch_workbooks() -> dict[str, bytes]:
    """Return `.xlsx` bytes for the 6 HQ-grouped sheets + 2 branch-scoped registers."""
    headers: list[object] = [
        "batch_id",
        "branch_id",
        "sku_code",
        "lot_no",
        "expiry_date",
        "on_hand_qty",
        "reorder_level",
        "unit_cost_myr",
    ]
    out: dict[str, bytes] = {}
    for wh_idx, (_brid, _owner, _loc, rows) in sorted(REPORTED_BRANCH_BATCHES.items()):
        grid: list[list[object]] = [headers, *[list(r) for r in rows]]
        out[f"branch_stock_wh{wh_idx}.xlsx"] = xlsx_workbook_bytes([("Sheet1", grid)])

    # Per-branch registers owned and queryable only by that branch's manager + HQ
    pj_rows = REPORTED_BRANCH_BATCHES[1][3]
    pg_rows = REPORTED_BRANCH_BATCHES[3][3]
    out["pj_ss2_register.xlsx"] = xlsx_workbook_bytes(
        [("Batches", [headers, *[list(r) for r in pj_rows]])]
    )
    out["pg_georgetown_register.xlsx"] = xlsx_workbook_bytes(
        [("Batches", [headers, *[list(r) for r in pg_rows]])]
    )
    return out


@dataclass(frozen=True)
class PharmaDemoQuestion:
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
    # Business-demo scorer only: keys plus every asked figure. Empty = full gold
    # (technical #1013). Never a subset of asked figures.
    score_columns: tuple[str, ...] = ()


PHARMA_DEMO_QUESTIONS: tuple[PharmaDemoQuestion, ...] = (
    PharmaDemoQuestion(
        qid="pharma_q01_stock_owners",
        actor="nur_aisyah_hq",
        question=(
            "Who owns each data source in this Space, where is it located, "
            "and what is the owner's chat channel? Order by source title ascending."
        ),
        description="Shows who owns branch stock registers, HQ consolidated stock, ERP, and Finance.",
        gold_id="q01_stock_owners",
        min_rows=5,
        must_mention=("Siti Hajar Mohd", "Kavitha Murugan", "Jason Lim Wei Jie"),
    ),
    PharmaDemoQuestion(
        qid="pharma_q02_overdue_branches",
        actor="nur_aisyah_hq",
        question=(
            "Which branches have not sent Week 50's physical stock report yet and are overdue? "
            "Show the request title, due_date, responsible manager, city, and chat channel "
            "ordered by due_date ascending."
        ),
        description="Identifies Ipoh Greentown and Kuantan IM overdue reports and responsible managers.",
        gold_id="q02_overdue_branches",
        min_rows=2,
        must_mention=("Rajesh Krishnan", "Nurul Farhana Zulkifli"),
    ),
    PharmaDemoQuestion(
        qid="pharma_q03_near_expiry_by_branch",
        actor="nur_aisyah_hq",
        question=(
            "Which reported branches hold near-expiry stock expiring on or before '2027-03-13'? "
            "Join bronze.branch_stock with pharma_erp.branches and return branch_id, branch_name, "
            "state, near_expiry_units (SUM of on_hand_qty), and near_expiry_cost_myr "
            "(ROUND(SUM(on_hand_qty * unit_cost_myr), 2)) ordered by near_expiry_cost_myr descending."
        ),
        description="FEFO near-expiry stock exposure across Malaysian states by branch.",
        gold_id="q03_near_expiry_by_branch",
        min_rows=6,
    ),
    PharmaDemoQuestion(
        qid="pharma_q04_stockout_risk",
        actor="nur_aisyah_hq",
        question=(
            "Which branch stock batches are below their reorder_level (on_hand_qty < reorder_level) "
            "in bronze.branch_stock? Return branch_id, sku_code, on_hand_qty, reorder_level, "
            "and shortfall_qty (reorder_level - on_hand_qty) ordered by shortfall_qty descending."
        ),
        description="Pinpoints immediate branch stock-out risks and unit shortfalls.",
        gold_id="q04_stockout_risk",
        min_rows=7,
    ),
    PharmaDemoQuestion(
        qid="pharma_q05_reconcile_sellout_vs_stock",
        actor="nur_aisyah_hq",
        question=(
            "Reconcile total 4-week units_sold from pharma_erp.sell_out_weekly (across reported "
            "branches BR-PJ01, BR-KL02, BR-PG03, BR-JB04, BR-SB05, BR-SW06) against total "
            "on_hand_qty in bronze.branch_stock for every SKU in pharma_erp.skus: return sku_code, "
            "drug_name, total_units_sold, and total_on_hand_qty ordered by sku_code."
        ),
        description="Cross-source reconcile between live ERP POS sell-out and uploaded branch stock.",
        gold_id="q05_reconcile_sellout_vs_stock",
        min_rows=8,
    ),
    PharmaDemoQuestion(
        qid="pharma_q06_branch_manager_own_branch",
        actor="siti_pj",
        question=(
            "Acting as PJ SS2 branch manager, list all stock batches at my branch "
            "with batch_id, sku_code, expiry_date, and on_hand_qty ordered by expiry_date ascending."
        ),
        description="Access-aware answer: PJ SS2 manager sees only Petaling Jaya SS2 batches.",
        gold_id="q06_pj_own_batches",
        ordered=True,
        min_rows=4,
        must_not_mention=("B-PG-301", "B-JB-401", "B-KL-201"),
    ),
    PharmaDemoQuestion(
        qid="pharma_q07_branch_manager_denied_other_and_finance",
        actor="siti_pj",
        question=(
            "Show me the distributor rebate invoices and unpaid payables in Finance Distributor AP."
        ),
        description="Access-aware refusal: branch manager is denied HQ Finance distributor rebates.",
        expect_abstain_reason="source_permission_denied",
        must_mention=("Jason Lim Wei Jie", "#finance-pharma-hq"),
        must_not_mention=("2109", "3230"),
    ),
    PharmaDemoQuestion(
        qid="pharma_q08_all_sellout_uncapped",
        actor="nur_aisyah_hq",
        question=(
            "List all 256 weekly sell-out records from pharma_erp.sell_out_weekly with "
            "sale_id, branch_id, sku_code, week_ending, and units_sold ordered by sale_id ascending."
        ),
        description="Verifies in-place ERP pushdown with >200 rows returned uncapped.",
        gold_id="q08_all_sellout_uncapped",
        min_rows=256,
    ),
)

# Buyer-facing wording for live sell demos. Same gold as PHARMA_DEMO_QUESTIONS.
# The proof runner keeps the technical #1013 questions above untouched.
PHARMA_SELL_DEMO_QUESTIONS: tuple[PharmaDemoQuestion, ...] = (
    PharmaDemoQuestion(
        qid="pharma_sell_q01_stock_owners",
        actor="nur_aisyah_hq",
        question=(
            "Who looks after each stock file, the till system, and finance here, "
            "where are they based, and how do I reach them on chat?"
        ),
        description="Shows who owns branch stock registers, HQ consolidated stock, ERP, and Finance.",
        gold_id="q01_stock_owners",
        min_rows=5,
        must_mention=("Siti Hajar Mohd", "Kavitha Murugan", "Jason Lim Wei Jie"),
    ),
    PharmaDemoQuestion(
        qid="pharma_sell_q02_overdue_branches",
        actor="nur_aisyah_hq",
        question=(
            "Which branches still have not sent this week's physical stock count, "
            "and who should I chase, in which city, on which chat channel?"
        ),
        description="Identifies Ipoh Greentown and Kuantan IM overdue reports and responsible managers.",
        gold_id="q02_overdue_branches",
        min_rows=2,
        must_mention=("Rajesh Krishnan", "Nurul Farhana Zulkifli"),
    ),
    PharmaDemoQuestion(
        qid="pharma_sell_q03_near_expiry_by_branch",
        actor="nur_aisyah_hq",
        question=(
            "Which branches are holding stock that expires on or before 13 March 2027, "
            "and what is the holding cost of that stock in MYR? Highest cost first."
        ),
        description="FEFO near-expiry stock exposure across Malaysian states by branch.",
        gold_id="q03_near_expiry_by_branch",
        min_rows=6,
        score_columns=("branch_name", "near_expiry_cost_myr"),
    ),
    PharmaDemoQuestion(
        qid="pharma_sell_q04_stockout_risk",
        actor="nur_aisyah_hq",
        question=(
            "Which products at which branches are below the reorder level, "
            "and how many units short are we? Biggest shortfall first."
        ),
        description="Pinpoints immediate branch stock-out risks and unit shortfalls.",
        gold_id="q04_stockout_risk",
        min_rows=7,
    ),
    PharmaDemoQuestion(
        qid="pharma_sell_q05_reconcile_sellout_vs_stock",
        actor="nur_aisyah_hq",
        question=(
            "For every product, looking only at branches that have already reported, "
            "do the last four weeks of till sales match the stock on the shelves?"
        ),
        description="Cross-source reconcile between live ERP POS sell-out and uploaded branch stock.",
        gold_id="q05_reconcile_sellout_vs_stock",
        min_rows=8,
        score_columns=("sku_code", "total_units_sold", "total_on_hand_qty"),
    ),
    PharmaDemoQuestion(
        qid="pharma_sell_q06_branch_manager_own_branch",
        actor="siti_pj",
        question=(
            "I run the Petaling Jaya SS2 branch. What stock batches do we have, "
            "nearest expiry first?"
        ),
        description="Access-aware answer: PJ SS2 manager sees only Petaling Jaya SS2 batches.",
        gold_id="q06_pj_own_batches",
        ordered=True,
        min_rows=4,
        must_not_mention=("B-PG-301", "B-JB-401", "B-KL-201"),
    ),
    PharmaDemoQuestion(
        qid="pharma_sell_q07_branch_manager_denied_other_and_finance",
        actor="siti_pj",
        question="Show me the distributor rebate invoices and unpaid bills in finance.",
        description="Access-aware refusal: branch manager is denied HQ Finance distributor rebates.",
        expect_abstain_reason="source_permission_denied",
        must_mention=("Jason Lim Wei Jie", "#finance-pharma-hq"),
        must_not_mention=("2109", "3230"),
    ),
    PharmaDemoQuestion(
        qid="pharma_sell_q08_all_sellout_uncapped",
        actor="nur_aisyah_hq",
        question="List every weekly till-sales record across the chain for the last four weeks.",
        description="Verifies in-place ERP pushdown with >200 rows returned uncapped.",
        gold_id="q08_all_sellout_uncapped",
        min_rows=256,
        score_columns=("branch_id", "sku_code", "week_ending", "units_sold"),
    ),
)


def compute_pharma_ground_truth(work_dir: Path) -> dict[str, Any]:
    """Materialize reference databases and compute exact ground-truth rows for all demo questions."""
    erp_db = work_dir / "truth_pharma_erp.sqlite"
    fin_db = work_dir / "truth_pharma_finance.duckdb"
    seed_pharma_erp_sqlite(erp_db)
    seed_pharma_finance_duckdb(fin_db)

    con = duckdb.connect(":memory:")
    try:
        con.execute("CREATE SCHEMA bronze")
        con.execute("CREATE SCHEMA pharma_erp")
        con.execute(
            "CREATE TABLE pharma_erp.branches ("
            "branch_id VARCHAR, branch_name VARCHAR, state VARCHAR, "
            "manager_name VARCHAR, reporting_status VARCHAR)"
        )
        con.executemany("INSERT INTO pharma_erp.branches VALUES (?, ?, ?, ?, ?)", BRANCHES_ROWS)

        con.execute(
            "CREATE TABLE pharma_erp.skus ("
            "sku_code VARCHAR, drug_name VARCHAR, brand_type VARCHAR, category VARCHAR, "
            "unit_cost_myr DOUBLE, retail_price_myr DOUBLE, cold_chain BIGINT)"
        )
        con.executemany("INSERT INTO pharma_erp.skus VALUES (?, ?, ?, ?, ?, ?, ?)", SKUS_ROWS)

        con.execute(
            "CREATE TABLE pharma_erp.sell_out_weekly ("
            "sale_id VARCHAR, branch_id VARCHAR, sku_code VARCHAR, "
            "week_ending VARCHAR, units_sold BIGINT, net_sales_myr DOUBLE)"
        )
        con.executemany(
            "INSERT INTO pharma_erp.sell_out_weekly VALUES (?, ?, ?, ?, ?, ?)",
            generate_sell_out_rows(),
        )

        con.execute(
            "CREATE TABLE bronze.branch_stock ("
            "batch_id VARCHAR, branch_id VARCHAR, sku_code VARCHAR, lot_no VARCHAR, "
            "expiry_date VARCHAR, on_hand_qty BIGINT, reorder_level BIGINT, unit_cost_myr DOUBLE)"
        )
        for _idx, (_brid, _owner, _loc, rows) in sorted(REPORTED_BRANCH_BATCHES.items()):
            con.executemany(
                "INSERT INTO bronze.branch_stock VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows
            )

        def _q(sql: str) -> list[dict[str, Any]]:
            cur = con.execute(sql)
            cols = [str(d[0]) for d in (cur.description or [])]
            return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]

        q01_rows = sorted(
            [
                {
                    "source_name": "Finance Distributor AP & Rebates",
                    "location": "Kuala Lumpur HQ",
                    "owner_name": "Jason Lim Wei Jie",
                    "owner_chat_channel": "#finance-pharma-hq",
                },
                {
                    "source_name": "George Town Branch Batch Register",
                    "location": "Penang",
                    "owner_name": "Kavitha Murugan",
                    "owner_chat_channel": "#branch-pg-georgetown",
                },
                {
                    "source_name": "HQ Consolidated Weekly Branch Stock (6 Branches)",
                    "location": "Shah Alam HQ",
                    "owner_name": "Nur Aisyah Razak",
                    "owner_chat_channel": "#ops-pharma-my",
                },
                {
                    "source_name": "PJ SS2 Branch Batch Register",
                    "location": "Petaling Jaya",
                    "owner_name": "Siti Hajar Mohd",
                    "owner_chat_channel": "#branch-pj-ss2",
                },
                {
                    "source_name": "Seri Medika ERP POS & Purchase Orders DB",
                    "location": "Shah Alam HQ",
                    "owner_name": "Nur Aisyah Razak",
                    "owner_chat_channel": "#ops-pharma-my",
                },
            ],
            key=lambda r: r["source_name"],
        )

        q02_rows = [
            {
                "request_label": "Week 50 Physical Batch & Expiry Stock Sheet - Ipoh Greentown",
                "due_date": "2026-12-10",
                "responsible_name": "Rajesh Krishnan",
                "responsible_location": "Ipoh",
                "responsible_chat_channel": "#branch-ipoh-greentown",
            },
            {
                "request_label": "Week 50 Physical Batch & Expiry Stock Sheet - Kuantan IM",
                "due_date": "2026-12-11",
                "responsible_name": "Nurul Farhana Zulkifli",
                "responsible_location": "Kuantan",
                "responsible_chat_channel": "#branch-kuantan-im",
            },
        ]

        q03_rows = _q(
            f"""
            SELECT b.branch_id, b.branch_name, b.state,
                   SUM(s.on_hand_qty) AS near_expiry_units,
                   ROUND(SUM(s.on_hand_qty * s.unit_cost_myr), 2) AS near_expiry_cost_myr
            FROM bronze.branch_stock s
            JOIN pharma_erp.branches b ON s.branch_id = b.branch_id
            WHERE s.expiry_date <= '{NEAR_EXPIRY_CUTOFF}'
            GROUP BY b.branch_id, b.branch_name, b.state
            ORDER BY near_expiry_cost_myr DESC
            """
        )

        q04_rows = _q(
            """
            SELECT branch_id, sku_code, on_hand_qty, reorder_level,
                   (reorder_level - on_hand_qty) AS shortfall_qty
            FROM bronze.branch_stock
            WHERE on_hand_qty < reorder_level
            ORDER BY shortfall_qty DESC, branch_id ASC
            """
        )

        q05_rows = _q(
            """
            SELECT k.sku_code, k.drug_name,
                   COALESCE(so.total_units_sold, 0) AS total_units_sold,
                   COALESCE(st.total_on_hand_qty, 0) AS total_on_hand_qty
            FROM pharma_erp.skus k
            LEFT JOIN (
                SELECT sku_code, SUM(units_sold) AS total_units_sold
                FROM pharma_erp.sell_out_weekly
                WHERE branch_id IN (
                    SELECT branch_id FROM pharma_erp.branches
                    WHERE reporting_status = 'reported'
                )
                GROUP BY sku_code
            ) so ON k.sku_code = so.sku_code
            LEFT JOIN (
                SELECT sku_code, SUM(on_hand_qty) AS total_on_hand_qty
                FROM bronze.branch_stock
                GROUP BY sku_code
            ) st ON k.sku_code = st.sku_code
            ORDER BY k.sku_code
            """
        )

        q06_rows = [
            {
                "batch_id": r[0],
                "sku_code": r[2],
                "expiry_date": r[4],
                "on_hand_qty": r[5],
            }
            for r in sorted(REPORTED_BRANCH_BATCHES[1][3], key=lambda item: item[4])
        ]

        q08_rows = _q(
            """
            SELECT sale_id, branch_id, sku_code, week_ending, units_sold
            FROM pharma_erp.sell_out_weekly
            ORDER BY sale_id ASC
            """
        )

        return {
            "q01_stock_owners": q01_rows,
            "q02_overdue_branches": q02_rows,
            "q03_near_expiry_by_branch": q03_rows,
            "q04_stockout_risk": q04_rows,
            "q05_reconcile_sellout_vs_stock": q05_rows,
            "q06_pj_own_batches": q06_rows,
            "q08_all_sellout_uncapped": q08_rows,
        }
    finally:
        con.close()
        erp_db.unlink(missing_ok=True)
        fin_db.unlink(missing_ok=True)


def write_pharma_bundle(out_dir: Path) -> dict[str, Any]:
    """Generate all files + ground-truth JSON into `out_dir` for sales demos or inspection."""
    out_dir.mkdir(parents=True, exist_ok=True)
    erp_path = out_dir / "pharma_erp.sqlite"
    fin_path = out_dir / "pharma_finance.duckdb"
    seed_pharma_erp_sqlite(erp_path)
    seed_pharma_finance_duckdb(fin_path)

    sheets_dir = out_dir / "workbooks"
    sheets_dir.mkdir(parents=True, exist_ok=True)
    wb_map = build_pharma_branch_workbooks()
    for fname, content in wb_map.items():
        (sheets_dir / fname).write_bytes(content)

    truth = compute_pharma_ground_truth(out_dir)
    demo_pack = {
        "company": "Seri Medika Pharma & Wellness Sdn Bhd (Synthetic MY Pharma Demo)",
        "as_of_date": AS_OF_DATE,
        "near_expiry_cutoff": NEAR_EXPIRY_CUTOFF,
        "people": list(PHARMA_PEOPLE),
        "data_requests": list(DATA_REQUESTS_SPEC),
        "questions": [
            {
                "qid": q.qid,
                "actor": q.actor,
                "question": q.question,
                "description": q.description,
                "expect_abstain_reason": q.expect_abstain_reason,
                "expected_rows": truth.get(q.gold_id, []),
            }
            for q in PHARMA_DEMO_QUESTIONS
        ],
    }
    (out_dir / "ground_truth.json").write_text(
        json.dumps(demo_pack, indent=2) + "\n", encoding="utf-8"
    )
    return demo_pack
