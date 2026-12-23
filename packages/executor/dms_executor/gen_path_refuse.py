"""GEN-PATH-REFUSE-01 — fail-closed named gap when the ontology cannot answer.

Compile already refuses unknown_measure / no_path. This module names that gap
on the customer envelope and treats a Cortex-ranked intended metric that does
not resolve onto the verified DMS ontology as the same refusal — never a
keyword bind or a confident badge.

Not GEN-03 ask_path 400 containment. Not COMPLETE.
"""

from __future__ import annotations

import os
from typing import Any

from cortex_client.compute import (
    query_plan_from_insights_ranking,
    ranking_is_noise,
    resolve_ranked_measure,
)

from dms_executor.ontology import Ontology
from dms_executor.plain_reasons import plain_refusal
from dms_executor.semantic_retrieve import intent_slots, load_measure_aliases

GAP_REASONS = frozenset(
    {
        "unknown_measure",
        "measure_proposed",
        "no_path",
        "unknown_object",
        "unknown_column",
        "ontology_unverified",
        "missing_metric",
        "missing_ontology",
        "missing_join",
        "fanout_refused",
        "ambiguous_path",
        "unknown_link",
        "coverage_invalid",
        "insights_unarmed",
        "insights_refused",
        "insights_unauthorized",
        "insights_timeout",
        "insights_call_cap",
        "insights_no_sql_no_ranking",
        "insights_ai_error",
        "insights_bearer_missing",
        "insights_bearer_insecure_transport",
        "unhonored_qualifier",
        "ungrounded_measure",
        # ONTO-DERIVE-01 (dms#277): a SQL-source Space's own ontology.
        "unverified_join",
        "no_declared_measure",
        "ontology_store_unavailable",
        "untyped_numeric",
        "ambiguous_measure",
        "rank_window_unhandled_terms",
        "ungrounded_qualifier",
        "rank_window_entity_mismatch",
        "rank_window_open_ended",
        "unrequested_offset",
        "loop_exhausted",
        "empty_result_unverified",
        "no_sql",
        "multi_statement",
        "warehouse_missing",
        # TOTAL-GUARD-01 (dms#531): an aggregate that can read one value twice.
        "repeated_input",
        # IMPOSSIBLE-FILTER-ZERO-01 (F-TBD-110): a string filter that matches no row.
        "value_not_found",
        # VALUE-VARIANT-SPLIT-01 (F-TBD-116): a filter that selects some spellings of a
        # stored value but not the others.
        "value_split",
        # PARSE-COVERAGE-01 (dms#947, DMS_PARSE_COVERAGE): an aggregate over a TRY_CAST
        # that parsed none of the rows it selected.
        "no_parseable_value",
    }
)

_GENERIC_ABSTAIN = (
    "I cannot certify an ontology-grounded query for that question, "
    "so I am not executing one."
)

#: Head-token (and a few full codes) to one customer sentence. Unknown codes
#: stay _GENERIC_ABSTAIN at runtime; the test fails if a build_abstain code
#: is missing. Not a question-text rule.
REASON_SENTENCES: dict[str, str] = {
    "abstain": "No figure was given, on purpose.",
    "ai_first_no_model_sql": "No model query was returned, so no figure was given.",
    "ambiguous_column": "More than one column fits that name, so no figure was given.",
    "ambiguous_measure": "More than one measure fits, so no figure was given until you choose.",
    "ambiguous_path": "More than one way to join the tables fits, so no figure was given.",
    "arbiter_disagree": "The checked results disagree, so no figure was given.",
    "as_of": "The as-of date could not be applied, so no figure was given.",
    "ask_failed": "The answer service did not return a result, so no figure was given.",
    "budget": "This question used the time allowed for one answer, so it stopped.",
    "budget_askback": (
        "There is a choice to continue or to narrow the question before a figure is given."
    ),
    "checker": "A result check did not pass, so no figure was given.",
    "clarify_ambiguous": "More than one reading fits, so no figure was given until you choose.",
    "clarify_neither": "You chose neither reading, so nothing ran. Ask it again in your own words.",
    "column_class_unsure": "A column's sensitivity could not be decided, so no figure was given.",
    "compile_without_ai": "There is no checked model query to agree with, so no figure was given.",
    "compute_unsure": "The calculation could not be checked, so no figure was given.",
    "coverage_invalid": (
        "The figure had no include, exclude, and unsure coverage, so it was not given."
    ),
    "cube_serve_rejected": (
        "The approved metric query could not be run and checked, so no figure was given."
    ),
    "currency_mismatch": (
        "The question and the data name different currencies, so no figure was given."
    ),
    "db_error": "The database returned an error, so no figure was given.",
    "definition_mismatch": (
        "The query does not match the approved definition, so no figure was given until you "
        "confirm it."
    ),
    "demo_scope": "That question is outside the demo data, so no figure was given.",
    "empty_result_unverified": (
        "The query returned nothing, and that empty result is not verified, so no figure was "
        "given."
    ),
    "envelope_demoted": "The result could not be certified, so no figure was given.",
    "execute_failed": "That reading could not be run, so no figure was given.",
    "explain": (
        "I cannot answer this: the database could not check the query. No figure was returned."
    ),
    "explain_repair": (
        "The fixed query still did not fit the data, so no figure was given until you choose."
    ),
    "fanout_grain": (
        "This breakdown would split a per-record figure across its detail rows, so no figure was "
        "given until you confirm."
    ),
    "fanout_refused": "That join would count the same row more than once, so no figure was given.",
    "filter_dropped": "A filter in the question was dropped, so no figure was given.",
    "filter_parse_failed": "A filter in the question could not be read, so no figure was given.",
    "function_missing": (
        "The query uses a function this database does not have, so no figure was given."
    ),
    "generate": "The query was not written, so no figure was given.",
    "generated_sql_not_served": (
        "The model wrote a query, but it did not pass the checks, so no figure was given."
    ),
    "grant_unreadable": "This Space's table list could not be read, so no figure was given.",
    "held_sql_not_served": (
        "The confirmed query did not run through the governed path, so no figure was given."
    ),
    "hostile_sql": (
        "I cannot answer this: the safety check refused the query. No figure was returned."
    ),
    "insights_ai_error": "The analysis service returned an error, so no figure was given.",
    "insights_bearer_insecure_transport": (
        "The analysis service refused an insecure connection, so no figure was given."
    ),
    "insights_bearer_missing": (
        "No credentials were available for the analysis service, so no figure was given."
    ),
    "insights_call_cap": "The analysis used its allowed calls, so no figure was given.",
    "insights_no_sql": "The model was asked for a query and returned none, so no figure was given.",
    "insights_no_sql_no_ranking": (
        "The analysis returned neither a query nor a ranking, so no figure was given."
    ),
    "insights_refused": "The analysis service refused the question, so no figure was given.",
    "insights_timeout": "The analysis took longer than the time limit, so no figure was given.",
    "insights_unarmed": "The analysis service was not turned on, so no figure was given.",
    "insights_unauthorized": (
        "The analysis service rejected the credentials, so no figure was given."
    ),
    "intent_spec_mismatch": (
        "The query does not match the intended meaning, so no figure was given."
    ),
    "intent_spec_unverified": "The intended meaning could not be verified, so no figure was given.",
    "join_unconfirmed": (
        "That join is not confirmed for this Space, so no figure was given until you say yes."
    ),
    "judge_refused": "A required check did not pass, so no figure was given.",
    "judge_unavailable": "The answer check could not run, so no figure was given.",
    "judge_unparseable": "The answer check gave no usable verdict, so no figure was given.",
    "ladder_exhausted": "The attempts to answer are used up, so no figure was given.",
    "loop_exhausted": "The attempts to repair the query are used up, so no figure was given.",
    "measure_drift": (
        "A measure does not match its approved definition, so no figure was given until you "
        "confirm it."
    ),
    "measure_link_mismatch": (
        "The measure does not match the linked columns, so no figure was given."
    ),
    "measure_proposed": "That measure is only a proposal, so no figure was given.",
    "measure_tie": "Two measures fit equally well, so no figure was given until you choose.",
    "measure_unranked": (
        "No measure stood out as the one to use, so no figure was given until you choose."
    ),
    "missing_column": "The query names a column that is not in the data, so no figure was given.",
    "missing_data": "You said data was missing from this answer. It was logged for review.",
    "missing_join": "A required join is missing, so no figure was given.",
    "missing_metric": "No metric is available for that question, so no figure was given.",
    "missing_ontology": "No approved model is loaded for this Space, so no figure was given.",
    "missing_table": "The query names a table that is not in the data, so no figure was given.",
    "model_unreachable": "I could not reach the model just now; ask again in a minute",
    "multi_statement": (
        "I cannot answer this: the query held more than one statement, and I run "
        "only one read-only query. No figure was returned."
    ),
    "no_candidate": "Nothing checked was available to answer, so no figure was given.",
    "no_declared_measure": "That measure is not declared for this Space, so no figure was given.",
    "no_path": "No join connects that question to the data, so no figure was given.",
    "no_plan": "No plan was produced for that question, so no figure was given.",
    "no_space": "No Space was selected, so no figure was given.",
    "no_sql": "No query was produced for that question, so no figure was given.",
    "not_in_data": "The data does not contain what the question asks for, so no figure was given.",
    "not_in_ontology": (
        "That item is not in the approved model for this Space, so no figure was given until you "
        "confirm it."
    ),
    "ontology": "The model for this Space could not be used, so no figure was given.",
    "ontology_store_unavailable": (
        "The model for this Space could not be loaded, so no figure was given."
    ),
    "ontology_unverified": (
        "The model for this Space has not been checked against the data, so no figure was given."
    ),
    "openvault_mint": "A credential could not be issued, so no figure was given.",
    "other": "The check did not finish in a named way, so no figure was given.",
    "path_not_allowed": "That path is not allowed, so no figure was given.",
    "pii": "That asks for personal data, so no figure was given.",
    "predictive": "History is not a forecast, so no figure was given.",
    "projection_mismatch": (
        "The result has a column the question did not ask to see, so no figure was given until you "
        "confirm it."
    ),
    "qualifier_ai": "The answer check asked about the meaning first, so no figure was given.",
    "query_sql_empty": "No query was produced, so no figure was given.",
    "rank_window_entity_mismatch": (
        "The ranking does not match the thing being counted, so no figure was given."
    ),
    "rank_window_open_ended": "The ranking has no end, so no figure was given.",
    "rank_window_unhandled_terms": (
        "The ranking uses a term this Space cannot apply, so no figure was given."
    ),
    "reading_lake_changed": (
        "The data behind that option changed since it was offered, so no figure was given. Ask "
        "again."
    ),
    "reading_missing": "That reading had no query to run, so no figure was given.",
    "reading_rejected": "That reading did not pass the check, so no figure was given.",
    "reconfirm_no": "You declined the suggested question, so no figure was given.",
    "repeated_input": (
        "The query could count the same value more than once, so no figure was given."
    ),
    "report_problem": "You reported a problem. It was logged for review.",
    "reserved_param": (
        "I cannot answer this: the query sets a date parameter that only the system may set. "
        "No figure was returned."
    ),
    "retry": "A later try can answer this. Nothing was served just now.",
    "revoked_measure": "That measure was revoked, so no figure was given.",
    "row_cap": "The query returned more rows than the limit, so no figure was given.",
    "rules_off": (
        "The checked rules for this answer are turned off, so no figure was given from them."
    ),
    "schema_repair_exhausted": (
        "The attempts to repair the table names are used up, so no figure was given."
    ),
    "serving_deadline_exceeded": (
        "The answer did not finish in the time allowed, so no figure was given."
    ),
    "serving_deadline_reserve": (
        "This question waited so a running answer could finish. Ask again in a moment."
    ),
    "serving_lease_cap": "Every answer slot is in use. Ask again in a moment.",
    "serving_lease_queue_full": "The queue for answers is full. Ask again in a moment.",
    "shape_misfit": "The query does not match the shape of the question, so no figure was given.",
    "space_catalog": (
        "No approved measure for this Space answered the question, so no figure was given."
    ),
    "sql_column_not_granted": (
        "This Space is not allowed to read that column, so no figure was given."
    ),
    "sql_dialect_unknown": (
        "I cannot answer this: the query is in a SQL dialect I cannot check. "
        "No figure was returned."
    ),
    "sql_not_analyzable": "The query could not be read, so no figure was given.",
    "sql_relation_not_granted": (
        "I cannot answer this: the data it needs has not been granted to this Space. "
        "Ask the steward who manages this Space to grant it in Studio, then ask again. "
        "No figure was returned."
    ),
    "sql_relation_unresolved": (
        "I cannot answer this: I could not read which table the query uses, "
        "so I did not run it. No figure was returned."
    ),
    "statement_not_allowed": (
        "I cannot answer this: that statement is not a read-only query. No figure was returned."
    ),
    "statement_timeout": "The query took longer than the time limit, so no figure was given.",
    "submit_failed": "The query could not be submitted, so no figure was given.",
    "syntax": "The query was not valid, so no figure was given.",
    "tenant_budget_denied": "This company has used its answer budget, so no figure was given.",
    "ticket_missing": "The failure record was missing, so no figure was given.",
    "tie_envelope": (
        "The tied rows could not be shown as a checked answer, so no figure was given until you "
        "confirm the full set."
    ),
    "too_slow": "You said this answer was too slow. It was logged for review.",
    "two_readings": (
        "Two readings of this question both fit, so no figure was given until you choose."
    ),
    "type_mismatch": "A value had the wrong kind for its column, so no figure was given.",
    "uncertified_paraphrase": "That wording is not the certified question, so no figure was given.",
    "undeclared_join": (
        "That join is not declared for this Space, so no figure was given until you confirm it."
    ),
    "ungranted": (
        "I cannot answer this: the data it needs has not been granted to this Space. "
        "Ask the steward who manages this Space to grant it in Studio, then ask again. "
        "No figure was returned."
    ),
    "ungranted:unparsed": (
        "I cannot answer this: I could not read which table the query uses, "
        "so I did not run it. No figure was returned."
    ),
    "ungranted_table": "That table is not shared with this Space, so no figure was given.",
    "ungrounded_measure": "That measure is not tied to this Space's data, so no figure was given.",
    "ungrounded_qualifier": (
        "A qualifier in the question is not tied to the data, so no figure was given."
    ),
    "unhonored_qualifier": (
        "A qualifier in the question was dropped from the query, so no figure was given."
    ),
    "unknown_column": (
        "The question names a column that is not defined here, so no figure was given."
    ),
    "unknown_link": "That link is not in the approved model, so no figure was given.",
    "unknown_measure": (
        "This question asks for a measure that is not defined here, so no figure was given."
    ),
    "unknown_object": (
        "The question names something this Space does not have, so no figure was given."
    ),
    "unrequested_offset": "The query skipped rows that were not asked for, so no figure was given.",
    "unspecified": "The reason was not named, so no figure was given.",
    "untyped_numeric": "A number in this result has no unit, so no figure was given.",
    "unverified_join": "That join is not an approved link in this Space, so no figure was given.",
    "unverified_join:cte_over_join": (
        "The query joins tables inside a WITH block, and the join check cannot verify that yet."
    ),
    "vague_question": (
        "The question can be read in more than one way, so no figure was given until you choose."
    ),
    "value_exists_pending": "Whether that value exists is still unchecked, so no figure was given.",
    "value_not_found": "That filter is not a stored value, so no figure was given.",
    "warehouse_missing": (
        "I cannot answer this: the data file for this Space is not available right now. "
        "No figure was returned."
    ),
    "wrong_grain": (
        "You said this answer was at the wrong level of detail. It was logged for review."
    ),
    "wrong_number": "You said this figure was wrong. It was logged for review.",
    "year_not_certified": "That year is not in the certified data, so no figure was given.",
}


def reason_sentence(reason: str) -> str:
    """Plain sentence for a reason code. Unknown codes do not raise.

    SQL-check codes (``validate:`` / ``checker:``) read ``VALIDATE_SENTENCES``
    when that map exists (VALIDATE-SENTENCE-01 / #958) so a grant miss never
    has two wordings depending on ``DMS_EXPLAIN``.
    """
    gap = str(reason or "").strip()
    if not gap:
        return REASON_SENTENCES["unspecified"]
    named = _sql_check_sentence(gap)
    if named:
        return named
    found = REASON_SENTENCES.get(gap)
    if found:
        return found
    text = _strip_check_prefix(gap)
    found = REASON_SENTENCES.get(text)
    if found:
        return found
    head, _, detail = text.partition(":")
    head = head.strip()
    if head == "ungranted" and detail.strip().lower() == "unparsed":
        return REASON_SENTENCES.get("ungranted:unparsed", _GENERIC_ABSTAIN)
    return REASON_SENTENCES.get(head, _GENERIC_ABSTAIN)


def _strip_check_prefix(reason: str) -> str:
    text = reason
    lowered = text.lower()
    while lowered.startswith(("validate:", "checker:")):
        text = text.split(":", 1)[1].strip()
        lowered = text.lower()
    return text


def _sql_check_sentence(reason: str) -> str | None:
    """Prefer VALIDATE-SENTENCE-01 when that map is on the module."""
    lookup = globals().get("validate_sentence")
    if callable(lookup):
        named = lookup(reason)
        if named:
            return named
        named = lookup(reason, bare=True)
        if named:
            return named
    validate = globals().get("VALIDATE_SENTENCES")
    if not isinstance(validate, dict):
        return None
    text = _strip_check_prefix(reason)
    head, _, detail = text.partition(":")
    head = head.strip().lower()
    if head == "ungranted" and detail.strip().lower() == "unparsed":
        return validate.get("sql_relation_unresolved")
    found = validate.get(text) or validate.get(head)
    return found if isinstance(found, str) and found.strip() else None


#: GRANT-READ-02 (dms#307): the Space's grant could not be read or was empty.
GRANT_UNREADABLE = "grant_unreadable"
_GRANT_UNREADABLE_TEXT = (
    "I could not read which tables this Space may use (gap: grant_unreadable), "
    "so I am not answering. No query ran and nothing was sent to a model. "
    "Check the Space's sources in Studio, then ask again."
)

#: The customer sentence shows the head only. The measure name stays in assumptions.
_HEAD_ONLY_GAPS = frozenset({"no_declared_measure"})

_NO_FIGURE = "No figure was returned."
#: VALIDATE-SENTENCE-01: a grant miss says the data is not granted and who grants it.
#: It never names the table: an ungranted name is not the asker's to read.
UNGRANTED_TEXT = (
    "I cannot answer this: the data it needs has not been granted to this Space. "
    "Ask the steward who manages this Space to grant it in Studio, then ask again. "
    + _NO_FIGURE
)
_UNREADABLE_SQL_TEXT = (
    "I cannot answer this: I could not read which table the query uses, "
    "so I did not run it. " + _NO_FIGURE
)
_FILE_READ_TEXT = (
    "I cannot answer this: the query tried to read a file, and I read only the "
    "tables granted to this Space. " + _NO_FIGURE
)
#: One sentence per head the SQL check (``validate_compiled_sql``, ``serve_gap``)
#: can return. tests/test_validate_sentence_01.py fails when a new head has none.
VALIDATE_SENTENCES: dict[str, str] = {
    "ungranted": UNGRANTED_TEXT,
    "sql_relation_not_granted": UNGRANTED_TEXT,
    "sql_relation_unresolved": _UNREADABLE_SQL_TEXT,
    "sql_dialect_unknown": (
        "I cannot answer this: the query is in a SQL dialect I cannot check. " + _NO_FIGURE
    ),
    "multi_statement": (
        "I cannot answer this: the query held more than one statement, and I run "
        "only one read-only query. " + _NO_FIGURE
    ),
    "statement_not_allowed": (
        "I cannot answer this: that statement is not a read-only query. " + _NO_FIGURE
    ),
    "hostile_sql": "I cannot answer this: the safety check refused the query. " + _NO_FIGURE,
    "reserved_param": (
        "I cannot answer this: the query sets a date parameter that only the system may set. "
        + _NO_FIGURE
    ),
    "warehouse_missing": (
        "I cannot answer this: the data file for this Space is not available right now. "
        + _NO_FIGURE
    ),
    "explain": "I cannot answer this: the database could not check the query. " + _NO_FIGURE,
    #: F-TBD-23: the generative lane's post-run threshold filter, under the same
    #: ``validate:`` prefix, left no row (generative_ask ``validate:keep_gt_empty``).
    "keep_gt_empty": (
        "I cannot answer this: no row passed the threshold in the question. " + _NO_FIGURE
    ),
}
_GRANT_MISS_HEADS = frozenset({"ungranted", "sql_relation_not_granted"})
#: Stage prefixes the generative lane (``validate:``) and the repair loop
#: (``checker:``, DMS_CLOOP_B) put in front of a SQL-check code.
_CHECK_PREFIXES = ("validate:", "checker:")


def validate_sentence(reason: str, *, bare: bool = False) -> str | None:
    """Named sentence for a SQL-check refusal, or None when it is not one.

    Reads ``validate:<code>[:detail]``, the repair loop's ``checker:<code>``, and
    a bare grant miss (``ungranted``, ``sql_relation_not_granted``). With ``bare``,
    any other bare SQL-check code too, unless it is a named gap with its own
    ``(gap: ...)`` sentence. The detail (a table name) is never shown.
    ``ungranted:unparsed`` is SQL the checker could not read, not a grant miss.
    ``ungranted:file`` is a file read, not a grant miss either (F-TBD-23).
    No sentence uses an apostrophe: a one-letter table name must not appear as a
    word in it (name_echo scans the envelope for ungranted names).
    """
    text = str(reason or "").strip()
    prefixed = False
    while text.lower().startswith(_CHECK_PREFIXES):
        text, prefixed = text.split(":", 1)[1].strip(), True
    head, _, detail = text.partition(":")
    head = head.strip().lower()
    if head == "ungranted" and detail.strip().lower() == "unparsed":
        return _UNREADABLE_SQL_TEXT
    if head == "ungranted" and detail.strip().lower() == "file":
        return _FILE_READ_TEXT
    if prefixed or head in _GRANT_MISS_HEADS or (bare and head not in GAP_REASONS):
        return VALIDATE_SENTENCES.get(head)
    return None


def gap_reason_name(reason: str) -> str | None:
    """Head token of a compile/ranking refusal, or None if not a named gap."""
    head = str(reason or "").strip().split(":", 1)[0].strip()
    return head if head in GAP_REASONS else None


@plain_refusal
def customer_abstain_text(reason: str) -> str:
    """Rendered ABSTAIN text. Named gaps appear in the sentence (hard rule 10)."""
    gap = str(reason or "").strip()
    if gap == GRANT_UNREADABLE:
        return _GRANT_UNREADABLE_TEXT
    from dms_core.ov_chat import busy_text, is_busy_reason, retry_from_reason

    if is_busy_reason(gap):
        # DMS-OV-WAIT-01: the model was busy. Say so and when to retry, no code.
        return busy_text(retry_from_reason(gap))
    if gap.startswith("currency_mismatch:"):
        body = gap.split(":", 1)[1].strip()
        return body if body else _GENERIC_ABSTAIN
    named_check = validate_sentence(gap, bare=True)
    if named_check is not None:
        return named_check
    for named in ("value_not_found", "value_split", "no_parseable_value"):
        if gap.startswith(f"{named}:"):
            # F-TBD-110 / F-TBD-116: the sentence names the column and its stored values.
            # PARSE-COVERAGE-01: the output column and the source column, no value.
            body = gap.split(":", 1)[1].strip()
            return f"{body} (gap: {named})" if body else _GENERIC_ABSTAIN
    head = gap_reason_name(gap)
    if head is None:
        if os.environ.get("DMS_EXPLAIN", "").strip() == "1":
            return reason_sentence(gap)
        return _GENERIC_ABSTAIN
    shown = head if head in _HEAD_ONLY_GAPS else gap
    return (
        "I cannot certify an ontology-grounded query for that question "
        f"(gap: {shown}), so I am not executing one."
    )


def ranking_missing_metric_gap(
    question: str,
    payload: dict[str, Any] | None,
    *,
    onto: Ontology | None,
) -> str | None:
    """Named unknown_measure when Cortex ranked an intended metric missing on DMS.

    Overlay recovery (ranked slots that compile) is not a gap. Transport miss
    (no Insights ontology ranking) is not a gap — product Cortex.ask still runs.
    """
    if not isinstance(payload, dict) or onto is None or not onto.measures:
        return None
    prefer = intent_slots(question, onto).get("measure")
    prefer_s = str(prefer).strip() if prefer else ""
    aliases = load_measure_aliases()
    specs = {name: (m.description or "") for name, m in onto.measures.items()}
    allowed = set(onto.measures)
    ranked = query_plan_from_insights_ranking(
        payload,
        allowed,
        aliases=aliases,
        specs=specs,
        prefer=prefer_s or None,
        question=question,
    )
    if isinstance(ranked, dict):
        raw = ranked.get("query_plan")
        if isinstance(raw, dict):
            measure = str(raw.get("measure") or "").strip()
            if measure and measure not in onto.measures:
                return f"unknown_measure: no measure named {measure!r}"
        return None
    onto_block = payload.get("ontology")
    if not isinstance(onto_block, dict):
        return None
    lock = prefer_s or None
    for row in onto_block.get("metrics") or []:
        if not isinstance(row, dict):
            continue
        mid = str(row.get("id") or "").strip()
        if not mid:
            continue
        resolved = resolve_ranked_measure(
            mid,
            allowed,
            aliases=aliases,
            specs=specs,
            prefer=lock,
        )
        if resolved is not None:
            continue
        if ranking_is_noise(mid, question=question, prefer=lock):
            continue
        return f"unknown_measure: no measure named {mid!r}"
    return None


__all__ = [
    "GAP_REASONS",
    "GRANT_UNREADABLE",
    "REASON_SENTENCES",
    "customer_abstain_text",
    "gap_reason_name",
    "ranking_missing_metric_gap",
    "reason_sentence",
]
