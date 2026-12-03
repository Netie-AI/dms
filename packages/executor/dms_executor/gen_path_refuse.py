"""GEN-PATH-REFUSE-01 — fail-closed named gap when the ontology cannot answer.

Compile already refuses unknown_measure / no_path. This module names that gap
on the customer envelope and treats a Cortex-ranked intended metric that does
not resolve onto the verified DMS ontology as the same refusal — never a
keyword bind or a confident badge.

Not GEN-03 ask_path 400 containment. Not COMPLETE.
"""

from __future__ import annotations

from typing import Any

from cortex_client.compute import (
    query_plan_from_insights_ranking,
    ranking_is_noise,
    resolve_ranked_measure,
)

from dms_executor.ontology import Ontology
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
    }
)

_GENERIC_ABSTAIN = (
    "I cannot certify an ontology-grounded query for that question, "
    "so I am not executing one."
)

#: GRANT-READ-02 (dms#307): the Space's grant could not be read or was empty.
GRANT_UNREADABLE = "grant_unreadable"
_GRANT_UNREADABLE_TEXT = (
    "I could not read which tables this Space may use (gap: grant_unreadable), "
    "so I am not answering. No query ran and nothing was sent to a model. "
    "Check the Space's sources in Studio, then ask again."
)

#: The customer sentence shows the head only. The measure name stays in assumptions.
_HEAD_ONLY_GAPS = frozenset({"no_declared_measure"})

#: F-TBD-23 VALIDATE-GAP-TEXT-01: the SQL check's own codes. ``validate:<code>``,
#: ``checker:<code>`` (the C-loop-B label for the same check), or the bare code
#: ``sql_refusal_envelope`` shows, names the check that stopped the query. What
#: follows the code (a table, a scanner code, an exception class) never reaches
#: the sentence; it stays in the ticket and the assumptions.
CHECK_PREFIXES = ("validate:", "checker:")
_GRANT_GAP = (
    "it reads data this Space has not been granted",
    "Ask a Space admin to grant that data in Studio, then ask again.",
)
_UNCHECKABLE = ("the query could not be checked against this Space's grants", "")
_NOT_ONE_READ = ("the query is not one read-only statement", "")
_CHECK_TEXT: dict[str, tuple[str, str]] = {
    "ungranted": _GRANT_GAP,
    "sql_relation_not_granted": _GRANT_GAP,
    "ungranted:file": ("it reads a file instead of a granted table", ""),
    "ungranted:unparsed": _UNCHECKABLE,
    "sql_relation_unresolved": _UNCHECKABLE,
    "sql_dialect_unknown": _UNCHECKABLE,
    "multi_statement": _NOT_ONE_READ,
    "statement_not_allowed": _NOT_ONE_READ,
    "hostile_sql": _NOT_ONE_READ,
    "explain": ("the database could not plan the query", ""),
    "warehouse_missing": ("this Space's data store is not available", ""),
    "reserved_param": ("the query sets a parameter DMS reserves", ""),
    "keep_gt_empty": ("no row passed the threshold in the question", ""),
}


def _check_gap_text(gap: str) -> str | None:
    """Named sentence for a SQL-check refusal, or None when ``gap`` is not one."""
    prefix = next((p for p in CHECK_PREFIXES if gap.startswith(p)), "")
    prefixed = bool(prefix)
    code = gap[len(prefix) :].strip()
    key = code if code in _CHECK_TEXT else code.split(":", 1)[0].strip()
    if key not in _CHECK_TEXT or (not prefixed and key in GAP_REASONS):
        return None
    why, then = _CHECK_TEXT[key]
    text = (
        f"I cannot certify a query for that question: {why} (gap: {key}), "
        "so I am not executing one."
    )
    return f"{text} {then}" if then else text


def gap_reason_name(reason: str) -> str | None:
    """Head token of a compile/ranking refusal, or None if not a named gap."""
    head = str(reason or "").strip().split(":", 1)[0].strip()
    return head if head in GAP_REASONS else None


def customer_abstain_text(reason: str) -> str:
    """Rendered ABSTAIN text. Named gaps appear in the sentence (hard rule 10)."""
    gap = str(reason or "").strip()
    if gap == GRANT_UNREADABLE:
        return _GRANT_UNREADABLE_TEXT
    checked = _check_gap_text(gap)
    if checked is not None:
        return checked
    if gap.startswith("currency_mismatch:"):
        body = gap.split(":", 1)[1].strip()
        return body if body else _GENERIC_ABSTAIN
    for named in ("value_not_found", "value_split"):
        if gap.startswith(f"{named}:"):
            # F-TBD-110 / F-TBD-116: the sentence names the column and its stored values.
            body = gap.split(":", 1)[1].strip()
            return f"{body} (gap: {named})" if body else _GENERIC_ABSTAIN
    head = gap_reason_name(gap)
    if head is None:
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
    "customer_abstain_text",
    "gap_reason_name",
    "ranking_missing_metric_gap",
]
