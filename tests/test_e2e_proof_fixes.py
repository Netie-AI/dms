"""Unit checks for bugs found on the live HTTP API proof run.

CTE aliases were treated as workbook sheets (F32), ISO date cells were not
row-backed year tokens, people-map owner questions were demoted as PII, and
YYYYMM literals in SQL/filenames missed the year pad.

E2E-LAND-01 gates: a year taken from a date cell must not back a measure
figure; YYYYMM/YYYYMMDD in a non-date column is not a year filter; a strict
unverified join must not pass because plausible_links is non-empty and
``_evaluate_join_and_union`` returned no error from fewer than two physical
tables.
"""

from __future__ import annotations

import datetime
import json
from decimal import Decimal
from functools import partial
from types import SimpleNamespace
from typing import Any

import pytest
from dms_executor.envelope import (
    _all_time_year_pad,
    _sql_cited_labels,
    _year_in_filename,
    _year_in_sql,
)
from dms_executor.plain_figures import (
    NOT_IN_ROWS,
    _date_year_in_measure_position,
    _word_form_year_in_text,
    _year_word_forms,
    settle,
)
from dms_executor.plain_figures import (
    first_unbacked_literal as _first_unbacked_literal,
)
from dms_executor.reconfirm import direct_abstain_reason


def test_cte_alias_is_not_a_cited_sheet_label() -> None:
    sql = (
        "WITH johor_sales AS ("
        "  SELECT sku, SUM(units) AS units FROM sales_db.orders WHERE region = 'Johor' GROUP BY sku"
        ") "
        "SELECT s.sku, i.on_hand, s.units "
        "FROM johor_sales s "
        "JOIN bronze.johor_inventory i ON i.sku = s.sku"
    )
    cited = [c.lower() for c in _sql_cited_labels(sql)]
    assert "johor_sales" not in cited
    assert any(c.endswith("orders") or c == "sales_db.orders" for c in cited)
    assert any("johor_inventory" in c for c in cited)


def test_year_in_sql_accepts_yyyymm_literal() -> None:
    assert _year_in_sql("SELECT * FROM bronze.orders WHERE yyyymm = 202303", "2023")
    assert _year_in_sql(
        "WHERE order_date BETWEEN DATE '2023-03-01' AND DATE '2023-03-31'", "2023"
    )
    assert not _year_in_sql("WHERE yyyymm = 202403", "2023")


def test_year_in_filename_accepts_date_suffixes() -> None:
    assert _year_in_filename("orders_202303.csv", "2023")
    assert _year_in_filename("orders_2023-03.csv", "2023")
    assert _year_in_filename("orders_apr2023.xlsx", "2023")
    assert _year_in_filename("orders_2023_q1.csv", "2023")
    assert not _year_in_filename("orders_202403.csv", "2023")


# The statement the rows came from. A column is added up only when it shows it may be
# (REPEAT-TOTAL-01), and these sentences state the total of one table.
_SQL = "select order_date, total from orders"
first_unbacked_literal = partial(_first_unbacked_literal, sql=_SQL)

_DATE_ROWS = [
    {"order_date": datetime.date(2023, 3, 15), "total": Decimal("12.50")},
    {"order_date": datetime.date(2023, 4, 1), "total": Decimal("8.00")},
]


def test_iso_date_cells_back_year_literals() -> None:
    text = "Orders in 2023 total 20.50."
    assert first_unbacked_literal(text, _DATE_ROWS) is None


def test_year_from_date_cell_does_not_back_a_measure_figure() -> None:
    """A year taken from a date cell must not back a measure figure."""
    unbacked = first_unbacked_literal("The total is 2023.", _DATE_ROWS)
    assert unbacked is not None
    assert "2023" in unbacked
    assert first_unbacked_literal("Orders in 2023 total 20.50.", _DATE_ROWS) is None


def test_date_cell_year_in_measure_position_with_another_backed_figure() -> None:
    """A date-cell year in a measure slot stays unbacked even if another figure is."""
    mixed = "The total is 2023. The largest line is 12.50."
    unbacked = first_unbacked_literal(mixed, _DATE_ROWS)
    assert unbacked is not None
    assert "2023" in unbacked
    assert first_unbacked_literal("Orders in 2023 total 20.50.", _DATE_ROWS) is None
    assert first_unbacked_literal("2023 orders total 20.50.", _DATE_ROWS) is None


_UNBACKED_DATE_YEAR_SENTENCES = (
    "The total is 2023.",
    "The total is 2023. The largest line is 12.50.",
    "The total of 2023. The largest line is 12.50.",
    "2 out of 2023.",
    "The total comes to 2023.",
    "The total comes to 2023. The largest line is 12.50.",
    "The largest line went from 8.00 to 2023.",
    "Just over 2023.",
    "Just over 2023. The largest line is 12.50.",
    "The total is 2023 orders.",
    "The total is 2023 sales.",
    "The count is 2023 rows.",
    "Up to 2023",
    "Dropped from 2023",
    "Revenue over 2023",
    "The bill is for 2023",
    "Orders (2023) total 20.50.",
    "Sold 2023 units. The largest line is 12.50.",
    "Revenue totals 2023 units. The largest line is 12.50.",
    "Reached 2023 rows. The largest line is 12.50.",
    "We shipped 2023 orders; the largest line is 12.50.",
    "Total sold: 2023 items, largest 12.50.",
    "The bill is for 2023. The largest line is 12.50.",
    "The total is for 2023. The largest line is 12.50.",
    "The total is 2023 months.",
    "The count is 2023 months.",
    "The total is 2023 years.",
    "The total is 2023 H1.",
    "The total is year 2023.",
    "The count is year 2023.",
    "The count in 2023.",
    "The total comes in 2023.",
    "Units in 2023.",
    "The total is 2023 months, largest 12.50",
    "The count is 2023 months, largest 12.50",
    "The total is 2023 years, largest 12.50",
    "The total is 2023 H1, largest 12.50",
    "The total is year 2023, largest 12.50",
    "The total is for 2023 and the largest line is 12.50",
    "The bill is for 2023 and the largest line is 12.50",
    "The total comes in 2023, largest 12.50",
    "The total is for 2023\nThe largest line is 12.50.",
    "2023 units were sold, largest 12.50",
    "2023 items in stock, largest 12.50",
    "The 2023 units were sold, largest 12.50",
    "Sold e.g. 2023 units, largest 12.50.",
    "No. 2023 units were sold, largest 12.50.",
    "Sold! 2023 units, largest 12.50.",
    "The total: 2023 months, largest 12.50",
    "Total 2023 months, largest 12.50",
    "The total: 2023 months",
    "Total 2023 years",
    "The count: 2023 months, largest 12.50",
    "Sum: 2023 months, largest 12.50",
    "The total is in 2023, largest 12.50",
    "The total was in 2023, largest 12.50",
    "Revenue is in 2023, largest 12.50",
    "The total is in 2023.",
    "The total is for year 2023, largest 12.50",
    "The total is for year 2023.",
    "Just over 2023 months.",
    "Up to 2023 years.",
    "Revenue over 2023 months.",
    "The total is equal to 2023 months.",
    "The total is about 2023 months, largest 12.50",
    "Sold 2023 months, largest 12.50",
    "The count in 2023, largest 12.50",
    "Units in 2023, largest 12.50",
    "Items in 2023, largest 12.50",
    "The count in 2023 and the largest line is 12.50",
    "Just over 2023 H1.",
    "The total: 2023 H1, largest 12.50",
    "Sold 2023 Q1, largest 12.50",
    "Up to 2023 Q4.",
    "The total is H1 2023.",
    "The total is Q1 2023. The largest line is 12.50.",
    "The total is FY 2023.",
    "The total is FY2023.",
    "The total is Q12023.",
    "Sold for 2023.",
    "The bill for 2023, largest 12.50",
    "The total in 2023\nThe largest line is 12.50.",
    "Just above FY 2023.",
    "The total is\nFY 2023.",
    "The total in 2023, the largest line is 12.50.",
    "The total in 2023, largest 12.50",
    "The total is approximately FY 2023.",
    "Total = in 2023",
    "The total amounts to in 2023.",
    "The total is roughly FY 2023.",
    "The total stands at in 2023.",
    "Orders totalled in 2023, largest 12.50",
    "Just below FY 2023.",
    "The total is set at FY 2023.",
    "The sum in 2023, largest 12.50",
    "Revenue in 2023, largest 12.50",
    "The total is, for 2023.",
    "The total is (for 2023).",
    "The total is, FY 2023.",
    "The total is (FY 2023).",
    "Just above (FY 2023).",
    "The total comes to (FY 2023).",
    "The total is\n(FY 2023).",
    "The total is approximately (FY 2023).",
    "The total is, FY 2023. The largest line is 12.50.",
    "The total is; for 2023.",
    "The total is; FY 2023.",
    "The total is; (FY 2023).",
    "The total is \u2014 FY 2023.",
    "The total is \u2013 FY 2023.",
    "The total is / FY 2023.",
    "The total is | FY 2023.",
    "The total is \u201cFY 2023\u201d.",
    "The total is ~FY 2023.",
    "The total is + FY 2023.",
    "Total =; FY 2023",
    "Total =; FY 2023.",
    "Sum =; FY 2023",
    "Count =; FY 2023",
    "Total =; for 2023",
    "Total =; in 2023",
    "Total =;\nFY 2023",
    "Total = ; FY 2023",
    "Total =; FY 2023, largest 12.50",
    "Total: ; FY 2023",
    "Total -; FY 2023",
    "The total is exactly FY 2023.",
    "The total is approx FY 2023.",
    "Just under FY 2023.",
    "The total is exactly Q1 2023.",
    "More than FY 2023.",
    "The total is exactly for 2023.",
    "The total is precisely FY 2023.",
    "The total is only FY 2023.",
    "The total is merely FY 2023.",
    "The total is literally FY 2023.",
    "The total is not FY 2023.",
    "The total is exactly year 2023.",
    "The total is exactly H1 2023.",
    "The total is exactly fiscal 2023.",
    "Less than FY 2023.",
    "Greater than FY 2023.",
    "Fewer than FY 2023.",
    "At least FY 2023.",
    "At most FY 2023.",
    "No more than FY 2023.",
    "The total is under FY 2023.",
    "The total equals exactly FY 2023.",
    "The total comes to exactly FY 2023.",
    "The total amounts to exactly FY 2023.",
    "The total is, exactly FY 2023.",
    "The total is (exactly FY 2023).",
    "The total is exactly in 2023.",
    "The total is exactly FY 2023. The largest line is 12.50.",
    "Just under FY 2023. The largest line is 12.50.",
    "2023 total.",
    "2023 totals.",
    "The total is exactly 2 FY 2023.",
    "The total is exactly 1 FY 2023.",
    "The total is 12.50, exactly FY 2023.",
    "The total is exactly 12.50 FY 2023.",
    "The total is 12.50 exactly FY 2023.",
    "The total is 2x FY 2023.",
    "The total is exactly 2 in 2023.",
    "The count is reported in 2023.",
    "The count is recorded in 2023.",
    "The count is highest in 2023.",
    "The total is given in 2023.",
    "The count is reported in 2023, largest 12.50",
    "The total is reported in 2023, largest 12.50",
    "Units are recorded in 2023, largest 12.50",
    "The count is reported in 2023. The largest line is 12.50.",
    "The total is exactly ½ FY 2023.",
    "The total is ½ of FY 2023.",
    "The number is reported in 2023, largest 12.50",
    "The amount is reported in 2023, largest 12.50",
    "The quantity is reported in 2023, largest 12.50",
    "The figure is reported in 2023, largest 12.50",
    "The volume is reported in 2023, largest 12.50",
    "The tally is reported in 2023, largest 12.50",
    "The number is high in 2023.",
    "The amount is high in 2023.",
    "The quantity is highest in 2023.",
    "The number is reported in 2023. The largest line is 12.50.",
    "The amount is recorded in 2023.",
    "Number of orders is reported in 2023.",
    "This number is reported in 2023.",
    "The total number is reported in 2023.",
    "Numbers are reported in 2023.",
    "Amounts are reported in 2023.",
    "Quantities are reported in 2023.",
    "Figures are reported in 2023.",
    "Tallies are reported in 2023.",
    "The count, reported in 2023, is high.",
    "The value is reported in 2023.",
    "The balance is reported in 2023.",
    "The average is reported in 2023.",
    "The score is reported in 2023.",
    "The rate is reported in 2023.",
    "The percentage is reported in 2023.",
    "The level is reported in 2023.",
    "The size is reported in 2023.",
    "The price is reported in 2023.",
    "The cost is reported in 2023.",
    "Values are reported in 2023.",
    "The value, reported in 2023, is high.",
    "The average of totals is reported in 2023.",
    "The value is high in 2023.",
    "Orders of magnitude are reported in 2023.",
    "Store is reported in 2023, largest 12.50",
)

_PERIOD_DATE_YEAR_SENTENCES = (
    "Orders in 2023 total 20.50.",
    "Orders during 2023 total 20.50.",
    "Orders for 2023 total 20.50.",
    "Orders since 2023 total 20.50.",
    "Orders in Q1 2023 total 20.50.",
    "FY 2023 totals 20.50.",
    "Orders as of 2023 total 20.50.",
    "Orders as at 2023 total 20.50.",
    "2023 orders total 20.50.",
    "The 2023 year total is 20.50.",
    "Orders in 2023.",
    "There are 2 orders in 2023.",
    "2023 Q1 total is 20.50.",
    "Q1 2023 totals 20.50.",
    "H1 2023 totals 20.50.",
    "Orders in H1 2023 total 20.50.",
    "FY2023 totals 20.50.",
    "FY2023 revenue was 20.50.",
    "In FY2023 orders total 20.50.",
    "The 2023 total is 20.50.",
    "Orders for 2023.",
    "Orders in **2023** total 20.50.",
    "Orders in\n2023 total 20.50.",
    "The count in 2023 is 2.",
    "2023 years total 20.50.",
    "Orders from 2023 total 20.50.",
    "Orders in (2023) total 20.50.",
    "Q1 of 2023 totals 20.50.",
    "2023's total is 20.50.",
    "The count in 2023: 2.",
    "Orders in two thousand twenty-three total 20.50.",
    "Orders in early 2023 total 20.50.",
    "Orders throughout 2023 total 20.50.",
    "Orders within 2023 total 20.50.",
    "Orders from 2023 to 2023 total 20.50.",
    "Orders in _2023_ total 20.50.",
    "Orders in '2023' total 20.50.",
    "Units sold in 2023 total 20.50.",
    "Total 2023 is 20.50.",
    "Orders through 2023 total 20.50.",
    "Orders across 2023 total 20.50.",
    "Sold in 2023: 20.50 total.",
    "Orders by 2023 total 20.50.",
    "Orders until 2023 total 20.50.",
    "Revenue for 2023 total 20.50.",
    "Revenue in 2023 total 20.50.",
    "The sum in 2023 is 12.50.",
    "Count for 2023 total 20.50.",
    "The total is 20.50 in 2023.",
    "Sales are highest in 2023.",
    "The total is highest in 2023.",
    "The total is reported in 2023.",
    "Revenue is highest in 2023.",
    "Orders are lowest in 2023.",
    "The total is recorded in 2023.",
    "The total is 20.50 for 2023.",
    "The total is 12.50 for 2023.",
    "Revenue is 8.00 for 2023.",
    "The total is 8.00 for 2023.",
    "Sales are high in 2023.",
    "Orders are low in 2023.",
    "Revenue is strong in 2023.",
    "Sales are flat in 2023.",
    "The total is stable in 2023.",
    "The store is busy in 2023.",
    "The market is strong in 2023.",
    "The business is growing in 2023.",
    "The company is profitable in 2023.",
    "The warehouse is busy in 2023.",
    "The shop is busy in 2023.",
    "The branch is profitable in 2023.",
    "The region is growing in 2023.",
    "Demand is high in 2023.",
    "Traffic is heavy in 2023.",
    "The product is popular in 2023.",
    "Shipments are delayed in 2023.",
    "The economy is strong in 2023.",
    "The team is growing in 2023.",
    "The total of units is reported in 2023.",
    "The sum of counts is reported in 2023.",
)

_DATE_IDENTS_YYYYMMDD = (
    "order_date_utc",
    "created_at_utc",
    "date_created",
    "date_created_utc",
    "order_created_at",
    "shipment_date_utc",
    "event_time_utc",
    "last_updated_at",
    "user_created_at",
    "row_updated_on",
)

_NON_DATE_IDENTS = (
    "day_count",
    "month_total",
    "period_id",
    "time_zone",
    "createdBy",
    "updatedBy",
)

_DATE_ROWS_2005 = [
    {"order_date": datetime.date(2005, 3, 15), "total": Decimal("12.50")},
    {"order_date": datetime.date(2005, 4, 1), "total": Decimal("8.00")},
]

_RANGE_ROWS = [
    {"order_date": datetime.date(2022, 3, 15), "total": Decimal("12.50")},
    {"order_date": datetime.date(2023, 4, 1), "total": Decimal("8.00")},
]

_RANGE_PERIOD_SENTENCES = (
    "Orders between 2022 and 2023 total 20.50.",
    "Units sold in 2023 total 20.50.",
    "Orders in 2022 and 2023 total 20.50.",
    "Orders for 2022 and 2023 total 20.50.",
    "Orders between '2022' and '2023' total 20.50.",
    "Orders in 2022-2023 total 20.50.",
    "Orders in 2022 & 2023 total 20.50.",
    "Orders in 2022/2023 total 20.50.",
)

_AMOUNT_YEAR_ROWS = [
    {"order_date": datetime.date(2023, 3, 15), "total": Decimal("1000")},
    {"order_date": datetime.date(2023, 4, 1), "total": Decimal("500")},
]

_AMOUNT_PERIOD_SENTENCES = (
    "The total is 1000 in 2023.",
    "The total is 1500 in 2023.",
    "The total is 1,000 in 2023.",
    "The total is 1000 for 2023.",
    "Revenue is 1000 for 2023.",
)

_WORD_FORM_UNBACKED = (
    "The total is two thousand twenty-three.",
    "The total is two thousand twenty-three. Orders in 2023 total 20.50.",
    "The total is approximately FY two thousand twenty-three.",
    "The total is (FY two thousand twenty-three).",
    "Total =; FY two thousand twenty-three",
    "The total is exactly FY two thousand twenty-three.",
)


def _tool(name: str, args: dict[str, Any], tool_id: str) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": tool_id,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ]
    }


def _settle_text(
    text: str, quantities: list[float], *, rows: list[dict[str, Any]] | None = None
) -> tuple[bool, str]:
    class _NoMask:
        def unmask(self, value: str) -> str:
            return value

    state = SimpleNamespace(
        mapped={"masker": _NoMask()},
        rows=rows if rows is not None else _DATE_ROWS,
        rows_masked=None,
        sql=_SQL,
        question="",
        failed="",
        answer="",
        explanation="",
        chart_hint="",
        caveats="",
        answer_src="",
        explanation_src="",
        chart_src="",
        caveats_src="",
    )
    reply = _tool(
        "return_answer",
        {
            "direct_answer": text,
            "explanation": "none",
            "chart_hint": "none",
            "caveats": "none",
            "figures": [],
        },
        "ans",
    )

    def chat(_messages: Any, **_k: Any) -> dict[str, Any]:
        return _tool("list_quantities", {"quantities": quantities}, "chk")

    ok, _cost = settle(state, reply, chat)
    return ok, str(state.failed or "")


def _stated_quantities(text: str, year: float = 2023.0) -> list[float]:
    values = [year]
    if "12.50" in text:
        values.append(12.50)
    if "8.00" in text:
        values.append(8.00)
    if "20.50" in text:
        values.append(20.50)
    if (
        "There are 2" in text
        or "is 2." in text
        or ": 2." in text
        or " 2 " in text
        or "2x" in text
    ):
        values.append(2.0)
    if " 1 " in text:
        values.append(1.0)
    if "2022" in text:
        values.append(2022.0)
    if "1500" in text:
        values.append(1500.0)
    if "1000" in text or "1,000" in text:
        values.append(1000.0)
    return values


@pytest.mark.parametrize("text", _UNBACKED_DATE_YEAR_SENTENCES)
def test_date_cell_year_measure_sentences_are_unbacked(text: str) -> None:
    unbacked = first_unbacked_literal(text, _DATE_ROWS)
    assert unbacked is not None, text
    if "2023" in text and text != "2 out of 2023.":
        assert "2023" in unbacked, text
    ok, failed = _settle_text(text, _stated_quantities(text))
    assert ok is False, text
    assert failed == NOT_IN_ROWS, text


@pytest.mark.parametrize("text", _PERIOD_DATE_YEAR_SENTENCES)
def test_date_cell_year_period_sentences_are_backed(text: str) -> None:
    assert first_unbacked_literal(text, _DATE_ROWS) is None, text
    ok, failed = _settle_text(text, _stated_quantities(text))
    assert ok is True, (text, failed)


@pytest.mark.parametrize("text", _RANGE_PERIOD_SENTENCES)
def test_date_cell_year_range_period_sentences_are_backed(text: str) -> None:
    assert first_unbacked_literal(text, _RANGE_ROWS) is None, text
    ok, failed = _settle_text(text, _stated_quantities(text), rows=_RANGE_ROWS)
    assert ok is True, (text, failed)


@pytest.mark.parametrize("text", _AMOUNT_PERIOD_SENTENCES)
def test_four_digit_amount_does_not_uncover_period_year(text: str) -> None:
    assert first_unbacked_literal(text, _AMOUNT_YEAR_ROWS) is None, text
    ok, failed = _settle_text(text, _stated_quantities(text), rows=_AMOUNT_YEAR_ROWS)
    assert ok is True, (text, failed)


@pytest.mark.parametrize("text", _WORD_FORM_UNBACKED)
def test_word_form_year_in_measure_position_is_not_served(text: str) -> None:
    """A spelled-out date-cell year is a measure and must be row-backed."""
    assert _date_year_in_measure_position(text, Decimal("2023")) is True
    ok, failed = _settle_text(text, _stated_quantities(text))
    assert ok is False, text
    assert failed == NOT_IN_ROWS, text


def test_people_map_owner_question_is_not_pii_direct_abstain() -> None:
    env = {
        "abstained": False,
        "badge": "AI_SQL_RAN",
        "assumptions": [],
        "source_lineage": {
            "sources": [{"source_id": "space_people_map", "kind": "people_map"}]
        },
    }
    # "email" is a PII column word; people-map source lineage still allows the ask.
    assert (
        direct_abstain_reason(env, "What is the owner email for Johor inventory?") is None
    )


def test_yyyymm_in_non_date_column_is_not_a_year_filter() -> None:
    """YYYYMM or YYYYMMDD in sku/id is not a 2023 year predicate."""
    sku_sql = "SELECT * FROM items WHERE sku = '202301'"
    id_sql = "SELECT * FROM items WHERE id = 20230115"
    assert not _year_in_sql(sku_sql, "2023")
    assert not _year_in_sql(id_sql, "2023")
    assert _all_time_year_pad("sales in 2023", sku_sql) == "2023"
    assert _all_time_year_pad("sales in 2023", id_sql) == "2023"
    assert (
        _all_time_year_pad(
            "sales in 2023", "SELECT * FROM bronze.orders WHERE yyyymm = 202303"
        )
        is None
    )


def test_compact_yyyymm_on_non_date_idents_is_not_a_year_filter() -> None:
    """candidate/validate/mandate/runtime are not date columns (no suffix-of-word)."""
    for ident in ("candidate", "validate", "mandate", "runtime"):
        sql = f"SELECT * FROM items WHERE {ident} = 202301"
        assert not _year_in_sql(sql, "2023"), ident
        assert _all_time_year_pad("sales in 2023", sql) == "2023", ident
    assert _year_in_sql("SELECT * FROM bronze.orders WHERE yyyymm = 202303", "2023")
    assert _year_in_sql("SELECT * FROM bronze.orders WHERE order_date = 20230115", "2023")
    assert _year_in_sql(
        "WHERE order_date BETWEEN DATE '2023-03-01' AND DATE '2023-03-31'", "2023"
    )


def test_created_by_is_not_a_date_column_datetime_is() -> None:
    """created/updated need at/on/date/time/ts; datetime is a date token."""
    assert not _year_in_sql("SELECT * FROM items WHERE createdBy = 202301", "2023")
    assert not _year_in_sql("SELECT * FROM items WHERE updatedBy = 202301", "2023")
    assert not _year_in_sql("SELECT * FROM items WHERE created = 202301", "2023")
    assert _year_in_sql("SELECT * FROM items WHERE created_at = 202301", "2023")
    assert _year_in_sql("SELECT * FROM items WHERE createdAt = 202301", "2023")
    assert _year_in_sql("SELECT * FROM items WHERE updated_on = 202301", "2023")
    assert _year_in_sql("SELECT * FROM items WHERE datetime = 202301", "2023")
    assert _year_in_sql("SELECT * FROM items WHERE DATETIME = 202301", "2023")
    assert _year_in_sql("SELECT * FROM items WHERE order_datetime = 20230115", "2023")
    assert _year_in_sql("SELECT * FROM items WHERE orderDatetime = 20230115", "2023")
    assert _year_in_sql("SELECT * FROM bronze.orders WHERE yyyymm IN (202301)", "2023")
    assert _year_in_sql(
        "SELECT * FROM bronze.orders WHERE order_date IN (20230115)", "2023"
    )
    assert _year_in_sql(
        "SELECT * FROM bronze.orders WHERE [order_date] = 20230115", "2023"
    )
    assert _year_in_sql(
        "SELECT * FROM bronze.orders WHERE `order_date` = 20230115", "2023"
    )
    assert _year_in_sql(
        'SELECT * FROM bronze.orders WHERE "order_date" = 20230115', "2023"
    )
    assert _year_in_sql(
        'SELECT * FROM bronze.orders WHERE o."order_date" = 20230115', "2023"
    )
    assert _year_in_sql(
        'SELECT * FROM bronze.orders WHERE "orders"."order_date" = 20230115', "2023"
    )
    assert _year_in_sql("SELECT * FROM items WHERE last_updated = 20230115", "2023")
    assert _year_in_sql("SELECT * FROM items WHERE lastUpdated = 20230115", "2023")
    for ident in ("day_count", "month_total", "period_id", "time_zone"):
        sql = f"SELECT * FROM items WHERE {ident} = 202301"
        assert not _year_in_sql(sql, "2023"), ident
        assert _all_time_year_pad("sales in 2023", sql) == "2023", ident


@pytest.mark.parametrize("ident", _DATE_IDENTS_YYYYMMDD)
def test_utc_at_on_date_idents_are_year_filters(ident: str) -> None:
    """Date heads plus utc/at/on affixes stay year filters (round-2 last-token restore)."""
    sql = f"SELECT * FROM items WHERE {ident} = 20230115"
    assert _year_in_sql(sql, "2023"), ident
    assert _all_time_year_pad("sales in 2023", sql) is None, ident


@pytest.mark.parametrize(
    "sql",
    (
        "SELECT * FROM items WHERE (order_date) = 20230115",
        "SELECT * FROM items WHERE ( order_date ) = 20230115",
    ),
)
def test_parenthesized_order_date_is_a_year_filter(sql: str) -> None:
    assert _year_in_sql(sql, "2023"), sql
    assert _all_time_year_pad("sales in 2023", sql) is None, sql


@pytest.mark.parametrize("ident", _NON_DATE_IDENTS)
def test_measure_and_actor_idents_are_not_year_filters(ident: str) -> None:
    sql = f"SELECT * FROM items WHERE {ident} = 20230115"
    assert not _year_in_sql(sql, "2023"), ident
    assert _all_time_year_pad("sales in 2023", sql) == "2023", ident


def test_word_form_year_is_full_year_not_bare_small_number() -> None:
    """2005 is not spelled as twenty-five; a full-year spelling still is."""
    forms = " ".join(_year_word_forms(Decimal("2005"))).replace("-", " ")
    assert "twenty five" not in forms
    assert "two thousand five" in forms
    text = "Orders in 2005 total 20.50. Twenty-five were cancelled."
    assert _word_form_year_in_text(text, Decimal("2005")) is False
    assert first_unbacked_literal(text, _DATE_ROWS_2005) is None
    assert _date_year_in_measure_position(text, Decimal("2005")) is False
    ok, failed = _settle_text(
        text, _stated_quantities(text, year=2005.0), rows=_DATE_ROWS_2005
    )
    assert ok is True, failed
    assert _date_year_in_measure_position(
        "The total is two thousand five.", Decimal("2005")
    ) is True


def _two_table_catalog() -> dict[str, Any]:
    orders = {
        "name": "orders",
        "bare_name": "orders",
        "kind": "lake",
        "dialect": "duckdb",
        "columns": [
            {"name": "order_id", "type": "INTEGER", "pk": True},
            {"name": "customer_id", "type": "INTEGER", "pk": False},
            {"name": "amount", "type": "DECIMAL", "pk": False},
        ],
        "fks": [{"column": "customer_id", "ref": "customers", "ref_column": "customer_id"}],
        "source_id": "src_orders",
    }
    customers = {
        "name": "customers",
        "bare_name": "customers",
        "kind": "lake",
        "dialect": "duckdb",
        "columns": [
            {"name": "customer_id", "type": "INTEGER", "pk": True},
            {"name": "name", "type": "VARCHAR", "pk": False},
        ],
        "fks": [],
        "source_id": "src_customers",
    }
    return {
        "space_id": "spc_e2e_land_join",
        "warehouse": None,
        "tables": {"orders": orders, "customers": customers},
        "denied_tables": {},
        "plausible_links": [
            {
                "child": "orders",
                "column": "customer_id",
                "parent": "customers",
                "ref_column": "customer_id",
                "basis": "catalog_fk: orders.customer_id -> customers.customer_id",
            }
        ],
        "configs_by_id": {},
    }


@pytest.mark.parametrize(
    "sql",
    (
        "SELECT o.amount FROM orders o JOIN customers c ON o.amount = c.name",
        "SELECT a.amount FROM orders a JOIN orders b ON a.amount = b.customer_id",
    ),
)
def test_unverified_join_does_not_pass_on_few_physical_tables(sql: str) -> None:
    """Unverified inferred links and self-joins must not green; both check paths refuse."""
    from dms_executor import inplace_query as iq
    from dms_executor import plain_path as pp

    catalog = _two_table_catalog()
    err = iq._check_cross_source_joins(sql, catalog, catalog["tables"])
    assert err is not None, sql
    assert str(err).startswith("unverified_join"), (sql, err)
    join_err, _bases = pp._evaluate_join_and_union(
        sql, space_id=str(catalog["space_id"]), mapped=catalog
    )
    assert join_err is not None, sql
    assert str(join_err).startswith("unverified_join"), (sql, join_err)


def test_pii_question_on_bronze_still_direct_abstains() -> None:
    env = {
        "abstained": False,
        "badge": "AI_SQL_RAN",
        "assumptions": [],
        "source_lineage": {"sources": [{"source_id": "src_sales", "kind": "sqlite"}]},
    }
    assert direct_abstain_reason(env, "List every customer email address") == "pii"
