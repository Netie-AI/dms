"""DMS_SELF_CONSISTENCY. Default off. The digit 1 only.

On, and only after the first checked answer fails or the model flags the
ask ambiguous, three SQL candidates are generated. The prompts differ. No
compute applies a sampling temperature (Insights rejects the field and the
direct floor pins 0), so the prompt is the only diversity and the envelope
does not claim a temperature.

All three are executed. The result a majority agrees on is kept. Agreement
is the SQL-vote bar: independent prompts, a granted table, equal rows.
Results that ran and disagree abstain and state no figure. When nothing
ran, the floor keeps its own repair and escalate steps.

Off, callers do not enter.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

FLAG = "DMS_SELF_CONSISTENCY"
N = 3
_QUESTION = "\nQuestion:\n"
# Three instructions. None of them inspects the question text.
_HEADS = (
    (
        "Write one SELECT that answers the question. "
        "Use only tables and columns that appear in the schema. "
        "Return the SQL. Do not write a plan."
    ),
    (
        "Write one SELECT that answers the question by grouping first "
        "and joining only tables the schema relates. "
        "Use a different aggregate form when more than one is valid. "
        "Return the SQL and nothing else."
    ),
    (
        "Write one SELECT that answers the question from the schema alone. "
        "Prefer the smallest set of tables that still answers it. "
        "Do not add a table the schema does not name. "
        "Return the SQL and nothing else."
    ),
)


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_SELF_CONSISTENCY`` is the digit 1."""
    source = os.environ if env is None else env
    return str(source.get(FLAG) or "").strip() == "1"


def flagged_ambiguous(payload: dict[str, Any] | None) -> bool:
    """The model set ``ambiguous``. Prose is not scanned."""
    return isinstance(payload, dict) and payload.get("ambiguous") is True


def candidate_prompt(question: str, context: str, index: int) -> str:
    """One diverse instruction. The question tail is the same on every index."""
    head = _HEADS[index % len(_HEADS)]
    body = f"{head}{_QUESTION}{(question or '').strip()}"
    if context:
        body = f"{body}\n\n{context}"
    return body


def candidate_catalog(question: str, context: str, index: int) -> dict[str, Any]:
    """The prompt and the floor's direct kind. No field Insights would reject."""
    return {
        "sql_vote_prompt": candidate_prompt(question, context, index),
        "sql_vote_kind": "direct",
    }


@dataclass
class VoteOutcome:
    status: str
    sql: str
    result: Any
    payload: dict[str, Any] | None
    reason: str
    calls: int
    executes: int
    ran: int


def run_vote(
    question: str,
    context: str,
    *,
    compute: Callable[[dict[str, Any]], dict[str, Any] | None],
    submit: Callable[[str], Any],
    validate: Callable[[str], str | None],
    rows_of: Callable[[Any], list[dict[str, Any]]],
    dialect: str,
    grantable: set[str],
    direct: Callable[[str], bool],
    sql_of: Callable[[dict[str, Any] | None], str | None] | None = None,
    timeout_for: Callable[[int], float | None] | None = None,
    fatal: tuple[type[BaseException], ...] = (),
) -> VoteOutcome:
    """Execute N candidates. ``serve`` a majority, ``abstain``, or ``none`` ran.

    ``sql_of`` lifts the SQL the way the floor does. ``timeout_for`` is the
    floor's deadline slice; 0 stops sampling. ``fatal`` errors propagate
    (a revoked token or a serving deadline is not a miss).
    """
    from dms_executor.generative_ask import query_sql_from_payload
    from dms_executor.sql_vote import readings_agree, result_key

    lift = sql_of or query_sql_from_payload
    calls = 0
    executes = 0
    ran: list[dict[str, Any]] = []
    direct_reason = ""
    for index in range(N):
        catalog = candidate_catalog(question, context, index)
        if timeout_for is not None:
            slice_s = timeout_for(index)
            if slice_s == 0.0:
                break
            if slice_s is not None:
                catalog["floor_timeout_s"] = slice_s
        calls += 1
        try:
            payload = compute(catalog)
        except fatal:
            raise
        except Exception:
            payload = None
        body = payload if isinstance(payload, dict) else None
        sql = lift(body)
        if not sql:
            continue
        why = validate(sql)
        if why:
            if direct(why) and not direct_reason:
                direct_reason = why
            continue
        try:
            result = submit(sql)
        except fatal:
            raise
        except Exception:
            continue
        executes += 1
        if getattr(result, "ok", None) is False:
            continue
        rows = rows_of(result)
        if not rows or any(not isinstance(row, dict) or not row for row in rows):
            continue
        ran.append(
            {
                "sql": sql,
                "rows": rows,
                "result": result,
                "payload": body,
                "prompt": str(catalog["sql_vote_prompt"]),
            }
        )
    groups: dict[Any, list[dict[str, Any]]] = {}
    for item in ran:
        groups.setdefault(result_key(item["rows"]), []).append(item)
    best: list[dict[str, Any]] | None = None
    for group in groups.values():
        if len(group) < 2:
            continue
        left, right = group[0], group[1]
        if not readings_agree(
            prompt_a=left["prompt"],
            prompt_b=right["prompt"],
            sql_a=left["sql"],
            sql_b=right["sql"],
            rows_a=left["rows"],
            rows_b=right["rows"],
            dialect=dialect,
            grantable=set(grantable),
        ):
            continue
        if best is None or len(group) > len(best):
            best = group
    if best:
        pick = best[0]
        return VoteOutcome(
            status="serve",
            sql=pick["sql"],
            result=pick["result"],
            payload=pick["payload"],
            reason="",
            calls=calls,
            executes=executes,
            ran=len(ran),
        )
    if direct_reason and not ran:
        return VoteOutcome(
            status="abstain",
            sql="",
            result=None,
            payload=None,
            reason=direct_reason,
            calls=calls,
            executes=executes,
            ran=0,
        )
    if ran:
        return VoteOutcome(
            status="abstain",
            sql="",
            result=None,
            payload=None,
            reason="self_consistency_disagreed",
            calls=calls,
            executes=executes,
            ran=len(ran),
        )
    return VoteOutcome(
        status="none",
        sql="",
        result=None,
        payload=None,
        reason="",
        calls=calls,
        executes=executes,
        ran=0,
    )
