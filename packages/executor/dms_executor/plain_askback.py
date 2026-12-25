"""What the plain path tells the model, and the person, when it cannot answer.

``join_help`` is context for the model after the Space join rule refused its
SQL. The rule itself is unchanged.

``suggest_question`` is the ask-back (rule 15): the model, with the same granted
schema it answered from, writes the closest question it can answer. It goes on
the envelope as ``reconfirm.suggested_question``; the reconfirm step mints the
Yes token, and Yes runs it through the normal ask. ``DMS_PLAIN_ASKBACK=1``.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any

_PREFIX = "unverified_join:"
#: Refusals that a different statement shape can fix. A missing or unmeasured
#: link is not one of them.
_SHAPES = frozenset(
    {
        "derived_table_over_join",
        "subquery_shape",
        "correlated_subquery",
        "cte_over_join",
        "set_operation",
        "non_link_predicate",
        "join_kind",
        "left_join_filter",
    }
)
_JOIN_HELP = (
    "The query did not run, because this Space can only check some join shapes. "
    "Write one flat SELECT that joins the base tables with JOIN ... ON the declared "
    "foreign key equalities. Keep JOIN out of CTEs, derived tables and subqueries. "
    "A subquery in WHERE reads exactly one table, with no join and no GROUP BY. "
    "For a ratio or a share, use FILTER or CASE inside the aggregates of that one "
    "SELECT, testing columns of the many side; put conditions on the other tables "
    "in WHERE."
)


_KEY_HELP = (
    "The query did not run. A join key has to be read straight from a base table: a "
    "column picked per group (latest, largest, first) is no longer a key. If you need "
    "a value from the other table, join the lookup table first, on the base table's own "
    "column, and pick the looked-up value in that same step, for example "
    "arg_max(lookup.value, base.dated) ... JOIN lookup ON base.key = lookup.key "
    "GROUP BY base.owner_id, then total it in an outer SELECT. If you do not need a "
    "column from the other table, leave the join out."
)


_LIST_HELP = (
    "The query did not run. A column list after a table, a subquery or a WITH name, as in "
    "FROM t x(a, b), renames the columns by position, so the join cannot be checked. Leave "
    "the list out and use the columns' own names. Name a calculated column with AS."
)


def join_help(reason: str) -> str:
    """How to rewrite a statement the join rule refused for its shape. Else empty."""
    if not reason.startswith(_PREFIX):
        return ""
    if " key_not_bare:" in reason:
        return _KEY_HELP
    if reason == "unverified_join:column_alias_list":
        return _LIST_HELP
    return _JOIN_HELP if reason[len(_PREFIX) :] in _SHAPES else ""


def enabled() -> bool:
    return os.environ.get("DMS_PLAIN_ASKBACK", "0").strip() == "1"


def suggest_question(
    env: dict[str, Any],
    *,
    question: str,
    system: Mapping[str, Any],
    chat: Callable[..., Any],
    text_of: Callable[[Mapping[str, Any]], str],
) -> None:
    """Put the model's closest answerable question on an abstain that asks nothing.

    A ``pii`` or destructive-SQL refusal and a card that already asks are left
    alone. Any model failure leaves the envelope as it was.
    """
    if not enabled() or env.get("abstained") is not True:
        return
    if env.get("clarify") or env.get("reconfirm") or env.get("permission_denied"):
        return
    from dms_executor.reconfirm import direct_abstain_reason

    if direct_abstain_reason(env, question) is not None:
        return
    if "about_service" in (env.get("assumptions") or ()):
        return  # it was answered; there is no closer question to offer
    ask = (
        "You could not give a checked answer to this question.\n"
        f"<question>\n{question}\n</question>\n"
        f"<why>\n{env.get('text') or ''}\n</why>\n"
        "Write the one closest question you could answer correctly from the granted "
        "schema, in plain words the person would use, with no SQL and no table or "
        "column names where an everyday word exists. Yes runs your question alone, "
        "so it must carry every condition they set and every definition they gave "
        "(what a word, code or period means, how a figure is worked out), on one "
        "line. A question that drops or loosens a condition answers something else: "
        "reply NONE instead. Also reply NONE if nothing close exists. Otherwise reply "
        "with that question only."
    )
    try:
        reply = chat([dict(system), {"role": "user", "content": ask}], tools=None)
        lines = text_of(reply).strip().splitlines()
    except Exception:  # noqa: BLE001 - no suggestion is the safe outcome
        return
    suggested = lines[0].strip().strip('"') if lines else ""
    if suggested and suggested.rstrip(".").upper() != "NONE":
        env["reconfirm"] = {"suggested_question": suggested[:2000]}
