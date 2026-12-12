"""DMS-ANSWERLOG-01. Flag ``DMS_ANSWER_LOG`` (digit 1 only, default off).

Every served answer is one log row (question, SQL, fingerprint, result_id,
data_version, grants hash, timestamps, latency) and a pointer to the full
stored result. Raw rows stay out of the log. ``DMS_SIM_CACHE`` also turns
logging on, because the cache reads this store.
"""

from __future__ import annotations

import hashlib
import math
import os
import threading
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dms_core.ids import mint_id

from dms_executor.answer_store import (
    AnswerStore,
    DuckAnswerStore,
    LogRecord,
    StoredResult,
)
from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.skills_quarantine import item_result_hash
from dms_executor.verified_queries import normalize_verified_question, scope_key

_STORES: dict[str, DuckAnswerStore] = {}
_STORE_LOCK = threading.Lock()

LOG_FLAG = "DMS_ANSWER_LOG"
CACHE_FLAG = "DMS_SIM_CACHE"
DIR_ENV = "DMS_ANSWER_LOG_DIR"
_VERSION_TABLE = "main._table_data_version"
_EMBED_DIM = 128
_GRAM = 3


def log_enabled() -> bool:
    """True when the log flag or the cache flag is the digit 1."""
    return os.environ.get(LOG_FLAG, "").strip() == "1" or cache_flag_on()


def cache_flag_on() -> bool:
    return os.environ.get(CACHE_FLAG, "").strip() == "1"


def normalize_question(question: str) -> str:
    return normalize_verified_question(question)


def grants_hash(grants: Sequence[str] | None) -> str:
    names = sorted({str(name).strip().lower() for name in (grants or []) if str(name).strip()})
    return hashlib.sha256("\n".join(names).encode("utf-8")).hexdigest()


def sql_fingerprint(sql: str, dialect: str | None = None) -> str:
    from dms_executor.sql_vote import normalize_sql

    text = normalize_sql(sql or "", dialect or SERVING_DIALECT)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def embed_text(text: str) -> tuple[float, ...]:
    """Local hashing embedding. No API key and no provider call."""
    vec = [0.0] * _EMBED_DIM
    folded = normalize_question(text)
    if not folded:
        return tuple(vec)
    padded = f"  {folded}  "
    width = _GRAM
    if len(padded) < width:
        padded = padded.ljust(width)
    for i in range(len(padded) - width + 1):
        gram = padded[i : i + width]
        digest = hashlib.sha256(gram.encode("utf-8")).digest()
        a = int.from_bytes(digest[:2], "big") % _EMBED_DIM
        b = int.from_bytes(digest[2:4], "big") % _EMBED_DIM
        vec[a] += 1.0
        vec[b] += 0.5
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return tuple(x / norm for x in vec)


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for a, b in zip(left, right, strict=True):
        dot += a * b
        na += a * a
        nb += b * b
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / math.sqrt(na * nb)


def store_for(space_id: str | None, warehouse: Path | None) -> AnswerStore:
    sid = scope_key(space_id)
    raw = os.environ.get(DIR_ENV, "").strip()
    if raw:
        root = Path(raw) / sid
    elif warehouse is not None:
        root = Path(warehouse).parent / "answer_log" / sid
    else:
        root = Path(os.environ.get("TMPDIR", "/tmp")) / "dms_answer_log" / sid
    key = str(root.resolve())
    with _STORE_LOCK:
        store = _STORES.get(key)
        if store is None:
            store = DuckAnswerStore(root)
            _STORES[key] = store
        return store


def bump_data_version(con: Any, table: str) -> int:
    """Per-table change marker. No-op when both flags are off."""
    if not log_enabled():
        return 0
    name = _bare_table(table)
    if not name:
        return 0
    con.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_VERSION_TABLE} (
          table_name VARCHAR PRIMARY KEY,
          version BIGINT,
          updated_at TIMESTAMP
        )
        """
    )
    row = con.execute(
        f"SELECT version FROM {_VERSION_TABLE} WHERE table_name = ?",
        [name],
    ).fetchone()
    nxt = int(row[0]) + 1 if row else 1
    if row:
        con.execute(
            f"UPDATE {_VERSION_TABLE} SET version = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE table_name = ?",
            [nxt, name],
        )
    else:
        con.execute(
            f"INSERT INTO {_VERSION_TABLE} (table_name, version, updated_at) "
            "VALUES (?, ?, CURRENT_TIMESTAMP)",
            [name, nxt],
        )
    return nxt


def table_version(con: Any, table: str) -> int:
    name = _bare_table(table)
    if not name:
        return 0
    try:
        row = con.execute(
            f"SELECT version FROM {_VERSION_TABLE} WHERE table_name = ?",
            [name],
        ).fetchone()
    except Exception:
        return 0
    return int(row[0]) if row else 0


def data_version_for_sql(
    sql: str,
    warehouse: Path | None,
    dialect: str | None = None,
) -> str:
    names = cited_table_names(sql, dialect)
    if warehouse is None or not Path(warehouse).exists():
        return _version_digest({name: 0 for name in names} or {"*": 0})
    from dms_executor.demo_warehouse import connect_serving

    try:
        con = connect_serving(Path(warehouse))
    except Exception:
        return _version_digest({name: 0 for name in names} or {"*": 0})
    try:
        versions = {name: table_version(con, name) for name in names}
    finally:
        con.close()
    if not versions:
        versions = {"*": 0}
    return _version_digest(versions)


def cited_table_names(sql: str, dialect: str | None = None) -> list[str]:
    from dms_executor.harness_sql import cited_tables

    names = cited_tables(sql or "", dialect or SERVING_DIALECT)
    out: list[str] = []
    for name in names:
        bare = _bare_table(name)
        if bare and bare not in out:
            out.append(bare)
    return out


def _bare_table(name: str) -> str:
    text = (name or "").strip().strip('"').strip("`")
    if "." in text:
        text = text.rsplit(".", 1)[-1]
    return text.strip().strip('"').lower()


def _version_digest(versions: Mapping[str, int]) -> str:
    lines = [f"{name}={versions[name]}" for name in sorted(versions)]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def is_eval_question(question: str) -> bool:
    from dms_executor.feedback_learn import eval_question_hashes, question_hash

    hashes, ok = eval_question_hashes()
    if not ok:
        return True
    if not hashes:
        return False
    return question_hash(question) in hashes


def stamp_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def put_answer(
    *,
    question: str,
    sql: str,
    rows: Sequence[Mapping[str, Any]],
    space_id: str | None,
    warehouse: Path | None,
    grants: Sequence[str] | None,
    latency_ms: int = 0,
    eval_pack: bool | None = None,
    dialect: str | None = None,
    asked_at: str | None = None,
) -> LogRecord | None:
    """Store the full result and append one log row. Flag off writes nothing."""
    if not log_enabled():
        return None
    statement = (sql or "").strip()
    if not statement:
        return None
    store = store_for(space_id, warehouse)
    stored = store.put_result(sql=statement, rows=rows)
    packed = bool(eval_pack) if eval_pack is not None else is_eval_question(question)
    now = stamp_now()
    record = LogRecord(
        log_id=mint_id("log"),
        space_id=scope_key(space_id),
        question=question or "",
        normalized_question=normalize_question(question or ""),
        embedding=embed_text(question or ""),
        sql=statement,
        sql_fingerprint=sql_fingerprint(statement, dialect),
        result_id=stored.result_id,
        result_sha256=stored.sha256,
        row_count=len(stored.rows),
        data_version=data_version_for_sql(statement, warehouse, dialect),
        grants_hash=grants_hash(grants),
        asked_at=asked_at or now,
        served_at=now,
        latency_ms=max(0, int(latency_ms)),
        eval_pack=packed,
    )
    store.append(record)
    return record


def note_answer(
    env: Mapping[str, Any] | None,
    *,
    question: str,
    space_id: str | None,
    warehouse: Path | None,
    grants: Sequence[str] | None,
    started: float | None = None,
    dialect: str | None = None,
) -> LogRecord | None:
    """Append a served envelope. Abstains and flag-off write nothing."""
    if not log_enabled() or not isinstance(env, dict):
        return None
    if env.get("abstained"):
        return None
    sql = env.get("sql_used")
    if not isinstance(sql, str) or not sql.strip():
        return None
    rows = env.get("rows")
    if not isinstance(rows, list):
        rows = []
    latency = 0
    if started is not None:
        latency = int((time.perf_counter() - started) * 1000)
    else:
        raw = env.get("latency_ms")
        if isinstance(raw, (int, float)):
            latency = int(raw)
    record = put_answer(
        question=question,
        sql=sql,
        rows=[row for row in rows if isinstance(row, dict)],
        space_id=space_id,
        warehouse=warehouse,
        grants=grants,
        latency_ms=latency,
        dialect=dialect,
        eval_pack=is_eval_question(question),
    )
    if record is not None and isinstance(env, dict):
        env["result_id"] = record.result_id
        env["result_sha256"] = record.result_sha256
        env["data_version"] = record.data_version
    return record


def load_result(
    result_id: str, *, space_id: str | None, warehouse: Path | None
) -> StoredResult | None:
    return store_for(space_id, warehouse).get_result(result_id)


def replay_sha256(
    record: LogRecord,
    *,
    warehouse: Path | None,
    space_id: str | None = None,
) -> str:
    """sha256 of the stored full result. Does not re-read the lake."""
    stored = store_for(space_id or record.space_id, warehouse).get_result(record.result_id)
    if stored is None:
        return ""
    return item_result_hash(stored.rows)
