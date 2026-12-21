"""Batch ingest with triage — honest receipts; UNSTRUCTURED never becomes a table.

Each data row's land decision is appended to ``bronze._land_row_log``.
"""

from __future__ import annotations

import csv
import hashlib
import logging
import os
import re
import shutil
import tempfile
import uuid
from collections import deque
from collections.abc import Iterable, Iterator, Sequence
from itertools import islice
from pathlib import Path
from typing import Any

from dms_core.triage import FileTriageResult, SheetClass, TriageReceipt

from dms_executor.bronze import (
    COLLISION_NOTE_SUFFIX,
    bronze_table_for_sheet,
    ingest_csv_bytes,
    refresh_upload_groups,
)
from dms_executor.demo_warehouse import connect_file, ensure_demo_warehouse, warehouse_path
from dms_executor.document_chunks import index_unstructured_upload
from dms_executor.lake_registry import IngestWaitTimeout
from dms_executor.lake_schema import ensure_lake_schemas
from dms_executor.silver_cleaner import clean_csv_file, silver_clean_enabled
from dms_executor.triage import (
    classify_path,
    is_document_file,
    is_json_file,
    json_pdf_enabled,
    json_to_csv_file,
    parse_csv_grid,
)
from dms_executor.warehouse_identity import maybe_sync_bronze_to_serving, sync_receipt_state

logger = logging.getLogger(__name__)

_HASH_CHUNK_BYTES = 1024 * 1024


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _blob_put(key: str, data: bytes, *, root: Path) -> str:
    """Local object-store stub — swap scenario: local FS → MinIO → S3 (ObjectStorePort)."""
    dest = root / "blobs" / "sha256" / key[:2] / key[2:4] / key
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        dest.write_bytes(data)
    return str(dest.as_posix())


def _blob_put_file(key: str, src: Path, *, root: Path) -> str:
    """Stream-copy ``src`` into the local blob store without whole-file RAM."""
    dest = root / "blobs" / "sha256" / key[:2] / key[2:4] / key
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        shutil.copyfile(src, dest)
    return str(dest.as_posix())


def _row_cells(row: list[Any]) -> list[str]:
    return [("" if c is None else str(c)).strip() for c in row]


def _blank_row(cells: list[str]) -> bool:
    return all(not c for c in cells)


def _numericish(text: str) -> bool:
    t = text.replace(",", "").replace(" ", "")
    if t.startswith("="):
        return False
    try:
        float(t)
        return True
    except ValueError:
        return False


_HEADERISH = re.compile(
    r"^(sku|category|region|month|revenue|units|id|name|date|qty|quantity|"
    r"sales|city|product|status|amount|value|code|type)",
    re.I,
)


def _looks_like_header(cells: list[str]) -> bool:
    nonempty = [c for c in cells if c]
    if len(nonempty) < 2 or any(_numericish(c) for c in nonempty):
        return False
    named = sum(1 for c in nonempty if _HEADERISH.match(c) or "_" in c)
    return named >= 2


# id, status, reason, cells (set only for an accepted data row).
_Fate = tuple[int, str, str, list[str] | None]

#: Leading underscore keeps these out of list_bronze_tables / the file picker.
#: Contiguous row-fate spans live in ``_land_row_ranges`` and ``_land_row_log``
#: projects per-row lineage via ``generate_series``, keeping O(spans) writes and
#: full per-row query compatibility.
_LAND_ROW_LOG = "bronze._land_row_log"
_LAND_ROW_RANGES = "bronze._land_row_ranges"

# (id_start, id_end, source, status, reason) — 1-based inclusive row bounds.
_LogSpan = tuple[int, int, str, str, str]


def _source_label(filename: str, sheet: str | None) -> str:
    if sheet:
        return f"{filename}#{sheet}"
    return filename


def _trim_before_land(classification: SheetClass, header_row: int | None) -> bool:
    """The CSV branch already trims when this is true. The log uses the same rule."""
    return classification == SheetClass.MULTI_TABLE or bool(header_row and header_row > 0)


_END = object()


def iter_row_fates(rows: Iterable[Sequence[Any]], header_row: int) -> Iterator[_Fate]:
    """Row fates for the trim path, one row at a time. Accepted cells are the body.

    Stop rules match the land trim: blank rows, trailing notes, totals, a
    repeated header, and a second table are not written. The header row itself
    is the schema line, not a data row. Every row read gets exactly one fate,
    including every row after a stop, so a caller can count conservation.

    Streaming (DMS-INGEST-01): the rows are pulled once from any iterator, so a
    sheet is never held whole. The only read-ahead is the section-break check,
    which looks past blank rows to the next non-blank one; blank rows waiting in
    that buffer are kept as empty lists.
    """
    it = iter(rows)
    lead = list(islice(it, header_row + 1))
    if len(lead) <= header_row:
        if not lead:
            yield (1, "failed", "no_extractable_grid", None)
            return
        for i in range(len(lead)):
            yield (i + 1, "failed", "no_extractable_grid", None)
        return
    for i in range(header_row):
        yield (i + 1, "dropped", "above_header", None)
    header_key = tuple(c.lower() for c in _row_cells(list(lead[header_row])))
    pending: deque[list[str]] = deque()

    def _pull() -> Any:
        if pending:
            return pending.popleft()
        raw: Any = next(it, _END)
        if raw is _END:
            return _END
        return _row_cells(list(raw))

    def _rest(start: int, reason: str) -> Iterator[_Fate]:
        k = start
        yield (k + 1, "dropped", reason, None)
        while pending:
            pending.popleft()
            k += 1
            yield (k + 1, "dropped", reason, None)
        for _raw in it:
            k += 1
            yield (k + 1, "dropped", reason, None)

    i = header_row + 1
    while True:
        cells = _pull()
        if cells is _END:
            return
        if _blank_row(cells):
            yield (i + 1, "dropped", "blank_row", None)
            i += 1
            continue
        nonempty = [c for c in cells if c]
        if len(nonempty) == 1 and len(nonempty[0]) > 40:
            yield from _rest(i, "trailing_note")
            return
        if nonempty and nonempty[0].lower() in {"total", "grand total", "sum"}:
            yield from _rest(i, "total_row")
            return
        row_key = tuple(c.lower() for c in cells)
        if row_key == header_key:
            yield (i + 1, "dropped", "duplicate_header", None)
            i += 1
            continue
        if _looks_like_header(cells) and row_key != header_key:
            yield from _rest(i, "second_table")
            return
        if len(nonempty) == 1:
            nxt: list[str] | None = None
            j = 0
            while True:
                if j < len(pending):
                    ahead = pending[j]
                else:
                    peeked: Any = next(it, _END)
                    if peeked is _END:
                        break
                    ahead = _row_cells(list(peeked))
                    pending.append([] if _blank_row(ahead) else ahead)
                if not _blank_row(ahead):
                    nxt = ahead
                    break
                j += 1
            if nxt is not None and _looks_like_header(nxt):
                if tuple(c.lower() for c in nxt) != header_key:
                    yield from _rest(i, "section_break")
                    return
        yield (i + 1, "accepted", "landed", cells)
        i += 1


def _grid_fates(grid: list[list[Any]], header_row: int) -> list[_Fate]:
    """Row fates for a grid already in memory. Same rule as ``iter_row_fates``."""
    return list(iter_row_fates(grid, header_row))


def _whole_file_fates(grid: list[list[Any]]) -> list[_Fate]:
    """Data rows when the original bytes are landed. Row 1 is the header."""
    return [(i + 1, "accepted", "landed", None) for i in range(1, len(grid))]


def _refused_fates(
    grid: list[list[Any]] | None, *, status: str, reason: str
) -> list[_Fate]:
    why = reason or "unspecified"
    if not grid:
        return [(1, status, why, None)]
    return [(i + 1, status, why, None) for i in range(len(grid))]


def _fail_accepted(fates: list[_Fate], reason: str) -> list[_Fate]:
    """Rows the trim kept, but the write did not land, are failed."""
    if not fates:
        return _refused_fates(None, status="failed", reason=reason)
    why = reason or "ingest_failed"
    out: list[_Fate] = []
    for row_id, status, prev, _cells in fates:
        if status == "accepted":
            out.append((row_id, "failed", why, None))
        else:
            out.append((row_id, status, prev, None))
    return out


def _maybe_silver_clean(csv_path: Path, scratch: Path, tag: str, tr: FileTriageResult) -> Path:
    """FM-07: clean the CSV about to land (default off, DMS_AUTO_SILVER_CLEAN=1).

    Returns the cleaned copy, or ``csv_path`` when the flag is off or the clean
    pass fails (landing the raw rows is safer than dropping the file). What the
    pass changed rides on the receipt reason, since row-log spans are positional.
    """
    if not silver_clean_enabled():
        return csv_path
    out = scratch / f"silver_{tag}.csv"
    try:
        rep = clean_csv_file(csv_path, out)
    except Exception as exc:  # noqa: BLE001
        logger.warning("silver clean skipped for %s: %s", tr.file, exc)
        return csv_path
    notes = []
    if rep.duplicates_removed:
        notes.append(f"dups_removed={rep.duplicates_removed}")
    if rep.currency_columns:
        notes.append(f"currency_cols={len(rep.currency_columns)}")
    if rep.date_columns:
        notes.append(f"date_cols={len(rep.date_columns)}")
    if rep.unwrapped_cells:
        notes.append(f"dynamo_cells={rep.unwrapped_cells}")
    if notes:
        tr.reason = f"{tr.reason}+silver_clean:{','.join(notes)}"[:180]
    return out


def _load_grid(filename: str, data: bytes, sheet: str | None) -> list[list[Any]] | None:
    lower = filename.lower()
    try:
        if lower.endswith((".xlsx", ".xlsm")):
            from dms_executor.triage import parse_xlsx_grids

            for name, grid in parse_xlsx_grids(data):
                if sheet is None or name == sheet:
                    return grid
            return None
        if lower.endswith(".xls"):
            return None
        return parse_csv_grid(data)
    except Exception:  # noqa: BLE001 - unreadable bytes still get one log row
        return None


def _append_span(
    spans: list[_LogSpan],
    id_start: int,
    id_end: int,
    source: str,
    status: str,
    reason: str,
) -> None:
    if id_end < id_start:
        return
    if spans:
        p_start, p_end, p_src, p_status, p_reason = spans[-1]
        if (
            p_src == source
            and p_status == status
            and p_reason == reason
            and id_start == p_end + 1
        ):
            spans[-1] = (p_start, id_end, source, status, reason)
            return
    spans.append((id_start, id_end, source, status, reason))


def _refused_spans(row_count: int, *, source: str, status: str, reason: str) -> list[_LogSpan]:
    why = reason or "unspecified"
    if row_count <= 0:
        return [(1, 1, source, status, why)]
    return [(1, row_count, source, status, why)]


def _fail_accepted_spans(
    spans: list[_LogSpan], *, source: str, reason: str
) -> list[_LogSpan]:
    why = reason or "ingest_failed"
    if not spans:
        return [(1, 1, source, "failed", why)]
    out: list[_LogSpan] = []
    for id_start, id_end, src, status, prev in spans:
        if status == "accepted":
            _append_span(out, id_start, id_end, src, "failed", why)
        else:
            _append_span(out, id_start, id_end, src, status, prev)
    return out


def _count_csv_rows(path: Path) -> int:
    try:
        with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
            return sum(1 for _ in csv.reader(handle))
    except Exception:  # noqa: BLE001
        return 0


def _count_source_rows(filename: str, path: Path, sheet: str | None, wb: Any = None) -> int:
    lower = filename.lower()
    try:
        if lower.endswith((".xlsx", ".xlsm")):
            if wb is not None:
                for name in wb.sheetnames:
                    if sheet is None or name == sheet:
                        return sum(1 for _ in wb[name].iter_rows(values_only=True))
                return 0
            from openpyxl import load_workbook

            with path.open("rb") as fh:
                opened = load_workbook(fh, read_only=True, data_only=True)
                try:
                    for name in opened.sheetnames:
                        if sheet is None or name == sheet:
                            return sum(1 for _ in opened[name].iter_rows(values_only=True))
                    return 0
                finally:
                    opened.close()
        if lower.endswith(".xls"):
            return 0
        return _count_csv_rows(path)
    except Exception:  # noqa: BLE001
        return 0


def _stream_trim_to_csv(
    rows: Iterable[Sequence[Any]],
    header_row: int,
    out_csv: Path,
    *,
    source: str,
) -> list[_LogSpan]:
    """Stream-trim ``rows`` directly to ``out_csv`` and return ``_LogSpan``s."""
    spans: list[_LogSpan] = []
    it = iter(rows)
    idx = 0
    while idx < header_row:
        try:
            next(it)
        except StopIteration:
            out_csv.write_bytes(b"")
            return [(1, max(1, idx), source, "failed", "no_extractable_grid")]
        idx += 1

    try:
        raw_hdr = next(it)
    except StopIteration:
        out_csv.write_bytes(b"")
        return [(1, max(1, idx), source, "failed", "no_extractable_grid")]

    if header_row > 0:
        _append_span(spans, 1, header_row, source, "dropped", "above_header")

    hdr_cells = _row_cells(list(raw_hdr))
    header_key = tuple(c.lower() for c in hdr_cells)
    next_idx = header_row + 1
    pushback: deque[tuple[int, list[str]]] = deque()

    def _pull() -> tuple[int, list[str]] | None:
        nonlocal next_idx
        if pushback:
            return pushback.popleft()
        try:
            raw = next(it)
        except StopIteration:
            return None
        cur = next_idx
        next_idx += 1
        return cur, _row_cells(list(raw))

    def _count_rest() -> int:
        nonlocal next_idx
        pushback.clear()
        for _ in it:
            next_idx += 1
        return next_idx

    with out_csv.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(hdr_cells)
        while True:
            item = _pull()
            if item is None:
                break
            i, cells = item
            if _blank_row(cells):
                _append_span(spans, i + 1, i + 1, source, "dropped", "blank_row")
                continue
            nonempty = [c for c in cells if c]
            if len(nonempty) == 1 and len(nonempty[0]) > 40:
                total = _count_rest()
                _append_span(spans, i + 1, total, source, "dropped", "trailing_note")
                break
            if nonempty and nonempty[0].lower() in {"total", "grand total", "sum"}:
                total = _count_rest()
                _append_span(spans, i + 1, total, source, "dropped", "total_row")
                break
            row_key = tuple(c.lower() for c in cells)
            if row_key == header_key:
                _append_span(spans, i + 1, i + 1, source, "dropped", "duplicate_header")
                continue
            if _looks_like_header(cells) and row_key != header_key:
                total = _count_rest()
                _append_span(spans, i + 1, total, source, "dropped", "second_table")
                break
            if len(nonempty) == 1:
                blanks: list[tuple[int, list[str]]] = []
                nxt_item: tuple[int, list[str]] | None = None
                while True:
                    cand = _pull()
                    if cand is None:
                        break
                    if _blank_row(cand[1]):
                        blanks.append(cand)
                    else:
                        nxt_item = cand
                        break
                if nxt_item is not None and _looks_like_header(nxt_item[1]):
                    nxt_key = tuple(c.lower() for c in nxt_item[1])
                    if nxt_key != header_key:
                        total = _count_rest()
                        _append_span(spans, i + 1, total, source, "dropped", "section_break")
                        break
                if nxt_item is not None:
                    pushback.appendleft(nxt_item)
                for b_item in reversed(blanks):
                    pushback.appendleft(b_item)
            writer.writerow(cells)
            _append_span(spans, i + 1, i + 1, source, "accepted", "landed")
    return spans


_ROW_LOG_VIEW_SQL = f"""
CREATE VIEW IF NOT EXISTS {_LAND_ROW_LOG} AS
SELECT
  r.ingest_id,
  g.id AS id,
  r.source,
  r.status,
  r.reason
FROM {_LAND_ROW_RANGES} AS r,
     generate_series(r.id_start, r.id_end) AS g(id)
"""


def _ensure_land_row_log_schema(con: Any) -> None:
    con.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_LAND_ROW_RANGES} (
          ingest_id VARCHAR,
          id_start BIGINT,
          id_end BIGINT,
          source VARCHAR,
          status VARCHAR,
          reason VARCHAR
        )
        """
    )
    existing = con.execute(
        """
        SELECT table_type FROM information_schema.tables
        WHERE table_schema = 'bronze' AND table_name = '_land_row_log'
        """
    ).fetchone()
    if existing and str(existing[0]).upper() == "BASE TABLE":
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(
                f"""
                INSERT INTO {_LAND_ROW_RANGES}
                  (ingest_id, id_start, id_end, source, status, reason)
                SELECT ingest_id, id::BIGINT, id::BIGINT, source, status, reason
                FROM {_LAND_ROW_LOG}
                """
            )
            con.execute(f"DROP TABLE {_LAND_ROW_LOG}")
            con.execute(_ROW_LOG_VIEW_SQL)
        except Exception:  # noqa: BLE001
            con.execute("ROLLBACK")
            raise
        con.execute("COMMIT")
    elif existing is None:
        con.execute(_ROW_LOG_VIEW_SQL)


def _write_land_row_log(
    path: Path,
    ingest_id: str,
    rows: Sequence[_LogSpan | tuple[int, str, str, str]],
) -> None:
    """Bulk-append row-fate spans into ``bronze._land_row_ranges`` via ``read_csv``."""
    spans: list[_LogSpan] = []
    for entry in rows:
        if len(entry) == 5:
            s_start, s_end, src, st, rsn = entry  # type: ignore[misc]
            _append_span(spans, int(s_start), int(s_end), str(src), str(st), str(rsn))
        else:
            r_id, src, st, rsn = entry  # type: ignore[misc]
            _append_span(spans, int(r_id), int(r_id), str(src), str(st), str(rsn))

    tmp_csv: Path | None = None
    if spans:
        tmp_csv = path.parent / f"_row_ranges_{ingest_id}.csv"
        with tmp_csv.open("w", encoding="utf-8", newline="") as handle:
            csv.writer(handle, lineterminator="\n").writerows(spans)

    con = connect_file(path, write=True)
    try:
        ensure_lake_schemas(con)
        _ensure_land_row_log_schema(con)
        if not spans or tmp_csv is None:
            return
        con.execute(
            f"""
            INSERT INTO {_LAND_ROW_RANGES}
              (ingest_id, id_start, id_end, source, status, reason)
            SELECT
              ?,
              id_start,
              id_end,
              COALESCE(source, ''),
              COALESCE(status, ''),
              COALESCE(reason, '')
            FROM read_csv(
              ?,
              columns := {{
                'id_start': 'BIGINT',
                'id_end': 'BIGINT',
                'source': 'VARCHAR',
                'status': 'VARCHAR',
                'reason': 'VARCHAR'
              }},
              header := false,
              auto_detect := false,
              delim := ',',
              quote := '\"',
              escape := '\"',
              strict_mode := false
            )
            """,
            [ingest_id, tmp_csv.as_posix()],
        )
    finally:
        con.close()
        if tmp_csv is not None:
            tmp_csv.unlink(missing_ok=True)


def _grid_to_csv_bytes(grid: list[list[Any]], header_row: int) -> bytes:
    import io

    if header_row >= len(grid):
        return b""
    rows = [_row_cells(r) for r in grid]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(rows[header_row])
    for _row_id, status, _reason, cells in _grid_fates(grid, header_row):
        if status == "accepted" and cells is not None:
            w.writerow(cells)
    return buf.getvalue().encode("utf-8")


def ingest_batch(
    files: Sequence[tuple[str, bytes | Path]],
    *,
    path: Path | None = None,
    space_id: str | None = None,
    database_url: str | None = None,
    tenant_id: str | None = None,
) -> TriageReceipt:
    """Classify every file/sheet; ingest clean/dirty tabular; blob unstructured.

    Accepts ``(filename, Path)`` on disk (streaming, zero whole-file memory) or
    ``(filename, bytes)`` for in-memory callers.

    Never hard-fails the whole batch — each file gets a named reason, except
    ``IngestWaitTimeout`` which propagates so HTTP callers retry on 409.
    UNSTRUCTURED with ``space_id`` + Postgres writes space-scoped chunks (RAG-01);
    without either, ``document_index`` stays ``pending`` — never a silent table.
    """
    ingest_id = str(uuid.uuid4())
    db_path = ensure_demo_warehouse(path or warehouse_path())
    blob_root = db_path.parent
    results: list[FileTriageResult] = []
    per_class: dict[str, int] = {}
    ingested_count = 0
    need_attention = 0
    log_spans: list[_LogSpan] = []
    conninfo = database_url if database_url is not None else os.environ.get("DATABASE_URL")
    tid = tenant_id or os.environ.get(
        "DMS_TENANT_ID", "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    )

    with tempfile.TemporaryDirectory(prefix="dms-batch-") as scratch_str:
        scratch = Path(scratch_str)
        for file_idx, (filename, payload) in enumerate(files):
            if isinstance(payload, Path):
                src_path = payload
            else:
                ext = Path(filename).suffix.lower()
                safe_ext = ext if ext and len(ext) <= 10 and ext[1:].isalnum() else ".bin"
                src_path = scratch / f"in_{file_idx}{safe_ext}"
                src_path.write_bytes(bytes(payload))

            triages = classify_path(filename=filename, path=src_path)
            # FM-05: a tabular JSON/NDJSON file is converted to a header-first CSV
            # and lands through the normal CSV path (flag off: never reached).
            data_path = src_path
            data_name = filename
            if (
                json_pdf_enabled()
                and is_json_file(filename)
                and triages
                and triages[0].classification
                in (SheetClass.TABULAR_CLEAN, SheetClass.TABULAR_DIRTY)
            ):
                json_csv = scratch / f"json_{file_idx}.csv"
                try:
                    json_to_csv_file(src_path, json_csv)
                    data_path = json_csv
                    data_name = f"{Path(filename).stem}.csv"
                except Exception as exc:  # noqa: BLE001
                    triages[0].classification = SheetClass.UNSTRUCTURED
                    triages[0].reason = f"json_convert_failed:{exc}"[:180]
            is_xlsx = filename.lower().endswith((".xlsx", ".xlsm"))
            wb = None
            wb_fh = None
            if is_xlsx:
                try:
                    from openpyxl import load_workbook

                    wb_fh = src_path.open("rb")
                    wb = load_workbook(wb_fh, read_only=True, data_only=True)
                except Exception:  # noqa: BLE001
                    wb = None
                    if wb_fh is not None:
                        wb_fh.close()
                        wb_fh = None

            try:
                file_digest: str | None = None
                for sheet_idx, tr in enumerate(triages):
                    per_class[tr.classification.value] = (
                        per_class.get(tr.classification.value, 0) + 1
                    )
                    source = _source_label(filename, tr.sheet)

                    if tr.classification == SheetClass.UNSTRUCTURED:
                        if file_digest is None:
                            file_digest = _sha256_file(src_path)
                        blob_key = _blob_put_file(file_digest, src_path, root=blob_root)
                        tr.blob_key = blob_key
                        tr.ingested = False
                        tr.document_index = "pending"
                        if space_id and conninfo:
                            try:
                                indexed = index_unstructured_upload(
                                    filename=filename,
                                    file_path=src_path,
                                    space_id=space_id,
                                    blob_key=blob_key,
                                    database_url=conninfo,
                                    tenant_id=tid,
                                )
                                tr.document_index = indexed["document_index"]
                                tr.chunk_count = int(indexed["chunk_count"])
                                tr.source_id = str(indexed["source_id"])
                            except Exception as exc:  # noqa: BLE001
                                tr.reason = f"{tr.reason}+chunk_index_failed:{exc}"[:180]
                                need_attention += 1
                        else:
                            if not space_id:
                                tr.reason = f"{tr.reason}+awaiting_space_id"
                            elif not conninfo:
                                tr.reason = f"{tr.reason}+awaiting_database_url"
                            need_attention += 1
                        if json_pdf_enabled() and is_document_file(filename):
                            n_rows = 1  # binary document: one row-log entry, no csv sniff
                        else:
                            n_rows = _count_source_rows(filename, src_path, tr.sheet, wb=wb)
                        for s_start, s_end, s_src, s_st, s_rsn in _refused_spans(
                            n_rows, source=source, status="dropped", reason=tr.reason
                        ):
                            _append_span(log_spans, s_start, s_end, s_src, s_st, s_rsn)
                        results.append(tr)
                        continue

                    if tr.classification == SheetClass.HEADERLESS:
                        tr.ingested = False
                        need_attention += 1
                        n_rows = _count_source_rows(filename, src_path, tr.sheet, wb=wb)
                        for s_start, s_end, s_src, s_st, s_rsn in _refused_spans(
                            n_rows, source=source, status="failed", reason=tr.reason
                        ):
                            _append_span(log_spans, s_start, s_end, s_src, s_st, s_rsn)
                        results.append(tr)
                        continue

                    file_spans: list[_LogSpan] = []
                    trimmed_csv: Path | None = None
                    whole_csv_mode = False
                    try:
                        if is_xlsx:
                            ws = None
                            if wb is not None:
                                for s_name in wb.sheetnames:
                                    if tr.sheet is None or s_name == tr.sheet:
                                        ws = wb[s_name]
                                        break
                            if ws is None or tr.header_row is None:
                                tr.ingested = False
                                tr.reason = tr.reason + "+no_extractable_grid"
                                need_attention += 1
                                n_rows = (
                                    sum(1 for _ in ws.iter_rows(values_only=True))
                                    if ws is not None
                                    else 0
                                )
                                for s_start, s_end, s_src, s_st, s_rsn in _refused_spans(
                                    n_rows, source=source, status="failed", reason=tr.reason
                                ):
                                    _append_span(log_spans, s_start, s_end, s_src, s_st, s_rsn)
                                results.append(tr)
                                continue

                            trimmed_csv = scratch / f"trim_{file_idx}_{sheet_idx}.csv"
                            file_spans = _stream_trim_to_csv(
                                ws.iter_rows(values_only=True),
                                tr.header_row,
                                trimmed_csv,
                                source=source,
                            )
                            sheet = tr.sheet or "sheet"
                            stem = f"{Path(filename).stem}_{sheet}"
                            receipt = ingest_csv_bytes(
                                filename=f"{stem}.csv",
                                file_path=_maybe_silver_clean(
                                    trimmed_csv, scratch, f"x{file_idx}_{sheet_idx}", tr
                                ),
                                path=db_path,
                                claim_name=bronze_table_for_sheet(filename, sheet).split(".", 1)[
                                    -1
                                ],
                                owner=f"{filename}#{sheet}",
                                space_id=space_id,
                            )
                        elif _trim_before_land(tr.classification, tr.header_row):
                            trimmed_csv = scratch / f"trim_{file_idx}_{sheet_idx}.csv"
                            with data_path.open(
                                "r", encoding="utf-8-sig", errors="replace", newline=""
                            ) as reader_fh:
                                file_spans = _stream_trim_to_csv(
                                    csv.reader(reader_fh),
                                    tr.header_row or 0,
                                    trimmed_csv,
                                    source=source,
                                )
                            receipt = ingest_csv_bytes(
                                filename=data_name,
                                file_path=_maybe_silver_clean(
                                    trimmed_csv, scratch, f"t{file_idx}_{sheet_idx}", tr
                                ),
                                path=db_path,
                                space_id=space_id,
                            )
                        else:
                            whole_csv_mode = True
                            receipt = ingest_csv_bytes(
                                filename=data_name,
                                file_path=_maybe_silver_clean(
                                    data_path, scratch, f"w{file_idx}_{sheet_idx}", tr
                                ),
                                path=db_path,
                                space_id=space_id,
                            )

                        if receipt.quarantined and not receipt.table:
                            tr.ingested = False
                            tr.reason = (
                                receipt.reasons[0]["reason"]
                                if receipt.reasons
                                else "ingest_failed"
                            )
                            need_attention += 1
                            if whole_csv_mode:
                                total_rows = _count_csv_rows(data_path)
                                file_spans = (
                                    [(2, total_rows, source, "failed", tr.reason)]
                                    if total_rows >= 2
                                    else [(1, 1, source, "failed", tr.reason)]
                                )
                            else:
                                file_spans = _fail_accepted_spans(
                                    file_spans, source=source, reason=tr.reason
                                )
                        else:
                            tr.ingested = True
                            tr.table = receipt.table
                            ingested_count += 1
                            if whole_csv_mode and receipt.ingested > 0:
                                personal_hdr = any(
                                    r.get("reason") == "csv_header_personal"
                                    for r in (receipt.reasons or ())
                                )
                                first_data_row = 1 if personal_hdr else 2
                                file_spans = [
                                    (
                                        first_data_row,
                                        first_data_row + receipt.ingested - 1,
                                        source,
                                        "accepted",
                                        "landed",
                                    )
                                ]
                            for note in receipt.reasons or ():
                                text = str(note.get("reason") or "")
                                if text.startswith("name ") and text.endswith(
                                    COLLISION_NOTE_SUFFIX
                                ):
                                    tr.reason = f"{tr.reason}+{text}"
                            if tr.classification in (
                                SheetClass.TABULAR_DIRTY,
                                SheetClass.MULTI_TABLE,
                            ):
                                need_attention += 1
                    except IngestWaitTimeout:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        tr.ingested = False
                        tr.reason = f"ingest_error:{exc}"[:180]
                        need_attention += 1
                        if whole_csv_mode:
                            total_rows = _count_csv_rows(src_path)
                            file_spans = (
                                [(2, total_rows, source, "failed", tr.reason)]
                                if total_rows >= 2
                                else [(1, 1, source, "failed", tr.reason)]
                            )
                        else:
                            file_spans = _fail_accepted_spans(
                                file_spans, source=source, reason=tr.reason
                            )
                    finally:
                        if trimmed_csv is not None:
                            trimmed_csv.unlink(missing_ok=True)

                    for s_start, s_end, s_src, s_st, s_rsn in file_spans:
                        _append_span(log_spans, s_start, s_end, s_src, s_st, s_rsn)
                    results.append(tr)
            finally:
                if wb is not None:
                    wb.close()
                if wb_fh is not None:
                    wb_fh.close()

    # Row fates are known before serving sync. Write them first so a sync
    # failure cannot skip the audit of what landed.
    _write_land_row_log(db_path, ingest_id, log_spans)

    logical_tables: list[dict[str, Any]] = []
    if ingested_count:
        shape_hashes: dict[str, str] = {}
        for tr in results:
            if tr.ingested and tr.table and tr.shape_fingerprint is not None:
                fp = tr.shape_fingerprint
                shape_hashes[tr.table] = (
                    f"{fp.col_count}:{fp.header_text_hash}:{fp.type_signature}"
                )
        try:
            member_to_group, logical_tables = refresh_upload_groups(
                path=db_path,
                space_id=space_id,
                shape_hashes=shape_hashes,
            )
            for tr in results:
                if tr.ingested and tr.table and tr.table in member_to_group:
                    tr.logical_table = member_to_group[tr.table]
                    tr.table = member_to_group[tr.table]
        except Exception as exc:  # noqa: BLE001
            logger.warning("upload group build skipped: %s", exc)

    # The sync outcome rides out on the receipt, not only in a log line. A
    # customer reads the receipt; nobody reads the warning (R-0011).
    sync_state = "not_attempted"
    sync_detail = ""
    if ingested_count:
        sync_state, sync_detail = sync_receipt_state(maybe_sync_bronze_to_serving(db_path))

    return TriageReceipt(
        files_seen=len(files),
        ingested=ingested_count,
        need_attention=need_attention,
        per_class=per_class,
        files=results,
        ingest_id=ingest_id,
        serving_sync=sync_state,
        serving_sync_detail=sync_detail,
        logical_tables=logical_tables,
    )
