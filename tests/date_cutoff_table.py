"""DATE-WRITINGS-04: the last look at #1141, its rows and its sentences, word for word.

Three lists, each sentence with the rows it names (``true`` is what a reader who
sees the rows would say). The rows are those of ``date_recheck_table.py`` and two
more: open orders, some due after the cut-off, and the days of July.

``LAST`` was frozen before its first run. ``COST`` was written with the two
proposed rules in hand (a cut-off date, a best day), before running them.
``MORE`` holds a few more cut-off sentences, written before the rule's first run.
The 71 sentences of the recheck stay in ``date_recheck_table.FROZEN``.

Run it to print the counts for the PR body::

    python tests/date_cutoff_table.py --other main=/tmp/pf_main.py

All figures are invented.
"""

# ruff: noqa: E501  (the sentences are kept word for word, one to a line)
from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import date_recheck_table as recheck
from date_recheck_table import FORMS, Case, Cell, _cases


def _open_orders(c: Cell) -> list[dict[str, Any]]:
    return [
        {"order_id": o, "due": c(y, m, d), "amount": v}
        for o, y, m, d, v in (
            ("SO-801", 2026, 12, 22, 4120.50),
            ("SO-807", 2026, 12, 28, 6310.75),
            ("SO-812", 2027, 1, 5, 8250.40),
            ("SO-815", 2027, 1, 14, 1980.20),
        )
    ]


def _july(c: Cell) -> list[dict[str, Any]]:
    return [{"day": c(2026, 7, d), "sales": 1000.25 + 37.5 * ((d * 7) % 31)} for d in range(1, 32)]


_MORE_ROWS: dict[str, Callable[[Cell], list[dict[str, Any]]]] = {
    "open_orders": _open_orders,
    "july": _july,
}

QUESTIONS = {
    **recheck.QUESTIONS,
    "open_orders": "Which orders are still open?",
    "july": "What were sales by day?",
}


def rows(table: str, form: str) -> list[dict[str, Any]]:
    if table in _MORE_ROWS:
        return _MORE_ROWS[table](FORMS[form])
    return recheck.rows(table, form)


# fmt: off
# ---------------------------------------------- frozen before the first run
LAST = _cases([
    # the date opens a sentence (_pair_bounds)
    ("T", "opens", "months", "I added up the invoices. July 2026 came to RM 201,440.90. August 2026 came to RM 187,965.35."),
    ("F", "opens", "months", "I added up the invoices. July 2026 came to RM 201,440.90. August 2026 came to RM 176,310.20."),
    ("T", "opens", "customers", "All four are active. 18 December 2026 is when Harborline Foods last ordered; it has bought RM 96,420.55."),
    ("F", "opens", "months", "Saya semak semua invois. Ogos 2026 mencatat RM 201,440.90."),
    ("T", "opens", "months", "Saya semak semua invois. Ogos 2026 mencatat RM 187,965.35."),
    ("F", "opens", "latemonth", "Did it get better? November 2026 had 17 late orders."),
    # the next clause
    ("T", "clause", "months", "September 2026 brought RM 176,310.20, whereas October 2026 brought RM 203,002.47 and December 2026 only RM 149,030.60."),
    ("F", "clause", "months", "September 2026 brought RM 176,310.20, whereas October 2026 brought RM 165,118.75 and December 2026 only RM 149,030.60."),
    ("T", "clause", "latemonth", "In September 2026, 14 orders were late, but October 2026 had only 9."),
    ("F", "clause", "latemonth", "In September 2026, 9 orders were late, but October 2026 had only 9."),
    ("T", "clause", "months", "Pada Julai 2026, jualan ialah RM 201,440.90, tetapi Ogos 2026 jatuh kepada RM 187,965.35."),
    ("F", "clause", "months", "Pada Julai 2026, jualan ialah RM 187,965.35, tetapi Ogos 2026 jatuh kepada RM 187,965.35."),
    # Chinese stops
    ("T", "zh stops", "months", "哪个月最好？2026年10月，为 RM 203,002.47！2026年12月最差，为 RM 149,030.60。"),
    ("F", "zh stops", "months", "哪个月最好？2026年11月，为 RM 203,002.47！2026年12月最差，为 RM 149,030.60。"),
    ("T", "zh stops", "stock", "2026年12月，Klang 库存 4,460；2026年11月，Klang 库存 4,875。"),
    ("F", "zh stops", "stock", "2026年12月，Klang 库存 4,875；2026年11月，Klang 库存 4,875。"),
    ("T", "zh stops", "latemonth", "2026年9月延迟 14 张。2026年10月延迟 9 张。2026年11月延迟 21 张。"),
    ("F", "zh stops", "latemonth", "2026年9月延迟 14 张。2026年10月延迟 21 张。2026年11月延迟 21 张。"),
    # two dates with no amount between them
    ("T", "two dates", "months", "November 2026 followed October 2026 with RM 165,118.75."),
    ("F", "two dates", "months", "November 2026 followed October 2026 with RM 149,030.60."),
    ("T", "two dates", "months", "After August 2026 slipped, September 2026 came to RM 176,310.20."),
    ("F", "two dates", "months", "After August 2026 slipped, September 2026 came to RM 187,965.35."),
    ("T", "two dates", "months", "Oktober 2026 mengatasi Julai 2026 dengan RM 203,002.47."),
    ("F", "two dates", "months", "Oktober 2026 mengatasi Julai 2026 dengan RM 187,965.35."),
    ("T", "two dates", "late", "PO-2252 was due on 11 September 2026 but came on 17 September 2026, 6 days late."),
    ("F", "two dates", "late", "PO-2252 was due on 11 September 2026 but came on 17 September 2026, 9 days late."),
    # day and month words
    ("T", "day/month word", "days", "Hari paling sibuk pada Disember 2026 mencatat 35 pesanan."),
    ("F", "day/month word", "days", "December 2026 closed at RM 2,975.60 on the last day of trading for the whole month."),
    ("T", "day/month word", "days", "2026年12月单日最高为 RM 14,210.95。"),
    ("F", "day/month word", "days", "The best day in December 2026 brought in RM 4,310.20."),
    ("T", "day/month word", "quarters", "The best month is not shown; Q3 2026 came to RM 565,716.45."),
    ("F", "day/month word", "months", "Over the three-month period, Q4 2026 brought in RM 203,002.47."),
    ("F", "day/month word", "months", "Bulan terbaik bagi Q4 2026 ialah RM 149,030.60."),
    ("T", "day/month word", "months", "Bulan terbaik bagi Q4 2026 ialah RM 203,002.47."),
    # cut-off dates
    ("T", "cut-off", "months", "As of December 2026, the best month is RM 203,002.47."),
    ("T", "cut-off", "months", "As of November 2026, the best month was RM 203,002.47."),
    ("F", "cut-off", "months", "As of November 2026, sales were RM 149,030.60."),
    ("F", "cut-off", "months", "Until October 2026, sales were RM 165,118.75."),
    ("F", "cut-off", "months", "截至2026年9月，销售额为 RM 203,002.47。"),
    ("F", "cut-off", "customers", "As of 27 November 2026, Harborline Foods had bought RM 96,420.55."),
    ("T", "cut-off", "customers", "As of 20 December 2026, Lotus Mart has bought RM 22,750.45."),
    ("T", "cut-off", "months", "Sehingga Oktober 2026, bulan terbaik ialah RM 203,002.47."),
    ("F", "cut-off", "months", "Sehingga Oktober 2026, bulan terendah ialah RM 149,030.60."),
])

# ------------------------------- what the two proposed rules would cost
COST = _cases([
    # cut-off words
    ("T", "cut-off cost", "months", "Sales held up until October 2026, then fell to RM 165,118.75."),
    ("T", "cut-off cost", "months", "Sales stayed strong until October, then dropped to RM 149,030.60 by December."),
    ("T", "cut-off cost", "months", "Jualan kukuh sehingga Oktober 2026, kemudian jatuh kepada RM 165,118.75."),
    ("T", "cut-off cost", "open_orders", "As of 28 December 2026, the largest open order is RM 8,250.40."),
    ("T", "cut-off cost", "open_orders", "As of 28 December 2026, SO-812 is still open at RM 8,250.40."),
    ("T", "cut-off cost", "months", "As of October 2026, the best month was RM 203,002.47."),
    ("T", "cut-off cost", "months", "As of October 2026, sales had been as low as RM 176,310.20."),
    ("T", "cut-off cost", "stock", "As of November 2026, Klang had 4,875 units."),
    ("T", "cut-off cost", "monthend", "As of 31 December 2026, stock stood at 7,445 units."),
    ("T", "cut-off cost", "quarters", "Until Q3 2026, the best quarter was RM 565,716.45."),
    ("T", "cut-off cost", "customers", "As of 20 December 2026, Harborline Foods has bought RM 96,420.55."),
    ("T", "cut-off cost", "months", "截至2026年12月，最好的月份为 RM 203,002.47。"),
    ("T", "cut-off cost", "months", "Sales came to RM 1,082,868.27 as of December 2026."),
    ("F", "cut-off cost", "months", "Sales stood at RM 149,030.60 as of November 2026."),
    ("F", "cut-off cost", "months", "As of November, sales were RM 149,030.60."),
    ("F", "cut-off cost", "stock", "As of October 2026, Klang had 4,875 units."),
    ("F", "cut-off cost", "quarters", "Until Q2 2026, the best quarter was RM 565,716.45."),
    # best and weakest day
    ("F", "best day", "days", "Hari terbaik pada Disember 2026 ialah RM 2,975.60."),
    ("F", "best day", "days", "Hari terbaik pada Disember ialah RM 2,975.60."),
    ("F", "best day", "july", "Hari terbaik pada Julai 2026 ialah RM 1,000.25."),
    ("F", "best day", "days", "The best day in December brought in RM 9,120.40."),
    ("F", "best day", "july", "The best day in July 2026 brought in RM 1,262.75."),
    ("T", "best day", "days", "The best day in December brought in RM 14,210.95."),
    ("T", "best day", "days", "The second best day in December brought in RM 12,480.75."),
    ("T", "best day", "days", "The first day we have for December shows 22 orders."),
    ("T", "best day", "days", "A middling day in December has around 19 orders."),
    ("T", "best day", "days", "The weakest day in December brought in RM 2,975.60."),
    ("T", "best day", "months", "The second month of Q4 2026 brought in RM 165,118.75."),
])

# ------------------------------- more cut-off sentences, before the rule's first run
MORE = _cases([
    ("T", "r4", "monthend", "As of 30 November 2026, stock stood at 8,265 units."),
    ("F", "r4", "monthend", "As of 30 November 2026, stock stood at 7,445 units."),
    ("T", "r4", "days", "As of 18 December 2026, the busiest day had 35 orders."),
    ("F", "r4", "days", "As of 17 December 2026, the busiest day had 35 orders."),
    ("T", "r4", "late", "As of 24 November 2026, PO-2231 was 4 days late."),
    ("T", "r4", "latemonth", "Setakat Disember 2026, bulan paling teruk ada 21 pesanan lewat."),
    ("F", "r4", "latemonth", "Setakat Oktober 2026, bulan paling teruk ada 21 pesanan lewat."),
    ("T", "r4", "months", "截止2026年11月，销售额最高为 RM 203,002.47。"),
    ("T", "r4", "months", "As of July 2026 we had RM 201,440.90, and it only got worse."),
    ("T", "r4", "months", "Before the drop to RM 149,030.60, sales were steady until November 2026."),
])
# fmt: on

LISTS: tuple[tuple[str, tuple[Case, ...]], ...] = (("last", LAST), ("cost", COST), ("more", MORE))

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
    for title, cases in LISTS:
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
