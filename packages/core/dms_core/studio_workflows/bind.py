"""Bind figures to grant-checked executed Space rows.

Caller-supplied rows, summaries, and SQL literals are not evidence. The
harness re-runs the SQL through the existing gated reader and keeps only
those cells. A grant miss or empty result is an honest abstain.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dms_core.studio_workflows.grounding import card_invented_numbers, evidence_numbers

RunSql = Callable[..., dict[str, Any]]


def bind_executed_rows(
    *,
    space_id: str,
    sql: str,
    run_sql: RunSql | None,
) -> dict[str, Any]:
    """Re-execute one statement. ``ok`` is true only when masked rows come back."""
    space = (space_id or "").strip()
    sql_text = (sql or "").strip()
    if not space:
        return _miss("space_required")
    if not sql_text:
        return _miss("sql_required")
    if run_sql is None:
        return _miss("execute_unavailable")
    try:
        result = run_sql(space_id=space, sql=sql_text)
    except ValueError as exc:
        return _miss(str(exc)[:80] or "execute_failed")
    except Exception:  # noqa: BLE001 — a broken runner is not evidence
        return _miss("execute_failed")
    if not isinstance(result, dict):
        return _miss("execute_failed")
    raw = result.get("rows")
    rows = [row for row in raw if isinstance(row, dict)] if isinstance(raw, list) else []
    if not rows:
        return _miss("insufficient_evidence")
    columns = [str(key) for key in rows[0].keys()][:48]
    return {
        "ok": True,
        "reason": "",
        "rows": rows[:50],
        "columns": columns,
        "sql": sql_text,
        "space_id": space,
    }


def verify_deck_payload(
    answers: list[dict[str, Any]],
    action_cards: list[dict[str, Any]],
    *,
    run_sql: RunSql | None,
    space_id: str = "",
) -> dict[str, Any]:
    """Re-execute each answer's SQL and drop cards that invent figures."""
    if run_sql is None:
        return _deck_miss("execute_unavailable")
    bound: list[dict[str, Any]] = []
    allowed: set[str] = set()
    fallback_space = (space_id or "").strip()
    for item in answers:
        if not isinstance(item, dict):
            continue
        sql = str(item.get("sql") or item.get("sql_used") or "").strip()
        space = str(item.get("space_id") or fallback_space).strip()
        if not sql:
            continue
        hit = bind_executed_rows(space_id=space, sql=sql, run_sql=run_sql)
        if not hit["ok"]:
            return _deck_miss(str(hit["reason"] or "execute_failed"))
        allowed |= evidence_numbers(rows=hit["rows"])
        bound.append(
            {
                **item,
                "sql": sql,
                "space_id": space,
                "rows": hit["rows"],
            }
        )
        if len(bound) >= 12:
            break
    if not bound:
        return _deck_miss("insufficient_evidence")
    cards = grounded_cards(action_cards, allowed)
    return {
        "ok": True,
        "reason": "",
        "answers": bound,
        "cards": cards,
        "allowed": allowed,
    }


def grounded_cards(raw: list[dict[str, Any]] | None, allowed: set[str]) -> list[dict[str, Any]]:
    """Keep cards whose figures already appear in executed rows."""
    out: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        if card_invented_numbers(item, allowed):
            continue
        out.append(item)
        if len(out) >= 8:
            break
    return out


def _miss(reason: str) -> dict[str, Any]:
    return {
        "ok": False,
        "reason": reason,
        "rows": [],
        "columns": [],
        "sql": "",
        "space_id": "",
    }


def _deck_miss(reason: str) -> dict[str, Any]:
    return {
        "ok": False,
        "reason": reason,
        "answers": [],
        "cards": [],
        "allowed": set(),
    }
