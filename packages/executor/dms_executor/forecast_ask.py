"""The model says when a question asks for a forecast (chat forecast, flag pair).

On only when ``DMS_ML_STUDIO`` and ``DMS_STUDIO_WORKFLOWS`` are both the digit 1.
Off, the ``run_sql`` tool, the dispatch and the envelope are byte for byte as
they were.

On, ``run_sql`` carries one optional field, ``forecast``. The model fills it
when the person asks what will happen in coming months; then its SQL returns the
monthly history. Nothing here reads the question: no word, phrase or pattern
decides. The answer stays a normal history answer with its own badge and
source. The envelope gains ``forecast_request``: the columns the model named and
how many months ahead. The chat card starts a run from it; the run reads the
history again with the same SQL and Netie's script fits it (``ml_forecast_script``).
The model never writes a forecast figure.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from typing import Any

FIELD = "forecast"
FLAGS = ("DMS_ML_STUDIO", "DMS_STUDIO_WORKFLOWS")
MAX_MONTHS_AHEAD = 12
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "Fill this only when the person asks what a measure will be in coming months "
        "(a projection of the future). Leave it out for every question about the past "
        "or the present. When you fill it, the SQL must return the monthly history: "
        "one row per calendar month, oldest first, with three columns: the month as a "
        "date (the first day of the month), the measure's total for that month, and "
        "the latest date in the data for that month (MAX of the row date). Netie fits "
        "and tests the forecast from those rows and shows it beside your answer. Do not "
        "write forecast figures yourself."
    ),
    "properties": {
        "month_column": {
            "type": "string",
            "description": "Output column holding the month date.",
        },
        "value_column": {
            "type": "string",
            "description": "Output column holding the monthly total to forecast.",
        },
        "last_day_column": {
            "type": "string",
            "description": "Output column holding the latest date seen in that month.",
        },
        "months_ahead": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_MONTHS_AHEAD,
            "description": "How many months ahead the person asked for. 3 when not said.",
        },
    },
    "required": ["month_column", "value_column", "last_day_column", "months_ahead"],
    "additionalProperties": False,
}


#: This ask's declaration while its envelope is built. Reset when ``stamp`` runs.
_DECLARED: ContextVar[dict[str, Any] | None] = ContextVar("forecast_declared", default=None)


def history_for_forecast() -> bool:
    """True while the envelope of an ask whose model declared a forecast is built.

    The served answer is then the history the forecast is fitted from, not a
    forecast. Only the model's field sets it; no question text is read.
    """
    return enabled() and _DECLARED.get() is not None


def enabled() -> bool:
    """Both flags are the exact digit 1."""
    return all(os.environ.get(name) == "1" for name in FLAGS)


def with_field(tools: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``tools`` with the optional ``forecast`` field on ``run_sql``. Unchanged when off."""
    if not enabled():
        return [dict(tool) for tool in tools]
    out: list[dict[str, Any]] = []
    for tool in tools:
        fn = tool["function"]
        if fn["name"] == "run_sql":
            params = fn["parameters"]
            params = {**params, "properties": {**params["properties"], FIELD: _SCHEMA}}
            fn = {**fn, "parameters": params}
        out.append({**tool, "function": fn})
    return out


def on_run_sql(state: Any, args: Mapping[str, Any]) -> None:
    """Keep what the model declared for this statement. A later statement replaces it."""
    if not enabled():
        return
    state.forecast_declared = parse(args.get(FIELD))
    _DECLARED.set(state.forecast_declared)


def parse(raw: Any) -> dict[str, Any] | None:
    """The declaration when it is whole and well formed, else None."""
    if not isinstance(raw, Mapping):
        return None
    names = {}
    for key in ("month_column", "value_column", "last_day_column"):
        value = raw.get(key)
        if not isinstance(value, str) or not _IDENT.fullmatch(value):
            return None
        names[key] = value
    ahead = raw.get("months_ahead")
    if isinstance(ahead, float) and ahead.is_integer():
        ahead = int(ahead)
    if isinstance(ahead, bool) or not isinstance(ahead, int):
        return None
    if not 1 <= ahead <= MAX_MONTHS_AHEAD:
        return None
    return {**names, "months_ahead": ahead}


def stamp(env: dict[str, Any], state: Any) -> dict[str, Any]:
    """Add ``forecast_request`` to a served answer whose rows hold the declared columns."""
    if not enabled():
        return env
    _DECLARED.set(None)
    declared = getattr(state, "forecast_declared", None)
    if not declared or env.get("abstained") is True:
        return env
    rows = env.get("rows")
    sql = env.get("sql_used")
    if not isinstance(rows, list) or not rows or not isinstance(sql, str) or not sql.strip():
        return env
    first = rows[0] if isinstance(rows[0], Mapping) else {}
    wanted = (declared["month_column"], declared["value_column"], declared["last_day_column"])
    if any(name not in first for name in wanted):
        said = env.get("assumptions")
        if isinstance(said, list):
            said.append("forecast_request_dropped: the rows do not hold the declared columns")
        return env
    env["forecast_request"] = {**declared, "sql": sql}
    return env
