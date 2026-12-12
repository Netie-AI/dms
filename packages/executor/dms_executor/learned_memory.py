"""DMS_LEARNED_MEMORY. Default off. The digit 1 only.

A Yes or Fix stores SQL only when this process already served that answer,
the confirmer is the asker, and the question and intent match that answer.
A Yes on a generic reading has a different question or no governed intent,
so it stores nothing.

Saved SQL lives on the Space warehouse ``_verified_queries`` table
(provenance ``learned_yes``), keyed by warehouse, Space, asker, and intent.
A process restart still finds it. Retrieved rows are few-shot ``<examples>``,
the asker's exact question first. An exact question with one intent is
re-executed live. Stored numbers are not kept and are not served. Two intents
for one question pick no SQL: both reach the model as examples and the floor
writes and checks a fresh one. Another asker's SQL is not retrieved. A grant
miss is not reused. An eval-pack hash is not stored or served. A Fix runs in
the Space the answer came from, and its rows go through the fail-closed mask.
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
    warehouse: Path | None


_GOVERNED: dict[str, _Governed] = {}


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_LEARNED_MEMORY`` is the digit 1."""
    source = os.environ if env is None else env
    return str(source.get(FLAG) or "").strip() == "1"


def reset() -> None:
    """Drop in-process Yes bindings. Durable rows stay on the warehouse."""
    with _LOCK:
        _GOVERNED.clear()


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
    warehouse: Path | None = None,
) -> None:
    """Remember a governed answer so only that asker can confirm it.

    Flag off does not write and does not add a key. The Yes binding is
    in-process; the SQL after Yes is the warehouse row.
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
    path = Path(warehouse) if warehouse is not None else None
    row = _Governed(
        answer_id=answer_id,
        question=asked,
        intent=intent,
        sql=statement,
        asker=who,
        space_id=(space_id or "").strip(),
        warehouse=path,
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


def _warehouse(rec: _Governed, warehouse: Path | None) -> Path:
    from dms_executor.demo_warehouse import warehouse_path

    if warehouse is not None:
        return Path(warehouse)
    if rec.warehouse is not None:
        return Path(rec.warehouse)
    return warehouse_path()


def _put(rec: _Governed, sql: str, warehouse: Path | None = None) -> None:
    from dms_executor.verified_queries import save_learned_sql

    try:
        saved = save_learned_sql(
            question=rec.question,
            sql=sql,
            space_id=rec.space_id,
            actor=rec.asker,
            intent=rec.intent,
            warehouse=_warehouse(rec, warehouse),
        )
    except ValueError as exc:
        raise MemoryRefused(str(exc)) from exc
    if not saved:
        raise MemoryRefused("not_stored")


def confirm(
    *,
    answer_id: str,
    question: str,
    intent: str,
    confirmer: str,
    warehouse: Path | None = None,
) -> dict[str, Any]:
    """Yes. Stores the governed SQL. A generic reading stores nothing."""
    rec = _bound(answer_id, question, intent, confirmer)
    _put(rec, rec.sql, warehouse=warehouse)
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

    The returned rows are the live run, masked, in full. Preview is a display
    concern. Nothing stored is returned.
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
    _put(rec, statement, warehouse=Path(warehouse))
    return {"saved": True, "sql": statement, "rows": list(shown or [])}


def _loaded(
    *,
    space_id: str | None,
    asker: str | None,
    warehouse: Path | None,
    grantable: set[str] | None,
    dialect: str | None,
) -> list[Any]:
    from dms_executor.verified_queries import list_learned_sql

    who = (asker or "").strip()
    if not who:
        return []
    return list_learned_sql(
        space_id=space_id,
        actor=who,
        warehouse=warehouse,
        grantable=grantable,
        dialect=dialect,
    )


def examples_context(
    question: str,
    *,
    space_id: str | None,
    asker: str | None,
    warehouse: Path | None = None,
    grantable: set[str] | None = None,
    dialect: str | None = None,
) -> str:
    """Few-shot block for this asker, exact question first. Empty when off."""
    if not enabled():
        return ""
    rows = _loaded(
        space_id=space_id,
        asker=asker,
        warehouse=warehouse,
        grantable=grantable,
        dialect=dialect,
    )
    if not rows:
        return ""
    asked = question or ""
    rows.sort(key=lambda row: str(row.get("question") or "") != asked)
    parts: list[str] = []
    for row in rows[:_EXAMPLE_CAP]:
        parts.append(f"Question: {row.get('question')}\nSQL: {row.get('sql')}")
    return "<examples>\n" + "\n".join(parts) + "\n</examples>"


def exact_action(
    question: str,
    *,
    space_id: str | None,
    asker: str | None,
    warehouse: Path | None = None,
    grantable: set[str] | None = None,
    dialect: str | None = None,
) -> tuple[str, str]:
    """``('run', sql)`` or ``('miss', '')``.

    Flag off is a miss. Two intents do not pick a SQL: that is a miss too,
    and both stored SQLs reach the model through :func:`examples_context`.
    Another asker, a grant miss, and an eval-pack hash are misses.
    """
    if not enabled():
        return ("miss", "")
    asked = question or ""
    if not (asker or "").strip() or not asked:
        return ("miss", "")
    hits = [
        row
        for row in _loaded(
            space_id=space_id,
            asker=asker,
            warehouse=warehouse,
            grantable=grantable,
            dialect=dialect,
        )
        if str(row.get("question") or "") == asked
    ]
    if not hits:
        return ("miss", "")
    intents = {str(row.get("intent") or "") for row in hits}
    if len(intents) != 1:
        return ("miss", "")
    return ("run", str(hits[0].get("sql") or ""))


def saved_sql(
    question: str,
    *,
    space_id: str | None,
    asker: str | None,
    warehouse: Path | None = None,
    grantable: set[str] | None = None,
    dialect: str | None = None,
) -> list[str]:
    """Stored SQL texts for tests. Rows are not stored."""
    asked = question or ""
    return [
        str(row.get("sql") or "")
        for row in _loaded(
            space_id=space_id,
            asker=asker,
            warehouse=warehouse,
            grantable=grantable,
            dialect=dialect,
        )
        if str(row.get("question") or "") == asked
    ]
