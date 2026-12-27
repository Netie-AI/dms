"""Upload PDF, DOCX, or Markdown. Chunk it. Embed only through a caller-supplied
OpenVault embedder. Citations are short excerpts, not the file.

``read_passages`` keeps where each passage sits: the PDF page, or the Word
heading it falls under, and a Word table row as its own passage. Company rules
(``DMS_COMPANY_RULES``) cite that place.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from xml.etree import ElementTree

from dms_core.skills.errors import SkillError

_MAX_UPLOAD = 2_000_000
_CHUNK = 800
_OVERLAP = 80
_MAX_CHUNKS = 40
_EXCERPT = 240
_W_T = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"

Embedder = Callable[[list[str]], object]


def extract_text(filename: str, data: bytes) -> tuple[str, str]:
    if len(data) > _MAX_UPLOAD:
        raise SkillError("document_too_large")
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if suffix in {"md", "markdown", "txt"}:
        return _utf8(data), suffix
    if suffix == "pdf":
        return _pdf(data), "pdf"
    if suffix == "docx":
        return _docx(data), "docx"
    raise SkillError("document_type")


def _utf8(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SkillError("document_unreadable") from exc


def _pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise SkillError("pdf_reader_missing") from exc
    try:
        reader = PdfReader(io.BytesIO(data))
        parts = [(page.extract_text() or "") for page in reader.pages]
    except Exception as exc:
        raise SkillError("document_unreadable") from exc
    return "\n".join(parts)


def _docx(data: bytes) -> str:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise SkillError("docx_unreadable") from exc
    total = sum(info.file_size for info in archive.infolist())
    if total > 8_000_000:
        raise SkillError("docx_too_large")
    try:
        xml = archive.read("word/document.xml")
    except KeyError as exc:
        raise SkillError("docx_unreadable") from exc
    if len(xml) > 4_000_000:
        raise SkillError("docx_too_large")
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as exc:
        raise SkillError("docx_unreadable") from exc
    return " ".join(node.text or "" for node in root.iter(_W_T))


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
#: An encrypted Office file is an OLE compound file, not a zip.
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
#: Company rules read whole handbooks. Swap: an object-store stream reader.
RULE_DOC_MAX = 50_000_000
_RULE_DOCX_XML_MAX = 64_000_000


@dataclass(frozen=True)
class Passage:
    """One paragraph or table row, and where it sits in its file."""

    text: str
    page: int | None
    section: str
    kind: str  # "paragraph" or "table_row"
    table: int | None = None
    row: int | None = None

    def place(self) -> str:
        """Plain words for where this passage is: page, section, table row."""
        bits: list[str] = []
        if self.page is not None:
            bits.append(f"page {self.page}")
        if self.section:
            bits.append(f"section “{self.section}”")
        if self.kind == "table_row" and self.table is not None and self.row is not None:
            bits.append(f"table {self.table}, row {self.row}")
        return ", ".join(bits) or "start of the file"


def read_passages(
    filename: str, data: bytes, *, max_bytes: int = RULE_DOC_MAX
) -> tuple[list[Passage], int | None]:
    """Passages in reading order, and the PDF page count (None for Word).

    Raises ``SkillError`` with ``document_type``, ``document_too_large``,
    ``document_password``, ``document_no_text`` or ``document_unreadable``.
    """
    if len(data) > max_bytes:
        raise SkillError("document_too_large")
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if suffix == "pdf":
        passages, pages = _pdf_passages(data)
    elif suffix == "docx":
        passages, pages = _docx_passages(data), None
    else:
        raise SkillError("document_type")
    if not passages:
        raise SkillError("document_no_text")
    return passages, pages


def _pdf_passages(data: bytes) -> tuple[list[Passage], int]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise SkillError("pdf_reader_missing") from exc
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise SkillError("document_unreadable") from exc
    if reader.is_encrypted:
        # An owner-only password still opens with an empty user password.
        try:
            opened = reader.decrypt("")
        except Exception as exc:
            raise SkillError("document_password") from exc
        if not opened:
            raise SkillError("document_password")
    out: list[Passage] = []
    try:
        pages = list(reader.pages)
        for number, page in enumerate(pages, 1):
            text = page.extract_text() or ""
            for para in _paragraphs(text):
                out.append(Passage(text=para, page=number, section="", kind="paragraph"))
    except SkillError:
        raise
    except Exception as exc:
        raise SkillError("document_unreadable") from exc
    return out, len(pages)


def _paragraphs(text: str) -> Iterator[str]:
    """Blank-line blocks; a page with no blank lines gives one passage per line."""
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    blocks = [block for block in raw.split("\n\n") if block.strip()]
    if len(blocks) <= 1:
        blocks = raw.split("\n")
    for block in blocks:
        line = " ".join(block.split())
        if line:
            yield line


def _docx_passages(data: bytes) -> list[Passage]:
    if data[:8] == _OLE_MAGIC:
        raise SkillError("document_password")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise SkillError("document_unreadable") from exc
    try:
        info = archive.getinfo("word/document.xml")
    except KeyError as exc:
        raise SkillError("document_unreadable") from exc
    if info.file_size > _RULE_DOCX_XML_MAX:
        raise SkillError("document_too_large")
    try:
        root = ElementTree.fromstring(archive.read(info))
    except (ElementTree.ParseError, zipfile.BadZipFile, OSError) as exc:
        raise SkillError("document_unreadable") from exc
    body = root.find(f"{_W}body")
    if body is None:
        raise SkillError("document_unreadable")
    out: list[Passage] = []
    section = ""
    tables = 0
    for child in body:
        if child.tag == f"{_W}p":
            text = _run_text(child)
            if not text:
                continue
            if _is_heading(child):
                section = text[:120]
            out.append(Passage(text=text, page=None, section=section, kind="paragraph"))
        elif child.tag == f"{_W}tbl":
            tables += 1
            for number, row in enumerate(child.iter(f"{_W}tr"), 1):
                cells = [_run_text(cell) for cell in row.findall(f"{_W}tc")]
                line = " | ".join(cell for cell in cells if cell)
                if line:
                    out.append(
                        Passage(
                            text=line,
                            page=None,
                            section=section,
                            kind="table_row",
                            table=tables,
                            row=number,
                        )
                    )
    return out


def _run_text(node: ElementTree.Element) -> str:
    return " ".join("".join(t.text or "" for t in node.iter(_W_T)).split())


def _is_heading(paragraph: ElementTree.Element) -> bool:
    style = paragraph.find(f"{_W}pPr/{_W}pStyle")
    if style is None:
        return False
    name = (style.get(f"{_W}val") or "").casefold()
    return name.startswith("heading") or name == "title"


def chunk_text(text: str) -> list[str]:
    body = " ".join((text or "").split())
    if not body:
        raise SkillError("document_empty")
    if len(body) > 200_000:
        body = body[:200_000]
    chunks: list[str] = []
    index = 0
    step = _CHUNK - _OVERLAP
    while index < len(body) and len(chunks) < _MAX_CHUNKS:
        chunks.append(body[index : index + _CHUNK])
        index += step
    return chunks


def embed_chunks(
    chunks: Sequence[str], embedder: Embedder | None
) -> tuple[list[list[float] | None], str]:
    """OpenVault vectors when the embedder returns them. Never a stand-in vector."""
    empty: list[list[float] | None] = [None] * len(chunks)
    if embedder is None:
        return empty, "unavailable"
    try:
        raw = embedder(list(chunks))
    except Exception:
        return empty, "unavailable"
    clean = _vectors(raw, len(chunks))
    if clean is None:
        return empty, "unavailable"
    vectors: list[list[float] | None] = [row for row in clean]
    return vectors, "openvault"


def excerpt(text: str) -> str:
    body = " ".join((text or "").split())
    if len(body) <= _EXCERPT:
        return body
    return body[:_EXCERPT]


def rank_chunks(
    question: str,
    chunks: Sequence[dict[str, object]],
    embedder: Embedder | None,
) -> list[int]:
    """Indexes, best first. Cosine when every chunk has an OpenVault vector.

    No vector means the first chunks, in order. DMS does not rank by words
    in the question.
    """
    vectors = [_as_vector(row.get("vector")) for row in chunks]
    if chunks and all(item is not None for item in vectors):
        query = _query_vector(question, embedder)
        if query is not None:
            scored = [
                (_cosine(query, item), index)
                for index, item in enumerate(vectors)
                if item is not None
            ]
            scored.sort(key=lambda item: item[0], reverse=True)
            return [index for score, index in scored if score > 0]
    return list(range(len(chunks)))


def _query_vector(question: str, embedder: Embedder | None) -> list[float] | None:
    if embedder is None:
        return None
    try:
        raw = embedder([question])
    except Exception:
        return None
    vectors = _vectors(raw, 1)
    if not vectors or vectors[0] is None:
        return None
    return vectors[0]


def _vectors(raw: object, count: int) -> list[list[float]] | None:
    if not isinstance(raw, list) or len(raw) != count:
        return None
    width: int | None = None
    out: list[list[float]] = []
    for item in raw:
        if not isinstance(item, list) or not item:
            return None
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in item):
            return None
        if width is None:
            width = len(item)
        if len(item) != width:
            return None
        out.append([float(value) for value in item])
    return out


def _as_vector(value: object) -> list[float] | None:
    if not isinstance(value, list) or not value:
        return None
    if any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in value):
        return None
    return [float(item) for item in value]


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = sum(a * a for a in left) ** 0.5
    right_norm = sum(b * b for b in right) ** 0.5
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)
