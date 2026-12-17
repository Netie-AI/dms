"""Business-demo scorer: asked keys + asked figures, never hidden gold cells.

NAS @59f1421 pharmacy_demo 6/8. q03 figures matched gold holding cost; the
scorer failed on unasked branch_id/state. q05 sold 808 vs gold 564 is
all-eight-branch till sales vs the six branches that sent a stock count.
"""

from __future__ import annotations

import sys
from pathlib import Path

from fixtures.malaysian_pharma import (
    PHARMA_DEMO_QUESTIONS,
    PHARMA_SELL_DEMO_QUESTIONS,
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
    assert sell_q03.score_columns == ("branch_name", "near_expiry_cost_myr")
    assert sell_q05.score_columns == ("sku_code", "total_units_sold", "total_on_hand_qty")
    q05 = sell_q05.question.lower()
    assert q05.startswith("for every product")
    assert "branches that sent" in q05
    assert "stock count" in q05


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
