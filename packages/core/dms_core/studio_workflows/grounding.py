"""Judge: every figure in an action card must already appear in the evidence.

This module does not write recommendations. It only extracts numbers and
refuses cards that invent figures the caller did not supply.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

_NUM = re.compile(
    r"(?<![A-Za-z_])[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?"
    r"|(?<![A-Za-z_])[-+]?\d+(?:\.\d+)?%?"
)

PRIORITIES = frozenset({"high", "medium", "low"})
NEXT_STEPS = frozenset({"deck", "action_connector", "follow_up_sql"})
_CARD_KEYS = (
    "title",
    "summary",
    "estimated_impact",
)


def canon_number(raw: str) -> str | None:
    """Strip grouping and a trailing percent. None when it is not a number."""
    text = raw.strip().rstrip("%").replace(",", "")
    if not text or text in {"+", "-"}:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    shown = format(value.normalize(), "f")
    if "." in shown:
        shown = shown.rstrip("0").rstrip(".")
    return shown or "0"


def numbers_in(text: str) -> set[str]:
    found: set[str] = set()
    for match in _NUM.finditer(text or ""):
        item = canon_number(match.group(0))
        if item is not None:
            found.add(item)
    return found


def _walk(value: Any, into: set[str]) -> None:
    if value is None:
        return
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float, Decimal)):
        item = canon_number(str(value))
        if item is not None:
            into.add(item)
        return
    if isinstance(value, str):
        into.update(numbers_in(value))
        return
    if isinstance(value, dict):
        for child in value.values():
            _walk(child, into)
        return
    if isinstance(value, (list, tuple)):
        for child in value:
            _walk(child, into)


def evidence_numbers(
    *,
    rows: list[dict[str, Any]] | None = None,
    forecast_summary: Any = None,
    verified_sql: str = "",
    columns: list[str] | None = None,
    as_of: str = "",
) -> set[str]:
    """Allowed figures come from executed rows only.

    ``forecast_summary``, SQL text, column names, and ``as_of`` are caller
    or query text. Walking them would let a client mint a figure.
    """
    del forecast_summary, verified_sql, columns, as_of
    found: set[str] = set()
    _walk(rows or [], found)
    return found


def evidence_is_sufficient(
    *,
    rows: list[dict[str, Any]] | None,
    forecast_summary: Any,
) -> bool:
    """Need at least one executed row. SQL or a summary alone is not enough."""
    del forecast_summary
    return bool(rows)


def card_invented_numbers(card: dict[str, Any], allowed: set[str]) -> list[str]:
    blob_parts = [str(card.get(key) or "") for key in _CARD_KEYS]
    blob_parts.extend(str(item) for item in card.get("rationale_numbers") or [] if item is not None)
    blob_parts.extend(str(item) for item in card.get("assumptions") or [] if item is not None)
    used = numbers_in(" ".join(blob_parts))
    return sorted(used - allowed)


def dump_evidence(
    *,
    question: str,
    forecast_summary: Any,
    verified_sql: str,
    columns: list[str] | None,
    rows: list[dict[str, Any]] | None,
    as_of: str,
) -> str:
    payload = {
        "forecast_summary": forecast_summary,
        "verified_sql": verified_sql,
        "columns": (columns or [])[:48],
        "rows": (rows or [])[:50],
        "as_of": as_of,
    }
    return (
        f"<question>\n{question}\n</question>\n"
        f"<evidence>\n{json.dumps(payload, default=str, ensure_ascii=True)}\n</evidence>"
    )
