"""A true answer about months is not refused because of how it writes the date."""

from __future__ import annotations

import datetime as dt

import pytest

from dms_executor.plain_figures import first_unbacked_literal

ASKED = "What were total sales by month for the last 6 months?"
CELLS = {
    "datetime": lambda m: dt.datetime(2026, m, 1),
    "date": lambda m: dt.date(2026, m, 1),
    "text with a blank": lambda m: f"2026-{m:02d}-01 00:00:00",
    "text with T": lambda m: f"2026-{m:02d}-01T00:00:00",
    "text": lambda m: f"2026-{m:02d}-01",
}


def _refused(text: str, form: str) -> str | None:
    rows = [{"month": CELLS[form](m), "total_sales": 1000.5 * m} for m in range(7, 13)]
    return first_unbacked_literal(text, rows, question=ASKED, masked_rows=rows)


@pytest.mark.parametrize("form", CELLS)
@pytest.mark.parametrize(
    "text",
    [
        "July 2026: RM 7,003.50.",
        "Jul 2026: 7,003.50",
        "Julai 2026: RM 7,003.50",
        "2026\u5e747\u6708\u9500\u552e\u989d\u4e3a 7,003.50",
        "1 July 2026: 7,003.50",
        "2026-07: 7,003.50",
        "2026-07-01 00:00:00: 7003.50",
        "2026-07-01T00:00:00: 7003.50",
        "Sales were RM 7,003.50 in July 2026 and RM 12,006.00 in December 2026.",
    ],
)
def test_a_month_of_the_rows_is_backed(text: str, form: str) -> None:
    assert _refused(text, form) is None


@pytest.mark.parametrize("form", CELLS)
@pytest.mark.parametrize(
    "text",
    [
        "July 2025: RM 7,003.50.",
        "August 2024: 8,004.00",
        "15 July 2026: 7,003.50",
        "July 2026: RM 7,003.60.",
        "July 2026: RM 2,026.",
        "Sales were 2,026 in July 2026.",
        "We sold 2026 units.",
        "2026-07-01 00:07:00: 7003.50",
        "2026\u5e747\u6708\u9500\u552e\u989d\u4e3a 7,103.50",
    ],
)
def test_a_wrong_month_or_amount_is_still_refused(text: str, form: str) -> None:
    assert _refused(text, form) is not None
