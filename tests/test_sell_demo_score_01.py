"""Business-demo scorer: asked keys + asked figures, never hidden gold cells.

NAS @28faddb pharmacy_demo 5/8. q03 served 2x gold (join fan-out). q05 listed
4 overdue requests instead of the 8-SKU reconcile. q08 gold required unasked
sale_id. q05 wording is branch reporting status; q08 scores asked till-sales
cells; q03 2x figures fail exact gold. The join-cardinality gate is not here.
"""

from __future__ import annotations

import sys
from pathlib import Path

from fixtures.malaysian_pharma import (
    BRANCHES_ROWS,
    DATA_REQUESTS_SPEC,
    NEAR_EXPIRY_CUTOFF,
    PHARMA_DEMO_QUESTIONS,
    PHARMA_SELL_DEMO_QUESTIONS,
    REPORTED_BRANCH_BATCHES,
    compute_pharma_ground_truth,
)
from fixtures.my_pharma_distributor import (
    DIST_DEMO_QUESTIONS,
    compute_distributor_ground_truth,
)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "verify"))

from e2e_api_proof import _asked_gold, _subset_row_match  # noqa: E402


def test_technical_pharma_keeps_full_gold_columns() -> None:
    assert all(q.score_columns == () for q in PHARMA_DEMO_QUESTIONS)
    sell_q03 = PHARMA_SELL_DEMO_QUESTIONS[2]
    sell_q05 = PHARMA_SELL_DEMO_QUESTIONS[4]
    sell_q08 = PHARMA_SELL_DEMO_QUESTIONS[7]
    assert sell_q03.score_columns == ("branch_name", "near_expiry_cost_myr")
    assert sell_q05.score_columns == ("sku_code", "total_units_sold", "total_on_hand_qty")
    assert sell_q08.score_columns == ("branch_id", "sku_code", "week_ending", "units_sold")
    q05 = sell_q05.question.lower()
    assert q05.startswith("for every product")
    assert "already reported" in q05
    assert "sent" not in q05
    assert "stock count" not in q05
    assert "request" not in q05


def test_q03_asked_columns_pass_when_hidden_gold_cells_absent(tmp_path: Path) -> None:
    gold = compute_pharma_ground_truth(tmp_path)["q03_near_expiry_by_branch"]
    asked = PHARMA_SELL_DEMO_QUESTIONS[2].score_columns
    nas = [
        {
            "branch_name": r["branch_name"],
            "near_expiry_cost_myr": r["near_expiry_cost_myr"],
            "near_expiry_units": r["near_expiry_units"],
        }
        for r in gold
    ]
    assert not _subset_row_match(gold, nas, scale=2)
    assert _subset_row_match(_asked_gold(gold, asked), nas, scale=2)
    wrong = [{**r, "near_expiry_cost_myr": float(r["near_expiry_cost_myr"]) + 1} for r in nas]
    assert not _subset_row_match(_asked_gold(gold, asked), wrong, scale=2)


def test_q05_eight_branch_sold_fails_and_matching_figures_pass(tmp_path: Path) -> None:
    gold = compute_pharma_ground_truth(tmp_path)["q05_reconcile_sellout_vs_stock"]
    asked = PHARMA_SELL_DEMO_QUESTIONS[4].score_columns
    amox = next(r for r in gold if r["sku_code"] == "SKU-AMOX-500")
    assert int(amox["total_units_sold"]) == 564
    assert int(amox["total_on_hand_qty"]) == 235

    eight_branch = []
    for r in gold:
        sold = 808 if r["sku_code"] == "SKU-AMOX-500" else r["total_units_sold"]
        eight_branch.append(
            {
                "sku_code": r["sku_code"],
                "units_sold_4wk": sold,
                "on_hand_qty": r["total_on_hand_qty"],
            }
        )
    assert not _subset_row_match(_asked_gold(gold, asked), eight_branch, scale=2)

    matching = [
        {
            "sku_code": r["sku_code"],
            "units_sold_4wk": r["total_units_sold"],
            "on_hand_qty": r["total_on_hand_qty"],
        }
        for r in gold
    ]
    assert _subset_row_match(_asked_gold(gold, asked), matching, scale=2)
    assert not _subset_row_match(gold, matching, scale=2)


def test_q05_four_request_rows_fail_product_reconcile(tmp_path: Path) -> None:
    gold = compute_pharma_ground_truth(tmp_path)["q05_reconcile_sellout_vs_stock"]
    asked = PHARMA_SELL_DEMO_QUESTIONS[4].score_columns
    assert len(gold) == 8
    requests = [{"title": r["title"], "status": r["status"]} for r in DATA_REQUESTS_SPEC]
    assert len(requests) == 4
    assert not _subset_row_match(_asked_gold(gold, asked), requests, scale=2)


def test_q03_query_person_fanout_doubles_holding_cost(tmp_path: Path) -> None:
    import duckdb

    gold = compute_pharma_ground_truth(tmp_path)["q03_near_expiry_by_branch"]
    asked = PHARMA_SELL_DEMO_QUESTIONS[2].score_columns
    gt = next(r for r in gold if str(r["branch_name"]).startswith("George Town"))
    pj = next(r for r in gold if str(r["branch_name"]).startswith("PJ SS2"))
    assert float(gt["near_expiry_cost_myr"]) == 2785.0
    assert float(pj["near_expiry_cost_myr"]) == 2270.0

    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE branches ("
        "branch_id VARCHAR, branch_name VARCHAR, state VARCHAR, "
        "manager_name VARCHAR, reporting_status VARCHAR)"
    )
    con.executemany("INSERT INTO branches VALUES (?, ?, ?, ?, ?)", BRANCHES_ROWS)
    con.execute(
        "CREATE TABLE branch_stock ("
        "batch_id VARCHAR, branch_id VARCHAR, sku_code VARCHAR, lot_no VARCHAR, "
        "expiry_date VARCHAR, on_hand_qty BIGINT, reorder_level BIGINT, "
        "unit_cost_myr DOUBLE)"
    )
    for _idx, (_brid, _owner, _loc, rows) in sorted(REPORTED_BRANCH_BATCHES.items()):
        con.executemany(
            "INSERT INTO branch_stock VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows
        )
    # HQ stock query_person_ids: nur_aisyah_hq, jason_lim_fin (2 rows per batch).
    con.execute("CREATE TABLE query_persons (person_id VARCHAR)")
    con.executemany(
        "INSERT INTO query_persons VALUES (?)",
        [("nur_aisyah_hq",), ("jason_lim_fin",)],
    )
    n_map = dict(
        con.execute(
            "SELECT branch_id, COUNT(*) FROM branch_stock "
            f"WHERE expiry_date <= '{NEAR_EXPIRY_CUTOFF}' GROUP BY branch_id"
        ).fetchall()
    )
    assert n_map["BR-PG03"] == 2
    assert n_map["BR-PJ01"] == 2
    fan = con.execute(
        "SELECT b.branch_name, "
        "ROUND(SUM(s.on_hand_qty * s.unit_cost_myr), 2) AS near_expiry_cost_myr "
        "FROM branch_stock s "
        "JOIN branches b ON s.branch_id = b.branch_id "
        "JOIN query_persons p ON true "
        f"WHERE s.expiry_date <= '{NEAR_EXPIRY_CUTOFF}' "
        "GROUP BY b.branch_name"
    ).fetchall()
    fan_map = {str(name): float(cost) for name, cost in fan}
    assert fan_map["George Town Pulau Tikus"] == 5570.0
    assert fan_map["PJ SS2 Flagship"] == 4540.0
    nas = [
        {"branch_name": "George Town Pulau Tikus", "near_expiry_cost_myr": 5570.0},
        {"branch_name": "PJ SS2 Flagship", "near_expiry_cost_myr": 4540.0},
    ]
    assert not _subset_row_match(_asked_gold([gt, pj], asked), nas, scale=2)
    doubled = [
        {**r, "near_expiry_cost_myr": round(float(r["near_expiry_cost_myr"]) * 2, 2)}
        for r in gold
    ]
    assert not _subset_row_match(_asked_gold(gold, asked), doubled, scale=2)
    assert _subset_row_match(_asked_gold(gold, asked), gold, scale=2)


def test_q08_asked_columns_drop_unasked_sale_id(tmp_path: Path) -> None:
    gold = compute_pharma_ground_truth(tmp_path)["q08_all_sellout_uncapped"]
    asked = PHARMA_SELL_DEMO_QUESTIONS[7].score_columns
    assert asked == ("branch_id", "sku_code", "week_ending", "units_sold")
    assert len(gold) == 256
    nas = [
        {
            "branch_id": r["branch_id"],
            "sku_code": r["sku_code"],
            "week_ending": r["week_ending"],
            "units_sold": r["units_sold"],
            "net_sales_myr": 1,
        }
        for r in gold
    ]
    assert not _subset_row_match(gold, nas, scale=2)
    assert _subset_row_match(_asked_gold(gold, asked), nas, scale=2)
    wrong = [{**r, "units_sold": int(r["units_sold"]) + 1} for r in nas]
    assert not _subset_row_match(_asked_gold(gold, asked), wrong, scale=2)


def test_dist_q02_lot_rows_fail_warehouse_grain(tmp_path: Path) -> None:
    gold = compute_distributor_ground_truth(tmp_path)["q02_expiry_90_by_warehouse"]
    asked = DIST_DEMO_QUESTIONS[1].score_columns
    assert len(gold) == 3
    assert _subset_row_match(_asked_gold(gold, asked), gold, scale=2)
    lots = [
        {
            "warehouse_name": "Penang DC",
            "sku_code": "SKU-C04",
            "sku_name": "Pneumococcal 13-valent",
            "lot_no": "LOT-PG-EXP1",
        },
        {
            "warehouse_name": "Shah Alam DC",
            "sku_code": "SKU-H03",
            "sku_name": "Insulin Aspart 100IU Pen",
            "lot_no": "LOT-SA-EXP2",
        },
        {
            "warehouse_name": "Johor Bahru DC",
            "sku_code": "SKU-H02",
            "sku_name": "Clopidogrel 75mg Tab 3x10",
            "lot_no": "LOT-JB-EXP1",
        },
        {
            "warehouse_name": "Penang DC",
            "sku_code": "SKU-L01",
            "sku_name": "Dengue NS1 Rapid Kit",
            "lot_no": "LOT-PG-EXP2",
        },
        {
            "warehouse_name": "Shah Alam DC",
            "sku_code": "SKU-N01",
            "sku_name": "Amlodipine 5mg Tab 3x10",
            "lot_no": "LOT-SA-EXP1",
        },
        {
            "warehouse_name": "Johor Bahru DC",
            "sku_code": "SKU-C01",
            "sku_name": "Influenza Quad Prefilled",
            "lot_no": "LOT-JB-EXP2",
        },
    ]
    assert not _subset_row_match(_asked_gold(gold, asked), lots, scale=2)


def test_dist_q04_asked_columns_keep_exact_margin(tmp_path: Path) -> None:
    gold = compute_distributor_ground_truth(tmp_path)["q04_principals_margin"]
    asked = DIST_DEMO_QUESTIONS[3].score_columns
    matching = [{c: r[c] for c in asked} for r in gold]
    assert _subset_row_match(_asked_gold(gold, asked), matching, scale=2)
    assert not _subset_row_match(gold, matching, scale=2)
    wrong = [{**r, "margin_myr": float(r["margin_myr"]) + 1} for r in matching]
    assert not _subset_row_match(_asked_gold(gold, asked), wrong, scale=2)
    coral = next(r for r in gold if r["principal_name"] == "Coral Bay Vaccines")
    nas = {
        "principal_name": "Coral Bay Vaccines",
        "sales_myr": 7048740.0,
        "cost_myr": 4174883.5,
        "margin_myr": 2873856.5,
    }
    same = all(
        abs(float(coral[k]) - float(nas[k])) < 0.051
        for k in ("sales_myr", "cost_myr", "margin_myr")
    )
    if same:
        assert _subset_row_match(_asked_gold([coral], asked), [nas], scale=2)
    else:
        assert not _subset_row_match(_asked_gold([coral], asked), [nas], scale=2)
