"""DMS_LEARNED_MEMORY. Default off. The digit 1 only.

A Yes or Fix stores SQL only when this process already served that answer,
the confirmer is the asker, and the question and intent match that answer.
A Yes on a generic reading has a different question or no governed intent,
so it stores nothing.

Retrieved rows are few-shot ``<examples>``, the asker's exact question
first. An exact question with one intent is re-executed live. Stored rows
are not kept and are not served. Two intents for one question pick no SQL:
both reach the model as examples and the floor writes and checks a fresh
one. Another asker's SQL is not retrieved. A Fix runs in the Space the
answer came from, and its rows go through the fail-closed mask.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

FLAG = "DMS_LEARNED_MEMORY"
_EXAMPLE_CAP = 3
_LOCK = threading.Lock()


class MemoryDisabled(RuntimeError):
    """The flag is off. Nothing was stored."""


class MemoryRefused(ValueError):
    """The confirm did not bind. Nothing was stored."""


@dataclass
class _Governed:
    answer_id: str
    question: str
    intent: str
    sql: str
    asker: str
    space_id: str


@dataclass
class _Saved:
    question: str
    intent: str
    sql: str
    asker: str
    space_id: str


_GOVERNED: dict[str, _Governed] = {}
_SAVED: dict[tuple[str, str, str, str], _Saved] = {}


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_LEARNED_MEMORY`` is the digit 1.

    ``DMS_EVAL_MODE=1`` is a miss even when this flag is on.
    """
    from dms_executor.eval_mode import blocks_memory

    if blocks_memory(env):
        return False
    source = os.environ if env is None else env
    return str(source.get(FLAG) or "").strip() == "1"


def reset() -> None:
    with _LOCK:
        _GOVERNED.clear()
        _SAVED.clear()


def intent_for(sql: str, dialect: str) -> str:
    """The answer's intent is its normalised SQL, not a reading of the question."""
    from dms_executor.sql_vote import normalize_sql

    return "answer:" + normalize_sql(sql or "", dialect or "")


def note_served(
    env: dict[str, Any],
    *,
    question: str,
    sql: str,
    asker: str | None,
    space_id: str | None,
    dialect: str,
) -> None:
    """Remember a governed answer so only that asker can confirm it.

    Flag off does not write and does not add a key.
    """
    if not enabled():
        return
    who = (asker or "").strip()
    asked = question or ""
    statement = (sql or "").strip()
    if not who or not asked or not statement:
        return
    answer_id = str(env.get("answer_id") or env.get("audit_id") or "").strip()
    if not answer_id:
        return
    intent = intent_for(statement, dialect)
    row = _Governed(
        answer_id=answer_id,
        question=asked,
        intent=intent,
        sql=statement,
        asker=who,
        space_id=(space_id or "").strip(),
    )
    with _LOCK:
        _GOVERNED[answer_id] = row
    env["learned_memory"] = {
        "answer_id": answer_id,
        "intent": intent,
        "asker": who,
        "question": asked,
    }


def _require() -> None:
    if not enabled():
        raise MemoryDisabled()


def _bound(answer_id: str, question: str, intent: str, confirmer: str) -> _Governed:
    _require()
    with _LOCK:
        rec = _GOVERNED.get((answer_id or "").strip())
    if rec is None:
        raise MemoryRefused("not_governed")
    who = (confirmer or "").strip()
    if not who or who != rec.asker:
        raise MemoryRefused("not_own_confirm")
    if (question or "") != rec.question:
        raise MemoryRefused("generic_reading")
    if not intent or intent != rec.intent:
        raise MemoryRefused("intent_mismatch")
    return rec


def _put(rec: _Governed, sql: str) -> None:
    row = _Saved(
        question=rec.question,
        intent=rec.intent,
        sql=sql,
        asker=rec.asker,
        space_id=rec.space_id,
    )
    key = (rec.space_id, rec.asker, rec.question, rec.intent)
    with _LOCK:
        _SAVED[key] = row


def confirm(
    *,
    answer_id: str,
    question: str,
    intent: str,
    confirmer: str,
) -> dict[str, Any]:
    """Yes. Stores the governed SQL. A generic reading stores nothing."""
    rec = _bound(answer_id, question, intent, confirmer)
    _put(rec, rec.sql)
    return {"saved": True, "answer_id": rec.answer_id, "sql": rec.sql}


def apply_fix(
    *,
    answer_id: str,
    question: str,
    intent: str,
    confirmer: str,
    sql: str,
    warehouse: Path,
    grantable: set[str],
    dialect: str,
    interpretation: str = "",
    space_id: str | None = None,
) -> dict[str, Any]:
    """Fix. Re-gates the edited SQL and runs it. The interpretation is ignored.

    The returned rows are the live run, masked. Nothing stored is returned.
    ``space_id`` is the Space the grants came from. It must be the answer's.
    """
    _ = interpretation
    rec = _bound(answer_id, question, intent, confirmer)
    if (space_id or "").strip() != rec.space_id:
        raise MemoryRefused("space_mismatch")
    from dms_core.pii import fail_closed_mask_payload

    from dms_executor.generative_ask import validate_compiled_sql
    from dms_executor.sql_loop import run_readonly

    statement = (sql or "").strip()
    why = validate_compiled_sql(
        statement,
        grantable=set(grantable),
        warehouse=warehouse,
        dialect=dialect,
    )
    if why:
        raise MemoryRefused(why)
    rows, err = run_readonly(statement, Path(warehouse))
    if err or rows is None:
        raise MemoryRefused(err or "submit_failed")
    masked = fail_closed_mask_payload(text="", rows=rows, values=[], sources=[])
    shown = masked.get("rows") if isinstance(masked, dict) else None
    _put(rec, statement)
    return {"saved": True, "sql": statement, "rows": list(shown or [])}


def examples_context(
    question: str,
    *,
    space_id: str | None,
    asker: str | None,
) -> str:
    """Few-shot block for this asker, exact question first. Empty when off."""
    if not enabled():
        return ""
    who = (asker or "").strip()
    sid = (space_id or "").strip()
    if not who:
        return ""
    with _LOCK:
        rows = [row for row in _SAVED.values() if row.asker == who and row.space_id == sid]
    if not rows:
        return ""
    asked = question or ""
    rows.sort(key=lambda row: row.question != asked)
    parts: list[str] = []
    for row in rows[:_EXAMPLE_CAP]:
        parts.append(f"Question: {row.question}\nSQL: {row.sql}")
    return "<examples>\n" + "\n".join(parts) + "\n</examples>"


def exact_action(
    question: str,
    *,
    space_id: str | None,
    asker: str | None,
) -> tuple[str, str]:
    """``('run', sql)`` or ``('miss', '')``.

    Flag off is a miss. Two intents do not pick a SQL: that is a miss too,
    and both stored SQLs reach the model through :func:`examples_context`.
    """
    if not enabled():
        return ("miss", "")
    who = (asker or "").strip()
    sid = (space_id or "").strip()
    asked = question or ""
    if not who or not asked:
        return ("miss", "")
    with _LOCK:
        hits = [
            row
            for row in _SAVED.values()
            if row.asker == who and row.space_id == sid and row.question == asked
        ]
    if not hits:
        return ("miss", "")
    intents = {row.intent for row in hits}
    if len(intents) != 1:
        return ("miss", "")
    return ("run", hits[0].sql)


def saved_sql(question: str, *, space_id: str | None, asker: str | None) -> list[str]:
    """Stored SQL texts for tests. Rows are not stored."""
    who = (asker or "").strip()
    sid = (space_id or "").strip()
    with _LOCK:
        return [
            row.sql
            for row in _SAVED.values()
            if row.asker == who and row.space_id == sid and row.question == (question or "")
        ]


def has_saved_for_space(space_id: str | None) -> bool:
    """True when this Space has at least one stored learned SQL example.

    Flag off is a miss: those rows are not retrieved as examples.
    """
    if not enabled():
        return False
    sid = (space_id or "").strip()
    if not sid:
        return False
    with _LOCK:
        return any(row.space_id == sid for row in _SAVED.values())
