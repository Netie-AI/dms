"""The model declares whether its result is what the person asked for (UNANSWERABLE-01).

A figure that traces to a row can still answer another question: asked for a churn
rate, the model counted employees, said so in a column alias, and the person read
"The result is 9." (dms#1088). No gate over figures can see that. The model can, so
``run_sql`` and ``return_answer`` make it say so in a field DMS reads:

- ``answers_question`` false is a limit. The statement does not run, or its rows are
  taken off the answer, and the person is told the data does not hold it.
- ``sentence`` and ``measures`` are the model's own words for the figure, in the
  person's language. DMS writes the executed cell into them.

A declaration is the model's word, not a check of it. ``answer_check`` is the second
opinion. No question text is read here (DR-0012).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from dms_executor import period_used

FIELD = "answers_question"
MAX_WORDING = 300
_ANSWERS = {
    "type": "boolean",
    "description": (
        "true when this result is what the person asked for, also under an assumption "
        "you state. false when the granted data does not hold what they asked for and "
        "this result measures something else, however close. DMS does not show a "
        "figure you mark false."
    ),
}
_RUN_FIELDS: dict[str, Any] = {
    "measures": {
        "type": "string",
        "description": (
            "What the result measures, as a short noun phrase in the language of the "
            "question, with no figures, dates or column names, for example: average days "
            "from order to shipment."
        ),
    },
    "unit": {
        "type": "string",
        "description": (
            "The unit of the figure: the currency the data holds it in (as the schema or "
            "rows write it), or a word such as days, orders or kg. Empty for a plain "
            "number or a percentage column."
        ),
    },
    "period_from": {
        "type": "string",
        "description": (
            "When the person asked about a period (a named one or a relative one such as "
            "last month): its first day, YYYY-MM-DD, counted from today. Empty when they "
            "named no period."
        ),
    },
    "period_to": {
        "type": "string",
        "description": "The last day of that period, YYYY-MM-DD. Empty when period_from is.",
    },
    FIELD: _ANSWERS,
    "sentence": {
        "type": "string",
        "description": (
            "Write no date or period in it: DMS states the dates itself. "
            "When the result is one single number: the sentence the person will read, in "
            "the language of the question, with {f1} where the number goes, for example: "
            "Orders took {f1} days to ship on average. DMS writes the number in. State "
            "nothing else you have not seen. Empty when the result has more than one value."
        ),
    },
}


def run_sql_tool(tools: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``tools`` with the declaration added to ``run_sql``, after the SQL it is about."""
    out: list[dict[str, Any]] = []
    for tool in tools:
        fn = tool["function"]
        if fn["name"] == "run_sql":
            schema = fn["parameters"]
            schema = {
                **schema,
                "properties": {**schema["properties"], **_RUN_FIELDS},
                "required": [*schema["required"], *_RUN_FIELDS],
            }
            fn = {**fn, "parameters": schema}
        out.append({**tool, "function": fn})
    return out


def answer_field() -> dict[str, Any]:
    return dict(_ANSWERS)


def _said_no(args: Mapping[str, Any]) -> bool:
    raw = args.get(FIELD)
    return raw is False or (isinstance(raw, str) and raw.strip().lower() == "false")


def _words(raw: Any) -> str:
    return " ".join(str(raw or "").split())[:MAX_WORDING]


def _key(sql: Any) -> str:
    return " ".join(str(sql or "").split()).casefold()


def on_run_sql(state: Any, args: Mapping[str, Any]) -> tuple[str, bool, bool] | None:
    """Keep the declaration. A tool reply when the statement must not run, else None.

    The first no goes back to the model, which may have a better query or can say what
    is missing. A second one ends the loop. The same statement sent again is still a no,
    whatever it now declares.
    """
    key = _key(args.get("sql"))
    if not _said_no(args) and key not in state.declared_no_sql:
        state.not_held = None
        state.measures = _words(args.get("measures"))
        state.sentence = _words(args.get("sentence"))
        state.unit = _words(args.get("unit"))
        state.period = period_used.window(args.get("period_from"), args.get("period_to"))
        return None
    again = state.not_held is not None or key in state.declared_no_sql
    state.declared_no_sql.add(key)
    state.not_held = _words(args.get("measures")) or (state.not_held or "")
    return (
        json.dumps(
            {
                "error": "does_not_answer: you marked this query as not answering the question",
                "next": (
                    "It did not run. If the granted data holds what was asked, send a "
                    "different query that measures it. Otherwise call ask_person with why "
                    "not_in_data: say what is missing, and give the closest question the "
                    "data can answer."
                ),
            }
        ),
        True,
        again,
    )


def close(state: Any) -> None:
    """A loop that ended on a declared no tells the person, in place of a failed query."""
    if state.not_held is None or state.rows or state.asked or state.stopped_ungranted:
        return
    if state.about or state.spelled:
        return
    state.asked = _not_in_data(state, "", state.not_held)


def on_answer(state: Any, reply: Mapping[str, Any]) -> bool:
    """True when ``return_answer`` declared a no: the rows are taken off the answer."""
    from dms_executor.plain_path import _tool_calls

    for call in _tool_calls(reply):
        if call["name"] == "return_answer" and _said_no(call["args"]):
            said = str(call["args"].get("direct_answer") or "")
            state.asked = _not_in_data(state, said, state.measures)
            state.rows = state.rows_masked = state.result = state.sql = None
            state.join_basis = []
            state.failed = ""
            return True
    return False


def _not_in_data(state: Any, said: str, measures: str) -> dict[str, Any]:
    from dms_executor.plain_path import _UNSTATED, _asked

    said = "" if "{f" in said or "DMSMASK_" in said else said
    asked = _asked(state, {"why": "not_in_data", "message": said})
    close_by = _asked(state, {"why": "not_in_data", "message": measures})["message"]
    canned = _UNSTATED["not_in_data"]
    if asked["message"] == canned and close_by != canned and "DMSMASK_" not in close_by:
        asked["message"] = f"{canned} The closest it can show: {close_by.rstrip('.')}."
    return asked


def keep_words(state: Any, reply: Mapping[str, Any]) -> None:
    """A statement DMS re-ran was never declared, so the answer call may name the figure."""
    from dms_executor.plain_path import _tool_calls

    for call in _tool_calls(reply):
        if call["name"] != "return_answer":
            continue
        args = call["args"]
        state.measures = state.measures or _words(args.get("measures"))
        state.unit = state.unit or _words(args.get("unit"))


def answer_words() -> dict[str, Any]:
    return {key: dict(_RUN_FIELDS[key]) for key in ("measures", "unit")}


def unit_of(state: Any) -> str:
    """The declared unit. A currency must be one the schema, SQL or question writes."""
    unit = str(getattr(state, "unit", "") or "").strip(" .:")
    if not unit or len(unit) > 12 or any(ch.isdigit() for ch in unit) or "DMSMASK" in unit:
        return ""
    if len(unit) > 3:
        return unit
    messages = getattr(state, "messages", None) or []
    heard = f"{messages[0].get('content') if messages else ''} {getattr(state, 'sql', '')} "
    heard += str(getattr(state, "question", ""))
    words = {w.casefold() for w in re.split(r"[^A-Za-z$€£¥]+", heard)}
    return unit if unit.casefold() in words else ""


def with_unit(figure: str, unit: str) -> str:
    """``RM 190,922.93`` and ``12 days``."""
    if not unit:
        return figure
    money = len(unit) <= 3 and (unit.isupper() or not unit.isalpha())
    return f"{unit} {figure}" if money else f"{figure} {unit}"


def scalar_sentence(state: Any, value: Decimal) -> str:
    """The model's own words around the one figure a query returned, or empty.

    Every other quantity in those words must be the person's own, in digits or in
    words: they were written before the query ran.
    """
    from dms_executor.plain_figures import lone_figure, numbers_backed
    from dms_executor.plain_path import _figures_said

    asked = str(getattr(state, "question", "") or "")
    label = str(getattr(state, "measures", "") or "").rstrip(" .:")
    sentence = str(getattr(state, "sentence", "") or "")
    candidates = [sentence if sentence.count("{f1}") == 1 else ""]
    plain = f"{label[:1].upper()}{label[1:]}: {with_unit('{f1}', unit_of(state))}."
    candidates.append(plain if label else "")
    for wording in candidates:
        rest = wording.replace("{f1}", " ")
        if not wording or "{" in rest or "}" in rest or "DMSMASK_" in rest:
            continue
        text = wording.replace("{f1}", lone_figure(value))
        if _figures_said(rest) <= _figures_said(asked) and numbers_backed(
            text, [{"value": value}], question=asked
        ):
            return text
    return ""


__all__ = [
    "FIELD",
    "answer_field",
    "answer_words",
    "keep_words",
    "unit_of",
    "with_unit",
    "close",
    "on_answer",
    "on_run_sql",
    "run_sql_tool",
    "scalar_sentence",
]
