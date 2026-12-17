"""Distributor sell demo misses (NL-105 lane 93). One test per fix."""

from __future__ import annotations

from dms_core.pii import classify_column, mask_payload
from fixtures.my_pharma_distributor import (
    DIST_DEMO_QUESTIONS,
    WAREHOUSES_ROWS,
)


def test_warehouse_names_are_not_masked_as_personal_data() -> None:
    """Miss 1: "Penang DC" matched the core "City XX" place-code rule (address PII),
    so the on-time answer lost its warehouse names and abstained. A warehouse name
    is a place of business, not personal data: every seeded name must pass through
    classify_column and mask_payload untouched, in the rows and in the answer text.
    """
    for _wid, name, _city, _state in WAREHOUSES_ROWS:
        assert classify_column("warehouse_name", [name], table="warehouses") is None, name
        got = mask_payload(
            text=f"{name} delivered 46 of 50 on time.",
            rows=[{"warehouse_name": name, "deliveries": 50}],
            values=[{"warehouse_name": name}],
        )
        blob = repr(got)
        assert name in blob, name
        assert "DMSMASK" not in blob, name


def test_on_time_question_names_the_warehouses_as_seeded() -> None:
    q03 = next(q for q in DIST_DEMO_QUESTIONS if q.qid == "dist_q03_ontime_by_warehouse")
    for _wid, name, city, _state in WAREHOUSES_ROWS:
        assert city in q03.question or name.split(" Warehouse")[0] in q03.question
