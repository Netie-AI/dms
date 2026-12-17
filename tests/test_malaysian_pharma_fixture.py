"""Ground-truth checks for the Malaysian pharmacy distributor demo fixture."""

from __future__ import annotations

from pathlib import Path

from fixtures.malaysian_pharma import (
    DATA_REQUESTS_SPEC,
    PHARMA_DEMO_QUESTIONS,
    PHARMA_PEOPLE,
    PHARMA_SELL_DEMO_QUESTIONS,
    compute_pharma_ground_truth,
)

_SQLISH = (
    "bronze.",
    "pharma_erp",
    "pharma_finance",
    "sell_out_weekly",
    "branch_stock",
    "group by",
    "order by",
    "sum(",
    "round(",
    "on_hand_qty",
    "branch_id",
    "sku_code",
    "sale_id",
    "week_ending",
    "reorder_level",
    "shortfall_qty",
)


def test_pharma_demo_script_has_eight_questions_and_two_overdue() -> None:
    assert len(PHARMA_DEMO_QUESTIONS) == 8
    assert len(PHARMA_PEOPLE) == 10
    pending = [r for r in DATA_REQUESTS_SPEC if r["status"] == "requested"]
    assert len(pending) == 2
    titles = " ".join(r["title"] for r in pending)
    assert "Ipoh" in titles
    assert "Kuantan" in titles
    denied = [q for q in PHARMA_DEMO_QUESTIONS if q.expect_abstain_reason]
    assert len(denied) == 1
    assert denied[0].actor == "siti_pj"
    assert PHARMA_DEMO_QUESTIONS[0].qid == "pharma_q01_stock_owners"
    assert "pharma_erp.sell_out_weekly" in PHARMA_DEMO_QUESTIONS[7].question


def test_pharma_sell_questions_are_business_language_same_gold() -> None:
    assert len(PHARMA_SELL_DEMO_QUESTIONS) == 8
    tech_gold = [q.gold_id for q in PHARMA_DEMO_QUESTIONS]
    sell_gold = [q.gold_id for q in PHARMA_SELL_DEMO_QUESTIONS]
    assert sell_gold == tech_gold
    blob = " ".join(q.question for q in PHARMA_SELL_DEMO_QUESTIONS).lower()
    for frag in _SQLISH:
        assert frag not in blob, frag
    denied = [q for q in PHARMA_SELL_DEMO_QUESTIONS if q.expect_abstain_reason]
    assert len(denied) == 1
    assert denied[0].actor == "siti_pj"
    q03 = PHARMA_SELL_DEMO_QUESTIONS[2].question.lower()
    assert "holding cost" in q03
    assert "worth" not in q03
    q05 = PHARMA_SELL_DEMO_QUESTIONS[4].question.lower()
    assert q05.startswith("for every product")
    assert "already reported" in q05
    assert "sent" not in q05
    assert "stock count" not in q05
    assert "request" not in q05


def test_pharma_ground_truth_row_counts(tmp_path: Path) -> None:
    truth = compute_pharma_ground_truth(tmp_path)
    assert len(truth["q01_stock_owners"]) >= 5
    assert len(truth["q02_overdue_branches"]) == 2
    assert len(truth["q03_near_expiry_by_branch"]) >= 6
    assert len(truth["q04_stockout_risk"]) >= 7
    assert len(truth["q05_reconcile_sellout_vs_stock"]) >= 8
    assert len(truth["q06_pj_own_batches"]) >= 4
    assert len(truth["q08_all_sellout_uncapped"]) == 256
    pj_ids = {row["batch_id"] for row in truth["q06_pj_own_batches"]}
    assert "B-PG-301" not in pj_ids
    assert "B-JB-401" not in pj_ids
