"""MONTH-CELL-01: a month cell written as 1997-12 is a date, not the figure 12."""

from __future__ import annotations

import datetime as dt

import pytest
from dms_executor.plain_figures import first_unbacked_literal, unbacked_quantity

ASKED = "Which month of 1997 had the highest revenue, and how much was it?"


@pytest.mark.parametrize(
    "cell",
    [dt.datetime(1997, 12, 1), dt.date(1997, 12, 1), "1997-12-01T00:00:00", "1997-12-01 00:00:00"],
)
@pytest.mark.parametrize(
    "text",
    [
        "1997-12 had the highest revenue, at 71,398.43.",
        "December (1997-12-01) was highest at 71,398.43.",
        "December 1997 (1997-12) had the highest revenue of 1997, at 71,398.43.",
    ],
)
def test_the_iso_month_of_the_cell_is_not_an_uncited_figure(cell: object, text: str) -> None:
    assert first_unbacked_literal(text, [{"month": cell, "revenue": 71398.43}], ASKED) is None


@pytest.mark.parametrize(
    ("text", "bad"),
    [
        ("1997-11 had the highest revenue, at 71,398.43.", "11"),
        ("1997-12 had 12 orders, worth 71,398.43.", "12"),
        ("1997-12 had the highest revenue, at 71,389.43.", "71,389.43"),
    ],
)
def test_another_month_a_count_or_a_changed_figure_is_still_caught(text: str, bad: str) -> None:
    rows = [{"month": dt.datetime(1997, 12, 1), "revenue": 71398.43}]
    got = first_unbacked_literal(text, rows, ASKED)
    assert got is not None and got.lstrip("-") == bad


def test_a_day_in_mid_month_or_a_clock_time_does_not_vouch_for_the_month() -> None:
    text = "1997-12 had the highest revenue, at 71,398.43."
    for cell in (dt.datetime(1997, 12, 15), dt.datetime(1997, 12, 1, 8, 30)):
        assert first_unbacked_literal(text, [{"m": cell, "revenue": 71398.43}], ASKED)


def test_the_second_reader_agrees() -> None:
    from decimal import Decimal

    rows = [{"month": dt.datetime(1997, 12, 1), "revenue": 71398.43}]
    text = "1997-12 had the highest revenue, at 71,398.43."
    stated = [Decimal("12"), Decimal("71398.43")]
    assert unbacked_quantity(stated, text, rows, masked_rows=rows, question=ASKED) is None
    assert unbacked_quantity([Decimal("9")], text, rows, masked_rows=rows, question=ASKED) == 9
