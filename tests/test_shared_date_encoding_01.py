"""Property: encodings of one date or number are backed; a changed one is not.

ISO and month-name writings of a July cell with the row figure are backed.
A wrong month with the same figure still passes on main (#1141).
"""

from __future__ import annotations

import datetime as dt

import pytest
from dms_executor.plain_figures import first_unbacked_literal

_CELL = dt.date(2026, 7, 1)
_AMOUNT = 7003.50
_ROWS = [{"month": _CELL, "amount": _AMOUNT}]
_Q = "What was July 2026 revenue?"
_OPEN = pytest.mark.xfail(strict=True, reason="open PR #1141 MONTH-REFUSED-01")


# text, backed. A new encoding is another row.
_TRUE: list[object] = [
    ("2026-07 had 7,003.50.", True),
    ("2026-07-01 had 7003.50.", True),
    ("7003.5", True),
    ("7,003.50", True),
    ("July 2026: RM 7,003.50.", True),
    ("Jul 2026: 7003.50", True),
    ("July 2026: 7,003.50", True),
]
_FALSE: list[object] = [
    ("2026-08 had 7,003.50.", False),
    ("2026-07 had 8,003.50.", False),
    ("July 2025: RM 7,003.50.", False),
    pytest.param("August 2026: RM 7,003.50.", False, marks=_OPEN),
]


@pytest.mark.parametrize("text, backed", _TRUE + _FALSE)
def test_encoding_of_the_cell(text: str, backed: bool) -> None:
    got = first_unbacked_literal(text, _ROWS, _Q)
    if backed:
        assert got is None, (text, got)
    else:
        assert got is not None, text
