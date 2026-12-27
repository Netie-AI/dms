"""Space-scoped verified question to SQL assets (VQ-02, VQ-RAG-01).

Steward-registered, not Cortex pack YAML. With ``DMS_VQ_RAG`` off (the
default), match is exact normalize plus synonyms stored on the asset, and
``maybe_verified_ask`` replays that SQL through Cortex. With the flag on,
that replay returns nothing. Similar rows are few-shot examples for the SQL
writer. Similarity is an embedding from the Cortex client when it exposes
one (OpenVault still picks the model) and Okapi BM25 otherwise. No word list.

Save-on-Yes stores one row per question: the question, the SQL, a schema
hash, and a provenance token (``yes:reconfirm`` or ``yes:vote``). A steward
adjust (``DMS_STUDIO_ADJUST``, default off) stores provenance
``steward_adjusted`` plus the actor only when ``DMS_VQ_RAG`` is on, the same
write gate as save-on-Yes. Lookup never replays that provenance.
Revoked rows are not retrieved. A
listed pack hash, SQL hash, or result hash is not written. Leading
underscore hides the table from Library listings.

Every read goes through ``_rows_for_space``, which applies
``filter_retrieved_rows``. Writes whose pack hash, SQL content hash, or
result hash is listed raise ``scored_pack_write_blocked``.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

from dms_executor.demo_ask import normalize_ask_question
from dms_executor.demo_grants import canonical_space_id
from dms_executor.demo_warehouse import (
    DEMO_TABLES,
    SERVING_DIALECT,
    ensure_demo_warehouse,
    warehouse_path,
)
from dms_executor.envelope import assert_envelope_valid, build_answer_envelope
from dms_executor.grant_struct import serve_gap
from dms_executor.manifest import SecurityEvent, reject_hostile_chat_sql
from dms_executor.pay_totals import is_withheld, pay_withheld
from dms_executor.row_listing import found_rows_text
from dms_executor.skills_quarantine import (
    canonical_pack_hash,
    filter_retrieved_rows,
    reject_scored_write,
)
from dms_executor.stated_values import missing_filter_value_reason
from dms_executor.total_guard import repeated_input_reason

#: Leading underscore keeps this out of list_bronze_tables / Library tree.
_TABLE = "main._verified_queries"
_LOCK = threading.Lock()
_IDENT = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\b")
_TOKEN = re.compile(r"\w+", re.UNICODE)
_KNOWN = frozenset(DEMO_TABLES)
_COMPANY = "company-default"
_FLAG = "DMS_VQ_RAG"
_FLAG_ON = frozenset({"1", "true", "yes", "on"})
_SAVE_PROVENANCE = frozenset({"yes:reconfirm", "yes:vote"})
_ADJUST_FLAG = "DMS_STUDIO_ADJUST"
_FEEDBACK_FLAG = "DMS_FEEDBACK_LOOP"
PROVENANCE_STEWARD_ADJUSTED = "steward_adjusted"
PROVENANCE_CREATE_ACCEPT = "create_accept"
PROVENANCE_FEEDBACK_YES = "feedback_yes"
PROVENANCE_FEEDBACK_APPROVED = "feedback_approved"
_FEEDBACK_PROVENANCE = frozenset(
    {PROVENANCE_FEEDBACK_YES, PROVENANCE_FEEDBACK_APPROVED}
)
# Filed from a grant ask-back. A proposal, never an answer to replay.
PROVENANCE_GRANT_PROPOSAL = "grant_askback_proposed"
# LEARN-PICKS-01: a reading the user picked. Context only, never replayed.
PROVENANCE_PICK = "pick_confirmed"
_NOT_REPLAYED = frozenset(
    {
        PROVENANCE_STEWARD_ADJUSTED,
        PROVENANCE_CREATE_ACCEPT,
        PROVENANCE_GRANT_PROPOSAL,
        PROVENANCE_PICK,
    }
    | _FEEDBACK_PROVENANCE
)
# ponytail: fixed preview size. Upgrade: the ask page size, still read-only.
_ADJUST_PREVIEW_CAP = 200
_SKIP_ROUTES = frozenset({"verified_query", "l1_governed_metric"})
# ponytail: fixed k. Upgrade: a caller token budget.
_EXAMPLE_LIMIT = 3
_BM25_K1 = 1.5
_BM25_B = 0.75
logger = logging.getLogger(__name__)


def scope_key(space_id: str | None) -> str:
    """Durable Space key. Blank / omitted is company-default, never 'all Spaces'."""
    raw = (space_id or "").strip()
    if not raw or raw == _COMPANY:
        return _COMPANY
    return canonical_space_id(raw)


def normalize_verified_question(question: str) -> str:
    return " ".join(normalize_ask_question(question).casefold().split())


def vq_rag_enabled() -> bool:
    """``DMS_VQ_RAG`` is off unless set to a true token.

    ``DMS_EVAL_MODE=1`` keeps the flag reading honest for tests, and the
    store functions still refuse IO. Retrieval itself is blocked in
    ``_rows_for_space`` / ``_connect``.
    """
    return os.environ.get(_FLAG, "").strip().lower() in _FLAG_ON


def studio_adjust_enabled() -> bool:
    """``DMS_STUDIO_ADJUST`` is off unless it is the digit 1."""
    return os.environ.get(_ADJUST_FLAG, "0").strip() == "1"


def feedback_examples_enabled() -> bool:
    """``DMS_FEEDBACK_LOOP`` is off unless it is the digit 1."""
    return os.environ.get(_FEEDBACK_FLAG, "0").strip() == "1"


class AdjustDisabled(RuntimeError):
    """The adjust flag is off. Nothing ran and nothing was stored."""


def _grantable(space_id: str | None, warehouse: Path | None) -> set[str]:
    from dms_executor import Executor

    lookup = None if scope_key(space_id) == _COMPANY else space_id
    return set(Executor(cortex=None, warehouse_path=warehouse).grantable_tables(space_id=lookup))


def _named_warehouse_tables(sql: str) -> set[str]:
    # ponytail: identifier scan against DEMO_TABLES — upgrade to sqlglot in this
    # package if stewards start registering CTE-heavy SQL that name-shadows tables.
    return {tok for tok in _IDENT.findall(sql or "") if tok in _KNOWN}


def _sql_outside_space(sql: str, grantable: set[str]) -> set[str]:
    return _named_warehouse_tables(sql) - grantable


def _ensure(con: duckdb.DuckDBPyConnection) -> None:
    from dms_executor.lake_schema import catalog_lock

    # First CREATE from two cursors write-write conflicts. Later IF NOT EXISTS does not.
    with catalog_lock:
        con.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_TABLE} (
              asset_id VARCHAR PRIMARY KEY,
              space_id VARCHAR NOT NULL,
              question VARCHAR NOT NULL,
              question_norm VARCHAR NOT NULL,
              sql_text VARCHAR NOT NULL,
              synonyms_json VARCHAR NOT NULL,
              created_at TIMESTAMPTZ,
              pack_hash VARCHAR,
              schema_hash VARCHAR,
              provenance VARCHAR,
              revoked_at TIMESTAMPTZ,
              actor VARCHAR
            )
            """
        )
        # Tables created before pack_hash existed. CREATE IF NOT EXISTS does not
        # add the column. NULL means no provenance: the filter then uses the SQL
        # content hash and, when result hashes are configured, the result hash.
        names = {
            str(row[0]).lower()
            for row in con.execute(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_name = '_verified_queries'
                """
            ).fetchall()
        }
        if "pack_hash" not in names:
            con.execute(f"ALTER TABLE {_TABLE} ADD COLUMN pack_hash VARCHAR")
            names.add("pack_hash")
        for column, decl in (
            ("schema_hash", "VARCHAR"),
            ("provenance", "VARCHAR"),
            ("revoked_at", "TIMESTAMPTZ"),
            ("actor", "VARCHAR"),
        ):
            if column not in names:
                con.execute(f"ALTER TABLE {_TABLE} ADD COLUMN {column} {decl}")


def _connect(
    path: Path | None, *, write: bool = False, seed: bool = True
) -> duckdb.DuckDBPyConnection:
    from dms_executor.demo_warehouse import connect_file, connect_serving
    from dms_executor.eval_mode import EvalIsolation, blocks_memory

    if blocks_memory():
        raise EvalIsolation("eval_mode_blocks_verified_queries")
    if not seed:
        db = Path(path) if path is not None else warehouse_path()
        if not db.is_file():
            raise FileNotFoundError(db)
    else:
        db = ensure_demo_warehouse(path)
    if write:
        return connect_file(db, write=True)
    return connect_serving(db)


def _cell(value: Any) -> Any:
    if isinstance(value, Decimal):
        # DuckDB DECIMAL. A string here is invisible to E4, so a true SUM
        # reads as an uncited figure.
        return float(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _json_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{str(k): _cell(v) for k, v in row.items()} for row in rows]


def _as_of() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _synonyms_norm(raw: list[str] | None) -> list[str]:
    out: list[str] = []
    for item in raw or []:
        n = normalize_verified_question(str(item))
        if n and n not in out:
            out.append(n)
    return out


def _stored_row(row: tuple[Any, ...]) -> dict[str, Any]:
    created = row[6]
    created_s = created.isoformat() if hasattr(created, "isoformat") else str(created)
    syn = json.loads(row[5] or "[]")
    revoked = row[10] if len(row) > 10 else None
    if revoked is not None and hasattr(revoked, "isoformat"):
        revoked = revoked.isoformat()
    return {
        "asset_id": row[0],
        "space_id": row[1],
        "question": row[2],
        "question_norm": row[3],
        "sql": row[4],
        "synonyms": syn if isinstance(syn, list) else [],
        "created_at": created_s,
        "pack_hash": row[7] if len(row) > 7 else None,
        "schema_hash": row[8] if len(row) > 8 else None,
        "provenance": row[9] if len(row) > 9 else None,
        "revoked_at": revoked,
        "actor": row[11] if len(row) > 11 else None,
    }


def _public_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "asset_id": row["asset_id"],
        "space_id": row["space_id"],
        "question": row["question"],
        "sql": row["sql"],
        "synonyms": row["synonyms"],
        "created_at": row["created_at"],
    }


def _rows_for_space(db: Path, sid: str, *, seed: bool = True) -> list[dict[str, Any]]:
    """Load one Space on the serving connection, then drop scored-pack rows.

    Register creates the table. Lookup does not: a missing table is no rows.
    A table from before a column existed is read with a null for that column.
    ``DMS_EVAL_MODE=1`` is no rows and does not open the store.
    """
    from dms_executor.eval_mode import blocks_memory

    if blocks_memory():
        return []

    def _expr(names: set[str], column: str) -> str:
        return column if column in names else "NULL"

    con = _connect(db, seed=seed)
    try:
        try:
            found = con.execute(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_name = '_verified_queries'
                """
            ).fetchall()
        except duckdb.CatalogException:
            return []
        names = {str(row[0]).lower() for row in found}
        if "asset_id" not in names:
            return []
        try:
            raw = con.execute(
                f"""
                SELECT asset_id, space_id, question, question_norm, sql_text,
                       synonyms_json, created_at, {_expr(names, "pack_hash")},
                       {_expr(names, "schema_hash")}, {_expr(names, "provenance")},
                       {_expr(names, "revoked_at")}, {_expr(names, "actor")}
                FROM {_TABLE}
                WHERE space_id = ?
                ORDER BY created_at DESC
                """,
                [sid],
            ).fetchall()
        except duckdb.CatalogException:
            return []
    finally:
        con.close()
    return filter_retrieved_rows((_stored_row(row) for row in raw), warehouse=db)


def register_verified_query(
    *,
    space_id: str,
    question: str,
    sql: str,
    synonyms: list[str] | None = None,
    pack_hash: str | None = None,
    path: Path | None = None,
    dialect: str | None = None,
) -> dict[str, Any]:
    """Persist a Space-scoped Q→SQL asset after hostile + grant checks."""
    from dms_executor.eval_mode import EvalIsolation, blocks_memory

    if blocks_memory():
        raise EvalIsolation("eval_mode_blocks_verified_queries")
    sid = scope_key(space_id)
    q = (question or "").strip()
    sql_text = (sql or "").strip()
    if not sid:
        raise ValueError("space_id_required")
    if not q:
        raise ValueError("question_required")
    if not sql_text:
        raise ValueError("sql_required")
    db = path or warehouse_path()
    grantable = _grantable(space_id, db)
    # Statement count before the hostile scanner, both inside serve_gap.
    # A plain ungranted demo table keeps the sql_not_in_space sentence.
    gap = serve_gap(sql_text, grantable=grantable, dialect=dialect)
    # A plain ungranted relation still reaches the demo-table sentence.
    # ``ungranted:file`` and ``ungranted:unparsed`` do too; anything else raises.
    if gap and gap != "ungranted" and not str(gap).startswith("ungranted:"):
        raise ValueError(gap)
    leaked = _sql_outside_space(sql_text, grantable)
    if leaked:
        raise ValueError(f"sql_not_in_space:{','.join(sorted(leaked))}")
    if gap:
        raise ValueError(gap)
    from dms_executor.space_ontology import lake_alias_list_reason

    # JOIN-ALIAS-LIST-01: renamed columns hide which ones a join compares. Replay refuses it too.
    renamed = lake_alias_list_reason(sql_text, db, grantable, dialect or SERVING_DIALECT)
    if renamed:
        raise ValueError(renamed)
    qn = normalize_verified_question(q)
    syn = _synonyms_norm(synonyms)
    carried = canonical_pack_hash(pack_hash)
    # Before DELETE: a blocked rewrite must not drop the row already stored.
    # Question text is not an exclusion input.
    reject_scored_write({"sql": sql_text, "pack_hash": carried}, warehouse=db)
    asset_id = f"vq_{uuid.uuid4().hex[:16]}"
    created = datetime.now(UTC)
    with _LOCK:
        con = _connect(db, write=True)
        try:
            _ensure(con)
            con.execute(
                f"DELETE FROM {_TABLE} WHERE space_id = ? AND question_norm = ?",
                [sid, qn],
            )
            con.execute(
                f"""
                INSERT INTO {_TABLE}
                  (asset_id, space_id, question, question_norm, sql_text,
                   synonyms_json, created_at, pack_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [asset_id, sid, q, qn, sql_text, json.dumps(syn), created, carried],
            )
        finally:
            con.close()
    return {
        "asset_id": asset_id,
        "space_id": sid,
        "question": q,
        "sql": sql_text,
        "synonyms": syn,
        "created_at": created.isoformat(),
    }


def list_verified_queries(*, space_id: str, path: Path | None = None) -> list[dict[str, Any]]:
    sid = scope_key(space_id)
    db = path or warehouse_path()
    return [_public_row(row) for row in _rows_for_space(db, sid)]


def list_gold_candidates(*, space_id: str, path: Path | None = None) -> list[dict[str, Any]]:
    """Rows the Space bench may copy as gold.

    Feedback rows are examples only. A grant proposal is a formula nobody ran.
    """
    sid = scope_key(space_id)
    db = path or warehouse_path()
    return [
        _public_row(row)
        for row in _rows_for_space(db, sid)
        if row.get("provenance") not in _FEEDBACK_PROVENANCE
        and row.get("provenance") != PROVENANCE_GRANT_PROPOSAL
    ]


def openvault_embedder(client: Any) -> Callable[[list[str]], Any] | None:
    """The client's embed callable, or None.

    Called with the texts only. No model name and no provider key. OpenVault
    still chooses the model when the client has this method.
    """
    if client is None:
        return None
    fn = getattr(client, "embed", None)
    if not callable(fn):
        fn = getattr(client, "embeddings", None)
    if not callable(fn):
        return None

    def _embed(texts: list[str]) -> Any:
        return fn(list(texts))

    return _embed


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall((text or "").casefold())


def _bm25_scores(query: str, docs: list[str]) -> list[float]:
    """Okapi BM25. Tokens are word characters. No stop list."""
    q_tokens = _tokens(query)
    if not q_tokens or not docs:
        return [0.0] * len(docs)
    tokenized = [_tokens(doc) for doc in docs]
    n = len(docs)
    avgdl = sum(len(toks) for toks in tokenized) / n
    df: dict[str, int] = {}
    for toks in tokenized:
        for tok in set(toks):
            df[tok] = df.get(tok, 0) + 1
    scores: list[float] = []
    for toks in tokenized:
        tf: dict[str, int] = {}
        for tok in toks:
            tf[tok] = tf.get(tok, 0) + 1
        dl = len(toks) or 1
        score = 0.0
        for tok in q_tokens:
            freq = tf.get(tok, 0)
            if not freq:
                continue
            n_q = df.get(tok, 0)
            idf = math.log(1.0 + (n - n_q + 0.5) / (n_q + 0.5))
            denom = freq + _BM25_K1 * (1.0 - _BM25_B + _BM25_B * dl / avgdl)
            score += idf * (freq * (_BM25_K1 + 1.0)) / denom
        scores.append(score)
    return scores


def _as_vectors(raw: Any, n: int) -> list[list[float]] | None:
    if not isinstance(raw, list) or len(raw) != n:
        return None
    out: list[list[float]] = []
    width = 0
    for item in raw:
        vec = item
        if isinstance(item, dict):
            vec = item.get("embedding")
            if vec is None:
                vec = item.get("vector")
        if not isinstance(vec, (list, tuple)) or not vec:
            return None
        try:
            nums = [float(x) for x in vec]
        except (TypeError, ValueError):
            return None
        if width and len(nums) != width:
            return None
        width = len(nums)
        out.append(nums)
    return out


def _cosine(left: list[float], right: list[float]) -> float:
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


def rank_texts(
    question: str,
    docs: list[str],
    embedder: Callable[[list[str]], Any] | None,
    *,
    limit: int,
    floor: float = 0.0,
) -> list[tuple[float, int]]:
    """``(score, index)`` above ``floor``, best first, at most ``limit``.

    The embedder scores the question against each doc when it returns one
    vector per text. Otherwise Okapi BM25. No word list. ``floor`` 0 keeps
    the verified-example ranker (a positive score only).
    """
    if not docs or limit <= 0:
        return []
    texts = [question, *docs]
    vectors = None
    if embedder is not None:
        try:
            vectors = _as_vectors(embedder(texts), len(texts))
        except Exception:
            logger.warning("verified_example_embed_unavailable")
            vectors = None
    if vectors is not None:
        scores = [_cosine(vectors[0], vectors[i + 1]) for i in range(len(docs))]
    else:
        scores = _bm25_scores(question, docs)
    kept = [(score, index) for index, score in enumerate(scores) if score > floor]
    kept.sort(key=lambda item: item[0], reverse=True)
    return kept[:limit]


def _rank_examples(
    question: str,
    rows: list[dict[str, Any]],
    embedder: Callable[[list[str]], Any] | None,
) -> list[dict[str, Any]]:
    if not rows:
        return []
    from dms_executor.pick_memory import masked_stored_text, skeleton_enabled

    docs = [str(row.get("question") or "") for row in rows]
    if skeleton_enabled():
        docs = [masked_stored_text(doc, str(row.get("sql") or "")) for doc, row in zip(docs, rows)]
    ranked = rank_texts(
        question,
        docs,
        embedder,
        limit=_EXAMPLE_LIMIT,
        floor=0.0,
    )
    return [rows[index] for _score, index in ranked]


def _learn(rows: list[dict[str, Any]], db: Path, dialect: str | None) -> list[dict[str, Any]]:
    """FEEDBACK-LEARN-01 eval exclusion and EXPLAIN quarantine. Flag off: rows."""
    from dms_executor.feedback_learn import learn_filter

    return learn_filter(rows, warehouse=db, dialect=dialect)


def _example_ok(row: dict[str, Any], allowed: set[str], dialect: str | None) -> bool:
    if row.get("revoked_at"):
        return False
    # A grant proposal is not a few-shot. Steward edits stay examples.
    if row.get("provenance") == PROVENANCE_GRANT_PROPOSAL:
        return False
    if row.get("provenance") == PROVENANCE_PICK:
        from dms_executor.pick_memory import pick_memory_enabled

        if not pick_memory_enabled():
            return False
    sql_text = str(row.get("sql") or "")
    if _sql_outside_space(sql_text, allowed):
        return False
    try:
        reject_hostile_chat_sql(sql_text)
    except SecurityEvent:
        return False
    return serve_gap(sql_text, grantable=allowed, dialect=dialect) is None


def _example_public(row: dict[str, Any]) -> dict[str, Any]:
    schema = row.get("schema_hash")
    provenance = row.get("provenance")
    out = {
        "asset_id": str(row.get("asset_id") or ""),
        "question": str(row.get("question") or ""),
        "sql": str(row.get("sql") or ""),
        "schema_hash": str(schema) if isinstance(schema, str) else "",
        "provenance": str(provenance) if isinstance(provenance, str) else "",
    }
    from dms_executor.cite_example import cite_enabled

    # CITE-EXAMPLE-01: the approver rides along only when the flag is on.
    if cite_enabled() and isinstance(row.get("actor"), str):
        out["actor"] = row["actor"]
    return out


def examples_text(rows: list[dict[str, Any]]) -> str:
    """Few-shot block. Empty when there is nothing to show the writer."""
    parts: list[str] = []
    for row in rows:
        question = " ".join(str(row.get("question") or "").split())
        sql = " ".join(str(row.get("sql") or "").split())
        if question and sql:
            parts.append(f"Question: {question}\nSQL: {sql}")
    return "\n".join(parts)


def retrieve_verified_examples(
    question: str,
    *,
    space_id: str | None = None,
    warehouse: Path | None = None,
    grantable: set[str] | None = None,
    dialect: str | None = None,
    embedder: Callable[[list[str]], Any] | None = None,
    force: bool = False,
    seed: bool = True,
    exclude_question: str | None = None,
) -> list[dict[str, Any]]:
    """Similar Space examples for the SQL writer. Never an answer to execute.

    Off when ``DMS_VQ_RAG`` is off, unless ``force`` (the ask ladder's context
    rung) or ``DMS_FEEDBACK_LOOP`` is on. The feedback flag, with retrieval
    otherwise off, returns only ``feedback_yes`` and ``feedback_approved``.
    Revoked rows and scored-pack rows are absent.
    ``DMS_EVAL_MODE=1`` returns nothing.
    ``exclude_question``: a stored row whose normalized question equals this
    one is dropped before ranking, so an ask never retrieves its own pair.
    None (the default) drops nothing.
    """
    from dms_executor.eval_mode import blocks_memory

    if blocks_memory():
        return []
    rag = vq_rag_enabled()
    feedback_only = False
    if not force and not rag:
        if not feedback_examples_enabled():
            return []
        feedback_only = True
    q = (question or "").strip()
    if not q:
        return []
    try:
        sid = scope_key(space_id)
        db = warehouse or warehouse_path()
        allowed = grantable if grantable is not None else _grantable(space_id, db)
        rows = _learn(
            [
                row
                for row in _rows_for_space(db, sid, seed=seed)
                if _example_ok(row, allowed, dialect)
            ],
            db,
            dialect,
        )
        if feedback_only:
            rows = [row for row in rows if row.get("provenance") in _FEEDBACK_PROVENANCE]
        rows = _pick_rows_kept(rows)
        if exclude_question is not None:
            own = normalize_verified_question(exclude_question)
            rows = [
                row
                for row in rows
                if normalize_verified_question(str(row.get("question") or "")) != own
            ]
    except Exception as exc:
        from dms_executor.lake_registry import SERVING_ERRORS

        if isinstance(exc, SERVING_ERRORS):
            raise
        logger.warning("verified_example_retrieve_unavailable")
        return []
    out = [_example_public(row) for row in _rank_examples(q, rows, embedder)]
    extra = _import_prompt_rows(
        q, space_id=sid, warehouse=db, grantable=allowed, dialect=dialect
    )
    if not extra:
        return out
    seen = {str(row.get("sql") or "") for row in out}
    for row in extra:
        sql_text = str(row.get("sql") or "")
        if sql_text and sql_text not in seen:
            out.append(row)
            seen.add(sql_text)
    return out


def _import_prompt_rows(
    ask_text: str,
    *,
    space_id: str,
    warehouse: Path,
    grantable: set[str],
    dialect: str | None,
) -> list[dict[str, Any]]:
    """Approved import examples. Empty when the import flag is off, before any read."""
    try:
        from dms_executor.semantic_import.store import approved_for_prompt

        return approved_for_prompt(
            ask_text,
            space_id=space_id,
            warehouse=warehouse,
            grantable=grantable,
            dialect=dialect,
        )
    except Exception:
        logger.warning("semantic_import_examples_unavailable")
        return []


def _schema_hash(
    warehouse: Path | None,
    grantable: set[str] | None,
    dialect: str | None,
) -> str:
    try:
        from dms_executor.schema_context import read_catalog

        fingerprint, _body = read_catalog(warehouse, grantable, dialect)
    except Exception:
        logger.warning("verified_example_schema_hash_unavailable")
        return ""
    return fingerprint if isinstance(fingerprint, str) else ""


def _provenance_ok(provenance: str) -> bool:
    """``yes:reconfirm``, ``yes:vote``, or ``yes:definition:<code>``."""
    if provenance in _SAVE_PROVENANCE:
        return True
    prefix = "yes:definition:"
    if not provenance.startswith(prefix):
        return False
    code = provenance[len(prefix) :]
    return bool(code) and code.isidentifier()


def maybe_save_checked_sql(
    *,
    question: str,
    sql: str,
    space_id: str | None,
    warehouse: Path | None,
    grantable: set[str] | None,
    dialect: str | None,
    provenance: str,
    served_route: str | None = None,
    abstained: bool = False,
) -> dict[str, Any] | None:
    """Store one checked answer. None when the flag is off or the write is refused.

    A failure here does not change the answer the caller already has.
    """
    from dms_executor.eval_mode import blocks_memory

    if blocks_memory():
        return None
    if not vq_rag_enabled() or abstained:
        return None
    if not _provenance_ok(provenance):
        return None
    if (served_route or "").strip() in _SKIP_ROUTES:
        return None
    try:
        return _save_example(
            question=question,
            sql=sql,
            space_id=space_id,
            warehouse=warehouse,
            grantable=grantable,
            dialect=dialect,
            provenance=provenance,
        )
    except Exception:
        logger.warning("verified_example_not_stored")
        return None


def _save_example(
    *,
    question: str,
    sql: str,
    space_id: str | None,
    warehouse: Path | None,
    grantable: set[str] | None,
    dialect: str | None,
    provenance: str,
    actor: str | None = None,
    proposal: bool = False,
) -> dict[str, Any] | None:
    from dms_executor.eval_mode import blocks_memory

    if blocks_memory():
        return None
    sid = scope_key(space_id)
    q = (question or "").strip()
    sql_text = (sql or "").strip()
    if not sid or not q or not sql_text:
        return None
    db = warehouse or warehouse_path()
    allowed = grantable if grantable is not None else _grantable(space_id, db)
    # A proposal is not served, so an ungranted table in the preview is not a
    # grant. Lookup and few-shot both skip this provenance.
    if not proposal:
        gap = serve_gap(sql_text, grantable=allowed, dialect=dialect)
        if gap:
            return None
        if _sql_outside_space(sql_text, allowed):
            return None
    try:
        reject_hostile_chat_sql(sql_text)
    except SecurityEvent:
        return None
    # Before DELETE: a blocked rewrite must not drop the row already stored.
    reject_scored_write({"sql": sql_text, "pack_hash": None}, warehouse=db)
    schema_hash = _schema_hash(db, allowed, dialect) or None
    qn = normalize_verified_question(q)
    asset_id = f"vq_{uuid.uuid4().hex[:16]}"
    created = datetime.now(UTC)
    with _LOCK:
        con = _connect(db, write=True)
        try:
            _ensure(con)
            if not proposal:
                con.execute(
                    f"DELETE FROM {_TABLE} WHERE space_id = ? AND question_norm = ?",
                    [sid, qn],
                )
            con.execute(
                f"""
                INSERT INTO {_TABLE}
                  (asset_id, space_id, question, question_norm, sql_text,
                   synonyms_json, created_at, pack_hash, schema_hash,
                   provenance, revoked_at, actor)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                [
                    asset_id,
                    sid,
                    q,
                    qn,
                    sql_text,
                    "[]",
                    created,
                    None,
                    schema_hash,
                    provenance,
                    actor,
                ],
            )
        finally:
            con.close()
    out = {
        "asset_id": asset_id,
        "space_id": sid,
        "question": q,
        "sql": sql_text,
        "schema_hash": schema_hash or "",
        "provenance": provenance,
        "created_at": created.isoformat(),
    }
    if actor:
        out["actor"] = actor
    return out


def revoke_verified_example(
    *,
    asset_id: str,
    space_id: str,
    path: Path | None = None,
) -> bool:
    """Mark one Space example revoked. A missing row is False."""
    sid = scope_key(space_id)
    token = (asset_id or "").strip()
    if not sid or not token:
        return False
    db = path or warehouse_path()
    with _LOCK:
        con = _connect(db, write=True)
        try:
            _ensure(con)
            updated = con.execute(
                f"""
                UPDATE {_TABLE}
                SET revoked_at = ?
                WHERE asset_id = ? AND space_id = ? AND revoked_at IS NULL
                RETURNING asset_id
                """,
                [datetime.now(UTC), token, sid],
            ).fetchall()
        finally:
            con.close()
    return bool(updated)


def _replayable(row: dict[str, Any]) -> bool:
    """Exact-match replay. Example rows and grant proposals are never answers."""
    if row.get("revoked_at"):
        return False
    return row.get("provenance") not in _NOT_REPLAYED


def save_proposed_example(
    *,
    question: str,
    sql: str,
    space_id: str | None,
    warehouse: Path | None,
    dialect: str | None,
    actor: str | None = None,
) -> dict[str, Any] | None:
    """Store one grant-askback proposal. Lookup will not replay it."""
    return _save_example(
        question=question,
        sql=sql,
        space_id=space_id,
        warehouse=warehouse,
        grantable=set(),
        dialect=dialect,
        provenance=PROVENANCE_GRANT_PROPOSAL,
        actor=actor,
        proposal=True,
    )


def _pick_rows_kept(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pick rows pass the #716 eval exclusion even with DMS_FEEDBACK_LEARN off."""
    picks = [row for row in rows if row.get("provenance") == PROVENANCE_PICK]
    if not picks:
        return rows
    from dms_executor.pick_memory import eval_kept

    kept = {id(row) for row in eval_kept(picks)}
    return [row for row in rows if row.get("provenance") != PROVENANCE_PICK or id(row) in kept]


def save_pick_example(
    *,
    question: str,
    sql: str,
    space_id: str,
    warehouse: Path | None,
    dialect: str | None,
) -> dict[str, Any] | None:
    """Store a picked reading that ran. The pick's SQL already passed the gate.

    Stored like a proposal, so a steward's row for the same question is kept.
    """
    if any(
        row.get("sql") == (sql or "").strip()
        for row in pick_rows(question, space_id=space_id, warehouse=warehouse)
    ):
        return None
    return _save_example(
        question=question,
        sql=sql,
        space_id=space_id,
        warehouse=warehouse,
        grantable=set(),
        dialect=dialect,
        provenance=PROVENANCE_PICK,
        actor="pick-memory",
        proposal=True,
    )


def pick_rows(question: str, *, space_id: str, warehouse: Path | None) -> list[dict[str, Any]]:
    """The Space's live pick rows for this question, after both exclusions."""
    db = warehouse or warehouse_path()
    rows = [
        row
        for row in _rows_for_space(db, scope_key(space_id))
        if row.get("provenance") == PROVENANCE_PICK
        and not row.get("revoked_at")
        and _hit(question, row)
    ]
    from dms_executor.pick_memory import eval_kept

    return eval_kept(rows)


def _hit(question: str, row: dict[str, Any]) -> bool:
    qn = normalize_verified_question(question)
    if not qn:
        return False
    if row.get("question_norm") == qn:
        return True
    syn = row.get("synonyms") or []
    return qn in syn if isinstance(syn, list) else False


def lookup_verified_query(
    question: str,
    *,
    space_id: str | None = None,
    warehouse: Path | None = None,
    grantable: set[str] | None = None,
    tables: list[str] | None = None,
    dialect: str | None = None,
) -> dict[str, str] | None:
    """Return ``{asset_id, sql}`` for a Space hit. Does not run SQL as the answer.

    ``DMS_VQ_RAG`` on: always None. The row is a few-shot example, not a replay.
    ``steward_adjusted``, ``create_accept``, ``feedback_yes``, and
    ``feedback_approved`` are never a hit, even when those flags are off.
    """
    if vq_rag_enabled() or tables:
        return None
    sid = scope_key(space_id)
    db = warehouse or warehouse_path()
    match = next(
        (
            row
            for row in _learn(_rows_for_space(db, sid), db, dialect)
            if _replayable(row) and _hit(question, row)
        ),
        None,
    )
    if match is None:
        return None
    sql_text = str(match["sql"])
    allowed = grantable if grantable is not None else _grantable(space_id, db)
    if _sql_outside_space(sql_text, allowed):
        return None
    try:
        reject_hostile_chat_sql(sql_text)
    except SecurityEvent:
        return None
    gap = serve_gap(sql_text, grantable=allowed, dialect=dialect)
    if gap:
        return None
    return {"asset_id": str(match["asset_id"]), "sql": sql_text}


def rows_from_submit_result(result: Any) -> list[dict[str, Any]]:
    """Pull row dicts from a Cortex submit QueryResult. Empty if unreadable."""
    out = getattr(result, "output", None)
    if out is None and isinstance(result, dict):
        out = result.get("output")
    if isinstance(out, list):
        return _json_rows([r for r in out if isinstance(r, dict)])
    if isinstance(out, dict):
        raw = out.get("rows")
        if raw is None:
            raw = out.get("data")
        if isinstance(raw, list):
            return _json_rows([r for r in raw if isinstance(r, dict)])
    extra = getattr(result, "additional_properties", None)
    if isinstance(extra, dict):
        raw = extra.get("rows")
        if isinstance(raw, list):
            return _json_rows([r for r in raw if isinstance(r, dict)])
    return []


def envelope_from_verified_submit(
    *,
    asset_id: str,
    sql_text: str,
    result: Any,
    question: str,
    space_id: str | None = None,
    session_id: str | None = None,
    audit_id: str | None = None,
) -> dict[str, Any]:
    """L0 envelope from Cortex-executed steward SQL. Caller must have submitted."""
    out_rows = rows_from_submit_result(result)
    run_id = getattr(result, "run_id", None) or ""
    receipt = (audit_id or "").strip() or (str(run_id).strip() if run_id else "")
    if not receipt:
        receipt = f"cortex_submit_{asset_id}"
    text = found_rows_text(out_rows)
    env = build_answer_envelope(
        answer_id=f"ans_{asset_id}",
        text=text,
        badge="L0_CERTIFIED",
        abstained=False,
        rows=out_rows,
        sql_used=sql_text,
        assumptions=[
            "verified question registered in Studio for this Space",
            "executed via Cortex submit",
        ],
        as_of=_as_of(),
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="verified_query",
        question=question,
        audit_id=receipt,
        run_id=str(run_id) if run_id else "",
    )
    assert_envelope_valid(env)
    from dms_executor.route_stamp import ROUTE_VERIFIED, stamp_route

    stamp_route(env, ROUTE_VERIFIED)
    return env


def replay_join_reason(
    sql_text: str,
    *,
    space_id: str | None,
    warehouse: Path | None,
    grantable: set[str] | None,
) -> str | None:
    """Rule 16 on a replayed statement: the generate door's ontology and join rule.

    The Space ontology resolves as ``live_ask`` resolves it for the generate
    door (the stored Space ontology, or ``Ontology.from_store`` under
    ``use_ask_space`` with ``DMS_ONTO_FROM_DATA``, one view laid over the
    derived base with ``DMS_ONTO_ONE_VIEW``), is measured on the lake now by
    ``load_verified_ontology``, and ``space_ontology.unverified_join_reason``
    decides. No ontology is zero verified links: one table passes, a join
    refuses ``unverified_join:no_ontology``. A demo Space with no data ontology
    runs ``demo_join_reason`` over the demo links, as the generate door does
    (DEMO-JOIN-RULE-01): a fan-out join refuses, a declared link serves. A
    store or lake that cannot be read proves no join:
    ``unverified_join:check_unavailable``.
    """
    from dms_core.control_plane.onto_data import use_ask_space

    from dms_executor.demo_grants import is_demo_space
    from dms_executor.generative_ask import (
        cached_verify_violations,
        demo_join_reason,
        join_check_unavailable,
        load_verified_ontology,
    )
    from dms_executor.ontology import (
        Ontology,
        onto_from_data_enabled,
        onto_one_view_enabled,
    )
    from dms_executor.space_ontology import (
        REASON_UNVERIFIED_JOIN,
        lake_alias_list_reason,
        load_space_ontology,
        relation_columns,
        unverified_join_reason,
    )

    lake = Path(warehouse) if warehouse is not None else warehouse_path()
    unavailable = f"{REASON_UNVERIFIED_JOIN}:check_unavailable"
    try:
        allowed = sorted(grantable if grantable is not None else _grantable(space_id, lake))
        with use_ask_space(space_id):
            one_view = onto_from_data_enabled() and onto_one_view_enabled()
            data_onto = Ontology.from_store() if onto_from_data_enabled() and not one_view else None
            space_onto = None
            if data_onto is None and not is_demo_space(space_id):
                space_onto = load_space_ontology(space_id)
            if one_view:
                data_onto = Ontology.from_store(base=space_onto)
        onto = data_onto if data_onto is not None else space_onto
        if onto is None:
            if is_demo_space(space_id):
                return demo_join_reason(sql_text, warehouse=lake, grantable=allowed)
            renamed = lake_alias_list_reason(sql_text, lake, allowed)
            if renamed:
                return renamed
            empty = Ontology()
            cols = relation_columns(empty, lake, allowed)
            refused = unverified_join_reason(sql_text, empty, [], columns_of=cols)
            return f"{REASON_UNVERIFIED_JOIN}:no_ontology" if refused else None
        measured = load_verified_ontology(lake, onto)
        if measured is None:
            return unavailable
        violations = cached_verify_violations(measured)
        if violations is None:
            return unavailable
        cols = relation_columns(measured, lake, allowed)
        return unverified_join_reason(sql_text, measured, violations, columns_of=cols)
    except Exception as exc:  # noqa: BLE001 - a check that cannot finish proves no join
        return join_check_unavailable(exc)


def maybe_verified_ask(
    question: str,
    *,
    space_id: str | None = None,
    session_id: str | None = None,
    warehouse: Path | None = None,
    grantable: set[str] | None = None,
    tables: list[str] | None = None,
    submit: Callable[[str], Any] | None = None,
    ledger_append: Callable[[dict[str, Any]], Any] | None = None,
    dialect: str | None = None,
    value_lake: Path | None = None,
) -> dict[str, Any] | None:
    """L0 envelope when this Space has a matching asset executed via Cortex.

    ``value_lake`` is the file Cortex submit runs on, for the filter-value probe
    (IMPOSSIBLE-FILTER-ZERO-01). None falls back to ``warehouse``.

    ``submit`` must be Cortex HTTP submit of the registered SQL. ``ledger_append``
    must be Cortex HTTP ledger. Missing either does not fall back to local DuckDB
    (F83). Grounded-file asks skip this path. Foreign Spaces miss on ``space_id``.
    ``DMS_VQ_RAG`` on: None. Stored SQL is not the answer.
    ``DMS_EVAL_MODE=1``: None. The store is not read.
    """
    from dms_executor.eval_mode import blocks_memory

    if blocks_memory():
        return None
    if vq_rag_enabled():
        return None
    hit = lookup_verified_query(
        question,
        space_id=space_id,
        warehouse=warehouse,
        grantable=grantable,
        tables=tables,
        dialect=dialect,
    )
    if hit is None:
        return None
    # TOTAL-GUARD-01 (dms#531): a registered statement is not a proof. One that
    # lets an aggregate read an input twice is no hit; the question takes the
    # normal ladder, where the same rule decides again.
    if repeated_input_reason(hit["sql"], dialect or SERVING_DIALECT):
        return None
    # IMPOSSIBLE-FILTER-ZERO-01 (F-TBD-110): a stored filter whose value is gone
    # from the lake is no hit either.
    if missing_filter_value_reason(
        hit["sql"],
        value_lake if value_lake is not None else warehouse,
        grantable=grantable,
        dialect=dialect,
    ):
        return None
    if submit is None or ledger_append is None:
        return None
    # Rule 16 (salvage 2026-12-02 row 2b): a stored statement is not a verified
    # link either. The join rule the generate door runs decides again at every
    # replay, so a link revoked or never declared cannot serve L0.
    join_why = replay_join_reason(
        hit["sql"], space_id=space_id, warehouse=warehouse, grantable=grantable
    )
    if join_why:
        from dms_executor.generative_ask import path_miss_envelope

        return path_miss_envelope(question, join_why, space_id=space_id, session_id=session_id)
    result = submit(hit["sql"])
    ok = getattr(result, "ok", None)
    if ok is False:
        return None
    if getattr(result, "output", None) is None:
        # Bind-shaped submit (no SQL output) must not stamp L0.
        return None
    run_id = str(getattr(result, "run_id", None) or "")
    led = ledger_append({"sql": hit["sql"], "run_id": run_id})
    entry_id = getattr(led, "entry_id", None) if led is not None else None
    if not (isinstance(entry_id, str) and entry_id.strip()):
        return None
    led_hash = getattr(led, "hash", None)
    if not (isinstance(led_hash, str) and led_hash.strip()) or led_hash == entry_id:
        return None
    return envelope_from_verified_submit(
        asset_id=hit["asset_id"],
        sql_text=hit["sql"],
        result=result,
        question=question,
        space_id=space_id,
        session_id=session_id,
        audit_id=entry_id.strip(),
    )


def _adjust_dialect(dialect: str | None) -> str:
    from dms_executor.demo_warehouse import SERVING_DIALECT

    return dialect if dialect is not None else SERVING_DIALECT


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _source_kinds(
    sql: str, rows: list[dict[str, Any]], *, db: Path, allowed: set[str], dialect: str | None
) -> dict[str, str]:
    """Row column -> PII kind from the source columns it reads (PII-LINEAGE-02)."""
    from dms_core.pii import classify_column, date_may_be_birth

    from dms_executor.demo_warehouse import connect_serving
    from dms_executor.output_lineage import UNKNOWN, output_kinds
    from dms_executor.plain_path import schema_map

    keys = list(rows[0]) if rows else []
    try:
        mapped = schema_map(db, allowed, dialect=dialect, space_id=None, ontology_items=None)
        # The lineage finds a table by its last name. Under "bronze.invoices" it found none, and
        # every column of every uploaded file came back masked. Two tables with one last name
        # keep their full names, so they stay masked.
        full = [str(info["name"]) for info in mapped["tables"].values()]
        last = [name.rsplit(".", 1)[-1].casefold() for name in full]
        real = {
            name.rsplit(".", 1)[-1] if last.count(end) == 1 else name: name
            for name, end in zip(full, last, strict=True)
        }
        tables = {
            short: [str(col["name"]) for col in info.get("columns") or []]
            for short, info in zip(real, mapped["tables"].values(), strict=True)
        }
        seen: dict[tuple[str, str], str | None] = {}

        def kind_of(table: str, column: str) -> str | None:
            if (table, column) not in seen:
                quoted = ".".join(_quoted(part) for part in real[table].split("."))
                name = _quoted(column)
                sql_sample = f"SELECT {name} FROM {quoted} WHERE {name} IS NOT NULL LIMIT 50"
                try:
                    con = connect_serving(db)
                    try:
                        values = [row[0] for row in con.execute(sql_sample).fetchall()]
                    finally:
                        con.close()
                    kind = classify_column(column, values, table=real[table])
                    # The stored column is known here: "issued_on" is no birthday for being a date.
                    if kind == "dob" and not date_may_be_birth(column, real[table]):
                        kind = None
                    seen[(table, column)] = kind
                except Exception:
                    seen[(table, column)] = UNKNOWN
            return seen[(table, column)]

        kinds = output_kinds(sql, tables, kind_of, dialect=dialect or SERVING_DIALECT)

        def run(probe: str) -> list[tuple[Any, ...]]:
            con = connect_serving(db)
            try:
                return list(con.execute(probe).fetchall())
            finally:
                con.close()

        by_full = {real[short]: columns for short, columns in tables.items()}
        held = pay_withheld(sql, by_full, keys, run, dialect=dialect or SERVING_DIALECT)
    except Exception:
        logger.warning("adjust_sql_source_kinds_unavailable")
        kinds = None
    if kinds is None or len(kinds) != len(keys):
        return {key: "unknown" for key in keys}
    out = {
        key: kind
        for key, kind in zip(keys, kinds, strict=True)
        if kind and not (kind == "pay" and key.casefold() in held)
    }
    for key in keys:
        name = key.casefold()
        if name in held and any(is_withheld(held[name], row.get(key)) for row in rows):
            out[key] = "pay"
    return out


def _mask_adjust_rows(
    sql: str, rows: list[dict[str, Any]], *, db: Path, allowed: set[str], dialect: str | None
) -> list[dict[str, Any]]:
    """Envelope mask plus the source-column mask. The SQL text is not returned."""
    prepared = _json_rows(rows)
    kinds = _source_kinds(sql, prepared, db=db, allowed=allowed, dialect=dialect)
    return mask_served_rows(sql, prepared, source_kinds=kinds)


def mask_served_rows(
    sql: str, rows: list[dict[str, Any]], *, source_kinds: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Rows of ``sql`` as a person may see them, wherever the statement ran."""
    from dms_core.pii import fail_closed_mask_payload

    from dms_executor.sql_currency import served_column_sources

    prepared = _json_rows(rows)
    try:
        sources = served_column_sources(sql)
    except Exception:
        logger.warning("adjust_sql_column_sources_unavailable")
        sources = None
    masked = fail_closed_mask_payload(
        text="",
        rows=prepared,
        values=[],
        sources=[],
        sql_used=None,
        column_sources=sources,
        source_kinds=source_kinds,
    )
    out = masked.get("rows")
    if not isinstance(out, list):
        return []
    return [row for row in out if isinstance(row, dict)]


def run_gated_sql(
    *,
    sql: str,
    space_id: str | None,
    path: Path | None = None,
    dialect: str | None = None,
    model_checks: bool = False,
) -> dict[str, Any]:
    """Model SQL gates, then one read-only run. No feature flag of its own.

    ``validate_compiled_sql`` is the grant, hostile, statement-count, and
    EXPLAIN check. ``replay_join_reason`` is rule 16 (verified links, no
    fan-out). ``run_readonly`` is the read-only execute. A refusal is
    ``ValueError`` whose text is that checker code. Rows are masked.

    ``model_checks`` is for SQL a caller or a model wrote (RULE-16-CALLER-SQL-01):
    the statement also passes rule 16 and the other plain-door checks.
    """
    sql_text = (sql or "").strip()
    if not sql_text:
        raise ValueError("sql_required")
    from dms_executor.generative_ask import validate_compiled_sql
    from dms_executor.lake_registry import SERVING_ERRORS
    from dms_executor.sql_loop import run_readonly

    db = path or warehouse_path()
    allowed = _grantable(space_id, db)
    read = _adjust_dialect(dialect)
    why = validate_compiled_sql(sql_text, grantable=allowed, warehouse=db, dialect=read)
    if why:
        raise ValueError(why)
    if model_checks:
        from dms_executor.plain_path import clear_kept_sql

        sql_text, why = clear_kept_sql(
            sql_text, warehouse=Path(db), grantable=allowed, dialect=read, space_id=space_id
        )
        if why:
            raise ValueError(why)
    try:
        rows, err = run_readonly(sql_text, Path(db))
    except SERVING_ERRORS:
        raise ValueError("serving_unavailable") from None
    if err or rows is None:
        raise ValueError(err or "execute_failed")
    masked = _mask_adjust_rows(sql_text, rows, db=Path(db), allowed=allowed, dialect=read)
    shown = masked[:_ADJUST_PREVIEW_CAP]
    return {
        "ok": True,
        "rows": shown,
        "row_count": len(masked),
        "truncated": len(masked) > _ADJUST_PREVIEW_CAP,
    }


def preview_adjusted_sql(
    *,
    sql: str,
    space_id: str | None,
    path: Path | None = None,
    dialect: str | None = None,
) -> dict[str, Any]:
    """Run steward SQL through the model SQL gates and return masked rows.

    The flag off raises ``AdjustDisabled`` before any read.
    """
    if not studio_adjust_enabled():
        raise AdjustDisabled()
    return run_gated_sql(sql=sql, space_id=space_id, path=path, dialect=dialect)


def save_steward_adjusted(
    *,
    question: str,
    sql: str,
    space_id: str | None,
    actor: str,
    path: Path | None = None,
    dialect: str | None = None,
) -> dict[str, Any] | None:
    """Re-check the SQL, then store one ``steward_adjusted`` example.

    Same write gate as save-on-Yes: ``DMS_VQ_RAG`` off returns None and writes
    nothing. The actor and a schema hash are required when it does write.
    ``DMS_STUDIO_ADJUST`` off stores nothing.
    """
    if not studio_adjust_enabled():
        raise AdjustDisabled()
    actor_id = (actor or "").strip()
    if not actor_id or len(actor_id) > 128:
        raise ValueError("actor_required")
    q = (question or "").strip()
    if not q:
        raise ValueError("question_required")
    db = path or warehouse_path()
    allowed = _grantable(space_id, db)
    read = _adjust_dialect(dialect)
    preview_adjusted_sql(sql=sql, space_id=space_id, path=db, dialect=read)
    if not vq_rag_enabled():
        return None
    if not _schema_hash(db, allowed, read):
        raise ValueError("schema_hash_unavailable")
    saved = _save_example(
        question=q,
        sql=sql,
        space_id=space_id,
        warehouse=db,
        grantable=allowed,
        dialect=read,
        provenance=PROVENANCE_STEWARD_ADJUSTED,
        actor=actor_id,
    )
    if not saved or not saved.get("schema_hash") or saved.get("actor") != actor_id:
        raise ValueError("not_stored")
    if saved.get("provenance") != PROVENANCE_STEWARD_ADJUSTED:
        raise ValueError("not_stored")
    return saved


def save_create_example(
    *,
    question: str,
    sql: str,
    space_id: str | None,
    actor: str,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
) -> dict[str, Any] | None:
    """Store one accepted SQL. Lookup never replays ``create_accept``.

    The row is a writer example. ``DMS_VQ_RAG`` is not required. A grant miss
    or a blocked pack hash stores nothing.
    """
    return _save_example(
        question=question,
        sql=sql,
        space_id=space_id,
        warehouse=warehouse,
        grantable=grantable,
        dialect=dialect,
        provenance=PROVENANCE_CREATE_ACCEPT,
        actor=actor,
    )
