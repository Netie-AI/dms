"""BUYER-YES-01: faults the mock buyers met on everyday questions."""

from __future__ import annotations

import pytest
from dms_executor.envelope import _is_time_series, _is_unit_split
from dms_executor.plain_figures import first_unbacked_literal

PRICE = [{"Price (RM)": "RM 350.00", "Unit": "per trip"}]


@pytest.mark.parametrize("text", ["Freight is RM 350 per trip.", "We charge 350.00 a trip."])
def test_a_price_kept_as_text_backs_the_figure(text: str) -> None:
    assert first_unbacked_literal(text, PRICE, question="What do we charge for freight?") is None


def test_a_figure_the_cell_does_not_hold_is_still_refused() -> None:
    assert first_unbacked_literal("Freight is RM 351 per trip.", PRICE) == "351"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT i.currency, COUNT(*) AS n, SUM(c.amount) AS v FROM cn c JOIN inv i "
        "ON i.no = c.ref GROUP BY i.currency",
        "SELECT COALESCE(i.currency, 'not recorded') AS currency, SUM(r.amount) AS v "
        "FROM r JOIN i ON 1 = 1 GROUP BY 1",
        "SELECT uom, SUM(qty) FROM stock GROUP BY uom",
    ],
)
def test_one_total_per_unit_is_not_a_ranking(sql: str) -> None:
    assert _is_unit_split(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT category, SUM(v) FROM s GROUP BY category",
        "SELECT currency, customer, SUM(v) FROM s GROUP BY currency, customer",
        "SELECT SUM(v) FROM s",
        "SELECT currency_note, SUM(v) FROM s GROUP BY currency_note",
    ],
)
def test_any_other_grouping_is_still_one(sql: str) -> None:
    assert not _is_unit_split(sql)


def test_a_time_series_is_read_as_before() -> None:
    assert _is_time_series("SELECT month, SUM(v) FROM s GROUP BY month")
    assert not _is_time_series("SELECT currency, SUM(v) FROM s GROUP BY currency")
