"""The line DMS writes under a list says how far the values go. It never adds them up."""

from __future__ import annotations

import pytest
from dms_executor.plain_figures import narrative_from_rows

MONTHS = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]

LISTS = {
    "price list": ([{"sku": f"A{i}", "unit_price": 10 * i} for i in range(1, 8)], "280"),
    "stock at month end": ([{"month": m, "closing_balance": 1000} for m in MONTHS], "6000"),
    "revenue of a month beside each machine": (
        [
            {"machine": p, "month": m, "scrap": 5, "revenue": r}
            for p in ("P1", "P2", "P3")
            for m, r in (("2026-10", 150), ("2026-11", 120))
        ],
        "810",
    ),
    "two different measures in one list": (
        [
            {"kpi": k, "month": m, "value": v}
            for k, v in (("Scrap", 5), ("Good output", 80))
            for m in MONTHS[:3]
        ],
        "255",
    ),
    "a row for all beside its parts": (
        [
            {"site": s, "month": m, "scrap": v}
            for s, v in (("All", 10), ("North", 6), ("South", 4))
            for m in MONTHS[:2]
        ],
        "40",
    ),
    "the whole beside each part": (
        [{"customer": f"C{i}", "grand_total": 280} for i in range(1, 8)],
        "1960",
    ),
}


@pytest.mark.parametrize("name", LISTS)
def test_a_list_is_never_added_up(name: str) -> None:
    rows, wrong = LISTS[name]
    text = narrative_from_rows(rows)
    assert text.startswith(f"I found {len(rows)} results; the table lists all of them.")
    assert "total" not in text.replace("grand total", "")
    assert wrong not in text.replace(",", "")


def test_the_lowest_and_highest_are_said() -> None:
    rows = [{"month": m, "sales_rm": 100 + i} for i, m in enumerate(MONTHS)]
    assert narrative_from_rows(rows).endswith("They range over sales rm from 100 to 105.")


def test_a_total_that_a_query_worked_out_is_still_said() -> None:
    assert "1093179.32" in narrative_from_rows([{"sales_rm": 1093179.32}]).replace(",", "")
