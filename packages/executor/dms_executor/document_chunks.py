"""Extract + chunk unstructured uploads for the document index (RAG-01).

No LLM. Dense vectors are deterministic char-trigrams in ``embed_meta`` (hybrid
search with lexical — upgrade to pgvector + model_provider when wired).
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

_MAX_UNSTRUCTURED_TEXT_BYTES = 16 * 1024 * 1024


def extract_text(
    filename: str,
    data: bytes | None = None,
    *,
    file_path: Path | None = None,
) -> str:
    """Pull readable text from UNSTRUCTURED workbook/doc bytes or path."""
    lower = filename.lower()
    if lower.endswith((".xlsx", ".xlsm")):
        from io import BytesIO

        from openpyxl import load_workbook

        fh = file_path.open("rb") if file_path is not None else None
        source: Any = fh if fh is not None else BytesIO(data or b"")
        try:
            wb = load_workbook(source, read_only=True, data_only=True)
            parts: list[str] = []
            total_chars = 0
            try:
                for sheet in wb.worksheets:
                    for row in sheet.iter_rows(values_only=True):
                        cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
                        if cells:
                            line = " ".join(cells)
                            parts.append(line)
                            total_chars += len(line)
                            if total_chars >= _MAX_UNSTRUCTURED_TEXT_BYTES:
                                break
                    if total_chars >= _MAX_UNSTRUCTURED_TEXT_BYTES:
                        break
            finally:
                wb.close()
        finally:
            if fh is not None:
                fh.close()
        return "\n".join(parts)
    if file_path is not None:
        with file_path.open("rb") as handle:
            raw = handle.read(_MAX_UNSTRUCTURED_TEXT_BYTES)
        return raw.decode("utf-8", errors="replace")
    return (data or b"").decode("utf-8", errors="replace")


def chunk_text(text: str, *, max_chars: int = 800) -> list[str]:
    """Paragraph-pack chunking — lexical retrieve can refine later (RAG-02)."""
    raw = (text or "").replace("\r\n", "\n").strip()
    if not raw:
        return []
    paragraphs = [p.strip() for p in raw.split("\n\n") if p.strip()]
    if not paragraphs:
        paragraphs = [ln.strip() for ln in raw.split("\n") if ln.strip()]
    out: list[str] = []
    buf = ""
    for para in paragraphs:
        if len(para) > max_chars:
            if buf:
                out.append(buf)
                buf = ""
            for i in range(0, len(para), max_chars):
                out.append(para[i : i + max_chars])
            continue
        candidate = f"{buf}\n\n{para}".strip() if buf else para
        if len(candidate) <= max_chars:
            buf = candidate
        else:
            if buf:
                out.append(buf)
            buf = para
    if buf:
        out.append(buf)
    return out


def index_unstructured_upload(
    *,
    filename: str,
    data: bytes | None = None,
    file_path: Path | None = None,
    space_id: str,
    blob_key: str | None,
    database_url: str | None = None,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Write space-scoped chunks. Returns receipt fields or raises ValueError."""
    conninfo = database_url or os.environ.get("DATABASE_URL")
    if not conninfo:
        raise ValueError("database_url_required")
    if not space_id:
        raise ValueError("space_id_required")
    tid = tenant_id or os.environ.get(
        "DMS_TENANT_ID", "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    )
    text = extract_text(filename, data, file_path=file_path)
    chunks = chunk_text(text)
    if not chunks:
        raise ValueError("no_extractable_text")

    from dms_core.control_plane.document_chunks import index_document

    source_id, count = index_document(
        conninfo,
        tenant_id=tid,
        space_id=space_id,
        ref=filename,
        chunks=chunks,
        blob_key=blob_key,
    )
    return {"source_id": source_id, "chunk_count": count, "document_index": "indexed"}


# ------------------------------------------------------------ hybrid doc + SQL
#: Default off. On: the plain path retrieves space-scoped document chunks for
#: the ask, hands them to the model as untrusted context beside the granted
#: schema, and a year the documents state is not demanded in the SQL.
HYBRID_FLAG = "DMS_HYBRID_DOC_SQL"
HYBRID_TOP_K = 4
HYBRID_CHUNK_CHARS = 700

_YEAR = re.compile(r"(?<![A-Za-z0-9-])((?:19|20)\d{2})(?![A-Za-z0-9_])")
_DOC_YEARS: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "dms_hybrid_doc_years", default=frozenset()
)


def hybrid_enabled(env: Mapping[str, str] | None = None) -> bool:
    bag = os.environ if env is None else env
    return str(bag.get(HYBRID_FLAG, "")).strip() == "1"


def years_in(texts: Iterable[str]) -> frozenset[str]:
    """Calendar years (four digits) stated in ``texts``."""
    return frozenset(y for text in texts for y in _YEAR.findall(text or ""))


def doc_context_years() -> frozenset[str]:
    """Years stated by the document context bound to the running ask."""
    return _DOC_YEARS.get()


@contextlib.contextmanager
def bind_doc_context(chunks: Sequence[str]) -> Iterator[None]:
    """Bind the years the retrieved chunks state for the envelope year guard."""
    token = _DOC_YEARS.set(years_in(chunks))
    try:
        yield
    finally:
        _DOC_YEARS.reset(token)


def retrieve_doc_context(
    question: str,
    *,
    space_id: str | None,
    database_url: str | None = None,
    tenant_id: str | None = None,
    top_k: int = HYBRID_TOP_K,
) -> list[str]:
    """Top space-scoped chunk texts for ``question``. Never raises: ``[]`` on any miss.

    Retrieval is lexical + dense over ``dms.document_chunks`` with the Space
    filter in SQL. No keyword, year or intent rule picks the chunks.
    """
    conninfo = database_url or os.environ.get("DATABASE_URL")
    if not (conninfo and space_id and (question or "").strip()):
        return []
    tid = tenant_id or os.environ.get("DMS_TENANT_ID", "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    try:
        from dms_core.control_plane.document_chunks import search_chunks

        hits = search_chunks(conninfo, tenant_id=tid, space_id=space_id, q=question, top_k=top_k)
    except Exception:  # noqa: BLE001 - documents are optional context, never a blocker
        return []
    out: list[str] = []
    for hit in hits:
        content = str(hit.get("content") or "").strip()
        if content:
            out.append(content[:HYBRID_CHUNK_CHARS])
    return out
