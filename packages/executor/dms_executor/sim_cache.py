"""DMS-CACHE-01. Flag ``DMS_SIM_CACHE`` (digit 1 only, default off).

Lookup order: exact normalized question, same SQL fingerprint, similar
question by local embedding plus an equivalence check. A similar miss
asks back instead of serving. Identical grants only. Eval-pack questions
are not reused. Unchanged data_version serves the stored full result;
an ingest bump re-runs the saved SQL live. Preview is display text only.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from contextvars import ContextVar, Token
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dms_core.ids import mint_id

from dms_executor.answer_log import (
    CACHE_FLAG,
    cache_flag_on,
    cosine,
    data_version_for_sql,
    embed_text,
    grants_hash,
    is_eval_question,
    load_result,
    log_enabled,
    normalize_question,
    sql_fingerprint,
    store_for,
)
from dms_executor.answer_store import LogRecord, StoredResult
from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.row_listing import LISTING_CAP, found_rows_text

_SIM_K = 8
_SIM_FLOOR = 0.05
_NUM = re.compile(r"(?<![A-Za-z0-9])\d+(?:\.\d+)?(?![A-Za-z0-9])")
_RERUN: ContextVar[bool] = ContextVar("dms_sim_cache_rerun", default=False)
_TURN: ContextVar[_Turn | None] = ContextVar("dms_sim_cache_turn", default=None)


@dataclass(frozen=True)
class _Turn:
    space_id: str
    warehouse: Path | None
    grants: tuple[str, ...]
    grants_key: str
    question: str
    started: float
    dialect: str


@dataclass(frozen=True)
class CacheHit:
    kind: str
    record: LogRecord
    action: str
    rows: tuple[Mapping[str, Any], ...]


def enabled() -> bool:
    """True only when ``DMS_SIM_CACHE`` is the digit 1."""
    return cache_flag_on()


def bind_turn(
    *,
    question: str,
    space_id: str | None,
    warehouse: Path | None,
    grants: Sequence[str] | None,
    dialect: str | None = None,
) -> Token[_Turn | None]:
    from dms_executor.verified_queries import scope_key

    turn = _Turn(
        space_id=scope_key(space_id),
        warehouse=Path(warehouse) if warehouse is not None else None,
        grants=tuple(sorted({str(g).strip() for g in (grants or []) if str(g).strip()})),
        grants_key=grants_hash(grants),
        question=question or "",
        started=time.perf_counter(),
        dialect=dialect or SERVING_DIALECT,
    )
    return _TURN.set(turn)


def reset_turn(token: Token[_Turn | None]) -> None:
    _TURN.reset(token)


def clear_turn() -> None:
    _TURN.set(None)


def current_turn() -> _Turn | None:
    return _TURN.get()


def lookup(
    question: str,
    *,
    space_id: str | None,
    warehouse: Path | None,
    grants: Sequence[str] | None,
    sql: str | None = None,
    dialect: str | None = None,
    eval_pack: bool | None = None,
) -> tuple[str, LogRecord | None]:
    """``(kind, record)``. kind is exact, fingerprint, similar, askback, or miss."""
    if not enabled():
        return ("miss", None)
    packed = bool(eval_pack) if eval_pack is not None else is_eval_question(question)
    if packed:
        return ("miss", None)
    store = store_for(space_id, warehouse)
    from dms_executor.verified_queries import scope_key

    sid = scope_key(space_id)
    key = grants_hash(grants)
    rows = store.records(space_id=sid, grants_hash=key, eval_pack=False)
    if not rows:
        return ("miss", None)
    asked = normalize_question(question)
    for rec in reversed(rows):
        if rec.normalized_question == asked:
            return ("exact", rec)
    if sql and sql.strip():
        fp = sql_fingerprint(sql, dialect)
        for rec in reversed(rows):
            if rec.sql_fingerprint == fp:
                return ("fingerprint", rec)
    query_vec = embed_text(question)
    ranked: list[tuple[float, LogRecord]] = []
    for rec in rows:
        score = cosine(query_vec, rec.embedding)
        if score >= _SIM_FLOOR:
            ranked.append((score, rec))
    ranked.sort(key=lambda item: item[0], reverse=True)
    similar = ranked[:_SIM_K]
    for _score, rec in similar:
        if equivalent(question, rec.question, rec.sql, dialect):
            return ("similar", rec)
    if similar:
        return ("askback", similar[0][1])
    return ("miss", None)


def equivalent(
    new_question: str,
    candidate_question: str,
    candidate_sql: str,
    dialect: str | None = None,
) -> bool:
    """Same numbers and the same SQL string literals that the candidate asked.

    A check, not a word rule: it refuses a serve when slots disagree.
    """
    if _numbers(new_question) != _numbers(candidate_question):
        return False
    new_fold = normalize_question(new_question)
    cand_fold = normalize_question(candidate_question)
    for lit in _sql_strings(candidate_sql, dialect):
        token = " ".join(lit.casefold().split())
        if len(token) < 2:
            continue
        if token in cand_fold and token not in new_fold:
            return False
    return True


def _numbers(text: str) -> tuple[str, ...]:
    return tuple(_NUM.findall(text or ""))


def _sql_strings(sql: str, dialect: str | None) -> tuple[str, ...]:
    from sqlglot import exp, parse_one

    try:
        tree = parse_one(sql or "", read=dialect or SERVING_DIALECT)
    except Exception:
        return ()
    if tree is None:
        return ()
    out: list[str] = []
    for node in tree.find_all(exp.Literal):
        if node.is_string and isinstance(node.this, str) and node.this.strip():
            out.append(node.this)
    return tuple(out)


def fingerprint_rows(sql: str) -> list[dict[str, Any]] | None:
    """Reuse a stored full result when this SQL already ran on unchanged data."""
    if not enabled() or _RERUN.get():
        return None
    turn = _TURN.get()
    if turn is None or not (sql or "").strip():
        return None
    if is_eval_question(turn.question):
        return None
    store = store_for(turn.space_id, turn.warehouse)
    fp = sql_fingerprint(sql, turn.dialect)
    rec: LogRecord | None = None
    for item in reversed(
        store.records(space_id=turn.space_id, grants_hash=turn.grants_key, eval_pack=False)
    ):
        if item.sql_fingerprint == fp:
            rec = item
            break
    if rec is None:
        return None
    current = data_version_for_sql(rec.sql, turn.warehouse, turn.dialect)
    if current != rec.data_version:
        return None
    stored = load_result(rec.result_id, space_id=turn.space_id, warehouse=turn.warehouse)
    if stored is None:
        return None
    return [dict(row) for row in stored.rows]


def take_cached(
    question: str,
    *,
    space_id: str | None,
    session_id: str | None,
    warehouse: Path | None,
    grants: Sequence[str] | None,
    dialect: str | None = None,
) -> dict[str, Any] | None:
    """Envelope on a hit or an equivalence ask-back. None on a miss or flag off."""
    if not enabled():
        return None
    kind, rec = lookup(
        question,
        space_id=space_id,
        warehouse=warehouse,
        grants=grants,
        dialect=dialect,
    )
    if kind == "miss" or rec is None:
        return None
    if kind == "askback":
        return _askback(
            question,
            rec,
            space_id=space_id,
            session_id=session_id,
        )
    served = _serve(
        rec,
        question=question,
        kind=kind,
        space_id=space_id,
        session_id=session_id,
        warehouse=warehouse,
        grants=grants,
        dialect=dialect,
    )
    return served


def _serve(
    rec: LogRecord,
    *,
    question: str,
    kind: str,
    space_id: str | None,
    session_id: str | None,
    warehouse: Path | None,
    grants: Sequence[str] | None,
    dialect: str | None,
) -> dict[str, Any] | None:
    current = data_version_for_sql(rec.sql, warehouse, dialect)
    action = "serve"
    stored: StoredResult | None = None
    rows: list[dict[str, Any]]
    if current == rec.data_version:
        stored = load_result(rec.result_id, space_id=space_id, warehouse=warehouse)
        if stored is None:
            return None
        rows = [dict(row) for row in stored.rows]
    else:
        action = "rerun"
        token = _RERUN.set(True)
        try:
            from dms_executor.sql_loop import run_readonly

            live, err = run_readonly(
                rec.sql,
                Path(warehouse) if warehouse is not None else Path("."),
                grants=set(grants or ()),
            )
        finally:
            _RERUN.reset(token)
        if err or live is None:
            return None
        rows = [row for row in live if isinstance(row, dict)]
    return _envelope(
        question=question,
        sql=rec.sql,
        rows=rows,
        kind=kind,
        action=action,
        record=rec,
        space_id=space_id,
        session_id=session_id,
    )


def _envelope(
    *,
    question: str,
    sql: str,
    rows: list[dict[str, Any]],
    kind: str,
    action: str,
    record: LogRecord,
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    from dms_executor.envelope import assert_envelope_valid, build_answer_envelope

    preview = found_rows_text(rows, cap=LISTING_CAP)
    env = build_answer_envelope(
        answer_id=mint_id("ans"),
        text=preview,
        badge="AI_SQL_RAN",
        abstained=False,
        sql_used=sql,
        rows=rows,
        contributing_sources=[
            {
                "ref_id": "ref_anslog",
                "container": "query",
                "kind": "sql",
                "row_count": len(rows),
                "contribution": 1.0,
            }
        ],
        drillthrough_token="demo_anslog",
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        question=question,
        route="sim_cache",
    )
    env["cache_hit"] = True
    env["cache_kind"] = kind
    env["cache_action"] = action
    env["result_id"] = record.result_id
    env["result_sha256"] = record.result_sha256
    env["data_version"] = record.data_version
    env["preview_rows"] = rows[:LISTING_CAP]
    assert_envelope_valid(env)
    return env


def _askback(
    question: str,
    rec: LogRecord,
    *,
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    from dms_executor.abstain import build_abstain
    from dms_executor.envelope import assert_envelope_valid, attach_clarify_block

    env = build_abstain(
        reason="cache_equiv_askback",
        question=question,
        stage="sim_cache",
        answer_id=mint_id("ans"),
        text="I need a closer reading before I reuse a saved answer.",
        values=[],
        rows=[],
        sql_used=None,
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="needs_clarification",
        abstain_reason="cache_equiv_askback",
    )
    attach_clarify_block(
        env,
        question=question,
        readings=[
            {
                "id": "r1",
                "text": rec.question,
                "sql_preview": rec.sql,
            }
        ],
        clarify_id=mint_id("clr"),
    )
    env["cache_hit"] = False
    env["cache_kind"] = "askback"
    assert_envelope_valid(env)
    return env


def pair_report(
    pairs: Sequence[Mapping[str, Any]],
    *,
    space_id: str,
    warehouse: Path | None,
    grants: Sequence[str],
    expect_hit: bool,
) -> dict[str, Any]:
    """Seed each pair.a, look up pair.b. Reports hit rate, p50, wrong serves."""
    from dms_executor.answer_log import put_answer

    times: list[float] = []
    hits = 0
    wrong = 0
    askbacks = 0
    for item in pairs:
        put_answer(
            question=str(item["a"]),
            sql=str(item["sql"]),
            rows=list(item.get("rows") or [{"n": 1}]),
            space_id=space_id,
            warehouse=warehouse,
            grants=grants,
            eval_pack=False,
        )
        t0 = time.perf_counter()
        kind, rec = lookup(
            str(item["b"]),
            space_id=space_id,
            warehouse=warehouse,
            grants=grants,
        )
        times.append((time.perf_counter() - t0) * 1000)
        if kind in {"exact", "fingerprint", "similar"} and rec is not None:
            hits += 1
            if not expect_hit:
                wrong += 1
        elif kind == "askback":
            askbacks += 1
    ordered = sorted(times)
    p50 = 0.0
    if ordered:
        p50 = ordered[len(ordered) // 2]
    n = len(pairs)
    return {
        "n": n,
        "hits": hits,
        "askbacks": askbacks,
        "wrong_serves": wrong,
        "hit_rate": (hits / n) if n else 0.0,
        "p50_ms": p50,
    }


# Silence unused import of CACHE_FLAG for grep of the env name.
_ = CACHE_FLAG, log_enabled
