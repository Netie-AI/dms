"""DATE-WRITINGS-02: how long the figure check takes on many rows.

5,000 order rows (a day cell, an order code with digits, a customer, an amount)
and an answer of a few lines. Prints the best of ``--repeat`` runs for this
branch and for each ``--other name=path`` copy of ``plain_figures.py``::

    python tests/date_pairing_bench.py --rows 5000 --other main=/tmp/pf_main.py

Not a test: seconds depend on the machine. The test that guards the cause is
``test_cells_not_in_the_answer_build_no_pattern`` in test_date_writings_02.py.
"""

from __future__ import annotations

import datetime as dt
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from date_pairing_table import _load


def order_rows(n: int) -> list[dict[str, Any]]:
    start = dt.date(2025, 1, 1)
    return [
        {
            "order_date": dt.datetime.combine(start + dt.timedelta(days=i % 730), dt.time()),
            "order_id": f"SO-{i:05d}",
            "customer": f"Customer {i % 300:03d}",
            "total": round(100 + (i * 37) % 9000 + (i % 100) / 100, 2),
        }
        for i in range(n)
    ]


def answer(rows: Sequence[dict[str, Any]], lines: int) -> str:
    out = []
    for k in range(lines):
        row = rows[(k * 997) % len(rows)]
        day = row["order_date"].date()
        out.append(
            f"{row['order_id']} from {row['customer']} on {day.isoformat()} "
            f"came to RM {row['total']:,.2f}."
        )
    return "\n".join(out)


def best_of(check: Callable[..., Any], text: str, rows: Any, repeat: int) -> float:
    best = float("inf")
    for _ in range(repeat):
        t0 = time.perf_counter()
        check(text, rows, "Which orders came in?")
        best = min(best, time.perf_counter() - t0)
    return best


def main(argv: Sequence[str]) -> int:
    root = Path(__file__).resolve().parents[1]
    for part in ("apps/api", "packages/core", "packages/cortex_client", "packages/executor"):
        sys.path.insert(0, str(root / part))
    from dms_executor.plain_figures import first_unbacked_literal as branch

    n = int(argv[argv.index("--rows") + 1]) if "--rows" in argv else 5000
    lines = int(argv[argv.index("--lines") + 1]) if "--lines" in argv else 3
    repeat = int(argv[argv.index("--repeat") + 1]) if "--repeat" in argv else 3
    columns: list[tuple[str, Callable[..., Any]]] = []
    for i, arg in enumerate(argv):
        if arg == "--other":
            name, path = argv[i + 1].split("=", 1)
            other = _load(Path(path), f"plain_figures_{name}")
            columns.append((name, other.first_unbacked_literal))
    columns.append(("branch", branch))
    rows = order_rows(n)
    text = answer(rows, lines)
    for name, check in columns:
        verdict = check(text, rows, "Which orders came in?")
        seconds = best_of(check, text, rows, repeat)
        print(f"{name}: {n} rows, {lines} lines: {seconds:.2f} s (refused: {verdict})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
