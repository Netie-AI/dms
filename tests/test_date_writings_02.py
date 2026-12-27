"""DATE-WRITINGS-02: an amount is judged against a date only when it is plainly that date's.

The review of #1141 found that "a figure next to the wrong date is refused" also
refused ordinary true sentences ("August was 187,320.10, down from 201,075.41 the
month before"), that "In July, 2026 units were sold" passed with an invented 2,026,
that 1 July's figure passed as July's when the rows are days, that a shifted list
on one line passed, and that the check was slow on many rows.

Every sentence of the review's lists is checked here over the four forms of a date
cell, and so are 40 sentences of our own about customers, stock and late orders,
written before the rule changed (``date_pairing_table.py``). A sentence that the
rule still gets wrong is marked ``xfail(strict=True)`` with its reason, so it shows
in every run and a change that fixes it is noticed.

The ask-path cases are asserted on POST /v1/chat/ask (rules 10, 10a). The model is
scripted; no provider is called.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from date_pairing_bench import answer, order_rows
from date_pairing_table import FORMS, OWN, QUESTIONS, REVIEW, Case, refused_forms, rows
from dms_executor import plain_figures as pf
from dms_executor import plain_path
from dms_executor.plain_figures import first_unbacked_literal
from test_date_writings_01 import _JULY, _MONTH_SQL, _ask_months
from test_plain_figure_words_01 import _model, _offered
from test_plain_path_01 import _answer, _quantities

#: Sentences the rule still gets wrong, and why. Each is in the PR body too.
EXCEPTIONS = {
    "In July 2026 units were sold.": (
        "with a plain space 'July 2026' is how the month is written; telling 'July 2026 "
        "units' from 'July 2026 sales' would need a list of counted words. Only a count "
        "equal to a year of the rows can pass this way."
    ),
    "Orders:\nJuly 2026\nAugust 2026": (
        "two months of the rows, each alone on its line, and no figure: nothing in it "
        "is a figure to refuse."
    ),
    "We opened 1 new branch in July 2026.": (
        "1 is accepted as a count (each month is in the rows once), as on main for "
        "'We opened 1 new branch.'; main refused it only for its year."
    ),
    "Delima Mart's last order was in October 2026, the oldest of the five.": (
        "one mid-month day (14 October) does not vouch for its month (MONTH-CELL-01), "
        "and the year reader refuses 'October 2026' as on main and live."
    ),
    "In 2026, 2026 orders were placed by the five customers.": (
        "bare years, not a date writing: the year reader reads both as the period, as "
        "on main and live."
    ),
    "September 2026: SKU-ALPHA 1,315, SKU-BETA 905.": (
        "another number stands between the date and 905, so 905 is not judged "
        "(ticket point 1); the branch before this repair refused it."
    ),
    "Four orders were late in November 2026.": (
        "the question names 2026, and a year the person wrote is theirs to name, as "
        "on main and live."
    ),
}


def _param(cases: tuple[Case, ...]) -> list[Any]:
    out = []
    for case in cases:
        marks = []
        if case.text in EXCEPTIONS:
            marks.append(pytest.mark.xfail(strict=True, reason=EXCEPTIONS[case.text]))
        kind = "true" if case.true else "false"
        out.append(pytest.param(case, id=f"{kind}:{case.table}:{case.text[:60]}", marks=marks))
    return out


def _assert_right(case: Case) -> None:
    hits = dict(zip(FORMS, refused_forms(first_unbacked_literal, case)))
    if case.true:
        assert not any(hits.values()), f"true sentence refused in {hits}: {case.text}"
    else:
        assert all(hits.values()), f"false sentence shown in {hits}: {case.text}"


# ------------------------------------------------------------- the review's lists
@pytest.mark.parametrize("case", _param(REVIEW))
def test_every_sentence_of_the_review(case: Case) -> None:
    _assert_right(case)


# --------------------------------------------------------------- our own 40
def test_our_own_sentences_are_twenty_and_twenty() -> None:
    assert sum(c.true for c in OWN) == 20 and sum(not c.true for c in OWN) == 20
    assert {c.table for c in OWN} == {"customers", "stock", "late"}


@pytest.mark.parametrize("case", _param(OWN))
def test_our_own_sentences(case: Case) -> None:
    _assert_right(case)


# ------------------------------------------------------ the findings, one by one
def _first(text: str, table: str = "months", form: str = "datetime") -> str | None:
    return first_unbacked_literal(text, rows(table, form), QUESTIONS[table])


def test_a_suffixed_amount_not_in_the_rows_is_refused() -> None:
    assert _first("July 2026 sales were about RM 250k.") == "250k"


def test_a_suffixed_amount_the_rows_hold_is_backed() -> None:
    held = [{"month": "2026-07-01", "total_sales": 250_000}]
    assert (
        first_unbacked_literal(
            "July 2026 sales were about RM 250k.",
            held,
            "What were July 2026 sales?",
        )
        is None
    )


def test_a_1_2m_suffixed_amount_the_rows_hold_is_backed() -> None:
    held = [{"month": "2026-07-01", "total_sales": 1_200_000}]
    assert first_unbacked_literal("Sales were 1.2m.", held, "What were sales?") is None


def test_uppercase_k_after_currency_is_an_amount() -> None:
    held = [{"month": "2026-07-01", "total_sales": 250_000}]
    assert (
        first_unbacked_literal(
            "July 2026 sales were about RM 250K.",
            held,
            "What were July 2026 sales?",
        )
        is None
    )


def test_uppercase_k_after_currency_without_the_amount_is_refused() -> None:
    assert _first("July 2026 sales were about RM 250K.") == "250K"


@pytest.mark.parametrize(
    "text",
    [
        "We finished 3rd with 7 sales.",
        "Growth was 10x at 7.",
        "The bag is 5kg; sales were 7.",
        "Open 24h; sales were 7.",
        "The 4K pack sold 7.",
    ],
)
def test_letter_suffixes_that_are_not_amounts_are_ignored(text: str) -> None:
    held = [{"n": 7}]
    assert first_unbacked_literal(text, held, "What were sales?") is None


def test_a_suffixed_token_in_the_question_is_backed() -> None:
    held = [{"n": 7}]
    assert first_unbacked_literal("Sales were 250k, and 7.", held, "What about 250k?") is None


def test_a_suffixed_token_in_a_row_is_backed() -> None:
    held = [{"sku": "250k", "n": 7}]
    assert first_unbacked_literal("SKU 250k sold 7.", held, "What sold?") is None


def test_sku_hyphen_suffixed_in_the_question_does_not_back_an_amount() -> None:
    held = [{"n": 7}]
    assert first_unbacked_literal("Sales were 250k.", held, "What about SKU-250k?") == "250k"


def test_sku_hyphen_suffixed_in_a_cell_does_not_back_an_amount() -> None:
    held = [{"sku": "SKU-250k", "n": 7}]
    assert first_unbacked_literal("Sales were 250k.", held, "What sold?") == "250k"


@pytest.mark.parametrize("text", ["SKU-250k sold 7.", "SKU/250k sold 7."])
def test_sku_glued_suffixed_in_the_answer_is_not_an_amount(text: str) -> None:
    held = [{"n": 7}]
    assert first_unbacked_literal(text, held, "What sold?") is None


@pytest.mark.parametrize("text", ["Sales were 100k-200k.", "Sales were 100k/200k."])
def test_range_end_suffixed_amount_is_refused_when_missing(text: str) -> None:
    held = [{"n": 100_000}]
    assert first_unbacked_literal(text, held, "What were sales?") == "200k"


def test_a_leading_minus_suffixed_amount_is_read() -> None:
    held = [{"n": 7}]
    assert first_unbacked_literal("Sales were -250k.", held, "What were sales?") == "-250k"


def test_unbacked_eur_and_gbp_uppercase_suffixes_are_refused() -> None:
    held = [{"n": 7}]
    assert first_unbacked_literal("Sales were EUR250K.", held, "What were sales?") == "250K"
    assert first_unbacked_literal("Sales were GBP 1.2M.", held, "What were sales?") == "1.2M"


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    "text",
    [
        "In July, 2026 units were sold.",
        "July. 2026 orders were placed.",
        "In Aug, 2026 customers bought from us.",
        "July 1, 2026 orders.",
    ],
)
def test_a_year_after_a_comma_or_stop_that_counts_a_word_is_a_figure(text: str, form: str) -> None:
    assert _first(text, form=form) == "2026"


def test_a_month_name_without_a_digit_is_not_blanked() -> None:
    dated, _mentions = pf._blank_backed_dates("In July, sales rose.", rows("months", "date"))
    assert dated == "In July, sales rose."
    assert _first("In July, 2026 units were sold.") == "2026"


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    "text",
    [
        "July 2026 sales were 1,262.75.",
        "2026-07 sales were 1,262.75.",
        "Q3 2026 sales were 1,262.75.",
        "Jul 2026: 1,262.75.",
        "Julai 2026: RM 1,262.75.",
        "2026年7月的销售额为 1,262.75。",
        "Sales for the whole of July 2026 came to 1,262.75.",
    ],
)
def test_one_day_is_not_the_month_when_the_rows_are_days(text: str, form: str) -> None:
    assert _first(text, "daily", form) == "1,262.75"


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    "text",
    [
        "1 July 2026: 1,262.75.",
        "July 2026 sales were 48,445.25.",
        "In July 2026 the highest single day brought in 2,125.25.",
        "2026-07-31 brought in 2,125.25.",
    ],
)
def test_a_day_and_the_month_total_still_stand_over_daily_rows(text: str, form: str) -> None:
    assert _first(text, "daily", form) is None


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    ("text", "bad"),
    [
        ("July 2026: 187,320.10, August 2026: 187,320.10.", "187,320.10"),
        ("2026年7月为 187,320.10，8月为 187,320.10。", "187,320.10"),
        ("Jul and Aug 2026 had 187,320.10 and 201,075.41.", "187,320.10"),
    ],
)
def test_a_shifted_list_on_one_line_is_refused_at_its_first_figure(
    text: str, bad: str, form: str
) -> None:
    # The refused figure is the one beside July, which is August's.
    assert _first(text, form=form) == bad


@pytest.mark.parametrize("form", FORMS)
def test_a_table_with_months_in_its_header_reads_each_column(form: str) -> None:
    good = "| Month | Jul 2026 | Aug 2026 |\n|---|---|---|\n| Sales | 201,075.41 | 187,320.10 |"
    bad = "| Month | Aug 2026 | Jul 2026 |\n|---|---|---|\n| Sales | 201,075.41 | 187,320.10 |"
    assert _first(good, form=form) is None
    assert _first(bad, form=form) == "201,075.41"


#: Written after the rule changed, to keep point 3 to rows that are days. Not
#: counted with the 40 of our own.
@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    ("text", "bad"),
    [
        ("In December 2026, SO-1057 was 12 days late.", None),
        ("In December 2026 the longest delay was 12 days.", None),
        ("December 2026: 12 days late.", None),
        ("In December 2026, SO-1063 was 12 days late.", "12"),
    ],
)
def test_over_order_rows_an_amount_in_the_month_is_an_order_of_that_month(
    text: str, bad: str | None, form: str
) -> None:
    assert _first(text, "late", form) == bad


def test_over_days_by_region_one_day_of_a_region_is_not_its_month() -> None:
    import datetime as dt

    table = [
        {"day": dt.date(2026, 7, d), "region": region, "sales": 1000 + 10 * d + bump}
        for d in range(1, 32)
        for region, bump in (("North", 5), ("South", 0))
    ]
    asked = "What were sales by day and region in July 2026?"
    assert first_unbacked_literal("In July 2026, North sold 1,015.", table, asked) == "1,015"
    assert first_unbacked_literal("On 1 July 2026, North sold 1,015.", table, asked) is None


# ------------------------------------------------------------------------ speed
def test_cells_not_in_the_answer_build_no_pattern(monkeypatch: pytest.MonkeyPatch) -> None:
    """500 order codes in the rows, two in the answer: only those two get a pattern."""
    table = order_rows(500)
    text = answer(table, 2)
    compiled: list[str] = []
    real = re.compile

    def counting(pattern: Any, flags: int = 0) -> Any:
        if isinstance(pattern, str) and "SO\\-" in pattern:
            compiled.append(pattern)
        return real(pattern, flags)

    monkeypatch.setattr(pf.re, "compile", counting)
    assert first_unbacked_literal(text, table, "Which orders came in?") is None
    named = {row["order_id"] for row in table if row["order_id"] in text}
    assert len(named) == 2
    assert compiled, "the codes in the answer are still read as cells"
    assert all(any(re.escape(code) in p for code in named) for p in compiled), compiled


# ------------------------------------------------------------------- the ask path
@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(plain_path.FLAG, raising=False)
    plain_path.reset_cache()


def test_a_true_comparison_with_the_month_before_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _model(
        [_answer("August 2026 was RM {f1}, down from RM {f2} the month before.", (2100.0, _JULY))],
        [_quantities([2100.0, _JULY])],
        sql=_MONTH_SQL,
    )
    body = _ask_months(tmp_path, monkeypatch, script)
    text = body["text"]
    assert body["abstained"] is False, text
    assert body["badge"] == "AI_SQL_RAN", text
    assert text.startswith("August 2026 was RM 2,100.00, down from RM 21,239.50 the month"), text
    assert "not in the query result" not in text
    assert len(body["rows"]) == 6
    assert body["rows"][0]["total_sales"] == pytest.approx(_JULY)
    assert body["rows"][1]["total_sales"] == pytest.approx(2100.0)
    assert _offered(script, "return_answer") == 1


def test_a_shifted_list_is_not_served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = _model(
        [_answer("July 2026: RM {f1}, August 2026: RM {f2}.", (2100.0, 2100.0))],
        [_quantities([2100.0, 2100.0])],
        sql=_MONTH_SQL,
    )
    body = _ask_months(tmp_path, monkeypatch, script)
    text = body["text"]
    assert "July 2026: RM 2,100.00" not in text, text
    assert len(body["rows"]) == 6
    # The rows are still shown, with a sentence built from their own cells.
    assert body["abstained"] is False, text
    assert "6 results" in text, text
