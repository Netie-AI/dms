"""DATE-WRITINGS-01: 40 true and 40 false sentences over six month rows.

The rows are what "What were total sales by month for the last 6 months?"
returns: one month cell and one total for each month, July to December 2026.
Each sentence is checked with ``first_unbacked_literal`` over the four cell
forms the plain path sees (a datetime, a date, "2026-07-01 00:00:00" and
"2026-07-01T00:00:00").

Run it to print the table for the PR body. With ``--main <path>`` it also
loads another copy of ``plain_figures.py`` (for example ``git show
main:packages/executor/dms_executor/plain_figures.py > /tmp/main_pf.py``) and
prints both columns::

    python tests/date_writings_table.py --main /tmp/main_pf.py

``tests/test_date_writings_01.py`` asserts the branch column.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

QUESTION = "What were total sales by month for the last 6 months?"
TOTALS = (7003.50, 6120.25, 5980.00, 6400.10, 7100.00, 6890.75)

FORMS: dict[str, Callable[[int, int], Any]] = {
    "datetime": lambda y, m: dt.datetime(y, m, 1),
    "date": lambda y, m: dt.date(y, m, 1),
    "text, blank": lambda y, m: f"{y}-{m:02d}-01 00:00:00",
    "text, T": lambda y, m: f"{y}-{m:02d}-01T00:00:00",
}


def month_rows(form: str) -> list[dict[str, Any]]:
    make = FORMS[form]
    return [{"month": make(2026, 7 + i), "total_sales": total} for i, total in enumerate(TOTALS)]


#: Every figure and every date in these is in the rows (39,494.60 is the column total).
TRUE: tuple[str, ...] = (
    "July 2026: RM 7,003.50.",
    "From Jul to Dec 2026, sales were 7,003.50 in July.",
    "2026-07-01 00:00:00: 7003.50",
    "2026-07-01T00:00:00: 7003.50",
    "2026-07: 7003.50",
    "2026-07-01: 7003.50",
    "Sales in July 2026 were RM 7,003.50.",
    "In July 2026, sales were 7,003.50.",
    "Jul 2026: 7,003.50; Aug 2026: 6,120.25.",
    "November 2026 was the best month at RM 7,100.00.",
    "Sales were 7,100.00 in November 2026 and 5,980.00 in September 2026.",
    "Julai 2026: RM 7,003.50.",
    "Ogos 2026: RM 6,120.25.",
    "Disember 2026: RM 6,890.75.",
    "2026年7月：RM 7,003.50。",
    "2026年12月的销售额为 6,890.75。",
    "7月: 7,003.50",
    "July: 7,003.50, August: 6,120.25.",
    "Q3 2026 began with 7,003.50 in July.",
    "2026 Q4 ended with 6,890.75 in December.",
    "1 July 2026: 7,003.50.",
    "July 1, 2026: 7,003.50.",
    "2026-07-01 00:00: 7003.50",
    "From July to December 2026 the highest month was November at 7,100.00.",
    "Jul–Dec 2026: the lowest month was September 2026 at 5,980.00.",
    "Julai hingga Disember 2026: tertinggi November 2026, RM 7,100.00.",
    "2026年7月至12月，11月最高，为 7,100.00。",
    "Over the 6 months, total sales were 39,494.60.",
    "Sales in 2026 by month peaked at 7,100.00 in November.",
    "Oct 2026: 6,400.10.",
    "Sept 2026: 5,980.00.",
    "December 2026 closed at RM 6,890.75, down from RM 7,100.00 in November 2026.",
    "2026-08-01T00:00:00 had 6,120.25 in sales.",
    "2026-09-01 00:00:00 | 5980.00",
    "2026-10: 6,400.10 and 2026-11: 7,100.00.",
    "The month of July 2026 had sales of RM7,003.50.",
    "Q3 2026 months: July 7,003.50, August 6,120.25, September 5,980.00.",
    "1 Ogos 2026: 6,120.25.",
    "2026年8月1日：6,120.25。",
    "Jul and Aug 2026 had 7,003.50 and 6,120.25.",
)

#: Each holds a figure, a date or a pairing the rows do not back.
FALSE: tuple[str, ...] = (
    "August 2025: RM 7,003.50.",
    "June 2026: RM 7,003.50.",
    "Sales were 2,026 in July 2026.",
    "July 2026: 2026 units.",
    "2026-07-01 08:30:00: 7003.50",
    "July 2026: RM 7,003.15.",
    "July 2026: RM 6,120.25.",
    "August 2026: RM 7,003.50.",
    "2026-08: 7003.50",
    "2026-07-15: 7003.50",
    "Q2 2026: 7,003.50.",
    "Julai 2026: RM 6,890.75.",
    "2026年7月：RM 7,100.00。",
    "2026年6月：RM 7,003.50。",
    "From Jun to Dec 2026, sales were 7,003.50 in July.",
    "Jul to Dec 2026 total was 39,494.66.",
    "November 2026 was the best month at RM 7,010.00.",
    "In July 2026, sales were 7,300.50.",
    "Sales were 7,100.00 in September 2026.",
    "December 2026: 6,980.75.",
    "January 2027: 6,890.75.",
    "2026-07-01 00:00:01: 7003.50",
    "2026-07-01T09:00: 7003.50",
    "July 2026 sales were 2026.",
    "The total for July 2026 was RM 2,026.00.",
    "Oct 2026: 6,401.10.",
    "Sept 2026: 6,400.10.",
    "1 July 2026: 7,030.50.",
    "July 1, 2026: 6,120.25.",
    "2026-09-01 00:00:00 | 5890.00",
    "Q4 2026 began with 7,003.50 in October.",
    "Over the 6 months, total sales were 39,949.60.",
    "Ogos 2026: RM 6,210.25.",
    "Disember 2026: RM 6,890.57.",
    "2026年12月的销售额为 6,980.75。",
    "July 2025: 7,003.50.",
    "2026-13: 7003.50",
    "Sales peaked at 7,100.00 in December 2026.",
    "2026-10: 7,100.00 and 2026-11: 6,400.10.",
    "In 2026 sales by month peaked at 7,100.50.",
)

Check = Callable[..., Any]


def refused(check: Check, text: str, form: str) -> bool:
    return check(text, month_rows(form), QUESTION) is not None


def counts(check: Check, forms: Sequence[str] = tuple(FORMS)) -> dict[str, tuple[int, int]]:
    """Per cell form: (true sentences refused, false sentences passed)."""
    out: dict[str, tuple[int, int]] = {}
    for form in forms:
        true_refused = sum(refused(check, text, form) for text in TRUE)
        false_passed = sum(not refused(check, text, form) for text in FALSE)
        out[form] = (true_refused, false_passed)
    return out


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def main(argv: Sequence[str]) -> int:
    root = Path(__file__).resolve().parents[1]
    for part in ("apps/api", "packages/core", "packages/cortex_client", "packages/executor"):
        sys.path.insert(0, str(root / part))
    from dms_executor.plain_figures import first_unbacked_literal as branch

    columns: list[tuple[str, Check]] = []
    if "--main" in argv:
        old = _load(Path(argv[argv.index("--main") + 1]), "plain_figures_main")
        columns.append(("main", old.first_unbacked_literal))
    columns.append(("branch", branch))
    print(f"{len(TRUE)} true and {len(FALSE)} false sentences; question: {QUESTION}")
    print()
    print(
        "| cell form | "
        + " | ".join(f"{name}: true refused | {name}: false passed" for name, _c in columns)
        + " |"
    )
    print("|---|" + "---|---|" * len(columns))
    for form in FORMS:
        cells = []
        for _name, check in columns:
            true_refused, false_passed = counts(check, (form,))[form]
            cells += [f"{true_refused} / {len(TRUE)}", f"{false_passed} / {len(FALSE)}"]
        print(f"| {form} | " + " | ".join(cells) + " |")
    print()
    print("| # | kind | sentence | " + " | ".join(name for name, _c in columns) + " |")
    print("|---|---|---|" + "---|" * len(columns))
    for kind, texts in (("true", TRUE), ("false", FALSE)):
        for number, text in enumerate(texts, start=1):
            verdicts = []
            for _name, check in columns:
                hits = [refused(check, text, form) for form in FORMS]
                verdicts.append(
                    "refused"
                    if all(hits)
                    else "passed"
                    if not any(hits)
                    else f"refused {sum(hits)}/4"
                )
            shown = text.replace("|", "\\|")
            print(f"| {number} | {kind} | {shown} | " + " | ".join(verdicts) + " |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
