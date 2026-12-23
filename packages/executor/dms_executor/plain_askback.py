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
import re
from collections.abc import Callable, Mapping
from typing import Any

import sqlglot
from sqlglot import exp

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


def join_help(reason: str) -> str:
    """How to rewrite a statement the join rule refused for its shape. Else empty."""
    if not reason.startswith(_PREFIX):
        return ""
    return _JOIN_HELP if reason[len(_PREFIX) :] in _SHAPES else ""


#: DMS_FAN_HELP (off): a rewrite for the three refusals where a join repeats rows.
_FAN_FLAG = "DMS_FAN_HELP"
_REPEATS = re.compile(r"(fan_trap|chasm_trap|parent_rows_repeat) \(([^\s,)]+)")
#: The forms the join rule accepts, so the hint never asks for one it refuses.
_PER_KEY = (
    "join {table} to each many-row table already totalled to one row per {key}: "
    "FROM {table} t LEFT JOIN (SELECT that table's matching column, SUM(...) AS x "
    "FROM that table GROUP BY that column) a ON a.its column = t.{key}. List t.{key} "
    "with those totals, and do not add them up again in the outer SELECT."
)
_ONE_TABLE = (
    "read one table alone and keep the other only as a filter: WHERE column IN "
    "(SELECT the matching column FROM the other table WHERE ...). The subquery reads "
    "exactly one table."
)
_FAN_HELP = {
    "fan_trap": (
        "{table} has one row per {key}, and the join repeats that row once per matching "
        "row on the other side, so anything added up or counted from {table} is too big. "
        "For a figure from one table, " + _ONE_TABLE + " To count {table} rows across "
        "the join, use COUNT(DISTINCT {table}.{key}). For figures from both sides, "
        + _PER_KEY + " Do not use SUM(DISTINCT ...)."
    ),
    "chasm_trap": (
        "{table} has one row per {key} and is joined to two tables that each have many "
        "rows per {key}, so every row of one is repeated for every row of the other. "
        "Never join the two many-row tables directly. If only one of them is measured, "
        + _ONE_TABLE + " If both are, " + _PER_KEY
    ),
    "parent_rows_repeat": (
        "Only columns of {table} are listed, and the join repeats each {table} row once "
        "per matching row. If the other table is only there to filter, drop the join and "
        + _ONE_TABLE + " Otherwise SELECT DISTINCT and include {table}.{key}, so two "
        "different rows with the same values stay two rows."
    ),
}


def fan_help(reason: str, sql: str) -> str:
    """How to rewrite a statement whose join repeats rows. Else empty.

    The table comes from the refusal and the key from the statement's own join
    equalities. The question is not read and the join rule is not changed.
    """
    if os.environ.get(_FAN_FLAG, "") != "1" or not reason.startswith(_PREFIX):
        return ""
    found = _REPEATS.match(reason[len(_PREFIX) :])
    if not found:
        return ""
    kind, table = found.group(1), found.group(2)
    return "The query did not run. " + _FAN_HELP[kind].format(
        table=table, key=_join_key(sql, table) or "key"
    )


def _join_key(sql: str, table: str) -> str:
    """The column of ``table`` the statement joins on. Empty when it cannot be read."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
        names = {
            node.alias_or_name.lower()
            for node in tree.find_all(exp.Table)
            if ".".join(p for p in (node.db, node.name) if p).lower().endswith(table.lower())
        }
        keys: list[str] = []
        for eq in tree.find_all(exp.EQ):
            left, right = eq.this, eq.expression
            if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
                continue
            for side, other in ((left, right), (right, left)):
                if side.table.lower() in names and other.table.lower() not in names:
                    keys.append(side.name)
    except Exception:  # noqa: BLE001 - the hint still reads without the column
        return ""
    return keys[0] if keys and len(set(k.lower() for k in keys)) == 1 else ""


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
