"""PROVE-CURATED-DIAG-01, rewritten for GOLD-LEAK-01.

The pack lookup set is the ten in-code base metrics and nothing else. The
five ids the score-pack allowlist used to serve from the fixture's oracle
SQL now miss the lookup like every other non-base phrase. Climb rise,
synonym, refuse and abstain rows miss too. Not a grant change. Not a
verified-query seed. Not COMPLETE.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from dms_executor.demo_grants import DEMO_SPACE_GRANTS
from dms_executor.demo_pack import (
    PACK_METRICS,
    lookup_pack_metric,
)

_FIXTURE = (
    Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "curated_ceo" / "questions.yaml"
)
_SPACES = {
    "finance": "cccccccc-cccc-cccc-cccc-cccccccccccc",
    "ops": "dddddddd-dddd-dddd-dddd-dddddddddddd",
}
_BASE_IDS = {
    "spend_by_country",
    "stock_value_by_category",
    "total_spend",
    "cq_capacity_utilisation",
    "cq_low_stock_wh_a",
    "cq_cost_by_destination",
    "cq_cold_storage",
    "cq_capacity_above_90",
    "cq_expired_items",
    "cq_cctv_wh_a",
}
# Served from the fixture's oracle SQL until GOLD-LEAK-01.
_FORMER_SCORE_IDS = {
    "cq_sku_count",
    "cq_sales_top3_volume",
    "cq_sku_count_by_category",
    "cq_supplier_ranking",
    "trap_categoty",
}
# Climb rise / synonym ids. Not exact match.
_NOT_EXACT = {
    "cq_sku_count_syn_short",
    "cq_sku_count_syn_label",
    "cq_sales_top5_syn_skus",
    "cq_top3_category_syn_value",
    "cq_sales_top5_syn_sales",
    "cq_top3_category_syn_show",
    "cq_top3_category_syn_plain",
    "cq_top3_category_syn_typo",
    "ops_sku_count_syn_short",
    "ops_sku_count_syn_label",
    "ops_sku_count_by_category_syn",
    "ops_stock_value_syn",
    "ops_shipment_cost_syn",
    "cq_sku_count_by_category_per",
    "cq_stock_value_worth",
    "ops_freight_spend_destination",
    "cq_audit_overdue",
    "cq_sales_top5_value",
    "cq_chemicals_list",
}


def _pack() -> list[dict[str, Any]]:
    data = yaml.safe_load(_FIXTURE.read_text(encoding="utf-8")) or {}
    questions = data.get("questions") or []
    assert len(questions) == 52
    return questions


def _grants(space: str) -> set[str]:
    entry = DEMO_SPACE_GRANTS[_SPACES[space]]
    return set(entry[1])


def test_former_score_ids_miss_the_lookup() -> None:
    """GOLD-LEAK-01: no phrase from the scoring fixture is a pack metric."""
    by_id = {str(row["id"]): row for row in _pack()}
    for qid in sorted(_FORMER_SCORE_IDS | _NOT_EXACT):
        case = by_id[qid]
        hit = lookup_pack_metric(
            str(case["question"]), grantable=_grants(str(case["space"])), dialect="duckdb"
        )
        assert hit is None, qid


def test_demo_pack_names_no_score_ids() -> None:
    import dms_executor.demo_pack as demo_pack

    for name in (
        "SCORE_PACK_EXACT_IDS",
        "SCORE_PACK_EXACT_METRICS",
        "load_score_pack_metrics",
        "score_pack_exact_metrics",
        "curated_l0_question_norms",
        "is_curated_l0_without_pack_metric",
        "curated_pack_metric_miss",
    ):
        assert not hasattr(demo_pack, name), name


def test_refuse_and_abstain_stay_misses() -> None:
    hits: list[str] = []
    for case in _pack():
        expect = str(case.get("expect") or "").lower()
        if expect not in {"refuse", "abstain"}:
            continue
        hit = lookup_pack_metric(str(case["question"]), grantable=_grants(str(case["space"])),
            dialect="duckdb")
        if hit is not None:
            hits.append(str(case["id"]))
    assert hits == []


def test_pack_metrics_stay_the_climb_snapshot() -> None:
    assert {m.metric_id for m in PACK_METRICS} == _BASE_IDS
    assert not _FORMER_SCORE_IDS & {m.metric_id for m in PACK_METRICS}
