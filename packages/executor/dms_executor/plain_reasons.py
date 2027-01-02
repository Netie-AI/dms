"""DMS_PLAIN_REASONS. Default on.

On unless the raw value is the digit ``0``, as ``DMS_PLAIN_PATH`` is. A typed
bool is honoured as given. Unset is on (dms#980: a
refusal that says only "I could not complete a query" while the reason sits in
the notes is no answer).

PLAIN-REASONS-01 (dms#980). One table from a refusal's reason code to the
words a business user reads: one plain sentence, then the next step. It
rewords an outcome the ask already decided. It never decides one, reads no
question text and changes no badge, figure or row (DR-0012). The code itself
stays where it was: in ``assumptions``, on the reconfirm block and in audit.

Render points call this module through ``plain_refusal`` (a renderer that
takes a reason) or ``plain_text`` (a sentence already built). Off, both hand
back the render point's own sentence, byte for byte.

Four codes keep their own detail. A filter value that matches no row
(``value_not_found``) or only some spellings (``value_split``) keeps the
sentence that names the column and its stored values (rule 12), then gets the
next step. A figure over cells that were not read (``no_parseable_value``)
keeps how many and which. A busy AI service (``ov_busy``) keeps its retry seconds. None of
them shows the code.

No sentence carries an apostrophe: a one-letter table name must not appear as
a word in it (name_echo scrubs ungranted names from the envelope).
"""

from __future__ import annotations

import functools
import os
from collections.abc import Callable, Mapping
from typing import Any

FLAG = "DMS_PLAIN_REASONS"
#: A query that ran and returned no row. The plain path and the empty-result
#: guard in ``envelope`` render it under this code.
EMPTY_RESULT = "empty_result"

_MISSING = object()
#: Stage prefixes in front of a SQL-check code (``validate:``, ``checker:``).
_PREFIXES = ("validate:", "checker:")
#: Codes whose body is already a customer sentence with the stored values in it.
_VALUE_HEADS = frozenset({"value_not_found", "value_split", "no_parseable_value"})
#: ``FilterMiss`` says this when it may not list the column's stored values.
_WITHHELD = "are not shown here"
#: A check that could not run at all opens with this, whatever it checks.
_NOT_CHECKED = "I could not check"
_BUSY = "ov_busy"

# The next steps. Every sentence in the table ends with exactly one of these.
REPHRASE = "Try asking again in other words, naming what to measure and any filter you want."
CHOOSE = "Ask again and say which one you mean."
VALUES = "Ask again using a value exactly as it is stored in the data."
FILTERS = "Check the names, dates and spellings in your question, or ask again with fewer filters."
NARROW = "Ask a narrower question, for example one period or one group at a time."
STEWARD = "Ask the steward who manages this Space to set this up in Studio, then ask again."
GRANT = "Ask the steward who manages this Space to grant it in Studio, then ask again."
SOURCES = "Ask the steward who manages this Space to check its sources in Studio, then ask again."
RETRY = "Ask again in a minute."
ADMIN = "Ask again in a minute, and if it keeps happening, tell your administrator."
TOMORROW = "Ask again tomorrow, or ask your administrator to raise the limit."
SETUP = "Ask your administrator to check the setup for this Space, then ask again."
OWN_WORDS = "Ask again in your own words when you are ready."
SPACE = "Pick a Space, then ask again."
NOTED = "Nothing more is needed from you."
NEXT_STEPS = (
    REPHRASE,
    CHOOSE,
    VALUES,
    FILTERS,
    NARROW,
    STEWARD,
    GRANT,
    SOURCES,
    RETRY,
    ADMIN,
    TOMORROW,
    SETUP,
    OWN_WORDS,
    SPACE,
    NOTED,
)

_NO_FIGURE = "so I did not give a figure."
_UNGRANTED = f"The data this question needs has not been granted to this Space, {_NO_FIGURE}"
_NO_QUERY = f"I could not write a query for this question, {_NO_FIGURE}"
_EMPTY = "The query ran, but no records matched what you asked for, so there is no figure to give."
_TWO_WAYS = f"Your question can be read in more than one way, {_NO_FIGURE}"
_NO_ANSWER = f"I could not find an answer I can stand behind, {_NO_FIGURE}"

#: Code to (plain sentence, next step), grouped by next step.
_TABLE: dict[str, tuple[str, str]] = {}


def _group(step: str, whys: Mapping[str, str]) -> None:
    for code, why in whys.items():
        if code in _TABLE:
            raise ValueError(f"plain reason listed twice: {code}")
        _TABLE[code] = (why, step)


_group(
    ADMIN,
    {
        "call_count_unwritable": f"This server cannot write to its disk, {_NO_FIGURE}",
        "vault_locked": f"The vault is locked, {_NO_FIGURE}",
    },
)
_group(TOMORROW, {"tenant_budget_denied": f"The daily limit of AI calls is used up, {_NO_FIGURE}"})
_group(
    REPHRASE,
    {
        "abstain": _NO_ANSWER,
        "other": _NO_ANSWER,
        "unspecified": _NO_ANSWER,
        "ai_first_no_model_sql": _NO_QUERY,
        "generate": _NO_QUERY,
        "no_sql": _NO_QUERY,
        "incomplete_or_inconsistent_result": (
            "I could not verify a complete and consistent set of supporting figures, "
            "so I did not give a figure."
        ),
        "query_sql_empty": _NO_QUERY,
        "insights_no_sql_no_ranking": _NO_QUERY,
        "model_asks": f"I need one more detail before I can answer, {_NO_FIGURE}",
        "playbook_ask_back": f"I need one more detail before I can answer, {_NO_FIGURE}",
        "model_cannot": (
            f"The data this Space can read does not answer this question, {_NO_FIGURE}"
        ),
        "not_in_data": f"The data does not hold what the question asks for, {_NO_FIGURE}",
        "demo_scope": f"That question is outside the demo data, {_NO_FIGURE}",
        "no_plan": f"I could not work out how to answer this question, {_NO_FIGURE}",
        "no_candidate": f"Nothing I could check answers this question, {_NO_FIGURE}",
        "compile_failed": f"I could not build a query from the approved definitions, {_NO_FIGURE}",
        "arbiter_disagree": f"Two checks of the answer disagreed, {_NO_FIGURE}",
        "as_of": f"I could not apply the date you asked about, {_NO_FIGURE}",
        "checker": f"The answer did not pass a check, {_NO_FIGURE}",
        "judge_refused": f"The answer did not pass a required check, {_NO_FIGURE}",
        "envelope_demoted": f"The result did not pass its final check, {_NO_FIGURE}",
        "compile_without_ai": f"I had no checked query to compare the answer with, {_NO_FIGURE}",
        "compute_unsure": f"I could not check the calculation, {_NO_FIGURE}",
        "coverage_invalid": (
            "I could not tell which records the figure includes and which it leaves out, "
            + _NO_FIGURE
        ),
        "execute_failed": f"The query could not run, {_NO_FIGURE}",
        "explain": f"The database could not check the query, {_NO_FIGURE}",
        "explain_binder_error": (
            f"The query named something the database does not have, {_NO_FIGURE}"
        ),
        "explain_repair": f"The corrected query still did not fit the data, {_NO_FIGURE}",
        "schema_repair_exhausted": (
            f"I could not match the names in the query to the data, {_NO_FIGURE}"
        ),
        "missing_column": f"The query named a column that is not in the data, {_NO_FIGURE}",
        "missing_table": f"The query named a table that is not in the data, {_NO_FIGURE}",
        "function_missing": (
            f"The query used a calculation this database does not support, {_NO_FIGURE}"
        ),
        "syntax": f"The query was not valid, {_NO_FIGURE}",
        "type_mismatch": f"A value in the query had the wrong type for its column, {_NO_FIGURE}",
        "sql_not_analyzable": "I could not read the query, so I did not run it.",
        "sql_relation_unresolved": (
            "I could not tell which table the query reads, so I did not run it."
        ),
        "sql_dialect_unknown": (
            "The query was written for a kind of database I cannot check, so I did not run it."
        ),
        "multi_statement": (
            "The query held more than one statement, and I run only one read-only query, "
            "so I did not run it."
        ),
        "hostile_sql": "The safety check refused the query, so I did not run it.",
        "statement_not_allowed": (
            "That statement would change the data instead of reading it, so I did not run it."
        ),
        "reserved_param": "The query set a date that only the system may set, so I did not run it.",
        "held_sql_not_served": (
            f"The confirmed query could not run through the checked path, {_NO_FIGURE}"
        ),
        "loop_exhausted": (
            "I tried to correct the query several times and it still did not pass the checks, "
            + _NO_FIGURE
        ),
        "ladder_exhausted": (
            f"I tried every way I have to answer this and none passed the checks, {_NO_FIGURE}"
        ),
        "repeated_tool": "I kept repeating the same step without getting closer, so I stopped.",
        "tool_cap": "I used every step allowed for one question without an answer, so I stopped.",
        "identical_sql": "The corrected query was the same as the one that failed, so I stopped.",
        "figure_not_in_rows": (
            "The answer named a figure that is not in the query result, so I did not give it."
        ),
        "mask_token_leak": (
            "The answer held a placeholder for hidden personal data, so I did not give it."
        ),
        "placeholder_answer": (
            "The answer came back as a blank template with no real words, so I did not give it."
        ),
        "filter_dropped": f"A filter in your question was left out of the query, {_NO_FIGURE}",
        "filter_parse_failed": f"I could not read a filter in your question, {_NO_FIGURE}",
        "unhonored_qualifier": f"Part of your question was left out of the query, {_NO_FIGURE}",
        "ungrounded_qualifier": (
            f"Part of your question does not match anything in the data, {_NO_FIGURE}"
        ),
        "unrequested_offset": f"The query skipped rows you did not ask to skip, {_NO_FIGURE}",
        "shape_misfit": f"The query did not match the shape of your question, {_NO_FIGURE}",
        "intent_spec_mismatch": f"The query did not match what your question means, {_NO_FIGURE}",
        "intent_spec_unverified": f"I could not confirm what your question means, {_NO_FIGURE}",
        "rank_window_entity_mismatch": (
            f"The ranking did not match the thing you asked to rank, {_NO_FIGURE}"
        ),
        "rank_window_open_ended": f"The ranking had no clear end, {_NO_FIGURE}",
        "rank_window_unhandled_terms": (
            f"Your ranking uses a term I cannot apply to this data, {_NO_FIGURE}"
        ),
        "repeated_input": f"The query could count the same value more than once, {_NO_FIGURE}",
        "fanout_refused": f"That link would count the same records more than once, {_NO_FIGURE}",
        "answer_check": (
            "I ran a query, but a check found that its result does not answer your "
            f"question, {_NO_FIGURE} Say which figure, grouping or period you want."
        ),
        "fanout_grain": (
            f"This breakdown would spread one figure across its detail rows, {_NO_FIGURE}"
        ),
        # Says what was checked: rows with a renamed measure column are
        # dropped unread, so it cannot say none passed (VALIDATE-SENTENCE-02).
        "keep_gt_empty": (
            f"The query ran, but I could not confirm that any row passed the limit, {_NO_FIGURE}"
        ),
        "unknown_object": f"Your question names something this Space does not have, {_NO_FIGURE}",
        "unknown_column": (
            f"Your question names a field that is not defined for this Space, {_NO_FIGURE}"
        ),
        "year_not_certified": f"That year is not in the approved data, {_NO_FIGURE}",
        "predictive": (
            "Past data does not tell what will happen next, so I did not give a forecast."
        ),
        "pii": f"That asks for personal data this Space does not share, {_NO_FIGURE}",
        "uncertified_paraphrase": (
            f"That wording is not the approved form of the question, {_NO_FIGURE}"
        ),
        "currency_mismatch": (
            "The question and the data use different currencies, and no conversion between "
            f"them is approved, {_NO_FIGURE}"
        ),
        "pick_rewrite_failed": f"Your choice could not be applied to this question, {_NO_FIGURE}",
        "pick_rewrite_rejected": (
            f"Your choice led to a query that did not pass the checks, {_NO_FIGURE}"
        ),
        "pick_kind_unknown": "That choice is not one this card offers, so nothing ran.",
        "reading_missing": f"That option had no query to run, {_NO_FIGURE}",
        "reading_rejected": "That option did not pass the check, so I did not run it.",
        "def_validate": f"The query does not match the approved definitions, {_NO_FIGURE}",
    },
)
_group(
    CHOOSE,
    {
        "ambiguous_column": f"More than one field fits that name, {_NO_FIGURE}",
        "ambiguous_measure": f"More than one measure fits your question, {_NO_FIGURE}",
        "ambiguous_path": (
            f"There is more than one way to link the data for this question, {_NO_FIGURE}"
        ),
        "clarify_ambiguous": _TWO_WAYS,
        "vague_question": _TWO_WAYS,
        "two_readings": _TWO_WAYS,
        "unsure": f"This result was not checked against a second query, {_NO_FIGURE}",
        "measure_tie": f"Two measures fit your question equally well, {_NO_FIGURE}",
        "measure_unranked": f"No single measure stood out for your question, {_NO_FIGURE}",
        "value_split": (
            "A filter in your question matches only some spellings of a stored value, " + _NO_FIGURE
        ),
    },
)
_group(
    VALUES,
    {
        "value_lookalike": (
            f"A filter in your question leaves out similar stored values, {_NO_FIGURE}"
        ),
        "row_state_unlabelled": (
            f"The query counted the same figure two ways and I could not "
            f"tell which is which, {_NO_FIGURE}"
        ),
        "shared_name": (
            f"One name is held by more than one record, and they were counted apart, {_NO_FIGURE}"
        ),
        "value_not_found": (
            f"A filter in your question does not match any value stored in the data, {_NO_FIGURE}"
        ),
        "value_exists_pending": (
            f"I could not check that the values in your question exist in the data, {_NO_FIGURE}"
        ),
    },
)
_group(
    FILTERS,
    {
        EMPTY_RESULT: _EMPTY,
        "empty_result_unverified": _EMPTY,
        "submit_had_no_rows": f"The database returned no result for the query, {_NO_FIGURE}",
    },
)
_group(
    NARROW,
    {
        "budget": "This question used all the time allowed for one answer, so I stopped.",
        "budget_askback": (
            "This question needs more time than one answer allows, so I paused before giving "
            "a figure."
        ),
        "ov_ask_budget_exceeded": (
            f"This question used all the AI calls allowed for one answer, {_NO_FIGURE}"
        ),
        "budget_exceeded": "This request used all the time allowed for it, so I stopped.",
        "insights_call_cap": (
            "This question used all the analysis calls allowed for one answer, so I stopped."
        ),
        "statement_timeout": f"The query took longer than allowed, {_NO_FIGURE}",
        "serving_deadline_exceeded": (
            f"The answer did not finish in the time allowed, {_NO_FIGURE}"
        ),
    },
)
_group(
    STEWARD,
    {
        "unknown_measure": (
            f"This Space has no approved definition for what you asked to measure, {_NO_FIGURE}"
        ),
        "measure_proposed": (
            f"What you asked to measure is proposed but not yet approved, {_NO_FIGURE}"
        ),
        "no_declared_measure": (
            f"What you asked to measure is not defined for this Space, {_NO_FIGURE}"
        ),
        "missing_metric": f"No approved measure covers this question, {_NO_FIGURE}",
        "ungrounded_measure": (
            f"What you asked to measure is not tied to the data in this Space, {_NO_FIGURE}"
        ),
        "untyped_numeric": f"A number in the result has no unit, {_NO_FIGURE}",
        "revoked_measure": f"That measure was withdrawn, {_NO_FIGURE}",
        "measure_drift": f"A measure no longer matches its approved definition, {_NO_FIGURE}",
        "measure_link_mismatch": (
            f"The measure does not match the columns it is linked to, {_NO_FIGURE}"
        ),
        "definition_mismatch": f"The query does not match the approved definition, {_NO_FIGURE}",
        "missing_join": (
            f"The tables this question needs are not linked in this Space, {_NO_FIGURE}"
        ),
        "no_path": f"No approved link connects the data this question needs, {_NO_FIGURE}",
        "unknown_link": f"That link between tables is not approved for this Space, {_NO_FIGURE}",
        "unverified_join": (
            "The query links tables in a way that is not approved for this Space, " + _NO_FIGURE
        ),
        "undeclared_join": (
            f"That link between tables is not declared for this Space, {_NO_FIGURE}"
        ),
        "join_unconfirmed": (
            f"That link between tables is not confirmed for this Space, {_NO_FIGURE}"
        ),
        "not_in_ontology": (
            f"That item is not in the approved definitions for this Space, {_NO_FIGURE}"
        ),
        "missing_ontology": f"This Space has no approved definitions loaded yet, {_NO_FIGURE}",
        "ontology": f"The approved definitions for this Space could not be used, {_NO_FIGURE}",
        "ontology_unverified": (
            "The definitions for this Space have not been checked against the data yet, "
            + _NO_FIGURE
        ),
        "column_class_unsure": (
            f"I could not tell whether a field holds personal data, {_NO_FIGURE}"
        ),
    },
)
_group(
    GRANT,
    {
        "ungranted": _UNGRANTED,
        "sql_relation_not_granted": _UNGRANTED,
        "ungranted_table": _UNGRANTED,
        "sql_column_not_granted": (
            f"A field this question needs has not been granted to this Space, {_NO_FIGURE}"
        ),
        "path_not_allowed": _UNGRANTED,
        "plain_ask_back": (
            f"This question needs a table that has not been granted to this Space, {_NO_FIGURE}"
        ),
        "source_permission_denied": (
            f"Your account cannot query that connected source in this Space, {_NO_FIGURE}"
        ),
    },
)
_group(
    SOURCES,
    {
        "grant_unreadable": "I could not read which tables this Space may use, so no query ran.",
        "no_database": "I could not open the data for this Space, so no query ran.",
        "schema_unavailable": "I could not read the tables of this Space, so no query ran.",
        "warehouse_missing": (
            f"The data file for this Space is not available right now, {_NO_FIGURE}"
        ),
        "table_not_found": (
            f"That table is not in the sources this Space can read, {_NO_FIGURE}"
        ),
        "no_parseable_value": (
            "The column this figure reads holds no value that reads as a number or date for "
            f"the records you asked about, {_NO_FIGURE}"
        ),
    },
)
_group(
    RETRY,
    {
        _BUSY: f"The AI service is busy right now, {_NO_FIGURE}",
        "retry": f"This could not be answered just now, {_NO_FIGURE}",
        "model_timeout": f"The AI service did not answer in time, {_NO_FIGURE}",
        "generate_timeout": f"Writing the query took longer than allowed, {_NO_FIGURE}",
        "insights_timeout": f"The analysis took longer than allowed, {_NO_FIGURE}",
        "serving_deadline_reserve": (
            "Another answer was still running, so this one waited and did not finish."
        ),
        "serving_lease_cap": "Every answer slot is busy right now, so I did not start this one.",
        "serving_lease_queue_full": (
            "The queue for answers is full right now, so I did not start this one."
        ),
        "reading_lake_changed": (
            f"The data behind that option changed after it was offered, {_NO_FIGURE}"
        ),
    },
)
_group(
    ADMIN,
    {
        "figure_check_unavailable": (
            "I could not check the figures in that answer, so I did not give it."
        ),
        "ask_failed": f"The answer service did not return a result, {_NO_FIGURE}",
        "plain_first_no_result": (
            f"No query returned a result, {_NO_FIGURE}"
        ),
        "plain_first_refused": (
            f"The question cannot be answered from the data in this Space, {_NO_FIGURE}"
        ),
        "model_unreachable": f"I could not reach the AI service just now, {_NO_FIGURE}",
        "provider_failed": (
            f"The model provider did not return a reply, {_NO_FIGURE}"
        ),
        "turns_exhausted": (
            f"The answer used the turns allowed, {_NO_FIGURE}"
        ),
        "usage_limited": (
            f"The model provider is usage-limited, {_NO_FIGURE}"
        ),
        "insights_ai_error": f"The analysis service returned an error, {_NO_FIGURE}",
        "insights_refused": f"The analysis service turned this request down, {_NO_FIGURE}",
        "submit_failed": f"The query could not be sent to the database, {_NO_FIGURE}",
        "db_error": f"The database returned an error, {_NO_FIGURE}",
        "ontology_store_unavailable": (
            f"The approved definitions for this Space could not be loaded, {_NO_FIGURE}"
        ),
        "company_rules_unreadable": (f"The company rules cannot be read right now, {_NO_FIGURE}"),
        "cube_serve_rejected": (
            f"The approved measure query could not be run and checked, {_NO_FIGURE}"
        ),
        "ledger_append_failed": f"The answer could not be recorded in the audit log, {_NO_FIGURE}",
        "ledger_entry_missing": f"The audit log did not confirm the answer, {_NO_FIGURE}",
        "ledger_hash_missing": f"The audit log did not confirm the answer, {_NO_FIGURE}",
        "ticket_missing": f"The record of this failure was missing, {_NO_FIGURE}",
    },
)
_group(
    SETUP,
    {
        "insights_unarmed": (
            f"The analysis service is not switched on for this Space, {_NO_FIGURE}"
        ),
        "insights_unauthorized": (
            f"The analysis service did not accept the sign-in for this request, {_NO_FIGURE}"
        ),
        "insights_bearer_missing": (
            f"The analysis service had no sign-in for this request, {_NO_FIGURE}"
        ),
        "insights_bearer_insecure_transport": (
            f"The analysis service refused a connection that was not secure, {_NO_FIGURE}"
        ),
        "openvault_mint": f"A sign-in for this request could not be issued, {_NO_FIGURE}",
        "rules_off": f"The checked rules for this answer are switched off, {_NO_FIGURE}",
    },
)
_group(
    OWN_WORDS,
    {
        "clarify_neither": "You chose neither option, so nothing ran.",
        "reconfirm_no": "You said no to the suggested question, so nothing ran.",
    },
)
_group(SPACE, {"no_space": f"No Space was selected, {_NO_FIGURE}"})
_group(
    NOTED,
    {
        "missing_data": "You said data was missing from this answer, and it was logged for review.",
        "report_problem": "You reported a problem, and it was logged for review.",
        "too_slow": "You said this answer was too slow, and it was logged for review.",
        "wrong_grain": (
            "You said this answer was at the wrong level of detail, and it was logged for review."
        ),
        "wrong_number": "You said this figure was wrong, and it was logged for review.",
    },
)

#: The one table: reason code to the words a business user reads.
REASON_SENTENCES: dict[str, str] = {code: f"{why} {step}" for code, (why, step) in _TABLE.items()}
#: A code the table does not list. Never the code itself.
GENERIC = f"{_NO_ANSWER} {REPHRASE}"


def enabled(value: Any = _MISSING, *, env: Mapping[str, Any] | None = None) -> bool:
    """On unless the raw value is the digit ``0``. A bool is used as given."""
    if value is not _MISSING:
        if isinstance(value, bool):
            return value
        raw: Any = value
    else:
        bag = os.environ if env is None else env
        raw = bag.get(FLAG) if isinstance(bag, Mapping) else None
        if isinstance(raw, bool):
            return raw
    return raw is None or str(raw).strip() != "0"


def _split(reason: str) -> tuple[str, str]:
    """``(head, detail)``. Stage prefixes are dropped; the head is lower case."""
    text = str(reason or "").strip()
    while text.lower().startswith(_PREFIXES):
        text = text.split(":", 1)[1].strip()
    head, _, detail = text.partition(":")
    return head.strip().lower(), detail.strip()


def plain_sentence(reason: str) -> str:
    """The plain words for ``reason``, whatever the flag. An unknown code is ``GENERIC``."""
    head, detail = _split(reason)
    if head == "ungranted" and detail.lower() == "unparsed":
        # SQL the checker could not read, not a grant miss (VALIDATE-SENTENCE-01).
        head = "sql_not_analyzable"
    if head == _BUSY:
        from dms_core.ov_chat import busy_text, retry_from_reason

        return busy_text(retry_from_reason(f"{_BUSY}:{detail}"))
    if head in _VALUE_HEADS and detail:
        # F-TBD-110 / F-TBD-116: the detail names the column and its stored values.
        # Values the person may not see are not ones they can be told to copy.
        step = FILTERS if _WITHHELD in detail else _TABLE[head][1]
        if detail.startswith(_NOT_CHECKED):
            step = ADMIN  # nothing in the question caused it
        return f"{detail} {step}"
    return REASON_SENTENCES.get(head, GENERIC)


def plain_text(reason: str, text: str) -> str:
    """``text`` while the flag is off; the plain words for ``reason`` while it is on."""
    return plain_sentence(reason) if enabled() else text


def plain_refusal(render: Callable[[str], str]) -> Callable[[str], str]:
    """Wrap a reason renderer. Off, the renderer runs as written."""

    @functools.wraps(render)
    def wrapped(reason: str) -> str:
        if not enabled():
            return render(reason)
        return plain_sentence(reason)

    return wrapped


__all__ = [
    "EMPTY_RESULT",
    "FLAG",
    "GENERIC",
    "NEXT_STEPS",
    "REASON_SENTENCES",
    "enabled",
    "plain_refusal",
    "plain_sentence",
    "plain_text",
]
