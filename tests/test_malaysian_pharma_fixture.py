"""Ground-truth checks for the Malaysian pharmacy distributor demo fixture."""

from __future__ import annotations

from pathlib import Path

from fixtures.malaysian_pharma import (
    DATA_REQUESTS_SPEC,
    PHARMA_DEMO_QUESTIONS,
    PHARMA_PEOPLE,
    compute_pharma_ground_truth,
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
