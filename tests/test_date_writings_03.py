"""DATE-WRITINGS-03: the recheck of #1141 found five faults in pairing a date with an amount.

1. A date that opens a sentence was lost: the date is blanked before the pairing,
   the sentence break took its first blank, and the sentence began one past it.
2. A date after the amount took it across a comma or a joining word, when a date
   stood before it: "In October 2026, sales reached A, while November 2026 ...".
3. The pairing read two Chinese sentences (。；！？) as one.
4. An amount was judged by a date after "as of" / "until", or by the second of two
   dates with no amount between them ("October 2026 overtook July 2026 with A").
   Two such dates now judge it against both their rows; "since" is still judged,
   because "has not ordered since D" names the row's own date.
5. Over rows that are days (or the months of a quarter), one row's figure was never
   allowed for the period, even when the sentence names one row ("the best day in
   December"). It is now, when the figure is one of the period's rows.

Every sentence of the recheck's lists is checked over the four forms of a date cell
(``date_recheck_table.py``). A sentence the rule still gets wrong is marked
``xfail(strict=True)`` with its reason, so a change that fixes it is noticed. The
group "second amount" (two figures of one row) is not repaired here: its wrong
results are marked known.

Two cases run through POST /v1/chat/ask with a scripted model (rules 10, 10a); no
provider is called. Invented figures only.
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any

import pytest
from date_pairing_table import rows as review_rows
from date_recheck_table import AIMED, FORMS, FROZEN, QUESTIONS, SECOND, Case, refused_forms, rows
from dms_executor import plain_path
from dms_executor.plain_figures import first_unbacked_literal
from test_date_writings_01 import _MONTH_SQL, _ask_months
from test_plain_figure_words_01 import _model, _offered
from test_plain_path_01 import _answer, _quantities

_TWO_IN_A_ROW = (
    "two figures of one row: another number stands between the date and this one, or "
    "the two figures are a list, so the second is not judged ('second amount', not in "
    "this ticket). Main refuses it only because it refuses the year."
)
#: Sentences the rule still gets wrong, and why. Each is in the PR body too.
EXCEPTIONS = {
    # ---- frozen: true, refused here and on main
    "Sales in November 2026 dropped 18.7% to RM 165,118.75, from RM 203,002.47 in October 2026.": (
        "18.7% is the change from October (rounded): no row backs it as a same-row "
        "percentage, as on main."
    ),
    "October 2026 brought in about RM 203 thousand.": (
        "'203 thousand' is read as 203, no row figure, as on main (see 'about RM 250k')."
    ),
    "In October 2026, sales rose by RM 26,692.27 to RM 203,002.47.": (
        "26,692.27 is a difference of two rows, not of one row, as on main."
    ),
    "| Month | Sales (RM) | Change |\n|:--|--:|--:|\n| Oct 2026 | 203,002.47 | +15.1% |\n"
    "| Nov 2026 | 165,118.75 | -18.7% |\n| Dec 2026 | 149,030.60 | -9.7% |": (
        "the changes between rows are no row's figure, as on main."
    ),
    "October 2026 had 427 orders worth RM 203,002.47, an average of RM 475.42 per order.": (
        "475.42 is a quotient of two cells, which no check derives, as on main."
    ),
    "Compared with the same quarter last year, Q4 2026 grew 3.8% to RM 517,151.82.": (
        "3.8% is a change between two rows, as on main."
    ),
    "Between 14 and 20 December 2026 we took 154 orders worth RM 61,643.30.": (
        "'14 and 20 December 2026': 14 is not read as a day, so it is a bare figure, as on main."
    ),
    "1. Harborline Foods: RM 96,420.55 (last order 2026-12-18)\n"
    "2. Kestrel Trading: RM 81,205.30 (last order 2026-11-27)": (
        "the list numbers 1. and 2. are read as figures; main refuses it the same way."
    ),
    "销售额从2026年7月的 RM 201,440.90 下降到2026年8月的 RM 187,965.35，环比下降 6.7%。": (
        "6.7% is a change between two rows, as on main."
    ),
    "2026年11月的销售额为 RM 165,118.75，比上个月少 RM 37,883.72。": (
        "37,883.72 is a difference of two rows, as on main."
    ),
    # ---- frozen: false, shown here, refused on main
    "October 2026: RM 203,002.47, USD 48,210.15.": _TWO_IN_A_ROW,
    "October 2026 had 427 orders worth RM 201,440.90.": _TWO_IN_A_ROW,
    "In November 2026 Penang rose to 3,390 while Klang dropped to 4,460.": _TWO_IN_A_ROW,
    "On 20 December 2026 we took 154 orders worth RM 61,643.30.": (
        "154 and 61,643.30 are the week's column totals: a total is no single row's "
        "figure and is not judged against one day ('the total of a week beside one day')."
    ),
    "Harborline Foods leads with RM 96,420.55 across 41 orders; its last order was on "
    "20 December 2026.": (
        "the wrong part is the date, not a figure: the pairing judges an amount by its "
        "date, never a date by the row the sentence names. Main refuses it only for "
        "its year."
    ),
    # ---- aimed: point 5, no word names one row
    "Q4 2026 started at RM 203,002.47.": (
        "the sentence names no single month of the quarter (no 'month'), so October's "
        "figure is not allowed for Q4; main shows it because it reads no quarter."
    ),
    # ---- aimed: "second amount", today's result kept
    "October 2026: 427 orders, RM 165,118.75; November 2026: 349 orders, RM 165,118.75.": (
        _TWO_IN_A_ROW
    ),
    "October 2026: Klang 5,240, Penang 3,390; November 2026: Klang 4,875, Penang 3,390.": (
        _TWO_IN_A_ROW
    ),
    "- October 2026: 427 orders, RM 165,118.75\n- November 2026: 349 orders, RM 203,002.47": (
        _TWO_IN_A_ROW
    ),
    "| Month | Orders | Sales |\n|---|---|---|\n| October 2026 | 427 | 165,118.75 |\n"
    "| November 2026 | 349 | 203,002.47 |": _TWO_IN_A_ROW,
    "| Month | Sales | Orders |\n|---|---|---|\n| October 2026 | 203,002.47 | 349 |\n"
    "| November 2026 | 165,118.75 | 427 |": _TWO_IN_A_ROW,
    "2026年10月：订单 427，销售额 165,118.75。": _TWO_IN_A_ROW,
    "| Month | RM | USD |\n|---|---|---|\n| Oct 2026 | 203,002.47 | 39,870.25 |\n"
    "| Nov 2026 | 165,118.75 | 49,120.80 |": _TWO_IN_A_ROW,
}


def _param(cases: tuple[Case, ...]) -> list[Any]:
    out = []
    for case in cases:
        marks = []
        if case.text in EXCEPTIONS:
            marks.append(pytest.mark.xfail(strict=True, reason=EXCEPTIONS[case.text]))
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


def test_every_exception_is_a_sentence_of_the_lists() -> None:
    texts = {c.text for c in (*FROZEN, *AIMED, *SECOND)}
    assert set(EXCEPTIONS) <= texts, set(EXCEPTIONS) - texts


def test_the_lists_are_whole() -> None:
    assert (sum(c.true for c in FROZEN), len(FROZEN)) == (35, 71)
    assert (sum(c.true for c in AIMED), len(AIMED)) == (38, 48)
    assert (sum(c.true for c in SECOND), len(SECOND)) == (3, 10)


@pytest.mark.parametrize("case", _param(FROZEN))
def test_the_71_frozen_sentences(case: Case) -> None:
    _assert_right(case)


@pytest.mark.parametrize("case", _param(AIMED))
def test_the_aimed_sentences(case: Case) -> None:
    _assert_right(case)


# ------------------------------------------------- 1. the date opens the sentence
@pytest.mark.parametrize("case", _param(SECOND))
def test_a_date_that_opens_the_second_sentence_is_read(case: Case) -> None:
    _assert_right(case)


# ------------------------------------------------------------ 2. the next clause
_NEXT_CLAUSE = [c for c in AIMED if c.group == "next clause" and c.true]
_AMOUNT = re.compile(r"\d{1,3}(?:,\d{3})+\.\d{2}")


def test_the_next_clause_group_has_eleven_true_sentences() -> None:
    assert len(_NEXT_CLAUSE) == 11


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("case", _NEXT_CLAUSE, ids=[c.text[:60] for c in _NEXT_CLAUSE])
def test_a_wrong_first_amount_before_the_next_clause_is_refused(case: Case, form: str) -> None:
    # September's figure stands in none of these sentences: as the first amount it
    # is the wrong month's.
    first = _AMOUNT.search(case.text)
    assert first is not None
    wrong = case.text[: first.start()] + "176,310.20" + case.text[first.end() :]
    assert _first(wrong, case.table, form) == "176,310.20"


# ------------------------------------------------------------ 3. Chinese stops
@pytest.mark.parametrize("form", FORMS)
def test_a_chinese_full_stop_ends_the_sentence_for_the_pairing(form: str) -> None:
    text = "2026年10月，销售额最高，为 RM 149,030.60。2026年12月最低，为 RM 149,030.60。"
    assert _first(text, "months", form) == "149,030.60"
    good = "2026年10月，销售额最高，为 RM 203,002.47。2026年12月最低，为 RM 149,030.60。"
    assert _first(good, "months", form) is None


# ------------------------------------------------------- 4. the nearer date
@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    "text",
    [
        # two dates, then an amount of neither
        "October 2026 overtook July 2026 with RM 149,030.60.",
        "November 2026 was down on October 2026, at RM 201,440.90.",
        # two dates of one row: the amount is still that row's
        "PO-2214 for Harborline Foods was due on 1 December 2026 and arrived on "
        "10 December 2026, 15 days late.",
        # "since" names the row's own date and is still judged
        "Lotus Mart has not ordered since 27 November 2026 and has bought RM 22,750.45.",
    ],
)
def test_two_dates_judge_the_amount_against_both_and_since_is_judged(text: str, form: str) -> None:
    table = "late" if "PO-" in text else "customers" if "Lotus" in text else "months"
    assert _first(text, table, form) is not None


# ------------------------------------------------------------- 5. the best day
def _two_months_of_days(cell: Any) -> list[dict[str, Any]]:
    return [
        {"order_date": cell(2026, m, d), "orders": n, "sales": v}
        for m, d, n, v in (
            (11, 27, 14, 5120.25),
            (11, 28, 19, 6305.80),
            (12, 1, 22, 7410.55),
            (12, 2, 31, 9840.10),
        )
    ]


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    ("text", "bad"),
    [
        ("The best day in December 2026 brought in RM 9,840.10.", None),
        ("Hari terbaik pada Disember 2026 ialah RM 9,840.10.", None),
        # A day of November is not the best day of December.
        ("The best day in December 2026 brought in RM 6,305.80.", "6,305.80"),
        # The rows are days: "month" names no row of December, and "days" is a count.
        ("December 2026 was our best month at RM 9,840.10.", "9,840.10"),
        ("December 2026 had busy days, at RM 9,840.10.", "9,840.10"),
    ],
)
def test_one_day_is_allowed_only_when_named_and_inside_the_month(
    text: str, bad: str | None, form: str
) -> None:
    table = _two_months_of_days(FORMS[form])
    assert first_unbacked_literal(text, table, QUESTIONS["days"]) == bad


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    ("text", "bad"),
    [
        ("The best month of Q4 2026 brought in RM 203,002.47.", None),
        ("The best month of Q4 2026 brought in RM 201,440.90.", "201,440.90"),
        # A day of the quarter would need "day" rows; the rows are months.
        ("The best day of Q4 2026 brought in RM 203,002.47.", "203,002.47"),
    ],
)
def test_the_month_of_a_quarter_must_be_one_of_its_rows(
    text: str, bad: str | None, form: str
) -> None:
    assert _first(text, "months", form) == bad


@pytest.mark.parametrize("form", ("datetime", "date", "text, blank", "text, T"))
@pytest.mark.parametrize(
    ("text", "table", "bad"),
    [
        ("July 2026 sales were 1,262.75.", "daily", "1,262.75"),
        ("In December 2026, SO-1063 was 12 days late.", "late", "12"),
    ],
)
def test_the_month_and_the_order_rows_stay_refused(
    text: str, table: str, bad: str, form: str
) -> None:
    from date_pairing_table import QUESTIONS as REVIEW_QUESTIONS

    assert first_unbacked_literal(text, review_rows(table, form), REVIEW_QUESTIONS[table]) == bad


def test_the_cell_forms_are_the_four_of_the_plain_path() -> None:
    assert FORMS["datetime"](2026, 7) == dt.datetime(2026, 7, 1)
    assert FORMS["text, T"](2026, 7, 3) == "2026-07-03T00:00:00"


# ------------------------------------------------------------------- the ask path
@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(plain_path.FLAG, raising=False)
    plain_path.reset_cache()


def test_a_wrong_month_that_opens_the_second_sentence_is_not_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 4,375.00 is September's; the sentence gives it to August.
    script = _model(
        [_answer("Sales were uneven. August 2026 came to RM {f1}.", (4375.0,))],
        [_quantities([4375.0])],
        sql=_MONTH_SQL,
    )
    body = _ask_months(tmp_path, monkeypatch, script)
    text = body["text"]
    assert "August 2026 came to RM 4,375.00" not in text, text
    assert body["abstained"] is False, text
    assert "6 results" in text, text
    rows_out = body["rows"]
    assert len(rows_out) == 6
    assert rows_out[1]["total_sales"] == pytest.approx(2100.0)
    assert rows_out[2]["total_sales"] == pytest.approx(4375.0)


def test_an_amount_and_the_next_clause_of_another_month_are_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _model(
        [
            _answer(
                "In October 2026, sales reached RM {f1}, while November 2026 rose to RM {f2}.",
                (3600.0, 6500.0),
            )
        ],
        [_quantities([3600.0, 6500.0])],
        sql=_MONTH_SQL,
    )
    body = _ask_months(tmp_path, monkeypatch, script)
    text = body["text"]
    assert body["abstained"] is False, text
    assert body["badge"] == "AI_SQL_RAN", text
    assert text.startswith(
        "In October 2026, sales reached RM 3600, while November 2026 rose to RM 6500."
    ), text
    assert "not in the query result" not in text
    rows_out = body["rows"]
    assert len(rows_out) == 6
    assert rows_out[3]["total_sales"] == pytest.approx(3600.0)
    assert rows_out[4]["total_sales"] == pytest.approx(6500.0)
    assert _offered(script, "return_answer") == 1
