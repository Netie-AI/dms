"""DATE-WRITINGS-03: the recheck of #1141, its rows and its sentences, word for word.

Three lists, each sentence with the rows it names. ``true`` is what a reader who
sees the rows would say. Each sentence is checked with ``first_unbacked_literal``
over the four forms a date cell takes on the plain path (a datetime, a date,
"2026-07-01 00:00:00" and "2026-07-01T00:00:00"); it counts as shown only when all
four forms show it.

``FROZEN`` holds 71 sentences written before they were first run and not edited
after. ``AIMED`` and ``SECOND`` were written after reading the rule, to find where
it goes wrong; they are not counted with the 71. Their groups are the points of
the ticket: "second sentence" (1), "next clause" (2 and 3), "nearer date" (4),
"best day" (5). "second amount" is two figures in one row and is not repaired here.

Run it to print the counts for the PR body. With ``--other name=path`` it also
loads other copies of ``plain_figures.py`` and prints their columns::

    python tests/date_recheck_table.py --other main=/tmp/pf_main.py

All figures are invented.
"""

# ruff: noqa: E501  (the sentences are kept word for word, one to a line)
from __future__ import annotations

import datetime as dt
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SALES = {7: 201440.90, 8: 187965.35, 9: 176310.20, 10: 203002.47, 11: 165118.75, 12: 149030.60}
USD = {7: 48210.15, 8: 44980.60, 9: 42105.35, 10: 49120.80, 11: 39870.25, 12: 35940.70}
ORD = {7: 418, 8: 391, 9: 366, 10: 427, 11: 349, 12: 318}

Cell = Callable[..., Any]
FORMS: dict[str, Cell] = {
    "datetime": lambda y, m, d=1: dt.datetime(y, m, d),
    "date": lambda y, m, d=1: dt.date(y, m, d),
    "text, blank": lambda y, m, d=1: f"{y}-{m:02d}-{d:02d} 00:00:00",
    "text, T": lambda y, m, d=1: f"{y}-{m:02d}-{d:02d}T00:00:00",
}


def _months(c: Cell) -> list[dict[str, Any]]:
    return [{"month": c(2026, m), "total_sales": v} for m, v in SALES.items()]


def _monthsn(c: Cell) -> list[dict[str, Any]]:
    return [{"month": c(2026, m), "total_sales": v, "orders": ORD[m]} for m, v in SALES.items()]


def _money(c: Cell) -> list[dict[str, Any]]:
    return [{"month": c(2026, m), "sales_myr": SALES[m], "sales_usd": USD[m]} for m in SALES]


def _quarters(c: Cell) -> list[dict[str, Any]]:
    return [
        {"quarter": c(y, m), "sales": v}
        for y, m, v in (
            (2025, 10, 498300.15),
            (2026, 1, 512750.40),
            (2026, 4, 487920.65),
            (2026, 7, 565716.45),
            (2026, 10, 517151.82),
        )
    ]


def _days(c: Cell) -> list[dict[str, Any]]:
    return [
        {"order_date": c(2026, 12, d), "orders": n, "sales": v}
        for d, n, v in (
            (14, 22, 9120.40),
            (15, 31, 12480.75),
            (16, 19, 7655.10),
            (17, 27, 10890.30),
            (18, 35, 14210.95),
            (19, 12, 4310.20),
            (20, 8, 2975.60),
        )
    ]


def _customers(c: Cell) -> list[dict[str, Any]]:
    return [
        {"customer": n, "last_order": c(2026, m, d), "sales": s, "orders": k}
        for n, m, d, s, k in (
            ("Harborline Foods", 12, 18, 96420.55, 41),
            ("Kestrel Trading", 11, 27, 81205.30, 36),
            ("Seri Murni", 12, 20, 60318.90, 29),
            ("Lotus Mart", 9, 14, 22750.45, 11),
        )
    ]


def _stock(c: Cell) -> list[dict[str, Any]]:
    return [
        {"month": c(2026, m), "warehouse": w, "on_hand": n}
        for m, w, n in (
            (10, "Klang", 5240),
            (10, "Penang", 3110),
            (11, "Klang", 4875),
            (11, "Penang", 3390),
            (12, "Klang", 4460),
            (12, "Penang", 2985),
        )
    ]


def _monthend(c: Cell) -> list[dict[str, Any]]:
    return [
        {"snapshot": c(2026, m, d), "on_hand": n}
        for m, d, n in ((10, 31, 8350), (11, 30, 8265), (12, 31, 7445))
    ]


def _late(c: Cell) -> list[dict[str, Any]]:
    return [
        {"order_id": o, "customer": n, "due": c(2026, *a), "delivered": c(2026, *b), "days_late": k}
        for o, n, a, b, k in (
            ("PO-2214", "Harborline Foods", (12, 1), (12, 10), 9),
            ("PO-2231", "Kestrel Trading", (11, 20), (11, 24), 4),
            ("PO-2240", "Seri Murni", (12, 8), (12, 23), 15),
            ("PO-2252", "Lotus Mart", (9, 11), (9, 17), 6),
        )
    ]


def _latemonth(c: Cell) -> list[dict[str, Any]]:
    return [
        {"month": c(2026, m), "late_orders": n, "avg_days_late": a}
        for m, n, a in ((9, 14, 5.5), (10, 9, 4.2), (11, 21, 7.8), (12, 17, 6.1))
    ]


_ROWS: dict[str, Callable[[Cell], list[dict[str, Any]]]] = {
    "months": _months,
    "monthsn": _monthsn,
    "money": _money,
    "quarters": _quarters,
    "days": _days,
    "customers": _customers,
    "stock": _stock,
    "monthend": _monthend,
    "late": _late,
    "latemonth": _latemonth,
}

QUESTIONS = {
    "months": "What were total sales by month for the last 6 months?",
    "monthsn": "Show sales and order counts by month.",
    "money": "Show sales by month in ringgit and US dollars.",
    "quarters": "How did sales go quarter by quarter?",
    "days": "How many orders did we get each day last week?",
    "customers": "Who are our biggest customers and when did they last order?",
    "stock": "How much stock was in each warehouse per month?",
    "monthend": "What was the stock at each month end?",
    "late": "Which orders were delivered late?",
    "latemonth": "How many orders were late each month?",
}


def rows(table: str, form: str) -> list[dict[str, Any]]:
    return _ROWS[table](FORMS[form])


@dataclass(frozen=True)
class Case:
    true: bool
    group: str
    table: str
    text: str


def _cases(raw: Sequence[tuple[str, str, str, str]]) -> tuple[Case, ...]:
    return tuple(Case(kind == "T", group, table, text) for kind, group, table, text in raw)


# fmt: off
# ----------------------------------------------- 71, frozen before the first run
FROZEN = _cases([
    # ---- months, English
    ("T", "months", "months", "The best month was October (203,002.47)."),
    ("F", "months", "months", "The best month was November (203,002.47)."),
    ("T", "months", "months", "The best month was October 2026 (RM 203,002.47), and the weakest was December 2026 (RM 149,030.60)."),
    ("F", "months", "months", "The best month was October 2026 (RM 203,002.47), and the weakest was November 2026 (RM 149,030.60)."),
    ("T", "months", "months", "Sales fell from RM 201,440.90 in July to RM 187,965.35 in August."),
    ("F", "months", "months", "Sales fell from RM 203,002.47 in July to RM 187,965.35 in August."),
    ("T", "months", "months", "December 2026 came in at RM 149,030.60, compared with RM 165,118.75 the month before."),
    ("F", "months", "months", "November 2026 came in at RM 149,030.60, compared with RM 165,118.75 the month before."),
    ("T", "months", "months", "Sales in November 2026 dropped 18.7% to RM 165,118.75, from RM 203,002.47 in October 2026."),
    ("F", "months", "months", "Sales in December 2026 dropped 18.7% to RM 165,118.75, from RM 203,002.47 in October 2026."),
    ("T", "months", "months", "Total sales from July to December 2026 were RM 1,082,868.27. October 2026 was the highest at RM 203,002.47."),
    ("F", "months", "months", "Total sales from July to December 2026 were RM 1,082,868.27. September 2026 was the highest at RM 203,002.47."),
    ("T", "months", "months", "October 2026 brought in about RM 203 thousand."),
    ("F", "months", "months", "December 2026 brought in about RM 203 thousand."),
    ("T", "months", "months", "In October 2026, sales rose by RM 26,692.27 to RM 203,002.47."),
    ("F", "months", "months", "In August 2026, sales rose by RM 26,692.27 to RM 203,002.47."),
    ("T", "months", "months", "Here are the monthly totals:\n\n- **July 2026:** RM 201,440.90\n- **August 2026:** RM 187,965.35\n- **September 2026:** RM 176,310.20\n\nOctober 2026 then recovered to RM 203,002.47."),
    ("F", "months", "months", "Here are the monthly totals:\n\n- **July 2026:** RM 201,440.90\n- **August 2026:** RM 176,310.20\n- **September 2026:** RM 187,965.35\n\nOctober 2026 then recovered to RM 203,002.47."),
    ("T", "months", "months", "| Month | Sales (RM) | Change |\n|:--|--:|--:|\n| Oct 2026 | 203,002.47 | +15.1% |\n| Nov 2026 | 165,118.75 | -18.7% |\n| Dec 2026 | 149,030.60 | -9.7% |"),
    ("F", "months", "months", "| Month | Sales (RM) | Change |\n|:--|--:|--:|\n| Oct 2026 | 203,002.47 | +15.1% |\n| Nov 2026 | 149,030.60 | -18.7% |\n| Dec 2026 | 165,118.75 | -9.7% |"),
    ("T", "months", "months", "Sales peaked in October 2026 and then slid to RM 149,030.60 by December 2026."),
    ("F", "months", "months", "Sales peaked in July 2026 at RM 203,002.47 and then slid to RM 149,030.60 by December 2026."),
    # ---- a month named once, three amounts after it
    ("T", "one month, three amounts", "money", "October 2026: RM 203,002.47, USD 49,120.80."),
    ("F", "one month, three amounts", "money", "October 2026: RM 203,002.47, USD 48,210.15."),
    ("T", "one month, three amounts", "money", "In November 2026 we sold RM 165,118.75 (USD 39,870.25)."),
    ("F", "one month, three amounts", "money", "In November 2026 we sold RM 149,030.60 (USD 35,940.70)."),
    ("T", "one month, three amounts", "monthsn", "October 2026 had 427 orders worth RM 203,002.47, an average of RM 475.42 per order."),
    ("F", "one month, three amounts", "monthsn", "October 2026 had 418 orders worth RM 203,002.47."),
    ("F", "one month, three amounts", "monthsn", "October 2026 had 427 orders worth RM 201,440.90."),
    # ---- quarters
    ("T", "quarters", "quarters", "Q3 2026 was the strongest quarter at RM 565,716.45, up from RM 487,920.65 in Q2 2026."),
    ("F", "quarters", "quarters", "Q4 2026 was the strongest quarter at RM 565,716.45, up from RM 487,920.65 in Q2 2026."),
    ("T", "quarters", "quarters", "Compared with the same quarter last year, Q4 2026 grew 3.8% to RM 517,151.82."),
    ("F", "quarters", "quarters", "Q4 2025 closed at RM 517,151.82."),
    # ---- days
    ("T", "days", "days", "The busiest day was 18 December 2026 with 35 orders and RM 14,210.95 in sales."),
    ("F", "days", "days", "The busiest day was 17 December 2026 with 35 orders and RM 14,210.95 in sales."),
    ("T", "days", "days", "Between 14 and 20 December 2026 we took 154 orders worth RM 61,643.30."),
    ("F", "days", "days", "On 20 December 2026 we took 154 orders worth RM 61,643.30."),
    ("T", "days", "days", "- 2026-12-19: 12 orders\n- 2026-12-20: 8 orders"),
    ("F", "days", "days", "- 2026-12-19: 8 orders\n- 2026-12-20: 12 orders"),
    # ---- customers
    ("T", "customers", "customers", "Harborline Foods leads with RM 96,420.55 across 41 orders; its last order was on 18 December 2026."),
    ("F", "customers", "customers", "Harborline Foods leads with RM 96,420.55 across 41 orders; its last order was on 20 December 2026."),
    ("T", "customers", "customers", "Lotus Mart has not ordered since 14 September 2026 and has bought RM 22,750.45."),
    ("F", "customers", "customers", "Lotus Mart has not ordered since 27 November 2026 and has bought RM 22,750.45."),
    ("T", "customers", "customers", "1. Harborline Foods: RM 96,420.55 (last order 2026-12-18)\n2. Kestrel Trading: RM 81,205.30 (last order 2026-11-27)"),
    ("F", "customers", "customers", "1. Harborline Foods: RM 96,420.55 (last order 2026-12-18)\n2. Kestrel Trading: RM 81,205.30 (last order 2026-12-20)"),
    # ---- stock
    ("T", "stock", "stock", "Klang held 4,460 units in December 2026, down from 4,875 in November 2026."),
    ("F", "stock", "stock", "Klang held 5,240 units in December 2026, down from 4,875 in November 2026."),
    ("T", "stock", "stock", "In November 2026 Penang rose to 3,390 while Klang dropped to 4,875."),
    ("F", "stock", "stock", "In November 2026 Penang rose to 3,390 while Klang dropped to 4,460."),
    ("T", "stock", "monthend", "Stock stood at 7,445 units on 31 December 2026, against 8,265 a month earlier."),
    ("F", "stock", "monthend", "Stock stood at 8,265 units on 31 December 2026, against 8,350 a month earlier."),
    # ---- late orders
    ("T", "late", "latemonth", "November 2026 was the worst month, with 21 late orders and an average delay of 7.8 days."),
    ("F", "late", "latemonth", "December 2026 was the worst month, with 21 late orders and an average delay of 7.8 days."),
    ("T", "late", "late", "PO-2240 for Seri Murni was due on 8 December 2026 and arrived on 23 December 2026, 15 days late."),
    ("F", "late", "late", "PO-2214 for Harborline Foods was due on 1 December 2026 and arrived on 10 December 2026, 15 days late."),
    ("T", "late", "latemonth", "Late orders fell to 17 in December 2026 from 21 the month before."),
    ("F", "late", "latemonth", "Late orders fell to 9 in December 2026 from 21 the month before."),
    # ---- Chinese
    ("T", "chinese", "months", "2026年10月销售额最高，为 RM 203,002.47；12月最低，为 RM 149,030.60。"),
    ("F", "chinese", "months", "2026年10月销售额最高，为 RM 203,002.47；11月最低，为 RM 149,030.60。"),
    ("T", "chinese", "months", "销售额从2026年7月的 RM 201,440.90 下降到2026年8月的 RM 187,965.35，环比下降 6.7%。"),
    ("F", "chinese", "months", "销售额从2026年7月的 RM 187,965.35 下降到2026年8月的 RM 176,310.20。"),
    ("T", "chinese", "months", "2026年11月的销售额为 RM 165,118.75，比上个月少 RM 37,883.72。"),
    ("F", "chinese", "months", "2026年9月的销售额为 RM 165,118.75，比上个月少 RM 37,883.72。"),
    ("T", "chinese", "latemonth", "2026年11月有 21 张订单延迟，是最多的一个月。"),
    ("F", "chinese", "latemonth", "2026年10月有 21 张订单延迟，是最多的一个月。"),
    # ---- Malay
    ("T", "malay", "months", "Jualan tertinggi dicatat pada Oktober 2026, iaitu RM 203,002.47."),
    ("F", "malay", "months", "Jualan tertinggi dicatat pada September 2026, iaitu RM 203,002.47."),
    ("T", "malay", "months", "Jualan turun daripada RM 203,002.47 pada Oktober 2026 kepada RM 165,118.75 pada November 2026."),
    ("F", "malay", "months", "Jualan turun daripada RM 201,440.90 pada Oktober 2026 kepada RM 165,118.75 pada November 2026."),
    ("T", "malay", "stock", "Pada Disember 2026, stok di Klang ialah 4,460 unit dan di Penang 2,985 unit."),
    ("F", "malay", "stock", "Pada Disember 2026, stok di Klang ialah 4,875 unit dan di Penang 2,985 unit."),
])

# ------------------------------- aimed: written after reading the rule and a first run
AIMED = _cases([
    # the amount belongs to the date before it; the next clause opens with another date
    ("T", "next clause", "months", "In October 2026, sales reached RM 203,002.47, while November 2026 fell to RM 165,118.75."),
    ("T", "next clause", "months", "In October, sales reached RM 203,002.47, while November fell to RM 165,118.75."),
    ("T", "next clause", "months", "October 2026 was the best month, at RM 203,002.47; July 2026 followed with RM 201,440.90."),
    ("T", "next clause", "months", "October was the best month, at RM 203,002.47; July followed with RM 201,440.90."),
    ("T", "next clause", "months", "In July 2026, sales were RM 201,440.90; in August 2026, they were RM 187,965.35."),
    ("T", "next clause", "months", "In July, sales were RM 201,440.90; in August, they were RM 187,965.35."),
    ("T", "next clause", "months", "In July 2026, sales were RM 201,440.90, but August 2026 was lower."),
    ("T", "next clause", "months", "October 2026 was the best month, with RM 203,002.47, and December 2026 the weakest, with RM 149,030.60."),
    ("T", "next clause", "months", "2026年7月，销售额为 RM 201,440.90，8月为 RM 187,965.35。"),
    ("T", "next clause", "months", "2026年10月销售额最高，为 RM 203,002.47；2026年12月最低，为 RM 149,030.60。"),
    ("T", "next clause", "months", "Pada Oktober 2026, jualan mencecah RM 203,002.47, manakala November 2026 turun kepada RM 165,118.75."),
    ("T", "second amount", "monthsn", "October 2026: 427 orders, RM 203,002.47; November 2026: 349 orders, RM 165,118.75."),
    ("T", "second amount", "monthsn", "October: 427 orders, RM 203,002.47; November: 349 orders, RM 165,118.75."),
    ("T", "second amount", "monthsn", "October 2026 had 427 orders worth RM 203,002.47, November 2026 had 349 orders worth RM 165,118.75."),
    ("T", "second amount", "stock", "October 2026: Klang 5,240, Penang 3,110; November 2026: Klang 4,875, Penang 3,390."),
    ("T", "second amount", "stock", "October: Klang 5,240, Penang 3,110; November: Klang 4,875, Penang 3,390."),
    ("T", "second amount", "stock", "In October 2026 Klang held 5,240 units and Penang 3,110, and in November 2026 Klang held 4,875 and Penang 3,390."),
    ("T", "second amount", "stock", "2026年10月：Klang 5,240，Penang 3,110；2026年11月：Klang 4,875，Penang 3,390。"),
    ("T", "second amount", "latemonth", "November 2026: 21 late orders, 7.8 days on average; December 2026: 17 late orders, 6.1 days on average."),
    ("T", "second amount", "days", "18 December 2026: 35 orders, RM 14,210.95; 19 December 2026: 12 orders, RM 4,310.20."),
    ("T", "second amount", "days", "2026-12-18: 35 orders, RM 14,210.95; 2026-12-19: 12 orders, RM 4,310.20."),
    # another date stands nearer than the one the amount is of
    ("T", "nearer date", "months", "October 2026 overtook July 2026 with RM 203,002.47."),
    ("T", "nearer date", "months", "October overtook July with RM 203,002.47."),
    ("T", "nearer date", "months", "November 2026 was down on October 2026, at RM 165,118.75."),
    ("T", "nearer date", "months", "As of December 2026, the best month is RM 203,002.47."),
    ("T", "nearer date", "months", "As of December, the best month is RM 203,002.47."),
    ("T", "nearer date", "customers", "As of 2026-12-20, Harborline Foods has bought RM 96,420.55."),
    ("T", "nearer date", "customers", "As of 20 December 2026, Harborline Foods has bought RM 96,420.55."),
    # a day's figure in a month
    ("T", "best day", "days", "The best day in December 2026 brought in RM 14,210.95."),
    ("T", "best day", "days", "The best day in December brought in RM 14,210.95."),
    ("T", "best day", "days", "In December 2026 the busiest day had 35 orders."),
    ("T", "best day", "days", "Our quietest day in December had 8 orders."),
    ("T", "best day", "months", "The best month of Q4 2026 brought in RM 203,002.47."),
    ("T", "best day", "months", "Q4 2026 started at RM 203,002.47."),
    # controls that must hold
    ("T", "control", "months", "October 2026: RM 203,002.47; November 2026: RM 165,118.75."),
    ("T", "control", "months", "October 2026 reached RM 203,002.47, while November 2026 fell to RM 165,118.75."),
    ("T", "control", "monthsn", "- October 2026: 427 orders, RM 203,002.47\n- November 2026: 349 orders, RM 165,118.75"),
    ("T", "control", "monthsn", "| Month | Orders | Sales |\n|---|---|---|\n| October 2026 | 427 | 203,002.47 |\n| November 2026 | 349 | 165,118.75 |"),
    ("F", "next clause", "months", "In October 2026, sales reached RM 165,118.75, while November 2026 fell to RM 149,030.60."),
    ("F", "next clause", "months", "In July 2026, sales were RM 187,965.35; in August 2026, they were RM 187,965.35."),
    ("F", "next clause", "months", "October 2026 was the best month, at RM 201,440.90; July 2026 followed with RM 201,440.90."),
    ("F", "second amount", "monthsn", "October 2026: 427 orders, RM 165,118.75; November 2026: 349 orders, RM 165,118.75."),
    ("F", "second amount", "stock", "October 2026: Klang 5,240, Penang 3,390; November 2026: Klang 4,875, Penang 3,390."),
    ("F", "second amount", "monthsn", "- October 2026: 427 orders, RM 165,118.75\n- November 2026: 349 orders, RM 203,002.47"),
    ("F", "second amount", "monthsn", "| Month | Orders | Sales |\n|---|---|---|\n| October 2026 | 427 | 165,118.75 |\n| November 2026 | 349 | 203,002.47 |"),
    ("F", "second amount", "monthsn", "| Month | Sales | Orders |\n|---|---|---|\n| October 2026 | 203,002.47 | 349 |\n| November 2026 | 165,118.75 | 427 |"),
    ("F", "second amount", "monthsn", "2026年10月：订单 427，销售额 165,118.75。"),
    ("F", "second amount", "money", "| Month | RM | USD |\n|---|---|---|\n| Oct 2026 | 203,002.47 | 39,870.25 |\n| Nov 2026 | 165,118.75 | 49,120.80 |"),
])

# ------------------------------------------------ the date opens the second sentence
SECOND = _cases([
    ("T", "second sentence", "months", "Sales were uneven. October 2026 was the highest at RM 203,002.47."),
    ("T", "second sentence", "months", "Here is what I found. October 2026: RM 203,002.47."),
    ("T", "second sentence", "latemonth", "Late orders went up and down. November 2026 had 21 late orders."),
    ("F", "second sentence", "months", "Sales were uneven. September 2026 was the highest at RM 203,002.47."),
    ("F", "second sentence", "months", "Here is what I found. November 2026: RM 203,002.47."),
    ("F", "second sentence", "months", "Here is what I found.\n\nAugust 2026 came to RM 201,440.90."),
    ("F", "second sentence", "months", "Sales fell in the end. 2026-12 came to RM 203,002.47."),
    ("F", "second sentence", "latemonth", "Late orders went up and down. October 2026 had 21 late orders."),
    ("F", "second sentence", "quarters", "Sales held up. Q4 2026 was the strongest quarter at RM 565,716.45."),
    ("F", "second sentence", "days", "It was a busy week. 17 December 2026 had 35 orders."),
])
# fmt: on

Check = Callable[..., Any]


def refused_forms(check: Check, case: Case) -> list[bool]:
    question = QUESTIONS[case.table]
    return [check(case.text, rows(case.table, f), question) is not None for f in FORMS]


def shown(check: Check, case: Case) -> bool:
    """Shown only when every cell form shows it."""
    return not any(refused_forms(check, case))


def _verdict(check: Check, case: Case) -> str:
    hits = refused_forms(check, case)
    if all(hits):
        return "refused"
    if not any(hits):
        return "shown"
    return f"refused {sum(hits)}/4"


def main(argv: Sequence[str]) -> int:
    from date_pairing_table import _load

    root = Path(__file__).resolve().parents[1]
    for part in ("apps/api", "packages/core", "packages/cortex_client", "packages/executor"):
        sys.path.insert(0, str(root / part))
    from dms_executor.plain_figures import first_unbacked_literal as branch

    columns: list[tuple[str, Check]] = []
    for i, arg in enumerate(argv):
        if arg == "--other":
            name, path = argv[i + 1].split("=", 1)
            other = _load(Path(path), f"plain_figures_{name}")
            columns.append((name, other.first_unbacked_literal))
    columns.append(("branch", branch))
    for title, cases in (("frozen", FROZEN), ("aimed", AIMED), ("second sentence", SECOND)):
        n_true = sum(c.true for c in cases)
        n_false = len(cases) - n_true
        print(f"## {title}: {n_true} true, {n_false} false\n")
        print("| | " + " | ".join(name for name, _c in columns) + " |")
        print("|---|" + "---|" * len(columns))
        true_line = [str(sum(shown(c, x) for x in cases if x.true)) for _n, c in columns]
        false_line = [str(sum(shown(c, x) for x in cases if not x.true)) for _n, c in columns]
        print(f"| true shown, of {n_true} | " + " | ".join(true_line) + " |")
        print(f"| false shown, of {n_false} | " + " | ".join(false_line) + " |\n")
        print("| kind | group | sentence | " + " | ".join(n for n, _c in columns) + " |")
        print("|---|---|---|" + "---|" * len(columns))
        for case in cases:
            text = case.text.replace("|", "\\|").replace("\n", "\\n")
            kind = "true" if case.true else "false"
            verdicts = [_verdict(c, case) for _n, c in columns]
            print(f"| {kind} | {case.group} | {text} | " + " | ".join(verdicts) + " |")
        print()
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main(sys.argv[1:]))
