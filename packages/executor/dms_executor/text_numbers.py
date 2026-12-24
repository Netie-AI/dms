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
#: A size word after the number. ``m`` alone is metres or millions, so both are accepted;
#: beside a currency, or in a column that writes one, it is a size only (``RM 1.2M``).
_SIZES = {
    "k": (1e3,),
    "m": (1.0, 1e6),
    "mn": (1e6,),
    "mil": (1e6,),
    "million": (1e6,),
    "b": (1.0, 1e9),
    "bn": (1e9,),
    "billion": (1e9,),
    "mio": (1e6,),
    "thousand": (1e3,),
}
#: Which side of an account an amount is on. The two sides have opposite signs.
_SIDES = frozenset({"cr", "dr"})
PERCENT = "%"

_CORE = re.compile(r"\d(?:.*\d)?", re.DOTALL)
_PLAIN = re.compile(r"\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_COMMA_GROUPS = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?")
_LAKH = re.compile(r"\d{1,2}(?:,\d{2})+,\d{3}(?:\.\d+)?")
_DOT_GROUPS = re.compile(r"\d{1,3}(?:\.\d{3})+,\d+|\d{1,3}(?:\.\d{3}){2,}")
_DECIMAL_COMMA = re.compile(r"\d+,\d{1,2}|\d+,\d{4,}")
_SPACED = re.compile(r"\d{1,3}(?:[ '\u2019]\d{3})+(?:[.,]\d+)?")
#: ``RS622`` is a stock code. The rupee is written ``Rs``.
_CODE = re.compile(r"(?:RS|RP)\d+")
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
    #: ``cr`` or ``dr`` when the cell says which side of the account it is on.
    side: str | None = None
    #: A size word with one meaning (``500K``): the column writes sizes.
    sized: bool = False
    #: ``1.2M`` with nothing in the column to say whether M is a size.
    undecided: bool = False

    @property
    def money(self) -> bool:
        return self.known_mark and self.mark not in (None, PERCENT)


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


def _one(word: str) -> str:
    """``boxes`` and ``box`` are one unit."""
    if word.endswith("es") and word[:-2].endswith(("x", "s", "z", "ch", "sh")):
        return word[:-2]
    return word[:-1] if word.endswith("s") and len(word) > 1 else word


def _minus(before: str) -> bool:
    """A minus in front of the amount. The one in ``INV-0012`` joins two parts of a name."""
    head, dash, _rest = before.partition("-")
    head = head.strip(" (")
    return bool(dash) and (not head or _currency(head) is not None)


def read_cell(text: str, *, money: bool = False) -> Reading | None:
    """The number ``text`` states, or None when it states none.

    ``money``: other cells of the column carry a currency mark or a plain size (``500K``),
    so ``1.2M`` is a size.
    """
    raw = unicodedata.normalize("NFKC", str(text)).replace("\u2212", "-").strip()
    found = _CORE.search(raw)
    if found is None or _CODE.fullmatch(raw):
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
    negative = ("(" in before and ")" in after) or _minus(before) or tail.startswith("-")
    sign = -1.0 if negative else 1.0
    mark: str | None = None
    side: str | None = None
    unknown: list[str] = []
    sizes: tuple[float, ...] = (1.0,)
    capital = False
    for part, last in ((before, False), (tail, True)):
        said = re.sub(r"[()+\-]", " ", part).strip(" .:")
        # ``US DOLLARS`` is one mark; ``M MYR`` is a size and a mark.
        for word in [said] if _currency(said) else said.split():
            low = word.casefold().strip(".")
            code = PERCENT if word == PERCENT else _currency(word)
            if code is not None:
                mark = code
            elif last and low in _SIZES:
                sizes, capital = _SIZES[low], word.isupper()
            elif low in _SIDES:
                side = low
            elif low:
                unknown.append(_one(low))
    if unknown and before[-1:].isalpha() and after[:1].isalpha():
        return None  # ``RM622XK``: letters run into both ends of the number, so it is a code
    known = mark is not None or not unknown
    if mark is None and unknown:
        mark = " ".join(unknown)
    if len(sizes) > 1 and (money or (known and mark not in (None, PERCENT))):
        sizes = sizes[1:]
    values = tuple(sign * value * size for size in sizes)
    if mark == PERCENT:
        values += tuple(v / 100 for v in values)
    if side is not None:
        values += tuple(-v for v in values)  # which side is the negative one is the SQL's to say
    sized = len(sizes) == 1 and sizes != (1.0,)
    return Reading(values, mark, known, comma, side, sized, capital and len(sizes) > 1)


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
