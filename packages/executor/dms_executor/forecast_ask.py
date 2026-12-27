"""The model says when a question asks about months that have not happened (chat forecast).

On only when ``DMS_ML_STUDIO`` and ``DMS_STUDIO_WORKFLOWS`` are both the digit 1.
Off, the ``run_sql`` tool, the dispatch, the answer step and the envelope are
byte for byte as they were.

On, ``run_sql`` carries one more field, ``forecast``, which the model fills on
every statement. ``future_months`` is its own word on whether the person asks
about months that have not happened yet. When it is true, the model also names
the output columns of a monthly history (the month and the monthly total) and
how many months ahead. Nothing here reads the question: no word, phrase or
pattern decides.

Three outcomes, all decided from the model's field and the executed rows:

- ``future_months`` false, or no field: the ask goes the old way.
- ``future_months`` true, the declaration is whole, and the rows are that
  monthly history: the model is not asked to judge or word the answer. The
  server writes one fixed sentence (``history_sentence``), every check on the
  SQL, the grants and the masks still runs on the envelope, and the served
  answer carries ``forecast_request``. Netie's script fits the forecast in the
  chat block (``ml_forecast_script``). The model never writes a forecast figure.
- ``future_months`` true and the rows are not a declared monthly history (an
  average times three, the wrong columns, one row): the answer is refused in one
  sentence that says how to ask (``REFUSED_TEXT``).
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
#: The fewest months a served history holds. One row is a figure, not a history.
MIN_HISTORY_ROWS = 2
REFUSED_REASON = "forecast_needs_monthly_history"
#: The one sentence a refused future ask reads. English: the page has no other language.
REFUSED_TEXT = (
    "This asks about months that have not happened yet, and the query did not return "
    "a monthly history to forecast from, so no figure is shown. Ask for a forecast of "
    "one total per month, for example: forecast monthly sales for the next 3 months."
)
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "Fill this on every run_sql call. future_months says whether the person asks "
        "what a measure will be in months that have not happened yet (a forecast or "
        "projection), judged against the dates in the data, not today's date. "
        "When future_months is true, the SQL must return the monthly history and "
        "nothing else: one row per calendar month, oldest first, two columns: the "
        "month (the first day of the month as a date, or the month as YYYY-MM text) "
        "and the measure's total for that month. Write it as one plain GROUP BY over "
        "the month, with no window function, no average over months and no "
        "multiplying: Netie fits and tests the forecast from those rows with its own "
        "code and shows it beside the history. Do not write forecast figures. "
        "answers_question is then about the history: true when these rows are the "
        "monthly history of the measure the person asked about."
    ),
    "properties": {
        "future_months": {
            "type": "boolean",
            "description": (
                "true when the person asks about months that have not happened yet. "
                "false for every question about the past or the present."
            ),
        },
        "month_column": {
            "type": "string",
            "description": (
                "When future_months is true: the output column holding the month (a "
                "date, YYYY-MM text or a YYYYMM number). When the month is in two columns, "
                "the one holding the month number 1 to 12."
            ),
        },
        "year_column": {
            "type": "string",
            "description": (
                "Only when the month is in two output columns: the one holding the year. "
                "Leave it out otherwise."
            ),
        },
        "value_column": {
            "type": "string",
            "description": (
                "When future_months is true: the output column holding the monthly total."
            ),
        },
        "months_ahead": {
            "type": "integer",
            "minimum": 1,
            "description": (
                "When future_months is true: how many months ahead the person asked "
                f"for, as asked, even above {MAX_MONTHS_AHEAD}. 3 when not said."
            ),
        },
    },
    "required": ["future_months"],
    "additionalProperties": False,
}


#: This ask's whole declaration while its envelope is built. Reset when ``stamp`` runs.
_DECLARED: ContextVar[dict[str, Any] | None] = ContextVar("forecast_declared", default=None)


#: Where the statement's tables are, set by the path that ran it (``note_reads``).
#: ``lake``: tables DMS holds itself (an upload, a daily copy). The forecast block reads
#: them again. ``live``: a connected source asked where it is. ``other``: anything else
#: (the Space's people map). The plain path reads the lake only.
LAKE, LIVE, OTHER = "lake", "live", "other"
LIVE_REASON = "forecast_needs_daily_copy"
#: The words of the sources page: "Live" and "Daily copy", under Sources.
LIVE_TEXT = (
    "A forecast needs a daily copy of this table. An admin can switch it on under Sources."
)
MONTHS_REASON = "forecast_months_unread"
#: The declared month column holds cells that are not months. Not "no history".
MONTHS_TEXT = (
    "The month column could not be read as months, so no forecast is shown. Ask for one "
    "total per month, with the month as a date or as text such as 2025-07."
)
PROJECTED_REASON = "forecast_months_after_data"


def note_reads(state: Any, where: str) -> None:
    """Keep where the last executed statement's tables are: ``LAKE``, ``LIVE`` or ``OTHER``."""
    state.forecast_reads = where


def _reads(state: Any) -> str:
    return str(getattr(state, "forecast_reads", LAKE) or LAKE)


def history_for_forecast() -> bool:
    """True while the envelope of an ask whose model declared a whole forecast is built.

    The served answer is then the history the forecast is fitted from, not a
    forecast. Only the model's field sets it; no question text is read.
    """
    return enabled() and _DECLARED.get() is not None


def history_last_year(rows: Sequence[Any] | None) -> int | None:
    """The year of the last month in ``rows`` while a declared history's envelope is built.

    None otherwise (always with the flags off). A year after it is the year the forecast
    looks into, not one the history leaves out. Cells only; the question is never read.
    """
    if not history_for_forecast():
        return None
    from dms_executor.ml_forecast_script import month_of

    declared = _DECLARED.get() or {}
    month, year = declared.get("month_column"), declared.get("year_column")
    found = [
        month_of(dict(row), str(month), year)
        for row in rows or []
        if isinstance(row, Mapping) and month
    ]
    if not found or None in found:
        return None
    return max(ym for ym in found if ym is not None)[0]


def enabled() -> bool:
    """Both flags are the exact digit 1."""
    return all(os.environ.get(name) == "1" for name in FLAGS)


def with_field(tools: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``tools`` with the ``forecast`` field on ``run_sql``, required. Unchanged when off."""
    if not enabled():
        return [dict(tool) for tool in tools]
    out: list[dict[str, Any]] = []
    for tool in tools:
        fn = tool["function"]
        if fn["name"] == "run_sql":
            params = fn["parameters"]
            params = {
                **params,
                "properties": {**params["properties"], FIELD: _SCHEMA},
                "required": [*params.get("required", []), FIELD],
            }
            fn = {**fn, "parameters": params}
        out.append({**tool, "function": fn})
    return out


def on_run_sql(state: Any, args: Mapping[str, Any]) -> tuple[str, bool, bool] | None:
    """Keep what the model declared for this statement. A later statement replaces it.

    The field is required while the flags are on. A ``run_sql`` call whose field is
    missing, or whose ``future_months`` cannot be read, does not run: the model is
    told once to fill it. A second such call runs as an ordinary statement, and its
    rows decide (``settle``): months after the table's last date are a guess at the
    future, refused in one plain sentence; anything else is answered as always. An
    ordinary question is never refused only because the field was left out. Returns
    the tool reply when the statement must not run, else None.
    """
    if not enabled():
        return None
    said = parse(args.get(FIELD))
    state.forecast_said = said
    state.forecast_declared = said if said and "month_column" in said else None
    _DECLARED.set(state.forecast_declared)
    state.forecast_unknown = False
    if said is not None:
        state.forecast_unfilled = False
        return None
    if getattr(state, "forecast_told", False):
        # Told once already: it runs, and the shape of its rows decides.
        state.forecast_unfilled = False
        state.forecast_unknown = True
        return None
    state.forecast_told = True
    state.forecast_unfilled = True
    # It did not run, so the very same call sent again is the model's answer to the
    # reply, not a repeat: both tool loops then forget this call's key.
    state.repeat_ok = True
    return UNFILLED_REPLY, True, False


#: The tool reply to a ``run_sql`` call without a readable ``forecast`` field.
UNFILLED_REPLY = (
    '{"error": "forecast_field_missing: the forecast field was missing or '
    'future_months was not true or false", "next": "It did not run. Send run_sql '
    'again with forecast.future_months set to true or false. When it is true, also '
    'set month_column, value_column and months_ahead, and return the monthly '
    'history."}'
)
UNFILLED_REASON = "forecast_field_missing"
#: The line above an answer whose model left the field out twice. It holds no figure.
UNSAID_LINE = (
    "The AI did not say whether this looks ahead. The figures come straight from the query."
)
#: The one sentence an ask reads when the model was told to fill the field and ran nothing.
UNFILLED_TEXT = (
    "The query was not run because it did not say whether it asks about months that "
    "have not happened yet, so no figure is shown. Ask again."
)
#: The field left out twice, and the rows hold months after the table's last date.
PROJECTED_TEXT = (
    "The answer holds months after the last date in the table, so its figures would be "
    "a guess and none is shown. Ask for a forecast of one total per month, for example: "
    "forecast monthly sales for the next 3 months."
)
DATES_REASON = "forecast_dates_unread"
#: The months read, but the table's own dates under them could not be read.
DATES_TEXT = (
    "The dates in the table behind these months could not be read, so it cannot be "
    "checked that every month is whole and no forecast is shown. Ask for one total per "
    "month of the table's own date column."
)


def unfilled(state: Any) -> bool:
    """The model was told to fill the field, and no statement ran after that."""
    return (
        enabled()
        and bool(getattr(state, "forecast_unfilled", False))
        and not getattr(state, "rows", None)
    )


def parse(raw: Any) -> dict[str, Any] | None:
    """What the model said: None, ``{"future_months": False}``, or future with or without columns.

    A future ask whose columns are whole and well formed carries ``month_column``,
    ``value_column`` and ``months_ahead``. A field that names the columns but leaves
    out ``future_months`` is a future ask: naming a history to forecast says so.
    """
    if not isinstance(raw, Mapping):
        return None
    future = _flag(raw.get("future_months"))
    names: dict[str, Any] = {}
    for key in ("month_column", "value_column"):
        value = raw.get(key)
        if isinstance(value, str) and _IDENT.fullmatch(value):
            names[key] = value
    ahead = raw.get("months_ahead")
    if isinstance(ahead, float) and ahead.is_integer():
        ahead = int(ahead)
    whole = (
        len(names) == 2
        and isinstance(ahead, int)
        and not isinstance(ahead, bool)
        and ahead >= 1
    )
    if future is None:
        if not whole:
            return None
        future = True
    if not future:
        return {"future_months": False}
    if not whole or not isinstance(ahead, int):
        return {"future_months": True}
    out: dict[str, Any] = {
        "future_months": True,
        **names,
        "months_ahead": min(ahead, MAX_MONTHS_AHEAD),
    }
    year = raw.get("year_column")
    if isinstance(year, str) and _IDENT.fullmatch(year) and year != names["month_column"]:
        # The month in two columns: this one holds the year, month_column 1 to 12.
        out["year_column"] = year
    if ahead > MAX_MONTHS_AHEAD:
        # Asked for more than the forecast goes: it goes to the limit and says so.
        out["months_asked"] = ahead
    return out


def _flag(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str) and raw.strip().lower() in {"true", "false"}:
        return raw.strip().lower() == "true"
    return None


def monthly_history(rows: Sequence[Mapping[str, Any]] | None, declared: Mapping[str, Any]) -> bool:
    """The rows are the declared monthly history: each a distinct month and a number.

    At least ``MIN_HISTORY_ROWS`` rows, every row holds the declared columns, each
    month reads as a calendar month (a date, ``YYYY-MM``, ``YYYYMM``, or a year and a
    month number in two columns) and appears once, and each total is a number or
    empty. Cells only; the question is never read.
    """
    from dms_executor.ml_forecast_script import month_of, number

    if not rows or len(rows) < MIN_HISTORY_ROWS:
        return False
    month, value = str(declared["month_column"]), str(declared["value_column"])
    year = declared.get("year_column")
    seen: set[tuple[int, int]] = set()
    for row in rows:
        if not isinstance(row, Mapping) or month not in row or value not in row:
            return False
        if year is not None and year not in row:
            return False
        ym = month_of(dict(row), month, year)
        if ym is None or ym in seen:
            return False
        seen.add(ym)
        if row[value] is not None and number(row[value]) is None:
            return False
    return True


def serves_history(state: Any) -> bool:
    """A whole forecast was declared and the rows that came back are its monthly history."""
    if not enabled() or _reads(state) != LAKE:
        # A live source cannot be read again by the block, so its rows are no history.
        return False
    declared = getattr(state, "forecast_declared", None)
    if not declared:
        return False
    return monthly_history(getattr(state, "rows", None), declared)


def months_in_table(
    rows: Sequence[Mapping[str, Any]],
    month_column: str,
    span: Mapping[str, Any],
    year_column: str | None = None,
) -> bool:
    """Every month in the rows lies between the table's own first and last month.

    ``span`` is what ``ml_studio.read_dates`` read from the table. A month after the
    table's last date is a projected row, not history (last year's months moved a
    year ahead, a month column shifted forward). No span read: not shown.
    """
    from dms_executor.ml_forecast_script import month_of, year_month

    first, last = year_month(span.get("first_month")), year_month(span.get("last_month"))
    if first is None or last is None:
        return False
    for row in rows:
        ym = month_of(dict(row), month_column, year_column)
        if ym is None or not first <= ym <= last:
            return False
    return True


def check_table_dates(state: Any) -> None:
    """Drop a declared history whose months the table does not hold. Then it is refused.

    Runs once, after the model's last statement and before the answer is served. It
    reads the first and last date of the table under the declared month, with the
    same grant and PII checks as the forecast run. When the dates cannot be read, or
    a month in the rows lies outside them, the declaration is dropped: ``refusal``
    then gives the one plain sentence, which says which of the two it was, and no
    rows are served.
    """
    if not serves_history(state):
        return
    from dms_executor.ml_studio import read_dates

    declared = state.forecast_declared
    month = str(declared["month_column"])
    year = declared.get("year_column")
    span, why = read_dates(
        str(getattr(state, "space_id", "") or ""), str(state.sql or ""), month, year_column=year
    )
    if why:
        state.forecast_dropped = DATES_REASON
    elif not months_in_table(state.rows or [], month, span, year):
        state.forecast_dropped = REFUSED_REASON
    else:
        return
    state.forecast_declared = None
    _DECLARED.set(None)


def projects_months(state: Any) -> bool:
    """The rows hold a month after the last date of the table they were read from.

    For a statement whose model left the field out twice: its rows are judged by
    their shape, never by words. Each output column whose cells all read as months
    is checked against the table's own dates (``ml_studio.read_dates``, through the
    path's own runner when it set one). A column whose dates cannot be read says
    nothing either way.
    """
    from dms_executor.ml_forecast_script import year_month
    from dms_executor.ml_studio import read_dates

    rows = [r for r in getattr(state, "rows", None) or [] if isinstance(r, Mapping)]
    if not rows:
        return False
    sql = str(getattr(state, "sql", "") or "")
    space = str(getattr(state, "space_id", "") or "")
    for column in rows[0]:
        cells = [r.get(column) for r in rows if r.get(column) is not None]
        months = [year_month(c) for c in cells]
        if not cells or None in months:
            continue
        span, why = read_dates(space, sql, str(column), run=getattr(state, "forecast_run", None))
        last = year_month(span.get("last_month")) if not why else None
        if last is not None and any(m is not None and m > last for m in months):
            return True
    return False


def refused(state: Any) -> bool:
    """The model said future months, and the rows that came back are no declared history."""
    if not enabled():
        return False
    said = getattr(state, "forecast_said", None)
    if not said or said.get("future_months") is not True:
        return False
    if not getattr(state, "rows", None):
        return False
    return not serves_history(state)


def settle(state: Any) -> str:
    """After the model's last statement: ``history``, ``refused`` or "" (the ask goes on).

    The one place both ask paths decide a forecast. ``history``: the rows are a whole,
    real monthly history and the server has written the fixed sentence; the model is not
    asked to word it. ``refused``: ``refusal`` gives the one sentence; nothing is composed.
    "": no forecast was asked, and the model words the answer as always.
    """
    if not enabled() or not getattr(state, "rows", None):
        return ""
    check_table_dates(state)
    if serves_history(state):
        write_history_answer(state)
        return "history"
    if getattr(state, "forecast_unknown", False):
        # The field was left out twice: the rows' shape tells a guess at the future
        # (months after the table's last date) from an ordinary answer.
        state.forecast_projected = projects_months(state)
    return "refused" if refusal(state) else ""


def refusal(state: Any) -> tuple[str, str] | None:
    """(reason, sentence) when the ask is refused in one plain sentence, else None.

    Decided from the model's field, where the tables are, and the executed rows. The
    sentence is the server's, never the model's, and holds no figure.
    """
    if not enabled():
        return None
    if refused(state):
        if _reads(state) == LIVE:
            return LIVE_REASON, LIVE_TEXT
        if _months_unread(state):
            return MONTHS_REASON, MONTHS_TEXT
        if getattr(state, "forecast_dropped", None) == DATES_REASON:
            return DATES_REASON, DATES_TEXT
        return REFUSED_REASON, REFUSED_TEXT
    if getattr(state, "forecast_projected", False) and getattr(state, "rows", None):
        return PROJECTED_REASON, PROJECTED_TEXT
    if (
        unfilled(state)
        and not getattr(state, "asked", None)
        and not getattr(state, "model_error", None)
    ):
        return UNFILLED_REASON, UNFILLED_TEXT
    return None


def _months_unread(state: Any) -> bool:
    """A whole declaration whose columns are in the rows, and a month cell that is no month."""
    from dms_executor.ml_forecast_script import month_of

    said = getattr(state, "forecast_said", None) or {}
    rows = getattr(state, "rows", None) or []
    month, year = said.get("month_column"), said.get("year_column")
    needed = [c for c in (month, year) if c]
    if not month or not rows:
        return False
    if not all(isinstance(r, Mapping) and all(c in r for c in needed) for r in rows):
        return False
    return any(month_of(dict(r), month, year) is None for r in rows)


def history_sentence(rows: Sequence[Any], asked: int | None = None) -> str:
    """The fixed sentence above a served history. Written by the server, never the model.

    ``asked`` is how many months ahead the model said the person asked for. More than
    ``MAX_MONTHS_AHEAD``: the sentence says the forecast stops at that limit.
    """
    count = len(rows)
    noun = "row" if count == 1 else "rows"
    text = f"Monthly history, {count} {noun}. The forecast block is below."
    if asked is not None and asked > MAX_MONTHS_AHEAD:
        text += (
            f" A forecast goes at most {MAX_MONTHS_AHEAD} months ahead, so it shows "
            f"{MAX_MONTHS_AHEAD} months, not {asked}."
        )
    return text


def write_history_answer(state: Any) -> None:
    """Put the fixed sentence on the state in place of a model's answer. No model call."""
    declared = getattr(state, "forecast_declared", None) or {}
    text = history_sentence(state.rows or [], declared.get("months_asked"))
    state.answer = state.answer_src = text
    state.explanation = state.explanation_src = ""
    state.caveats = state.caveats_src = ""
    state.chart_hint = state.chart_src = ""


def stamp(env: dict[str, Any], state: Any) -> dict[str, Any]:
    """Add ``forecast_request`` to a served answer whose rows are the declared history."""
    if not enabled():
        return env
    _DECLARED.set(None)
    if getattr(state, "forecast_unknown", False):
        # Served or not, the record says the model never said whether it was a forecast.
        noted = env.get("assumptions")
        if isinstance(noted, list) and UNFILLED_REASON not in noted:
            noted.append(UNFILLED_REASON)
        text = env.get("text")
        if env.get("abstained") is not True and isinstance(text, str) and text.strip():
            # A served answer says, above it, that the model never said.
            env["text"] = f"{UNSAID_LINE}\n\n{text}"
    declared = getattr(state, "forecast_declared", None)
    if not declared or env.get("abstained") is True:
        return env
    rows = env.get("rows")
    sql = env.get("sql_used")
    if not isinstance(rows, list) or not isinstance(sql, str) or not sql.strip():
        return env
    if not monthly_history(rows, declared):
        said = env.get("assumptions")
        if isinstance(said, list):
            said.append("forecast_request_dropped: the rows are not the declared monthly history")
        return env
    env["forecast_request"] = {
        "month_column": declared["month_column"],
        "value_column": declared["value_column"],
        "months_ahead": declared["months_ahead"],
        "sql": sql,
    }
    if declared.get("year_column"):
        env["forecast_request"]["year_column"] = declared["year_column"]
    return env
