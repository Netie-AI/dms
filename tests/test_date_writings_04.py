"""DATE-WRITINGS-04: a figure after a cut-off date, and a month word that is a length.

1. After "as of", "as at", "setakat", 截至 or 截止 a date is a cut-off: the amount is
   no longer judged against that date's row, but it must not stand only in rows
   after the date. "As of November 2026, sales were A" with December's A is wrong
   for certain. "until" and "sehingga" count only when they open the sentence:
   "Sales held up until October 2026, then fell to A" turns at October. Rows that
   are things with a code or a name of their own (orders, customers) are left
   out: an open order can be due after the date.
2. A month or day word after a count ("three-month", "3-month", "tiga bulan")
   is a length, and names no single row of a period.

Every sentence of the last look's lists (``date_cutoff_table.py``) is checked over
the four forms of a date cell. A false sentence the rule does not reach is marked
``xfail(strict=True)`` with its reason, so a change that reaches it is noticed.

One case of point 1 runs through POST /v1/chat/ask with a scripted model (rules 10,
10a); no provider is called. Invented figures only.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest
from date_cutoff_table import COST, LAST, MORE, QUESTIONS, Case, refused_forms, rows
from date_recheck_table import FORMS
from dms_executor import plain_path
from dms_executor.plain_figures import (
    _ONE_ROW_WORD,
    _names_one_row,
    _rows_not_after,
    first_unbacked_literal,
)
from test_date_writings_01 import _MONTH_SQL, _ask_months
from test_plain_figure_words_01 import _model, _offered
from test_plain_path_01 import _answer, _quantities

_BEST_IS_NOT_CHECKED = (
    "a word that names one row ('best day', 'bulan terbaik') lets any row of the period "
    "stand; whether that row is the best or the worst is not checked (a middle day "
    "called the best). Not in this ticket."
)
#: False sentences the rule does not reach, and why. Each is in the PR body too.
KNOWN = {
    # ---- last
    "In September 2026, 9 orders were late, but October 2026 had only 9.": (
        "9 is September's own month number, a figure of September's date cell, so the "
        "first 9 is backed by September's row. Shown on the base too."
    ),
    "After August 2026 slipped, September 2026 came to RM 187,965.35.": (
        "two dates with no amount between them judge the amount against both rows "
        "(DATE-WRITINGS-03); August's figure is one of them."
    ),
    "December 2026 closed at RM 2,975.60 on the last day of trading for the whole month.": (
        "'the last day' names one row, and 2,975.60 is the last day's row; that the "
        "sentence gives it to the whole month is not read."
    ),
    "The best day in December 2026 brought in RM 4,310.20.": _BEST_IS_NOT_CHECKED,
    "Bulan terbaik bagi Q4 2026 ialah RM 149,030.60.": _BEST_IS_NOT_CHECKED,
    "As of 27 November 2026, Harborline Foods had bought RM 96,420.55.": (
        "the rows are customers, things with a name of their own: they are left out of "
        "the cut-off rule, as an open order can be due after the date."
    ),
    # ---- cost
    "Hari terbaik pada Disember 2026 ialah RM 2,975.60.": _BEST_IS_NOT_CHECKED,
    "Hari terbaik pada Disember ialah RM 2,975.60.": _BEST_IS_NOT_CHECKED,
    "Hari terbaik pada Julai 2026 ialah RM 1,000.25.": _BEST_IS_NOT_CHECKED,
    "The best day in December brought in RM 9,120.40.": _BEST_IS_NOT_CHECKED,
    "The best day in July 2026 brought in RM 1,262.75.": _BEST_IS_NOT_CHECKED,
}


def _param(cases: tuple[Case, ...]) -> list[Any]:
    out = []
    for case in cases:
        marks = []
        if case.text in KNOWN:
            marks.append(pytest.mark.xfail(strict=True, reason=KNOWN[case.text]))
        kind = "true" if case.true else "false"
        out.append(pytest.param(case, id=f"{kind}:{case.group}:{case.text[:60]}", marks=marks))
    return out


def _assert_right(case: Case) -> None:
    hits = dict(zip(FORMS, refused_forms(first_unbacked_literal, case)))
    if case.true:
        assert not any(hits.values()), f"true sentence refused in {hits}: {case.text}"
    else:
        assert all(hits.values()), f"false sentence shown in {hits}: {case.text}"


def _first(text: str, table: str, form: str) -> str | None:
    return first_unbacked_literal(text, rows(table, form), QUESTIONS[table])


def test_the_lists_are_whole() -> None:
    assert (sum(c.true for c in LAST), len(LAST)) == (21, 43)
    assert (sum(c.true for c in COST), len(COST)) == (19, 28)
    assert (sum(c.true for c in MORE), len(MORE)) == (7, 10)


def test_every_known_one_is_a_false_sentence_of_the_lists() -> None:
    false = {c.text for c in (*LAST, *COST, *MORE) if not c.true}
    assert set(KNOWN) <= false, set(KNOWN) - false


@pytest.mark.parametrize("case", _param(LAST))
def test_the_last_look_sentences(case: Case) -> None:
    _assert_right(case)


@pytest.mark.parametrize("case", _param(COST))
def test_what_the_rules_cost(case: Case) -> None:
    _assert_right(case)


@pytest.mark.parametrize("case", _param(MORE))
def test_more_cut_off_sentences(case: Case) -> None:
    _assert_right(case)


# ------------------------------------------------------------ 1. the cut-off date
@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    ("text", "table", "bad"),
    [
        ("As of November 2026, sales were RM 149,030.60.", "months", "149,030.60"),
        ("As at September 2026, sales were RM 203,002.47.", "months", "203,002.47"),
        ("截止2026年9月，销售额为 RM 203,002.47。", "months", "203,002.47"),
        ("Setakat Ogos 2026, jualan ialah RM 176,310.20.", "months", "176,310.20"),
        ("Until Q2 2026, the best quarter was RM 565,716.45.", "quarters", "565,716.45"),
        ("It was steady. Until October 2026, sales were RM 165,118.75.", "months", "165,118.75"),
        # stays shown: a row on or before the date, a turn at "until", open orders
        ("As of December 2026, the best month is RM 203,002.47.", "months", None),
        ("Sales held up until October 2026, then fell to RM 165,118.75.", "months", None),
        ("As of 28 December 2026, SO-812 is still open at RM 8,250.40.", "open_orders", None),
    ],
)
def test_an_amount_after_a_cut_off_date_must_be_of_a_row_not_after_it(
    text: str, table: str, bad: str | None, form: str
) -> None:
    assert _first(text, table, form) == bad


def test_the_rows_not_after_a_cut_off() -> None:
    months = rows("months", "date")  # July to December 2026
    assert _rows_not_after(("m", 2026, 9), months) == frozenset({0, 1, 2})
    assert _rows_not_after(("q", 2026, 3), months) == frozenset({0, 1, 2})
    assert _rows_not_after(("n", 8), months) == frozenset({0, 1})
    assert _rows_not_after(("d", dt.date(2026, 10, 1)), months) == frozenset({0, 1, 2, 3})
    assert _rows_not_after(None, months) is None
    # A month named alone over two years: cannot tell which one.
    assert _rows_not_after(("n", 10), rows("quarters", "date")) is None
    # A row with no date cell is kept.
    assert _rows_not_after(("m", 2026, 7), [*months, {"total_sales": 1.0}]) == frozenset({0, 6})


# ---------------------------------------------- 2. a month word after a count
@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    ("text", "bad"),
    [
        ("Over the three-month period, Q4 2026 brought in RM 203,002.47.", "203,002.47"),
        # the 3 is no row's figure: the digit scan refuses it first
        ("Over the 3-month period, Q4 2026 brought in RM 203,002.47.", "3"),
        ("Dalam tempoh tiga bulan, Q4 2026 mencatat RM 203,002.47.", "203,002.47"),
        ("2026年Q4三个月里，销售额为 RM 203,002.47。", "203,002.47"),
        # one row named: stays shown
        ("The best month of Q4 2026 brought in RM 203,002.47.", None),
        ("Bulan terbaik bagi Q4 2026 ialah RM 203,002.47.", None),
        ("Over the three-month period, the best month of Q4 2026 was RM 203,002.47.", None),
    ],
)
def test_a_month_word_after_a_count_names_no_row(text: str, bad: str | None, form: str) -> None:
    assert _first(text, "months", form) == bad


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("Over the 3-month period", False),
        ("Over the 3 month period", False),
        ("over a one-month stretch", False),
        ("dalam tempoh dua belas bulan", False),
        ("过去十一个月", False),
        ("The best month", True),
        ("The 3rd month", True),
        ("最好的一个月", True),
        ("Over the three-month period, the best month", True),
    ],
)
def test_a_count_before_the_month_word(text: str, names: bool) -> None:
    word = _ONE_ROW_WORD["month"]
    assert _names_one_row(word, text, 0, len(text)) is names


@pytest.mark.parametrize("form", FORMS)
def test_the_best_day_stays_shown(form: str) -> None:
    assert _first("The best day in December brought in RM 14,210.95.", "days", form) is None
    assert _first("2026年12月单日最高为 RM 14,210.95。", "days", form) is None
    bad = "Over a 7-day week in December 2026 we sold RM 14,210.95."
    assert _first(bad, "days", form) == "14,210.95"


# ------------------------------------------------------------------- the ask path
@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(plain_path.FLAG, raising=False)
    plain_path.reset_cache()


def test_a_figure_after_the_cut_off_date_is_not_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 6,500.00 is November's; the sentence gives it to the months up to October.
    script = _model(
        [_answer("As of October 2026, sales were RM {f1}.", (6500.0,))],
        [_quantities([6500.0])],
        sql=_MONTH_SQL,
    )
    body = _ask_months(tmp_path, monkeypatch, script)
    text = body["text"]
    assert "As of October 2026, sales were RM" not in text, text
    assert body["abstained"] is False, text
    assert "6 results" in text, text
    rows_out = body["rows"]
    assert len(rows_out) == 6
    assert [str(row["month"])[:7] for row in rows_out] == [f"2026-{m:02d}" for m in range(7, 13)]
    assert rows_out[3]["total_sales"] == pytest.approx(3600.0)
    assert rows_out[4]["total_sales"] == pytest.approx(6500.0)


def test_a_figure_before_the_cut_off_date_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 2,100.00 is August's, the lowest month up to the cut-off.
    script = _model(
        [_answer("As of November 2026, the lowest month was RM {f1}.", (2100.0,))],
        [_quantities([2100.0])],
        sql=_MONTH_SQL,
    )
    body = _ask_months(tmp_path, monkeypatch, script)
    text = body["text"]
    assert body["abstained"] is False, text
    assert body["badge"] == "AI_SQL_RAN", text
    assert text.startswith("As of November 2026, the lowest month was RM 2100"), text
    assert "not in the query result" not in text
    rows_out = body["rows"]
    assert len(rows_out) == 6
    assert rows_out[1]["total_sales"] == pytest.approx(2100.0)
    assert _offered(script, "return_answer") == 1
