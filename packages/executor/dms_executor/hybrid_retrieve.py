"""DMS_HYBRID_RETRIEVE. Default off. The digit 1 only.

Library: hybrid full-text + vector retrieval with optional BGE rerank.
Retrieval selects and ranks context. It never writes SQL or an answer,
never widens grants, and never returns an ungranted table.

Not wired into the serving ask path. The flag is the later door.

Ladder, highest first:
``fts_vector_rerank`` -> ``fts_vector`` -> ``fts`` -> ``token_bm25``.
DuckDB FTS / VSS are LOAD-only so CI stays offline and does not download.
FlagEmbedding and sentence-transformers are optional extras; weights load
only from a local path in ``DMS_HYBRID_RERANK_MODEL`` / ``DMS_HYBRID_EMBED_MODEL``.

Licences of optional extras (not installed by default):
FlagEmbedding MIT; sentence-transformers Apache-2.0. DuckDB FTS and VSS MIT.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

logger = logging.getLogger(__name__)

FLAG = "DMS_HYBRID_RETRIEVE"
EMBED_MODEL_ENV = "DMS_HYBRID_EMBED_MODEL"
RERANK_MODEL_ENV = "DMS_HYBRID_RERANK_MODEL"

KIND_TABLE = "table"
KIND_COLUMN = "column"
KIND_VALUE = "value"

Rung = Literal["fts_vector_rerank", "fts_vector", "fts", "token_bm25", "off"]
RUNG_FTS_VECTOR_RERANK: Rung = "fts_vector_rerank"
RUNG_FTS_VECTOR: Rung = "fts_vector"
RUNG_FTS: Rung = "fts"
RUNG_TOKEN_BM25: Rung = "token_bm25"
RUNG_OFF: Rung = "off"

RRF_K = 60
DEFAULT_K = 10
RERANK_POOL = 20
# ponytail: 40 distinct values, 80 chars. Same ceiling as value_link.
# Upgrade: INDEX_COLUMN_CAP when the prompt budget grows.
_DISTINCT_CAP = 40
_VALUE_CHARS = 80
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_TOKEN = re.compile(r"\w+", re.UNICODE)
_STOP = frozenset(
    {
        "the",
        "a",
        "an",
        "of",
        "our",
        "we",
        "is",
        "are",
        "in",
        "on",
        "for",
        "to",
        "and",
        "or",
        "do",
        "have",
        "what",
        "which",
        "me",
        "please",
        "does",
        "with",
        "from",
        "that",
        "this",
        "be",
        "as",
        "at",
        "it",
    }
)

Embedder = Callable[[list[str]], Any]
Reranker = Callable[[str, list[str]], Sequence[float]]


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_HYBRID_RETRIEVE`` is the digit 1."""
    source = os.environ if env is None else env
    return str(source.get(FLAG) or "").strip() == "1"


@dataclass(frozen=True)
class IndexDoc:
    """One retrieval document. ``text`` is what keyword/vector rank."""

    doc_id: str
    kind: str
    table: str
    column: str | None
    value: str | None
    text: str


@dataclass(frozen=True)
class RetrievedHit:
    kind: str
    table: str
    column: str | None
    value: str | None
    score: float
    rank: int
    doc_id: str


@dataclass(frozen=True)
class RetrieveResult:
    hits: tuple[RetrievedHit, ...]
    rung: Rung
    used_fts: bool
    used_vector: bool
    used_vss: bool
    used_rerank: bool
    keyword_backend: str
    vector_backend: str


@dataclass(frozen=True)
class Capabilities:
    fts: bool
    vss: bool
    embedder: bool
    reranker: bool


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[str]],
    *,
    k: int = RRF_K,
) -> list[tuple[str, float]]:
    """Fuse rank lists. Ties break on ``doc_id`` so the order is deterministic."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        seen: set[str] = set()
        for rank, doc_id in enumerate(ranking, start=1):
            if not doc_id or doc_id in seen:
                continue
            seen.add(doc_id)
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def rung_name(*, used_fts: bool, used_vector: bool, used_rerank: bool) -> Rung:
    if used_fts and used_vector and used_rerank:
        return RUNG_FTS_VECTOR_RERANK
    if used_fts and used_vector:
        return RUNG_FTS_VECTOR
    if used_fts:
        return RUNG_FTS
    return RUNG_TOKEN_BM25


_EXT: tuple[bool, bool] | None = None


def reset_probe() -> None:
    """Test hook. Drops the cached LOAD probe."""
    global _EXT
    _EXT = None


def probe_extensions() -> tuple[bool, bool]:
    """LOAD-only. A download of the extension is never requested."""
    global _EXT
    if _EXT is not None:
        return _EXT
    try:
        import duckdb
    except ImportError:
        _EXT = (False, False)
        return _EXT
    con = duckdb.connect(":memory:")
    try:
        fts = _load_extension(con, "fts")
        vss = _load_extension(con, "vss")
        _EXT = (fts, vss)
        return _EXT
    finally:
        con.close()


def resolve_embedder(embedder: Embedder | None = None) -> Embedder | None:
    """Caller first. Else a local sentence-transformers path. Never downloads."""
    if embedder is not None:
        return embedder
    path = os.environ.get(EMBED_MODEL_ENV, "").strip()
    if not path:
        return None
    local = Path(path)
    if not local.exists():
        return None
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        return None
    try:
        model = SentenceTransformer(str(local), local_files_only=True)
    except Exception:
        logger.info("hybrid_retrieve_embed_unavailable")
        return None

    def _embed(texts: list[str]) -> list[list[float]]:
        vectors = model.encode(texts, convert_to_numpy=True, normalize_embeddings=True)
        return [list(map(float, row)) for row in vectors]

    return _embed


def resolve_reranker(reranker: Reranker | None = None) -> Reranker | None:
    """Caller first. Else FlagEmbedding from a local path. Never downloads."""
    if reranker is not None:
        return reranker
    path = os.environ.get(RERANK_MODEL_ENV, "").strip()
    if not path:
        return None
    local = Path(path)
    if not local.exists():
        return None
    try:
        from FlagEmbedding import FlagReranker
    except ImportError:
        return None
    try:
        model = FlagReranker(str(local), use_fp16=False)
    except Exception:
        logger.info("hybrid_retrieve_rerank_unavailable")
        return None

    def _score(question: str, docs: list[str]) -> list[float]:
        if not docs:
            return []
        pairs = [[question, doc] for doc in docs]
        raw = model.compute_score(pairs, normalize=True)
        if isinstance(raw, (int, float)):
            return [float(raw)]
        return [float(item) for item in raw]

    return _score


def probe_capabilities(
    *,
    embedder: Embedder | None = None,
    reranker: Reranker | None = None,
) -> Capabilities:
    fts, vss = probe_extensions()
    return Capabilities(
        fts=fts,
        vss=vss,
        embedder=resolve_embedder(embedder) is not None,
        reranker=resolve_reranker(reranker) is not None,
    )


def build_index(
    catalog: Mapping[str, Any] | None,
    grantable: Collection[str] | None,
    ontology: Any | None = None,
) -> tuple[IndexDoc, ...]:
    """Granted tables, columns, and positively-cleared non-PII values only."""
    granted = _granted(grantable)
    if not granted or not isinstance(catalog, Mapping):
        return ()
    datasets = _datasets(catalog)
    docs: list[IndexDoc] = []
    seen: set[str] = set()
    for dataset in datasets:
        table = _clean(dataset.get("name"), 64)
        if not _ident(table) or table.casefold() not in granted:
            continue
        table_bits = [
            table,
            _loose(table),
            _clean(dataset.get("description"), 240),
            *_synonyms(dataset.get("synonyms")),
            _ontology_text(ontology, table, None),
        ]
        table_id = f"table:{table.casefold()}"
        docs.append(
            IndexDoc(
                doc_id=table_id,
                kind=KIND_TABLE,
                table=table,
                column=None,
                value=None,
                text=_join(table_bits),
            )
        )
        seen.add(table_id)
        raw_cols = dataset.get("columns")
        if not isinstance(raw_cols, list):
            continue
        for raw in raw_cols:
            if not isinstance(raw, Mapping):
                continue
            column = _clean(raw.get("name"), 64)
            if not _ident(column):
                continue
            type_name = _clean(raw.get("type") or raw.get("data_type"), 32) or "text"
            col_bits = [
                table,
                column,
                _loose(column),
                type_name,
                _clean(raw.get("description"), 240),
                *_synonyms(raw.get("synonyms")),
                _ontology_text(ontology, table, column),
            ]
            col_id = f"column:{table.casefold()}.{column.casefold()}"
            docs.append(
                IndexDoc(
                    doc_id=col_id,
                    kind=KIND_COLUMN,
                    table=table,
                    column=column,
                    value=None,
                    text=_join(col_bits),
                )
            )
            seen.add(col_id)
            tagged = bool(raw.get("tagged") or raw.get("non_personal"))
            values = _values(raw)
            if not _value_allowed(table, column, values, tagged=tagged):
                continue
            for value in values:
                value_id = f"value:{table.casefold()}.{column.casefold()}={value.casefold()}"
                if value_id in seen:
                    continue
                seen.add(value_id)
                docs.append(
                    IndexDoc(
                        doc_id=value_id,
                        kind=KIND_VALUE,
                        table=table,
                        column=column,
                        value=value,
                        text=_join([table, column, value]),
                    )
                )
    return tuple(docs)


def retrieve(
    question: str,
    catalog: Mapping[str, Any] | None,
    *,
    grantable: Collection[str] | None,
    ontology: Any | None = None,
    embedder: Embedder | None = None,
    reranker: Reranker | None = None,
    k: int = DEFAULT_K,
    allow_fts: bool = True,
    allow_vss: bool = True,
    allow_vector: bool = True,
    allow_rerank: bool = True,
) -> RetrieveResult:
    """Rank granted tables, columns, and cleared values for ``question``."""
    docs = build_index(catalog, grantable, ontology)
    if not docs or k <= 0:
        return RetrieveResult(
            hits=(),
            rung=RUNG_TOKEN_BM25,
            used_fts=False,
            used_vector=False,
            used_vss=False,
            used_rerank=False,
            keyword_backend="none",
            vector_backend="none",
        )
    by_id = {doc.doc_id: doc for doc in docs}
    fts_ok = bool(allow_fts) and probe_extensions()[0]
    keyword_ids, keyword_backend = _keyword_ranks(docs, question, use_fts=fts_ok)
    used_fts = keyword_backend == "duckdb_fts"

    embed_fn = resolve_embedder(embedder) if allow_vector else None
    vector_ids: list[str] = []
    vector_backend = "none"
    used_vss = False
    if embed_fn is not None:
        vector_ids, vector_backend, used_vss = _vector_ranks(
            docs, question, embed_fn, allow_vss=allow_vss
        )
    used_vector = bool(vector_ids) and vector_backend != "none"

    if used_fts and used_vector:
        fused = reciprocal_rank_fusion([keyword_ids, vector_ids])
        ordered_ids = [doc_id for doc_id, _score in fused]
        scores = {doc_id: score for doc_id, score in fused}
    elif used_vector and not used_fts:
        fused = reciprocal_rank_fusion([keyword_ids, vector_ids])
        ordered_ids = [doc_id for doc_id, _score in fused]
        scores = {doc_id: score for doc_id, score in fused}
    elif used_fts:
        ordered_ids = keyword_ids
        scores = _rank_scores(keyword_ids)
    else:
        ordered_ids = keyword_ids
        scores = _rank_scores(keyword_ids)

    rerank_fn = resolve_reranker(reranker) if allow_rerank else None
    used_rerank = False
    if rerank_fn is not None and ordered_ids:
        pool_ids = ordered_ids[: max(RERANK_POOL, k)]
        pool_docs = [by_id[doc_id] for doc_id in pool_ids if doc_id in by_id]
        try:
            rerank_scores = list(rerank_fn(question, [doc.text for doc in pool_docs]))
        except Exception:
            logger.info("hybrid_retrieve_rerank_failed")
            rerank_scores = []
        if len(rerank_scores) == len(pool_docs):
            paired = sorted(
                zip(pool_docs, rerank_scores, strict=True),
                key=lambda item: (-float(item[1]), item[0].doc_id),
            )
            ordered_ids = [doc.doc_id for doc, _score in paired]
            scores = {doc.doc_id: float(score) for doc, score in paired}
            used_rerank = True

    hits: list[RetrievedHit] = []
    for rank, doc_id in enumerate(ordered_ids[:k], start=1):
        doc = by_id.get(doc_id)
        if doc is None:
            continue
        hits.append(
            RetrievedHit(
                kind=doc.kind,
                table=doc.table,
                column=doc.column,
                value=doc.value,
                score=float(scores.get(doc_id, 0.0)),
                rank=rank,
                doc_id=doc.doc_id,
            )
        )
    return RetrieveResult(
        hits=tuple(hits),
        rung=rung_name(used_fts=used_fts, used_vector=used_vector, used_rerank=used_rerank),
        used_fts=used_fts,
        used_vector=used_vector,
        used_vss=used_vss,
        used_rerank=used_rerank,
        keyword_backend=keyword_backend,
        vector_backend=vector_backend,
    )


def picked_tables(result: RetrieveResult) -> list[str]:
    """Unique tables in rank order. Never an ungranted name: the index is clipped."""
    out: list[str] = []
    seen: set[str] = set()
    for hit in result.hits:
        key = hit.table.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(hit.table)
    return out


def picked_columns(result: RetrieveResult) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for hit in result.hits:
        if not hit.column:
            continue
        key = f"{hit.table.casefold()}.{hit.column.casefold()}"
        if key in seen:
            continue
        seen.add(key)
        out.append(f"{hit.table}.{hit.column}")
    return out


def picked_values(result: RetrieveResult) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for hit in result.hits:
        if hit.kind != KIND_VALUE or not hit.value:
            continue
        key = hit.value.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(hit.value)
    return out


def _load_extension(con: Any, name: str) -> bool:
    try:
        con.execute(f"LOAD {name}")
        return True
    except Exception:
        return False


def _keyword_ranks(
    docs: Sequence[IndexDoc], question: str, *, use_fts: bool
) -> tuple[list[str], str]:
    if use_fts:
        ranked = _fts_rank(docs, question)
        if ranked is not None:
            return ranked, "duckdb_fts"
    return _bm25_rank(docs, question), "bm25"


def _fts_rank(docs: Sequence[IndexDoc], question: str) -> list[str] | None:
    try:
        import duckdb
    except ImportError:
        return None
    con = duckdb.connect(":memory:")
    try:
        if not _load_extension(con, "fts"):
            return None
        con.execute("CREATE TABLE docs (id VARCHAR, content VARCHAR)")
        con.executemany(
            "INSERT INTO docs VALUES (?, ?)",
            [(doc.doc_id, doc.text) for doc in docs],
        )
        con.execute("PRAGMA create_fts_index('docs', 'id', 'content')")
        rows = con.execute(
            "SELECT id, fts_main_docs.match_bm25(id, ?) AS score "
            "FROM docs WHERE score IS NOT NULL ORDER BY score DESC, id",
            [question],
        ).fetchall()
        return [str(row[0]) for row in rows if row and row[0]]
    except Exception:
        logger.info("hybrid_retrieve_fts_unavailable")
        return None
    finally:
        con.close()


def _bm25_rank(docs: Sequence[IndexDoc], question: str) -> list[str]:
    from dms_executor.verified_queries import rank_texts

    texts = [doc.text for doc in docs]
    ranked = rank_texts(question, texts, None, limit=len(docs), floor=0.0)
    if ranked:
        return [docs[index].doc_id for _score, index in ranked]
    # rank_texts drops a zero score. Keep a stable name-overlap order so a
    # question that only shares a table token still retrieves something.
    scored: list[tuple[int, str]] = []
    q_toks = _tokens(question)
    for doc in docs:
        overlap = len(q_toks & _tokens(doc.text))
        if overlap:
            scored.append((-overlap, doc.doc_id))
    scored.sort()
    return [doc_id for _score, doc_id in scored]


def _vector_ranks(
    docs: Sequence[IndexDoc],
    question: str,
    embedder: Embedder,
    *,
    allow_vss: bool,
) -> tuple[list[str], str, bool]:
    from dms_executor.verified_queries import _as_vectors, _cosine

    texts = [question, *(doc.text for doc in docs)]
    try:
        vectors = _as_vectors(embedder(texts), len(texts))
    except Exception:
        logger.info("hybrid_retrieve_embed_failed")
        return [], "none", False
    if vectors is None:
        return [], "none", False
    query_vec = vectors[0]
    doc_vecs = vectors[1:]
    if allow_vss:
        vss_ids = _vss_rank(docs, query_vec, doc_vecs)
        if vss_ids is not None:
            return vss_ids, "duckdb_vss", True
    scored: list[tuple[float, str]] = []
    for doc, vec in zip(docs, doc_vecs, strict=True):
        scored.append((-_cosine(query_vec, vec), doc.doc_id))
    scored.sort()
    return [doc_id for _score, doc_id in scored], "cosine", False


def _vss_rank(
    docs: Sequence[IndexDoc],
    query_vec: list[float],
    doc_vecs: Sequence[list[float]],
) -> list[str] | None:
    if not docs or not query_vec:
        return None
    dim = len(query_vec)
    if any(len(vec) != dim for vec in doc_vecs):
        return None
    try:
        import duckdb
    except ImportError:
        return None
    con = duckdb.connect(":memory:")
    try:
        if not _load_extension(con, "vss"):
            return None
        con.execute(f"CREATE TABLE vecs (id VARCHAR, embedding FLOAT[{dim}])")
        con.executemany(
            "INSERT INTO vecs VALUES (?, ?)",
            [(doc.doc_id, list(vec)) for doc, vec in zip(docs, doc_vecs, strict=True)],
        )
        try:
            con.execute("CREATE INDEX vecs_hnsw ON vecs USING HNSW (embedding)")
        except Exception:
            # Sequential cosine still counts as VSS only when LOAD vss worked
            # and we queried through DuckDB arrays. HNSW is best-effort.
            pass
        sql_sim = (
            f"SELECT id, array_cosine_similarity(embedding, ?::FLOAT[{dim}]) "
            "AS score FROM vecs ORDER BY score DESC, id"
        )
        sql_dist = (
            f"SELECT id, (1.0 - array_cosine_distance(embedding, ?::FLOAT[{dim}])) "
            "AS score FROM vecs ORDER BY score DESC, id"
        )
        try:
            rows = con.execute(sql_sim, [list(query_vec)]).fetchall()
        except Exception:
            rows = con.execute(sql_dist, [list(query_vec)]).fetchall()
        return [str(row[0]) for row in rows if row and row[0]]
    except Exception:
        logger.info("hybrid_retrieve_vss_unavailable")
        return None
    finally:
        con.close()


def _rank_scores(ordered_ids: Sequence[str]) -> dict[str, float]:
    return {doc_id: 1.0 / (RRF_K + rank) for rank, doc_id in enumerate(ordered_ids, start=1)}


def _granted(grantable: Collection[str] | None) -> set[str]:
    if not grantable:
        return set()
    out: set[str] = set()
    for item in grantable:
        bare = str(item or "").rsplit(".", 1)[-1].strip()
        if _ident(bare):
            out.add(bare.casefold())
    return out


def _datasets(catalog: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = catalog.get("datasets")
    if not isinstance(raw, list):
        raw = catalog.get("tables")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, Mapping)]


def _synonyms(raw: Any) -> list[str]:
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        return []
    out: list[str] = []
    for item in items:
        text = _clean(item, 80)
        if text and text not in out:
            out.append(text)
    return out


def _values(raw: Mapping[str, Any]) -> tuple[str, ...]:
    blob = raw.get("values")
    if blob is None:
        blob = raw.get("samples")
    if isinstance(blob, str):
        items = [blob]
    elif isinstance(blob, (list, tuple)):
        items = list(blob)
    else:
        return ()
    out: list[str] = []
    for item in items:
        if item is None:
            continue
        text = " ".join(str(item).split())
        if not text or len(text) > _VALUE_CHARS:
            continue
        if text not in out:
            out.append(text)
        if len(out) >= _DISTINCT_CAP:
            break
    return tuple(out)


def _value_allowed(table: str, column: str, values: Sequence[str], *, tagged: bool) -> bool:
    from dms_core.pii import column_is_pii

    from dms_executor.schema_context import _column_positively_cleared

    try:
        if not _column_positively_cleared(table, column, tagged=tagged):
            return False
        if column_is_pii(column, values, table=table):
            return False
    except Exception:
        return False
    return True


def _ontology_text(ontology: Any, table: str, column: str | None) -> str:
    if ontology is None:
        return ""
    parts: list[str] = []
    objects = getattr(ontology, "objects", None)
    measures = getattr(ontology, "measures", None)
    folded = table.casefold()
    if isinstance(objects, dict):
        for obj in objects.values():
            relation = str(getattr(obj, "relation", "") or "")
            name = str(getattr(obj, "name", "") or "")
            if relation.casefold() != folded and name.casefold() != folded:
                continue
            parts.append(name)
            parts.extend(_synonyms(getattr(obj, "synonyms", ())))
            parts.append(_clean(getattr(obj, "description", ""), 240))
    if isinstance(measures, dict) and column is None:
        for measure in measures.values():
            grain = str(getattr(measure, "grain", "") or "")
            rel = grain
            if isinstance(objects, dict) and grain in objects:
                rel = str(getattr(objects[grain], "relation", grain) or grain)
            if rel.casefold() != folded and grain.casefold() != folded:
                continue
            parts.append(str(getattr(measure, "name", "") or ""))
            parts.append(_clean(getattr(measure, "description", ""), 240))
            parts.extend(_synonyms(getattr(measure, "synonyms", ())))
    if isinstance(ontology, Mapping):
        notes = ontology.get(table) or ontology.get(table.casefold())
        if isinstance(notes, str):
            parts.append(notes)
        elif isinstance(notes, Mapping) and column:
            extra = notes.get(column) or notes.get(column.casefold())
            if isinstance(extra, str):
                parts.append(extra)
    return _join(parts)


def _ident(name: str) -> bool:
    return bool(name) and _IDENT.fullmatch(name) is not None


def _clean(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    return text[:limit]


def _loose(text: str) -> str:
    return text.replace("_", " ")


def _join(parts: Sequence[str]) -> str:
    return " ".join(part for part in parts if part)


def _tokens(text: str) -> set[str]:
    out: set[str] = set()
    for raw in _TOKEN.findall((text or "").lower()):
        if raw in _STOP or len(raw) < 2:
            continue
        out.add(raw)
        if len(raw) > 3 and raw.endswith("s"):
            out.add(raw[:-1])
    return out
