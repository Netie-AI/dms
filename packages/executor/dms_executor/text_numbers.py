"""TEXT-MONEY-01 (dms#947): what number a text cell plainly states.

A second reading of a cell, independent of the SQL that read it. ``parse_coverage``
compares the two. This module writes no answer and no SQL: it says "this cell states
1,200.50", "this cell states 500 in MYR" or "this cell states no number".

Read: thousands separators (``1,200``, ``1.200,50``, ``1 200,50``, ``1'200``, ``1,20,000``),
a currency or unit mark on either side, a percent sign, and a negative written as
``(500)``, ``-500``, ``RM -500`` or ``500-``. Anything else states no number.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass

#: Writings of a currency that ``sql_currency`` does not list. A bare ``$`` is its own
#: case there (USD); a dollar with a country letter is not a US dollar.
_MARKS = {
    "S$": "SGD",
    "SG$": "SGD",
    "A$": "AUD",
    "AU$": "AUD",
    "C$": "CAD",
    "CA$": "CAD",
    "HK$": "HKD",
    "NT$": "TWD",
    "NZ$": "NZD",
    "US$": "USD",
    "RP": "IDR",
    "RS": "INR",
    "\u20b9": "INR",
    "\u20a9": "KRW",
    "\u0e3f": "THB",
    "\u20ab": "VND",
    "\u20b1": "PHP",
    "\u00a5": "\u00a5",
}
#: A size word after the number. ``m`` is metres or millions: both are accepted.
_SIZES = {
    "k": (1e3,),
    "m": (1.0, 1e6),
    "mn": (1e6,),
    "mil": (1e6,),
    "million": (1e6,),
    "b": (1.0, 1e9),
    "bn": (1e9,),
    "billion": (1e9,),
}
PERCENT = "%"

_CORE = re.compile(r"\d(?:.*\d)?", re.DOTALL)
_PLAIN = re.compile(r"\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_COMMA_GROUPS = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?")
_LAKH = re.compile(r"\d{1,2}(?:,\d{2})+,\d{3}(?:\.\d+)?")
_DOT_GROUPS = re.compile(r"\d{1,3}(?:\.\d{3})+,\d+|\d{1,3}(?:\.\d{3}){2,}")
_DECIMAL_COMMA = re.compile(r"\d+,\d{1,2}|\d+,\d{4,}")
_SPACED = re.compile(r"\d{1,3}(?:[ '\u2019]\d{3})+(?:[.,]\d+)?")
#: A plain decimal that is also a whole number with a dot for thousands.
_DOT_OR_GROUP = re.compile(r"[+-]?\d{1,3}\.\d{3}")


@dataclass(frozen=True)
class Reading:
    """The number a cell states. ``values`` holds each honest value of one writing."""

    values: tuple[float, ...]
    #: A currency code, ``%``, or the unit word as written. None: no mark.
    mark: str | None = None
    #: The mark is a currency or a percent sign, not a word this module does not know.
    known_mark: bool = True
    #: True for a decimal comma or dot thousands, False for the other way, None: neither.
    decimal_comma: bool | None = None


def _number(core: str) -> tuple[float, bool | None] | None:
    if _PLAIN.fullmatch(core):
        return float(core), (False if "." in core else None)
    if _COMMA_GROUPS.fullmatch(core) or _LAKH.fullmatch(core):
        return float(core.replace(",", "")), (False if "." in core else None)
    if _DOT_GROUPS.fullmatch(core):
        return float(core.replace(".", "").replace(",", ".")), True
    if _DECIMAL_COMMA.fullmatch(core):
        return float(core.replace(",", ".")), True
    if _SPACED.fullmatch(core):
        joined = re.sub(r"[ '\u2019]", "", core)
        return float(joined.replace(",", ".")), (True if "," in joined else None)
    return None


def _currency(word: str) -> str | None:
    from dms_executor.sql_currency import _iso_from_value

    text = word.strip().rstrip(".").upper()
    return _MARKS.get(text) or _iso_from_value(text)


def read_cell(text: str) -> Reading | None:
    """The number ``text`` states, or None when it states none."""
    raw = unicodedata.normalize("NFKC", str(text)).replace("\u2212", "-").strip()
    found = _CORE.search(raw)
    if found is None:
        return None
    core, before, after = found.group(0), raw[: found.start()], raw[found.end() :]
    if before.lstrip("+-( ") == ".":
        core, before = f"0.{core}", before.replace(".", "")
    got = _number(core)
    if got is None:
        return None
    value, comma = got
    tail = after.strip()
    # ``500.-`` and ``500/-`` close an amount, they do not make it negative.
    closed = re.match(r"^[.,/]\s*-+", tail)
    if closed:
        tail = tail[closed.end() :]
    negative = ("(" in before and ")" in after) or "-" in before or tail.startswith("-")
    sign = -1.0 if negative else 1.0
    words = [w for w in (re.sub(r"[()+\-]", " ", p).strip(" .:") for p in (before, tail)) if w]
    mark: str | None = None
    known = True
    sizes: tuple[float, ...] = (1.0,)
    for word in words:
        code = PERCENT if word == PERCENT else _currency(word)
        if code is not None:
            mark, known = code, True
        elif word is words[-1] and tail and word.casefold() in _SIZES:
            sizes = _SIZES[word.casefold()]
        elif mark is None:
            mark, known = word.casefold().rstrip("s"), False
    values = tuple(sign * value * size for size in sizes)
    if mark == PERCENT:
        values += tuple(v / 100 for v in values)
    return Reading(values, mark, known, comma)


def dot_thousands(text: str) -> float | None:
    """``1.200`` read as 1200, for a column that writes a decimal comma elsewhere."""
    raw = str(text).strip()
    return float(raw.replace(".", "")) if _DOT_OR_GROUP.fullmatch(raw) else None


def agrees(reading: Reading, value: float | None, *, step: float = 0.0) -> bool:
    """The SQL's value for the cell is one the cell states. ``step``: the cast's rounding
    (1 for an integer type, 0.01 for two decimals)."""
    if value is None or not math.isfinite(value):
        return False
    return any(abs(value - v) <= max(1e-6 * abs(v), 1e-9, step) for v in reading.values)


__all__ = ["PERCENT", "Reading", "agrees", "dot_thousands", "read_cell"]
