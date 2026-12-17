"""Ground-truth checks for the fictional Malaysian pharma distributor fixture."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from dms_executor.bronze import upload_group_stem
from fixtures.my_pharma_distributor import (
    CENTRAL_SALES_FILENAME,
    CUSTOMERS_ROWS,
    DIST_DEMO_QUESTIONS,
    DIST_PEOPLE,
    FORBIDDEN_NAME_FRAGMENTS,
    MIN_ORDER_LINES,
    NORTH_SOUTH_CUSTOMER_NAMES,
    PLANTED_OVERDUE,
    STOCK_MONTHS,
    WAREHOUSES_ROWS,
    compute_distributor_ground_truth,
    generate_operational_bundle,
    seed_distributor_finance_duckdb,
    stock_filename,
)


def _blob() -> str:
    parts = [
        str(DIST_PEOPLE),
        str(CUSTOMERS_ROWS),
        str(WAREHOUSES_ROWS),
        str(PLANTED_OVERDUE),
        " ".join(q.question for q in DIST_DEMO_QUESTIONS),
    ]
    return " ".join(parts).lower()


_SQLISH = (
    "bronze.",
    "dist_erp",
    "dist_finance",
    "group by",
    "order by",
    "sum(",
    "round(",
    "on_hand_qty",
    "sku_code",
    "warehouse_id",
    "customer_id",
    "reorder_level",
)


def test_distributor_script_has_eight_questions_and_one_denial() -> None:
    assert len(DIST_DEMO_QUESTIONS) == 8
    denied = [q for q in DIST_DEMO_QUESTIONS if q.expect_abstain_reason]
    assert len(denied) == 1
    assert denied[0].actor == "amirul_central"
    assert denied[0].expect_abstain_reason == "source_permission_denied"
    cities = {row[2] for row in WAREHOUSES_ROWS}
    assert cities == {"Shah Alam", "George Town", "Johor Bahru"}
    blob = " ".join(q.question for q in DIST_DEMO_QUESTIONS).lower()
    for frag in _SQLISH:
        assert frag not in blob, frag
    q02q = DIST_DEMO_QUESTIONS[1].question.lower()
    assert "warehouses are holding" in q02q
    assert "holding cost" in q02q
    q06q = DIST_DEMO_QUESTIONS[5].question.lower()
    assert q06q.startswith("for every product")
    assert "november 2026 warehouse stock" in q06q


def test_distributor_data_uses_only_fictional_names() -> None:
    blob = _blob()
    for frag in FORBIDDEN_NAME_FRAGMENTS:
        assert frag not in blob, frag


def test_distributor_order_lines_meet_malaysian_size() -> None:
    bundle = generate_operational_bundle()
    assert len(bundle.lines) >= MIN_ORDER_LINES
    assert len(bundle.orders) == 12_500
    assert bundle is generate_operational_bundle()


def test_distributor_ground_truth_row_counts(tmp_path: Path) -> None:
    truth = compute_distributor_ground_truth(tmp_path)
    assert truth["order_line_count"] >= MIN_ORDER_LINES
    q01 = truth["q01_ar_over_90"]
    assert len(q01) == 4
    by_id = {row["customer_id"]: float(row["overdue_myr"]) for row in q01}
    assert by_id["CUST-G01"] == 310000.00
    assert by_id["CUST-H01"] == 185400.00
    assert by_id["CUST-P01"] == 96120.00
    assert by_id["CUST-C01"] == 42750.00
    assert q01[0]["customer_id"] == "CUST-G01"

    q03 = truth["q03_ontime_by_warehouse"]
    assert len(q03) == 3
    pct = {row["warehouse_id"]: float(row["on_time_pct"]) for row in q03}
    assert pct["WH-SA01"] == 92.0
    assert pct["WH-PG02"] == 80.0
    assert pct["WH-JB03"] == 70.0

    q02 = truth["q02_expiry_90_by_warehouse"]
    assert len(q02) == 3
    assert {row["warehouse_name"] for row in q02} == {
        "Shah Alam Warehouse",
        "Penang Warehouse",
        "Johor Bahru Warehouse",
    }
    assert all("sku_code" not in row for row in q02)
    assert len(truth["q04_principals_margin"]) == 6
    assert truth["q04_principals_margin"][0]["margin_myr"] >= truth["q04_principals_margin"][-1][
        "margin_myr"
    ]
    assert len(truth["q05_stockout_risk"]) >= 5
    assert len(truth["q06_reconcile_erp_vs_files"]) == 24

    q07 = truth["q07_rep_own_territory"]
    assert len(q07) >= 3
    names = {str(row["customer_name"]) for row in q07}
    for other in NORTH_SOUTH_CUSTOMER_NAMES:
        assert other not in names

    again = compute_distributor_ground_truth(tmp_path)
    assert again["q01_ar_over_90"] == q01
    assert again["q06_reconcile_erp_vs_files"] == truth["q06_reconcile_erp_vs_files"]


def test_distributor_month_files_group_to_one_bronze_stem() -> None:
    stems = {upload_group_stem(stock_filename(m))[0] for m in STOCK_MONTHS}
    assert stems == {"warehouse_stock"}
    assert all(upload_group_stem(stock_filename(m))[1] for m in STOCK_MONTHS)
    central_stem, central_part = upload_group_stem(CENTRAL_SALES_FILENAME)
    assert central_stem == "central_territory_sales"
    assert central_part is True


def test_seeded_distributor_duckdb_opens_read_only_from_another_process(
    tmp_path: Path,
) -> None:
    """NAS 2026-12-17: inplace probe got source_probe_failed:IOException.

    Writer left a WAL. DuckDB read_only cannot replay it. Seed must CHECKPOINT
    and close so the API process can open the file.
    """
    path = (tmp_path / "dist_finance.duckdb").resolve()
    seed_distributor_finance_duckdb(path)
    assert path.is_file()
    assert not Path(str(path) + ".wal").exists()
    script = (
        "import duckdb\n"
        f"con = duckdb.connect({str(path)!r}, read_only=True)\n"
        "n = con.execute('SELECT COUNT(*) FROM invoices').fetchone()[0]\n"
        "cols = [r[0] for r in con.execute('DESCRIBE invoices').fetchall()]\n"
        "con.close()\n"
        "print(n)\n"
        "print(','.join(cols))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
    )
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert int(lines[0]) > 0
    assert "customer_name" in lines[1].split(",")
