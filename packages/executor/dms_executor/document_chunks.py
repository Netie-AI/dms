"""Extract + chunk unstructured uploads for the document index (RAG-01).

No LLM. Dense vectors are deterministic char-trigrams in ``embed_meta`` (hybrid
search with lexical — upgrade to pgvector + model_provider when wired).
"""

from __future__ import annotations

import os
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
    if lower.endswith((".pdf", ".docx")):
        from dms_executor.company_rules import enabled as rules_enabled

        if rules_enabled():
            # DMS_COMPANY_RULES=1: PDF and Word bytes are read as documents,
            # never decoded as UTF-8 (that gave garbage). Off: unchanged below.
            return _document_text(filename, data, file_path)
    if file_path is not None:
        with file_path.open("rb") as handle:
            raw = handle.read(_MAX_UNSTRUCTURED_TEXT_BYTES)
        return raw.decode("utf-8", errors="replace")
    return (data or b"").decode("utf-8", errors="replace")


def _document_text(filename: str, data: bytes | None, file_path: Path | None) -> str:
    """Paragraphs of a PDF or DOCX, blank-line separated. ``ValueError`` names why not."""
    from dms_core.skills.documents import read_passages
    from dms_core.skills.errors import SkillError

    raw = file_path.read_bytes() if file_path is not None else (data or b"")
    try:
        passages, _pages = read_passages(filename, raw)
    except SkillError as exc:
        raise ValueError(exc.code) from exc
    return "\n\n".join(passage.text for passage in passages)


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
