"""Upload PDF, DOCX, or Markdown. Chunk it. Embed only through a caller-supplied
OpenVault embedder. Citations are short excerpts, not the file.

``read_passages`` keeps where each passage sits: the PDF page, or the Word
heading it falls under, and a Word table row as its own passage. Company rules
(``DMS_COMPANY_RULES``) cite that place.
"""

from __future__ import annotations

import io
import math
import re
import statistics
import time
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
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
#: Above these a file is refused with one sentence, before it is stored or sent anywhere.
RULE_PAGES_MAX = 1_000
RULE_PASSAGES_MAX = 2_000
#: Lines closer than this many font sizes belong to one paragraph; further apart start one.
_LINE_GAP = 1.6
#: Or this many times the page's usual line step.
_STEP_GAP = 1.3


@dataclass(frozen=True)
class Passage:
    """One paragraph or table row, and where it sits in its file.

    ``number`` is the paragraph's place: on its page for a PDF, in the file for Word.
    """

    text: str
    page: int | None
    section: str
    kind: str  # "paragraph" or "table_row"
    table: int | None = None
    row: int | None = None
    number: int | None = None

    def place(self) -> str:
        """Plain words for where this passage is: page, section, paragraph or table row."""
        bits: list[str] = []
        if self.page is not None:
            bits.append(f"page {self.page}")
        if self.section:
            bits.append(f"section “{self.section}”")
        if self.kind == "table_row" and self.table is not None and self.row is not None:
            bits.append(f"table {self.table}, row {self.row}")
        elif self.number is not None:
            bits.append(f"paragraph {self.number}")
        return ", ".join(bits) or "start of the file"


@dataclass(frozen=True)
class DocumentText:
    """What a rule file holds: passages in reading order, the PDF page count, and the
    PDF pages that gave no text (scanned pages) by number."""

    passages: list[Passage]
    pages: int | None
    blank_pages: tuple[int, ...] = ()


def read_passages(
    filename: str, data: bytes, *, max_bytes: int | None = None
) -> tuple[list[Passage], int | None]:
    """Passages in reading order, and the PDF page count (None for Word).

    Raises ``SkillError`` as ``read_document`` does.
    """
    doc = read_document(filename, data, max_bytes=max_bytes)
    return doc.passages, doc.pages


def read_document(
    filename: str,
    data: bytes,
    *,
    max_bytes: int | None = None,
    deadline: float | None = None,
) -> DocumentText:
    """Read one PDF or DOCX for company rules.

    ``deadline`` is a ``time.monotonic()`` value; past it the read stops. Raises
    ``SkillError`` with ``document_type``, ``document_too_large``,
    ``document_too_many_pages``, ``document_too_many_passages``,
    ``document_too_slow``, ``document_password``, ``document_no_text`` or
    ``document_unreadable``. Nothing is cut: a file over a limit is refused whole.
    """
    if len(data) > (RULE_DOC_MAX if max_bytes is None else max_bytes):
        raise SkillError("document_too_large")
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if suffix == "pdf":
        doc = _pdf_document(data, deadline)
    elif suffix == "docx":
        doc = DocumentText(_docx_passages(data, deadline), None)
    else:
        raise SkillError("document_type")
    if not doc.passages:
        raise SkillError("document_no_text")
    return doc


def _tick(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() > deadline:
        raise SkillError("document_too_slow")


def _room(out: list[Passage]) -> None:
    if len(out) > RULE_PASSAGES_MAX:
        raise SkillError("document_too_many_passages")


def _pdf_document(data: bytes, deadline: float | None) -> DocumentText:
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
    blank: list[int] = []
    try:
        count = len(reader.pages)
        if count > RULE_PAGES_MAX:
            raise SkillError("document_too_many_pages")
        for number, page in enumerate(reader.pages, 1):
            _tick(deadline)
            if deadline is not None and _content_size(page) > _BIG_PAGE:
                paras = _page_apart(data, number - 1, deadline)
            else:
                paras = _page_paragraphs(page, deadline)
            if not paras:
                blank.append(number)
            for index, para in enumerate(paras, 1):
                out.append(
                    Passage(text=para, page=number, section="", kind="paragraph", number=index)
                )
            _room(out)
    except SkillError:
        raise
    except Exception as exc:
        raise SkillError("document_unreadable") from exc
    return DocumentText(out, count, tuple(blank) if out else ())


#: A page whose drawing instructions are larger than this is read in a child process.
#: The PDF reader parses a page's instructions in one call that cannot be stopped from
#: inside, so a page of 150,000 lines would run seconds past the time limit; a child is
#: stopped at the limit. Smaller pages are read in place, where each piece of text
#: checks the limit.
_BIG_PAGE = 512 * 1024


def _content_size(page: Any) -> int:
    """Bytes of the page's own drawing instructions, decoded. Unknown: 0."""
    try:
        contents = page.get("/Contents")
        if contents is None:
            return 0
        found = contents.get_object()
        streams = found if isinstance(found, list) else [found]
        return sum(len(stream.get_object().get_data()) for stream in streams)
    except Exception:  # noqa: BLE001 - the in-place read reports an unreadable page
        return 0


def _page_child(data: bytes, index: int, seconds: float, out: Any) -> None:
    """In the child: read one page and send back its paragraphs, or the reason it failed."""
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            reader.decrypt("")
        out.send(("ok", _page_paragraphs(reader.pages[index], time.monotonic() + seconds)))
    except SkillError as exc:
        out.send(("error", exc.code))
    except Exception:  # noqa: BLE001 - one plain reason goes back to the parent
        out.send(("error", "document_unreadable"))
    finally:
        out.close()


def _page_apart(data: bytes, index: int, deadline: float) -> list[str]:
    """One big page read in a child process that is stopped when the time is up."""
    import multiprocessing

    left = deadline - time.monotonic()
    if left <= 0:
        raise SkillError("document_too_slow")
    context = multiprocessing.get_context("spawn")
    mine, theirs = context.Pipe(duplex=False)
    child = context.Process(target=_page_child, args=(data, index, left, theirs), daemon=True)
    child.start()
    theirs.close()
    try:
        if not mine.poll(max(deadline - time.monotonic(), 0.0)):
            raise SkillError("document_too_slow")
        try:
            status, value = mine.recv()
        except EOFError as exc:
            raise SkillError("document_unreadable") from exc
    finally:
        mine.close()
        if child.is_alive():
            child.kill()
        child.join(1.0)
    if status != "ok":
        raise SkillError(str(value))
    return list(value)


@dataclass
class _Line:
    text: str
    y: float | None
    size: float


def _page_paragraphs(page: object, deadline: float | None = None) -> list[str]:
    """The page's paragraphs: printed lines joined until the vertical gap says a new one.

    The gap is read from where each line sits on the page, not from its words, so a
    sentence that wraps, a bullet under its lead line, and an exception on the next
    line stay one passage.
    """
    pieces: list[tuple[str, float | None, float]] = []

    def visit(text: str, cm: Any, tm: Any, _font: Any, font_size: Any) -> None:
        # Called for each piece of text: a page of 150,000 lines stops inside the page.
        if len(pieces) % 500 == 0:
            _tick(deadline)
        if not text:
            return
        try:
            y = float(tm[4]) * float(cm[1]) + float(tm[5]) * float(cm[3]) + float(cm[5])
            scale = math.hypot(float(tm[2]), float(tm[3])) * math.hypot(float(cm[2]), float(cm[3]))
            size = float(font_size) * (scale or 1.0)
        except (TypeError, ValueError, IndexError):
            y, size = None, 0.0
        pieces.append((text, y, size))

    text = page.extract_text(visitor_text=visit) or ""  # type: ignore[attr-defined]
    if not text.strip():
        return []
    if "".join(p[0] for p in pieces) != text:
        # The positions do not line up with the text: blank-line blocks, lines joined.
        blocks = text.replace("\r", "\n").split("\n\n")
        return [para for block in blocks if block.strip() for para in _block_paragraphs(block)]
    lines: list[_Line] = []
    current = _Line("", None, 0.0)
    for chunk, y, size in pieces:
        parts = chunk.split("\n")
        for index, part in enumerate(parts):
            if index:
                lines.append(current)
                current = _Line("", None, 0.0)
            if part.strip() and current.y is None:
                current.y, current.size = y, size
            current.text += part
    lines.append(current)
    lines = [line for line in lines if line.text.strip()]
    _tick(deadline)
    return _join_lines(lines, deadline)


#: A line that opens a numbered or bulleted item: ``1.``, ``2)``, ``(a)``, ``iv.``, ``•``, ``-``.
_ITEM = re.compile(
    r"^(?:\(?(?:\d{1,3}(?:\.\d{1,3})*|[a-zA-Z]|[ivxlcIVXLC]{1,5})[.)]|\([0-9a-zA-Z]{1,4}\)"
    r"|[•·▪◦●○■□‣⁃*–—-])\s+\S"
)


def _item_kind(words: str) -> str | None:
    """``number``, ``letter``, ``roman`` or ``bullet`` for an item line; None for any other."""
    if not _ITEM.match(words):
        return None
    mark = words.split(None, 1)[0].strip("().")
    if not mark or not mark[0].isalnum():
        return "bullet"
    if mark[0].isdigit():
        return "number"
    return "letter" if len(mark) == 1 else "roman"


class _Items:
    """Where a numbered or bulleted item opens a new passage.

    Every item opens one, except under a lead line ending in ":": there only an item
    of the lead's own kind does (``3.`` after ``2. Credit limits:``), and the ``a)``
    items below it stay with it, as one rule. A lead that is not an item keeps them all.
    """

    def __init__(self) -> None:
        self.lead = False
        self.kind: str | None = None

    def opens(self, held: str, words: str) -> bool:
        kind = _item_kind(words)
        if not held or kind is None:
            return False
        return not self.lead or kind == self.kind

    def took(self, held: str, words: str, fresh: bool) -> None:
        if fresh:
            self.lead, self.kind = False, _item_kind(words)
        self.lead = self.lead or held.endswith(":")


def _join_lines(lines: list[_Line], deadline: float | None = None) -> list[str]:
    steps = [
        a.y - b.y
        for a, b in zip(lines, lines[1:], strict=False)
        if a.y is not None and b.y is not None and a.y - b.y > 0.5 * max(a.size, b.size, 1.0)
    ]
    usual = statistics.median(steps) if steps else None
    paras: list[str] = []
    held = ""
    items = _Items()
    for index, line in enumerate(lines):
        if index % 2_000 == 0:
            _tick(deadline)
        words = " ".join(line.text.split())
        if held and (_breaks(lines[index - 1], line, usual) or items.opens(held, words)):
            paras.append(held)
            held = ""
        fresh = not held
        held = _glue(held, words)
        items.took(held, words, fresh)
    if held:
        paras.append(held)
    return paras


def _block_paragraphs(block: str) -> list[str]:
    """One blank-line block: a new passage at each numbered or bulleted item."""
    paras: list[str] = []
    held = ""
    items = _Items()
    for raw in block.split("\n"):
        words = " ".join(raw.split())
        if not words:
            continue
        if items.opens(held, words):
            paras.append(held)
            held = ""
        fresh = not held
        held = _glue(held, words)
        items.took(held, words, fresh)
    if held:
        paras.append(held)
    return paras


def _breaks(before: _Line, line: _Line, usual: float | None) -> bool:
    if before.y is None or line.y is None:
        return True
    size = max(before.size, line.size, 1.0)
    step = before.y - line.y
    if abs(step) <= 0.5 * size:
        return False  # the same printed line, read in two parts
    if step < 0:
        return True  # back up the page: a new column or box
    if step > _LINE_GAP * size or (usual is not None and step > _STEP_GAP * usual):
        return True
    return abs(before.size - line.size) > 0.15 * size  # a heading and its text


def _wide(ch: str) -> bool:
    """Chinese, Japanese and full-width text: lines join with no space."""
    code = ord(ch)
    return 0x2E80 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF or 0xFF00 <= code <= 0xFFEF


def _glue(held: str, words: str) -> str:
    if not held:
        return words
    if not words:
        return held
    return held + ("" if _wide(held[-1]) and _wide(words[0]) else " ") + words


def _docx_passages(data: bytes, deadline: float | None = None) -> list[Passage]:
    """Paragraphs and table rows in reading order, read as a stream.

    Text inside content controls and text boxes is kept. The first row of a table
    names its columns, and every later cell is written ``column: value``, so an
    empty cell never shifts a value under the wrong name. A file past
    ``RULE_PASSAGES_MAX`` stops while it is read, not after.
    """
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
    out: list[Passage] = []
    section = ""
    tables = 0
    paragraphs = 0
    in_table = 0
    in_paragraph = 0
    rows: list[tuple[list[tuple[str, int]], bool]] = []
    seen = 0
    try:
        with archive.open(info) as handle:
            for event, node in ElementTree.iterparse(handle, events=("start", "end")):
                seen += 1
                if seen % 500 == 0:
                    _tick(deadline)
                tag = node.tag
                if event == "start":
                    if tag == f"{_W}tbl":
                        in_table += 1
                        if in_table == 1:
                            tables += 1
                            rows = []
                    elif tag == f"{_W}p":
                        in_paragraph += 1
                    continue
                if tag == f"{_W}p":
                    in_paragraph -= 1
                    if in_paragraph or in_table:
                        continue
                    text = _run_text(node)
                    heading = _is_heading(node)
                    node.clear()
                    if not text:
                        continue
                    if heading:
                        section = text[:120]
                    paragraphs += 1
                    out.append(
                        Passage(
                            text=text,
                            page=None,
                            section=section,
                            kind="paragraph",
                            number=paragraphs,
                        )
                    )
                    _room(out)
                elif tag == f"{_W}tr" and in_table == 1:
                    rows.append((_cells(node), _marked_header(node)))
                    node.clear()
                    if len(rows) > RULE_PASSAGES_MAX:
                        raise SkillError("document_too_many_passages")
                elif tag == f"{_W}tbl":
                    in_table -= 1
                    if not in_table:
                        node.clear()
                        for row, line in enumerate(_table_lines(rows), 1):
                            if not line:
                                continue
                            out.append(
                                Passage(
                                    text=line,
                                    page=None,
                                    section=section,
                                    kind="table_row",
                                    table=tables,
                                    row=row,
                                )
                            )
                            _room(out)
                        rows = []
    except SkillError:
        raise
    except (ElementTree.ParseError, zipfile.BadZipFile, OSError, EOFError) as exc:
        raise SkillError("document_unreadable") from exc
    return out


def _cells(row: ElementTree.Element) -> list[tuple[str, int]]:
    """The cells of one row in order, with how many grid columns each spans.

    Cells inside a content control are kept. A merged cell (``gridSpan``) counts
    as its width, so the cells after it stay under their own column.
    """
    out: list[tuple[str, int]] = []
    for child in row:
        if child.tag == f"{_W}tc":
            out.append((_run_text(child), _span(child)))
        elif child.tag == f"{_W}sdt":
            out.extend((_run_text(cell), _span(cell)) for cell in child.iter(f"{_W}tc"))
    return out


def _span(cell: ElementTree.Element) -> int:
    grid = cell.find(f"{_W}tcPr/{_W}gridSpan")
    try:
        return max(1, min(int(grid.get(f"{_W}val") or 1), 63)) if grid is not None else 1
    except ValueError:
        return 1


def _marked_header(row: ElementTree.Element) -> bool:
    """Word marks the row as a header row (repeat at the top of each page)."""
    mark = row.find(f"{_W}trPr/{_W}tblHeader")
    if mark is None:
        return False
    return (mark.get(f"{_W}val") or "true").casefold() not in {"0", "false", "off"}


def _has_digit(text: str) -> bool:
    return any(ch.isdigit() for ch in text)


def _names_row(rows: list[tuple[list[tuple[str, int]], bool]]) -> bool:
    """The first row names the columns: Word marks it, or it is clearly names.

    Clearly names: two rows or more, every first-row cell has text, no digit, and
    no two are the same, and some column it names holds a figure in every later
    row that fills it. A cover table (``Factory | Penang plant``) and a two-column
    list (``Refunds | RM 500``) are kept as they are.
    """
    if not rows:
        return False
    if rows[0][1]:
        return True
    first = [text for text, _span in rows[0][0]]
    if len(rows) < 2 or len(first) < 2 or not all(first):
        return False
    if any(_has_digit(t) for t in first) or len({t.casefold() for t in first}) != len(first):
        return False
    later = [_by_column(cells) for cells, _mark in rows[1:]]
    for column in _by_column(rows[0][0]):
        filled = [row[column] for row in later if row.get(column)]
        if filled and all(_has_digit(text) for text in filled):
            return True
    return False


def _by_column(cells: list[tuple[str, int]]) -> dict[int, str]:
    """Each cell's text at the grid column it starts in."""
    out: dict[int, str] = {}
    at = 0
    for text, span in cells:
        out[at] = text
        at += span
    return out


def _table_lines(rows: list[tuple[list[tuple[str, int]], bool]]) -> list[str]:
    """One line per row. ``column: value`` only under a row that names the columns."""
    if not _names_row(rows):
        return [" | ".join(text for text, _span in cells if text) for cells, _mark in rows]
    names = {at: text or f"column {at + 1}" for at, text in _by_column(rows[0][0]).items()}
    lines = [" | ".join(text for text, _span in rows[0][0] if text)]
    for cells, _mark in rows[1:]:
        parts = []
        for at, text in _by_column(cells).items():
            if not text:
                continue
            # A cell under no named column (past the header, or mid-merge) keeps its place.
            name = names.get(at) or f"column {at + 1}"
            parts.append(f"{name}: {text}")
        lines.append(" | ".join(parts))
    return lines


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
