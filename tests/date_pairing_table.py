"""DATE-WRITINGS-02: sentences that judge a figure against the date it stands next to.

Two sets, each checked with ``first_unbacked_literal`` over the four forms a date
cell takes on the plain path (a datetime, a date, "2026-07-01 00:00:00" and
"2026-07-01T00:00:00"). A sentence counts as shown only when all four forms show it.

``REVIEW`` is every sentence of the review of PR #1141, word for word, with the
rows it was written for. ``OWN`` is 20 true and 20 false sentences about other
tables (customers, stock, late orders), written before the code was changed. The
review's lists were used to shape the rule; ``OWN`` was not.

Run it to print the tables for the PR body. With ``--other name=path`` (more than
once) it also loads other copies of ``plain_figures.py`` and prints their columns::

    python tests/date_pairing_table.py --other main=/tmp/pf_main.py --other live=/tmp/pf_live.py
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

QUESTION = "What were total sales by month for the last 6 months?"

#: A date cell in the four forms the plain path sees.
FORMS: dict[str, Callable[[dt.date], Any]] = {
    "datetime": lambda d: dt.datetime(d.year, d.month, d.day),
    "date": lambda d: d,
    "text, blank": lambda d: f"{d.isoformat()} 00:00:00",
    "text, T": lambda d: f"{d.isoformat()}T00:00:00",
}

# ------------------------------------------------------------------------ rows
#: The review's rows: sales by month, July to December 2026.
MONTH_TOTALS = (
    (dt.date(2026, 7, 1), 201075.41),
    (dt.date(2026, 8, 1), 187320.10),
    (dt.date(2026, 9, 1), 176004.75),
    (dt.date(2026, 10, 1), 203003.05),
    (dt.date(2026, 11, 1), 165890.20),
    (dt.date(2026, 12, 1), 148524.59),
)
#: July 2025, for the sentences that compare with a year earlier.
LAST_YEAR = (dt.date(2025, 7, 1), 180400.35)


def _daily_july() -> tuple[tuple[dt.date, float], ...]:
    """31 days of July 2026. 1 July is 1,262.75, the best day 2,125.25, the month 48,445.25."""
    days = [1262.75] + [1480.00 + 5 * k for k in range(2, 30)] + [1447.25, 2125.25]
    assert len(days) == 31 and round(sum(days), 2) == 48445.25
    return tuple((dt.date(2026, 7, i + 1), v) for i, v in enumerate(days))


DAILY_TOTALS = _daily_july()
DAILY_MONTH = 48445.25

#: Customers: total sales and the day of each one's last order.
CUSTOMERS = (
    ("Acme Sdn Bhd", 90210.40, dt.date(2026, 11, 28)),
    ("Beta Trading", 75118.30, dt.date(2026, 12, 20)),
    ("Citra Foods", 41900.00, dt.date(2026, 12, 5)),
    ("Delima Mart", 12480.65, dt.date(2026, 10, 14)),
    ("华联超市", 28305.90, dt.date(2026, 9, 30)),
)
#: Stock on hand by month and SKU (the month cell is the first day, date_trunc).
STOCK = (
    (dt.date(2026, 7, 1), "SKU-ALPHA", 1240),
    (dt.date(2026, 7, 1), "SKU-BETA", 860),
    (dt.date(2026, 8, 1), "SKU-ALPHA", 1180),
    (dt.date(2026, 8, 1), "SKU-BETA", 905),
    (dt.date(2026, 9, 1), "SKU-ALPHA", 1315),
    (dt.date(2026, 9, 1), "SKU-BETA", 790),
)
#: Late orders in December 2026.
LATE = (
    ("SO-1041", "Acme Sdn Bhd", dt.date(2026, 12, 2), dt.date(2026, 12, 9), 7),
    ("SO-1057", "Beta Trading", dt.date(2026, 12, 10), dt.date(2026, 12, 22), 12),
    ("SO-1063", "Citra Foods", dt.date(2026, 12, 15), dt.date(2026, 12, 18), 3),
    ("SO-1070", "Delima Mart", dt.date(2026, 12, 18), dt.date(2026, 12, 26), 8),
)


def rows(table: str, form: str) -> list[dict[str, Any]]:
    cell = FORMS[form]
    if table == "months":
        return [{"month": cell(d), "total_sales": v} for d, v in MONTH_TOTALS]
    if table == "months_last_year":
        return [{"month": cell(d), "total_sales": v} for d, v in (LAST_YEAR, *MONTH_TOTALS)]
    if table == "daily":
        return [{"day": cell(d), "total_sales": v} for d, v in DAILY_TOTALS]
    if table == "customers":
        return [
            {"customer": name, "total_sales": v, "last_order": cell(d)}
            for name, v, d in CUSTOMERS
        ]
    if table == "stock":
        return [{"month": cell(d), "sku": sku, "on_hand": n} for d, sku, n in STOCK]
    if table == "late":
        return [
            {
                "order_id": oid,
                "customer": who,
                "due_date": cell(due),
                "delivered_date": cell(got),
                "days_late": late,
            }
            for oid, who, due, got, late in LATE
        ]
    raise KeyError(table)


QUESTIONS = {
    "months": QUESTION,
    "months_last_year": "What were total sales by month, and July a year earlier?",
    "daily": "What were sales by day in July 2026?",
    "customers": "Which customers bought the most, and when did each last order?",
    "stock": "How much stock of each SKU was on hand at each month end?",
    "late": "Which orders were delivered late in December 2026?",
}


@dataclass(frozen=True)
class Case:
    text: str
    table: str
    true: bool
    #: Where the review put it: "A B" = shown by main and live, and so on.
    group: str = ""


def _cases(table: str, true: bool, group: str, texts: Sequence[str]) -> list[Case]:
    return [Case(t, table, true, group) for t in texts]


M, MLY, D, C = "months", "months_last_year", "daily", "customers"

# ---------------------------------------------------- the review, word for word
REVIEW: tuple[Case, ...] = (
    # True, shown by A and B, refused by C (19)
    *_cases(M, True, "true: A B shown, C refused", (
        "From July to December, sales fell from 201,075.41 to 148,524.59.",
        "Between July and December, sales dropped from RM 201,075.41 to RM 148,524.59.",
        "July and August brought in 201,075.41 and 187,320.10.",
        "July, August and September came to 201,075.41, 187,320.10 and 176,004.75.",
        "Sales were 203,003.05, 201,075.41 and 187,320.10 in October, July and August.",
        "August was 187,320.10, down from 201,075.41 the month before.",
        "December closed at 148,524.59, against a high of 203,003.05.",
        "Sales peaked in October at 203,003.05 and ended the year at 148,524.59.",
        "The low was 148,524.59 and the high was 203,003.05, in October.",
        "Every month since July has been between 148,524.59 and 203,003.05.",
    )),
    *_cases(C, True, "true: A B shown, C refused", (
        "Acme has the highest sales at RM 90,210.40, and the most recent order came on 2026-12-20.",
        "The most recent order was on 2026-12-20, and the largest customer is Acme at RM 90,210.40.",  # noqa: E501
    )),
    *_cases(M, True, "true: A B shown, C refused", (
        "Q1 2026 and Q2 2026 are not in this result.",
        "2026-08 was 187,320.10, down from 201,075.41 the month before.",
        "2026-07 and 2026-08 brought in 201,075.41 and 187,320.10.",
        "In the six months to December, sales were between 148,524.59 and 203,003.05.",
        "Compared with July, December is lower: 148,524.59 against 201,075.41.",
        "December is lower than July (148,524.59 vs 201,075.41).",
        "Sales went from 201,075.41 to 148,524.59 between July and December.",
    )),
    # True, shown by B, refused by A and C (13)
    *_cases(M, True, "true: B shown, A C refused", (
        "From July to December 2026, the highest monthly sales were RM 203,003.05.",
        "Jul–Dec 2026: sales ranged from 148,524.59 to 203,003.05.",
        "Between July 2026 and December 2026 the best month reached RM 203,003.05.",
        "July 2026 and August 2026 brought in 201,075.41 and 187,320.10 respectively.",
        "October 2026 beat December 2026, 203,003.05 against 148,524.59.",
        "August 2026 was 187,320.10, down from 201,075.41 the month before.",
        "December 2026 closed at RM 148,524.59, against a high of RM 203,003.05.",
        "Sales peaked in October 2026 at 203,003.05 and ended the year at 148,524.59.",
        "2026年8月为 187,320.10，低于上个月的 201,075.41。",
    )),
    *_cases(C, True, "true: B shown, A C refused", (
        "Acme has the highest sales at RM 90,210.40, and the most recent order came on 20 December 2026.",  # noqa: E501
    )),
    *_cases(MLY, True, "true: B shown, A C refused", (
        "July 2026 was 201,075.41, up from 180,400.35 a year earlier.",
    )),
    *_cases(D, True, "true: B shown, A C refused", (
        "In July 2026 the highest single day brought in 2,125.25.",
    )),
    *_cases(M, True, "true: B shown, A C refused", (
        "As of December 2026, the best month on record is worth 203,003.05.",
    )),
    # False, refused by A and B, shown by C (9)
    *_cases(M, False, "false: A B refused, C shown", (
        "2026年7月为 187,320.10，8月为 187,320.10。",
        "In July, 2026 units were sold.",
        "Orders were highest in July, 2026 in all.",
        "Between July and August, 2026 orders came in.",
        "Our best month was July. 2026 orders were placed.",
        "In Aug, 2026 customers bought from us.",
        "Since October, 2026 orders were shipped.",
        "We closed in July. 2026 customers came back.",
        "Jul to Dec, 2026 customers bought.",
    )),
    # False, refused by A, shown by B and C (16)
    *_cases(M, False, "false: A refused, B C shown", (
        "July 2026: 187,320.10, August 2026: 187,320.10.",
        "July 2026: 187,320.10, August 2026: 176,004.75, September 2026: 176,004.75.",
        "July 2026 brought in 203,003.05, more than October 2026.",
        "| Month | Aug 2026 | Jul 2026 |\n|---|---|---|\n| Sales | 201,075.41 | 187,320.10 |",
        "Jul and Aug 2026 had 187,320.10 and 201,075.41.",
    )),
    *_cases(MLY, False, "false: A refused, B C shown", (
        "Sales in July 2026 were 180,400.35, up from 201,075.41 in July 2025.",
    )),
    *_cases(M, False, "false: A refused, B C shown", (
        "July 2026 sales were about RM 250k.",
        "In July 2026 units were sold.",
        "July 2026.50 was the average basket.",
        "Orders:\nJuly 2026\nAugust 2026",
        "July 1, 2026 orders.",
        "We opened 1 new branch in July 2026.",
    )),
    *_cases(D, False, "false: A refused, B C shown", (
        "July 2026 sales were 1,262.75.",
        "Sales for the whole of July 2026 came to 1,262.75.",
        "2026年7月的销售额为 1,262.75。",
    )),
    *_cases(M, False, "false: A refused, B C shown", (
        "In July 2026, 2026 units were sold.",
    )),
    # Named in the findings, outside the four lists.
    *_cases(M, False, "false: in the findings", (
        "August 2026: RM 201,075.41.",
        "For August 2026 we recorded total sales of RM 201,075.41.",
        "Sales reached RM 203,003.05, the highest, in November 2026.",
        "2,026 units were sold.",
        "7 customers bought in July 2026.",
        "12 customers bought in July 2026.",
    )),
    *_cases(MLY, False, "false: in the findings", (
        "July 2026: RM 180,400.35.",
    )),
    *_cases(D, False, "false: in the findings", (
        "2026-07 sales were 1,262.75.",
        "Q3 2026 sales were 1,262.75.",
    )),
)

# --------------------------------- 40 of our own, written before the code changed
S, L = "stock", "late"
OWN: tuple[Case, ...] = (
    *_cases(C, True, "own true", (
        "Beta Trading placed the most recent order, on 2026-12-20.",
        "Acme Sdn Bhd is the largest customer at RM 90,210.40; its last order was on 28 November 2026.",  # noqa: E501
        "Citra Foods last ordered on 5 December 2026 and has bought RM 41,900.00 in total.",
        "华联超市 last ordered on 2026-09-30, with sales of RM 28,305.90.",
        "The five customers bought RM 248,015.25 in total.",
        "Delima Mart's last order was in October 2026, the oldest of the five.",
        "The most recent order came on 20 December 2026, from Beta Trading, which has RM 75,118.30 in sales.",  # noqa: E501
    )),
    *_cases(S, True, "own true", (
        "SKU-ALPHA held 1,240 units at the end of July 2026.",
        "In August 2026, SKU-BETA had 905 units on hand.",
        "September 2026: SKU-ALPHA 1,315, SKU-BETA 790.",
        "SKU-BETA fell from 905 in August 2026 to 790 in September 2026.",
        "Stock of SKU-ALPHA was highest in September 2026, at 1,315 units.",
        "2026年7月，SKU-ALPHA 库存 1,240，SKU-BETA 库存 860。",
        "Julai 2026: SKU-ALPHA 1,240 unit, SKU-BETA 860 unit.",
    )),
    *_cases(L, True, "own true", (
        "SO-1057 was the latest delivery: due 2026-12-10, delivered 2026-12-22, 12 days late.",
        "Four orders were late in December 2026; the longest delay was 12 days.",
        "SO-1063 was 3 days late, delivered on 18 December 2026.",
        "Delima Mart's order SO-1070 was due on 2026-12-18 and arrived 8 days late, on 2026-12-26.",
        "Orders were late by 3 to 12 days in December 2026.",
        "Acme Sdn Bhd's order SO-1041 arrived on 9 December 2026, 7 days after it was due.",
    )),
    *_cases(C, False, "own false", (
        "The most recent order came on 2026-12-21, from Beta Trading.",
        "Acme Sdn Bhd's last order was on 28 November 2025.",
        "Citra Foods last ordered in December 2026 and has bought RM 41,090.00.",
        "In December, 2026 customers ordered from us.",
        "华联超市 last ordered on 2026年9月31日.",
        "The five customers bought RM 248,015.52 in total.",
        "In 2026, 2026 orders were placed by the five customers.",
    )),
    *_cases(S, False, "own false", (
        "SKU-ALPHA held 1,180 units in July 2026.",
        "August 2026: SKU-BETA 860.",
        "September 2026: SKU-ALPHA 1,315, SKU-BETA 905.",
        "In June 2026, SKU-ALPHA had 1,240 units.",
        "SKU-BETA had 790 units in Ogos 2026.",
        "2026年8月，SKU-ALPHA 库存 1,240。",
        "Stock of SKU-ALPHA was 2026 units in July 2026.",
        "July, 2026 units of SKU-ALPHA were on hand.",
    )),
    *_cases(L, False, "own false", (
        "SO-1057 was delivered on 2026-12-22, 8 days late.",
        "SO-1063 was due on 15 December 2026 and was 12 days late.",
        "Four orders were late in November 2026.",
        "SO-1041 arrived on 2026-12-09 00:30:00, 7 days late.",
        "The longest delay was 12 days, on the order delivered 2026-12-26.",
    )),
)

Check = Callable[..., Any]


def refused_forms(check: Check, case: Case) -> list[bool]:
    question = QUESTIONS[case.table]
    return [check(case.text, rows(case.table, f), question) is not None for f in FORMS]


def shown(check: Check, case: Case) -> bool:
    """Shown only when every cell form shows it."""
    return not any(refused_forms(check, case))


def right(check: Check, case: Case) -> bool:
    """A true sentence shown, or a false one refused in every form."""
    hits = refused_forms(check, case)
    return not any(hits) if case.true else all(hits)


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _verdict(check: Check, case: Case) -> str:
    hits = refused_forms(check, case)
    if all(hits):
        return "refused"
    if not any(hits):
        return "shown"
    return f"refused {sum(hits)}/4"


def main(argv: Sequence[str]) -> int:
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
    for title, cases in (("review", REVIEW), ("own", OWN)):
        n_true = sum(c.true for c in cases)
        n_false = len(cases) - n_true
        print(f"## {title}: {n_true} true, {n_false} false\n")
        print("| | " + " | ".join(name for name, _c in columns) + " |")
        print("|---|" + "---|" * len(columns))
        true_line = [str(sum(shown(c, x) for x in cases if x.true)) for _n, c in columns]
        false_line = [str(sum(shown(c, x) for x in cases if not x.true)) for _n, c in columns]
        print(f"| true shown, of {n_true} | " + " | ".join(true_line) + " |")
        print(f"| false shown, of {n_false} | " + " | ".join(false_line) + " |\n")
        print("| kind | table | sentence | " + " | ".join(n for n, _c in columns) + " |")
        print("|---|---|---|" + "---|" * len(columns))
        for case in cases:
            text = case.text.replace("|", "\\|").replace("\n", "\\n")
            kind = "true" if case.true else "false"
            verdicts = [_verdict(c, case) for _n, c in columns]
            print(f"| {kind} | {case.table} | {text} | " + " | ".join(verdicts) + " |")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
