"""FEEDBACK-LEARN-01 (dms#652): learn SQL shapes from feedback, never figures.

Behind ``DMS_FEEDBACK_LEARN`` (digit 1 only, default off). With the flag off
nothing here runs and the verified-question store behaves as it does today.

The store already keeps a confirmed question and its SQL, never its result,
and every replay or example is executed live. This module adds two guards on
the rows that store hands to an ask, for few-shot context and for exact replay:

- **Eval exclusion.** An operator names a file of eval-pack question hashes
  (``DMS_EVAL_QUESTION_HASHES_FILE``, one sha256 of the normalized question per
  line; ``scripts/feedback_leakage_report.py --write-hashes`` makes it). A
  stored example whose own question is in that pack is not used, so a scored
  run cannot rise by replaying or copying a saved answer to its own question.
  A file that is named but unreadable, empty or malformed fails closed: no
  stored example is used at all.
- **EXPLAIN quarantine.** A stored example whose SQL no longer passes EXPLAIN
  on the Space warehouse (a column was dropped, a table renamed) is
  quarantined: it is recorded in ``main._verified_quarantine`` and never used.
  Only DuckDB lakes are checked; a row for another dialect is kept as today.

The match is on the stored example's question, never on the question being
asked, so this is not a word rule.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import threading
from collections.abc import Iterable, Iterator
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dms_executor.demo_warehouse import SERVING_DIALECT

LEARN_ENV = "DMS_FEEDBACK_LEARN"
EVAL_HASHES_ENV = "DMS_EVAL_QUESTION_HASHES_FILE"
QUARANTINE_TABLE = "main._verified_quarantine"
EXPLAIN_FAILED = "explain_failed"
EVAL_EXCLUDED = "eval_question"
_DUCKDB = frozenset({"", SERVING_DIALECT})
_CACHE_CAP = 512

logger = logging.getLogger(__name__)

_EVAL_OVERRIDE: ContextVar[frozenset[str] | None] = ContextVar(
    "dms_feedback_eval_hashes", default=None
)
_EXPLAIN_CACHE: dict[tuple[str, int, str], tuple[bool, str]] = {}
_CACHE_LOCK = threading.Lock()


def feedback_learn_enabled() -> bool:
    return os.environ.get(LEARN_ENV, "").strip() == "1"


def question_hash(text: str) -> str:
    """sha256 of the store's normalized question. The eval file holds these."""
    from dms_executor.verified_queries import normalize_verified_question

    return hashlib.sha256(normalize_verified_question(text).encode("utf-8")).hexdigest()


@contextlib.contextmanager
def eval_exclusion(hashes: Iterable[str] | None) -> Iterator[None]:
    """Use these hashes for this context, whatever the environment says.

    An empty iterable means leakage on: nothing is excluded.
    """
    token = _EVAL_OVERRIDE.set(frozenset(hashes or ()))
    try:
        yield
    finally:
        _EVAL_OVERRIDE.reset(token)


def eval_question_hashes() -> tuple[frozenset[str], bool]:
    """(hashes, ok). Not ok means the named file is unusable: fail closed."""
    bound = _EVAL_OVERRIDE.get()
    if bound is not None:
        return bound, True
    raw = os.environ.get(EVAL_HASHES_ENV)
    if raw is None:
        return frozenset(), True
    try:
        lines = Path(raw.strip()).read_text(encoding="utf-8").splitlines()
    except OSError:
        return frozenset(), False
    hashes = {line.strip().lower() for line in lines if line.strip()}
    valid = all(len(h) == 64 and all(c in "0123456789abcdef" for c in h) for h in hashes)
    if not hashes or not valid:
        return frozenset(), False
    return frozenset(hashes), True


def _explain(sql: str, warehouse: Path) -> tuple[bool, str]:
    from dms_executor.demo_warehouse import connect_serving
    from dms_executor.manifest import SecurityEvent, reject_hostile_chat_sql

    try:
        reject_hostile_chat_sql(sql)
    except SecurityEvent:
        return False, "hostile_sql"
    try:
        con = connect_serving(warehouse)
    except Exception:  # noqa: BLE001 -- no lake to check against: do not quarantine
        return True, "unchecked"
    try:
        con.execute(f"EXPLAIN {sql}")
    except Exception as exc:  # noqa: BLE001 -- any refusal is a failed EXPLAIN
        return False, f"{type(exc).__name__}: {str(exc).splitlines()[0][:200] if str(exc) else ''}"
    finally:
        con.close()
    return True, "ok"


def explain_ok(sql: str, warehouse: Path) -> tuple[bool, str]:
    """EXPLAIN the stored SQL on the lake as it is now. Cached per lake version."""
    try:
        stamp = warehouse.stat().st_mtime_ns
    except OSError:
        return True, "unchecked"
    key = (str(warehouse), stamp, sql)
    with _CACHE_LOCK:
        hit = _EXPLAIN_CACHE.get(key)
    if hit is not None:
        return hit
    result = _explain(sql, warehouse)
    with _CACHE_LOCK:
        if len(_EXPLAIN_CACHE) >= _CACHE_CAP:
            _EXPLAIN_CACHE.clear()
        _EXPLAIN_CACHE[key] = result
    return result


def _ensure_quarantine(con: Any) -> None:
    from dms_executor.lake_schema import catalog_lock

    with catalog_lock:
        con.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {QUARANTINE_TABLE} (
              asset_id VARCHAR NOT NULL,
              space_id VARCHAR NOT NULL,
              reason VARCHAR NOT NULL,
              detail VARCHAR,
              quarantined_at TIMESTAMPTZ
            )
            """
        )


def record_quarantine(row: dict[str, Any], reason: str, detail: str, warehouse: Path) -> bool:
    """Write one quarantine mark for a steward to see. Best effort: the row is
    excluded whether or not the mark is written."""
    from dms_executor.demo_warehouse import connect_file
    from dms_executor.verified_queries import _LOCK

    asset_id = str(row.get("asset_id") or "")
    space_id = str(row.get("space_id") or "")
    if not asset_id:
        return False
    try:
        with _LOCK:
            con = connect_file(warehouse, write=True)
            try:
                _ensure_quarantine(con)
                seen = con.execute(
                    f"SELECT 1 FROM {QUARANTINE_TABLE} WHERE asset_id = ? AND reason = ?",
                    [asset_id, reason],
                ).fetchone()
                if seen is None:
                    con.execute(
                        f"INSERT INTO {QUARANTINE_TABLE} VALUES (?, ?, ?, ?, ?)",
                        [asset_id, space_id, reason, detail[:300], datetime.now(UTC)],
                    )
            finally:
                con.close()
    except Exception:  # noqa: BLE001 -- the mark is for stewards; exclusion stands
        logger.warning("verified_quarantine_write_failed")
        return False
    return True


def list_quarantine(warehouse: Path, space_id: str | None = None) -> list[dict[str, Any]]:
    from dms_executor.demo_warehouse import connect_serving

    try:
        con = connect_serving(warehouse)
    except Exception:  # noqa: BLE001
        return []
    try:
        query = f"SELECT asset_id, space_id, reason, detail FROM {QUARANTINE_TABLE}"
        params: list[Any] = []
        if space_id:
            query += " WHERE space_id = ?"
            params.append(space_id)
        rows = con.execute(query, params).fetchall()
    except Exception:  # noqa: BLE001 -- no table yet is no quarantine
        return []
    finally:
        con.close()
    return [
        {"asset_id": r[0], "space_id": r[1], "reason": r[2], "detail": r[3]} for r in rows
    ]


def learn_filter(
    rows: Iterable[dict[str, Any]],
    *,
    warehouse: Path,
    dialect: str | None = None,
) -> list[dict[str, Any]]:
    """The stored rows an ask may use. Flag off: every row, unchanged."""
    kept = list(rows)
    if not feedback_learn_enabled():
        return kept
    hashes, ok = eval_question_hashes()
    if not ok:
        logger.warning("eval_question_hashes_unusable")
        return []
    out: list[dict[str, Any]] = []
    for row in kept:
        stored = str(row.get("question") or "")
        if hashes and question_hash(stored) in hashes:
            continue
        sql = str(row.get("sql") or "")
        if sql and (dialect or "").strip().lower() in _DUCKDB:
            passed, detail = explain_ok(sql, warehouse)
            if not passed:
                record_quarantine(row, EXPLAIN_FAILED, detail, warehouse)
                continue
        out.append(row)
    return out


__all__ = [
    "EVAL_HASHES_ENV",
    "EXPLAIN_FAILED",
    "LEARN_ENV",
    "QUARANTINE_TABLE",
    "eval_exclusion",
    "eval_question_hashes",
    "explain_ok",
    "feedback_learn_enabled",
    "learn_filter",
    "list_quarantine",
    "question_hash",
    "record_quarantine",
]
