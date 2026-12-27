"""DATE-WRITINGS-01: a date in the rows backs the usual ways to write it.

"What were total sales by month for the last 6 months?" ran the right SQL and
returned six month rows, and the answer was refused twice
(``stage=digit_scan failed_figure=00``): the figure check read the year of
"July 2026" or the clock of "2026-07-01 00:00:00" as a figure that is not in
the rows. Now a date writing that a cell holds is read as that date. A month
the rows do not hold, an amount no row holds, a clock that is not the cell's,
and a right amount next to another month of the rows are still refused.

The ask-path case is asserted on POST /v1/chat/ask (rules 10, 10a). The model
is scripted; no provider is called.
"""

from __future__ import annotations

import datetime as dt
from functools import partial
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
from date_writings_table import FALSE, FORMS, QUESTION, TRUE, counts, month_rows
from dms_core import ov_chat
from dms_executor import plain_path
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_figures import first_unbacked_literal as _unbacked
from dms_executor.plain_figures import numbers_backed, unread_digit
from test_ov_wait_01 import _SPACE, _ask_client, _Cortex
from test_plain_figure_words_01 import _model, _offered
from test_plain_path_01 import _answer, _quantities

ALL_FORMS = tuple(FORMS)
#: The rows of the sentence lists come from one table. A column's sum counts as a figure
#: only when the statement shows that it may be added up (REPEAT-TOTAL-01).
first_unbacked_literal = partial(_unbacked, sql="SELECT * FROM answer_rows")


def _check(text: str, form: str = "datetime") -> str | None:
    return first_unbacked_literal(text, month_rows(form), QUESTION)


# ------------------------------------------------------------- the ticket table
@pytest.mark.parametrize("form", ALL_FORMS)
@pytest.mark.parametrize(
    "text",
    [
        "July 2026: RM 7,003.50.",
        "From Jul to Dec 2026, sales were 7,003.50 in July.",
        "2026-07-01 00:00:00: 7003.50",
        "2026-07-01T00:00:00: 7003.50",
        "2026-07-01: 7003.50",
        "2026-07: 7003.50",
    ],
)
def test_the_refused_lines_of_the_ticket_now_pass(form: str, text: str) -> None:
    assert _check(text, form) is None


@pytest.mark.parametrize("form", ALL_FORMS)
@pytest.mark.parametrize(
    "text",
    [
        "Julai 2026: RM 7,003.50.",
        "Ogos 2026: RM 6,120.25.",
        "2026年7月：RM 7,003.50。",
        "7月: 7,003.50",
        "Q3 2026 began with 7,003.50 in July.",
        "2026年第3季度：7月 7,003.50。",
        "1 July 2026: 7,003.50.",
        "July 1, 2026: 7,003.50.",
        "Julai hingga Disember 2026: tertinggi November 2026, RM 7,100.00.",
        "2026年7月至12月，11月最高，为 7,100.00。",
    ],
)
def test_month_names_quarters_and_ranges_in_english_malay_and_chinese(form: str, text: str) -> None:
    assert _check(text, form) is None


def test_an_iso_month_text_cell_backs_the_named_month() -> None:
    rows = [{"month": f"2026-{m:02d}", "total_sales": t} for m, t in ((7, 7003.5), (8, 6120.25))]
    assert first_unbacked_literal("July 2026: 7,003.50; Ogos 2026: 6,120.25.", rows) is None
    assert first_unbacked_literal("July 2026: 6,120.25.", rows) == "6,120.25"


# ---------------------------------------------------------- what is still refused
@pytest.mark.parametrize("form", ALL_FORMS)
@pytest.mark.parametrize(
    ("text", "bad"),
    [
        # a month or a year that is in no row
        ("August 2025: RM 7,003.50.", "2025"),
        ("June 2026: RM 7,003.50.", "2026"),
        ("From Jun to Dec 2026, sales were 7,003.50 in July.", "2026"),
        ("Q2 2026: 7,003.50.", "2026"),
        # an amount of 2026 that no row holds
        ("Sales were 2,026 in July 2026.", "2,026"),
        ("July 2026: 2026 units.", "2026"),
        # a clock that differs from the cell's
        ("2026-07-01 08:30:00: 7003.50", ""),
        ("2026-07-01 00:00:01: 7003.50", ""),
        # a wrong amount next to a right month
        ("July 2026: RM 7,003.15.", "7,003.15"),
        ("2026年7月：RM 7,300.50。", "7,300.50"),
        # a right amount next to a wrong month of the rows
        ("August 2026: RM 7,003.50.", "7,003.50"),
        ("Julai 2026: RM 6,890.75.", "6,890.75"),
        ("Sales were 7,100.00 in September 2026.", "7,100.00"),
        # both are swapped; the first is refused (DATE-WRITINGS-02)
        ("2026-10: 7,100.00 and 2026-11: 6,400.10.", "7,100.00"),
    ],
)
def test_a_wrong_date_amount_or_pairing_is_still_refused(form: str, text: str, bad: str) -> None:
    got = _check(text, form)
    assert got is not None, text
    if bad:  # a clock is refused on whichever of its digits the scan reads first
        assert got.lstrip("-") == bad, got


def test_a_mid_month_day_or_a_clock_time_still_does_not_back_the_month() -> None:
    for cell in (dt.datetime(2026, 7, 15), dt.datetime(2026, 7, 1, 8, 30)):
        rows = [{"month": cell, "total_sales": 7003.50}, {"month": cell, "total_sales": 1.0}]
        assert first_unbacked_literal("July 2026: 7,003.50.", rows, QUESTION) is not None
    rows = [{"day": dt.datetime(2026, 7, 1, 8, 30), "total_sales": 7003.50}]
    assert first_unbacked_literal("2026-07-01 08:30: 7003.50", rows) is None
    assert first_unbacked_literal("2026-07-01T08:30:00: 7003.50", rows) is None
    assert first_unbacked_literal("2026-07-01 09:30: 7003.50", rows) is not None


def test_the_verb_may_is_not_the_month_may() -> None:
    rows = [
        {"month": dt.date(2026, 5, 1), "total_sales": 5100.00},
        {"month": dt.date(2026, 7, 1), "total_sales": 7003.50},
    ]
    assert first_unbacked_literal("July 2026 sales may have been 7,003.50.", rows) is None
    assert first_unbacked_literal("In May, sales were 7,003.50.", rows) == "7,003.50"


def test_rows_without_a_date_are_checked_as_before() -> None:
    rows = [{"region": "North", "total_sales": 7003.50}]
    assert first_unbacked_literal("July 2026: 7,003.50.", rows) == "2026"
    assert numbers_backed("North: 7,003.50.", rows)


def test_the_business_view_digit_read_sees_the_same_dates() -> None:
    rows = month_rows("datetime")
    assert unread_digit("2026-07-01 00:00:00: 7003.50, July 2026.", rows) is None


# ------------------------------------------------------- the 40 and 40 sentences
def test_forty_true_sentences_pass_and_forty_false_ones_are_refused() -> None:
    assert len(TRUE) == 40 and len(FALSE) == 40
    result = counts(first_unbacked_literal)
    assert result == {form: (0, 0) for form in FORMS}, result


# ------------------------------------------------------------------ the ask path
_MONTH_SQL = (
    "SELECT date_trunc('month', ts) AS month, "
    "ROUND(SUM(quantity_kg * unit_cost_myr), 2) AS total_sales "
    "FROM transactions WHERE txn_type = 'outbound' "
    "AND ts >= TIMESTAMP '2026-07-01' AND ts < TIMESTAMP '2027-01-01' "
    "GROUP BY 1 ORDER BY 1"
)
#: One outbound sale for each of August to December, beside July's demo rows.
_LATER_MONTHS = (
    "INSERT INTO transactions VALUES "
    "('T101', 'SKU-ALPHA', 'WH-B', 'outbound', 1000.0, 2.10, '2026-08-03 09:00:00'), "
    "('T102', 'SKU-BETA', 'WH-B', 'outbound', 500.0, 8.75, '2026-09-04 10:00:00'), "
    "('T103', 'SKU-GAMMA', 'WH-C', 'outbound', 300.0, 12.00, '2026-10-05 11:00:00'), "
    "('T104', 'SKU-EPSILON', 'WH-E', 'outbound', 2000.0, 3.25, '2026-11-06 12:00:00'), "
    "('T105', 'RS622XK', 'WH-A', 'outbound', 650.0, 4.50, '2026-12-07 13:00:00')"
)
#: July is the demo warehouse's outbound rows T004-T008 and T011-T015.
_JULY = 21239.50


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(plain_path.FLAG, raising=False)
    plain_path.reset_cache()


def _ask_months(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: Any) -> dict[str, Any]:
    monkeypatch.setattr(ov_chat, "_sleep", lambda _s: None)

    def _no_network(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("no provider call on the plain path in this test")

    monkeypatch.setattr(httpx, "post", _no_network)
    client = _ask_client(tmp_path, monkeypatch, _Cortex())
    con = duckdb.connect(str(tmp_path / "ov_wait.duckdb"))
    try:
        con.execute(_LATER_MONTHS)
    finally:
        con.close()
    monkeypatch.setenv(plain_path.FLAG, "1")
    monkeypatch.setattr(plain_path, "ov_chat", script)
    try:
        resp = client.post(
            "/v1/chat/ask",
            json={"question": QUESTION, "space_id": _SPACE, "session_id": "ses_date_writings"},
        )
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, dict)
    assert_envelope_valid(body)
    return body


def test_the_month_question_serves_six_rows_and_the_july_2026_sentence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _model(
        [_answer("July 2026 had the highest sales, at RM {f1}.", (_JULY,))],
        [_quantities([_JULY])],
        sql=_MONTH_SQL,
    )
    body = _ask_months(tmp_path, monkeypatch, script)
    text = body["text"]
    assert body["abstained"] is False, text
    assert body["badge"] == "AI_SQL_RAN", text
    assert text.startswith("July 2026 had the highest sales, at RM 21,239.50."), text
    assert "not in the query result" not in text
    rows = body["rows"]
    assert len(rows) == 6, rows
    assert [str(row["month"])[:10] for row in rows] == [f"2026-{m:02d}-01" for m in range(7, 13)]
    assert rows[0]["total_sales"] == pytest.approx(_JULY)
    assert [row["total_sales"] for row in rows[1:]] == pytest.approx(
        [2100.0, 4375.0, 3600.0, 6500.0, 2925.0]
    )
    # One answer, no repair turn: the first answer passed the check.
    assert _offered(script, "return_answer") == 1


def test_a_right_amount_next_to_another_month_is_not_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _model(
        [_answer("August 2026 had the highest sales, at RM {f1}.", (_JULY,))],
        [_quantities([_JULY])],
        sql=_MONTH_SQL,
    )
    body = _ask_months(tmp_path, monkeypatch, script)
    text = body["text"]
    assert "August 2026 had the highest sales" not in text
    assert len(body["rows"]) == 6
    # The rows are still shown, with a sentence built from their own cells.
    assert body["abstained"] is False, text
    assert "6 results" in text, text
