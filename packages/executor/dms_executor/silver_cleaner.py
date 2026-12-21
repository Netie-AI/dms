"""Automated silver cleaner (FM-07) — default off, ``DMS_AUTO_SILVER_CLEAN=1``.

Generic, schema-agnostic CSV clean pass run before rows land in bronze:

* unwrap DynamoDB typed attributes (``{"S": "x"}``, ``{"N": "3"}`` ...)
* parse currency strings (``RM 1,234.50``, ``$1,200.00``, ``(45.00)``) to plain numerics
* normalise mixed date formats to ISO ``YYYY-MM-DD``
* drop exact duplicate rows, and (optionally) duplicates on caller-named key columns

No column names, customer names or fixed schemas are assumed. A column is only
rewritten when most of its non-blank values parse; anything that does not parse
is left untouched (abstain over invent). Ambiguous day/month slash dates are
left as-is rather than guessed.
"""

from __future__ import annotations

import csv
import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

FLAG = "DMS_AUTO_SILVER_CLEAN"
_COLUMN_PARSE_RATIO = 0.8

DYNAMO_TYPE_KEYS = frozenset({"S", "N", "B", "BOOL", "NULL", "SS", "NS", "BS", "L", "M"})


def silver_clean_enabled() -> bool:
    return os.environ.get(FLAG, "").strip().lower() in ("1", "true", "yes", "on")


# --------------------------------------------------------------------------- DynamoDB


def is_dynamo_typed(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and len(value) == 1
        and next(iter(value)) in DYNAMO_TYPE_KEYS
    )


def unwrap_dynamo(value: Any) -> Any:
    """Recursively unwrap a DynamoDB typed attribute; other values pass through."""
    if not is_dynamo_typed(value):
        return value
    (tag, inner), = value.items()
    if tag == "NULL":
        return None
    if tag == "N":
        return inner if isinstance(inner, str) else str(inner)
    if tag in ("NS",):
        return [unwrap_dynamo({"N": x}) for x in inner]
    if tag == "L":
        return [unwrap_dynamo(x) for x in inner]
    if tag == "M":
        return {k: unwrap_dynamo(v) for k, v in inner.items()}
    return inner


def _unwrap_cell(cell: str) -> str:
    text = cell.strip()
    if not (text.startswith("{") and text.endswith("}")):
        return cell
    try:
        parsed = json.loads(text)
    except ValueError:
        return cell
    if not is_dynamo_typed(parsed):
        return cell
    out = unwrap_dynamo(parsed)
    if out is None:
        return ""
    if isinstance(out, bool):
        return "true" if out else "false"
    if isinstance(out, (list, dict)):
        return json.dumps(out, sort_keys=True)
    return str(out)


# --------------------------------------------------------------------------- currency

_CCY_CODE = r"[A-Za-z]{2,3}"
_CCY_SYM = r"[$€£¥₹₩₫₱฿]"
_CURRENCY_RE = re.compile(
    rf"^\s*(?P<neg_paren>\()?\s*(?P<sign>[+-])?\s*"
    rf"(?:(?P<pre>{_CCY_SYM}|{_CCY_CODE})\.?\s*)?(?P<sign2>[+-])?\s*"
    rf"(?P<num>\d[\d,.\s']*\d|\d)"
    rf"\s*(?P<post>{_CCY_SYM}|{_CCY_CODE})?\s*(?P<close>\))?\s*$"
)


def _normalise_number(num: str) -> str | None:
    num = num.replace(" ", "").replace("'", "")
    last_comma, last_dot = num.rfind(","), num.rfind(".")
    if last_comma >= 0 and last_dot >= 0:
        dec_sep = "," if last_comma > last_dot else "."
    elif last_comma >= 0:
        # "1,234" / "1,234,567" are thousands; "12,5" / "1234,50" are decimals
        tail = num[last_comma + 1 :]
        dec_sep = "," if (num.count(",") == 1 and len(tail) != 3) else None
    elif last_dot >= 0:
        tail = num[last_dot + 1 :]
        dec_sep = "." if num.count(".") == 1 or len(tail) != 3 else None
        if num.count(".") > 1:
            dec_sep = None
    else:
        dec_sep = None
    if dec_sep:
        whole, _, frac = num.rpartition(dec_sep)
        if "," in whole and not re.fullmatch(r"\d{1,3}(?:,\d{3})+", whole):
            return None
        whole = re.sub(r"[.,]", "", whole)
        num = f"{whole}.{frac}"
    else:
        if "," in num and not re.fullmatch(r"\d{1,3}(?:,\d{3})+", num):
            return None
        num = re.sub(r"[.,]", "", num)
    return num if re.fullmatch(r"\d+(\.\d+)?", num) else None


def parse_currency(text: str) -> tuple[str, bool] | None:
    """Return ``(plain_decimal, had_marker)`` or ``None`` if not a numeric string.

    ``had_marker`` is True when the text carried a currency symbol/code,
    thousands separators or accounting parentheses (i.e. it was not already a
    plain number).
    """
    m = _CURRENCY_RE.match(text)
    if not m:
        return None
    pre, post = m.group("pre"), m.group("post")
    if pre and post:
        return None
    if bool(m.group("neg_paren")) != bool(m.group("close")):
        return None
    raw_num = m.group("num")
    token = pre or post
    if token and token.isalpha():
        # Letter codes (RM, USD) must be set apart or sit on a formatted number;
        # otherwise "ID001"-style identifiers would be coerced to numbers.
        spaced = re.search(rf"{re.escape(token)}\.?\s", text) or re.search(
            rf"\s{re.escape(token)}\s*\)?$", text
        )
        if not (spaced or re.search(r"[.,]", raw_num)):
            return None
    num = _normalise_number(raw_num)
    if num is None:
        return None
    try:
        dec = Decimal(num)
    except InvalidOperation:
        return None
    negative = bool(m.group("neg_paren")) or "-" in (m.group("sign") or "") + (
        m.group("sign2") or ""
    )
    marker = bool(pre or post or m.group("neg_paren") or "," in raw_num or " " in raw_num.strip())
    out = f"-{dec}" if negative and dec != 0 else str(dec)
    return out, marker


# --------------------------------------------------------------------------- dates

_MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}
_ISO_RE = re.compile(
    r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})"
    r"(?:[T ]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?$"
)
_SLASH_RE = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})$")
_DMY_NAME_RE = re.compile(r"^(\d{1,2})(?:st|nd|rd|th)?[\s-]+([A-Za-z]{3,9})\.?,?[\s-]+(\d{4})$")
_MDY_NAME_RE = re.compile(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})$")


def _mk(y: int, m: int, d: int) -> str | None:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def _parse_date_cell(text: str, order: str | None) -> tuple[str | None, str]:
    """Return (iso, kind). kind in {"iso","named","slash","none"}; slash needs ``order``."""
    t = text.strip()
    m = _ISO_RE.match(t)
    if m:
        return _mk(int(m.group(1)), int(m.group(2)), int(m.group(3))), "iso"
    m = _DMY_NAME_RE.match(t)
    if m and m.group(2).lower() in _MONTHS:
        return _mk(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1))), "named"
    m = _MDY_NAME_RE.match(t)
    if m and m.group(1).lower() in _MONTHS:
        return _mk(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2))), "named"
    m = _SLASH_RE.match(t)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if order == "dmy":
            return _mk(y, b, a), "slash"
        if order == "mdy":
            return _mk(y, a, b), "slash"
        return None, "slash"
    return None, "none"


def _slash_order(values: Sequence[str]) -> str | None:
    """Infer day/month order from the column's own evidence; ``None`` if ambiguous."""
    dmy = mdy = False
    for v in values:
        m = _SLASH_RE.match(v.strip())
        if not m:
            continue
        a, b = int(m.group(1)), int(m.group(2))
        if a > 12 >= b:
            dmy = True
        elif b > 12 >= a:
            mdy = True
    if dmy and not mdy:
        return "dmy"
    if mdy and not dmy:
        return "mdy"
    return None


# --------------------------------------------------------------------------- report + driver


@dataclass
class SilverCleanReport:
    rows_in: int = 0
    rows_out: int = 0
    duplicates_removed: int = 0
    unwrapped_cells: int = 0
    currency_columns: list[str] = field(default_factory=list)
    date_columns: list[str] = field(default_factory=list)
    ambiguous_date_columns: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _blank(v: str) -> bool:
    return not v or not v.strip()


def _plan_columns(
    header: list[str], rows: list[list[str]]
) -> tuple[dict[int, str], dict[int, str | None], list[str]]:
    currency: dict[int, str] = {}
    dates: dict[int, str | None] = {}
    ambiguous: list[str] = []
    for i, name in enumerate(header):
        vals = [r[i] for r in rows if i < len(r) and not _blank(r[i])]
        if not vals:
            continue
        need = max(1, int(len(vals) * _COLUMN_PARSE_RATIO + 0.9999))
        cur = [parse_currency(v) for v in vals]
        if sum(c is not None for c in cur) >= need and any(c and c[1] for c in cur):
            currency[i] = name
            continue
        order = _slash_order(vals)
        kinds = [_parse_date_cell(v, order) for v in vals]
        ok = sum(1 for iso, _ in kinds if iso)
        if ok >= need and any(k != "iso" for _, k in kinds):
            dates[i] = order
            continue
        slash = sum(1 for _, k in kinds if k == "slash")
        if order is None and slash and (ok + slash) >= need:
            ambiguous.append(name)
    return currency, dates, ambiguous


def clean_rows(
    header: list[str],
    rows: list[list[str]],
    *,
    key_columns: Sequence[str] | None = None,
) -> tuple[list[list[str]], SilverCleanReport]:
    rep = SilverCleanReport(rows_in=len(rows))
    width = len(header)
    work: list[list[str]] = []
    for r in rows:
        r = list(r[:width]) + [""] * (width - len(r))
        for i, cell in enumerate(r):
            new = _unwrap_cell(cell)
            if new != cell:
                rep.unwrapped_cells += 1
                r[i] = new
        work.append(r)
    currency, dates, ambiguous = _plan_columns(header, work)
    rep.currency_columns = [header[i] for i in currency]
    rep.date_columns = [header[i] for i in dates]
    rep.ambiguous_date_columns = ambiguous
    for r in work:
        for i in currency:
            if not _blank(r[i]):
                parsed = parse_currency(r[i])
                if parsed:
                    r[i] = parsed[0]
        for i, order in dates.items():
            if not _blank(r[i]):
                iso, _ = _parse_date_cell(r[i], order)
                if iso:
                    r[i] = iso
    key_idx = [header.index(k) for k in (key_columns or ()) if k in header]
    seen: set[tuple[str, ...]] = set()
    out: list[list[str]] = []
    for r in work:
        norm = tuple(c.strip() for c in r)
        sig = tuple(norm[i].casefold() for i in key_idx) if key_idx else norm
        if sig in seen:
            continue
        seen.add(sig)
        out.append(r)
    rep.duplicates_removed = len(work) - len(out)
    rep.rows_out = len(out)
    return out, rep


def clean_csv_file(
    src: Path, dst: Path, *, key_columns: Sequence[str] | None = None
) -> SilverCleanReport:
    """Clean a header-first CSV into ``dst`` (UTF-8). Raises on unreadable input."""
    with src.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if header is None:
            dst.write_text("", encoding="utf-8")
            return SilverCleanReport()
        rows = [r for r in reader if any(not _blank(c) for c in r)]
    cleaned, rep = clean_rows(header, rows, key_columns=key_columns)
    with dst.open("w", encoding="utf-8", newline="") as out:
        w = csv.writer(out)
        w.writerow(header)
        w.writerows(cleaned)
    return rep


__all__ = [
    "FLAG",
    "SilverCleanReport",
    "clean_csv_file",
    "clean_rows",
    "is_dynamo_typed",
    "parse_currency",
    "silver_clean_enabled",
    "unwrap_dynamo",
]