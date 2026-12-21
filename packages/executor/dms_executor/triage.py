"""Sheet triage classifier — header scoring, blank-band, type consistency.

Operates on in-memory grids (list[list[str|None]]). Excel bytes are read via
openpyxl load_workbook(read_only=True) — never create a Workbook, never call
save, never use pandas Excel export writers.

Swap scenario: openpyxl → LibreOffice headless CSV export if binary quirks dominate.
"""

from __future__ import annotations

import csv
import hashlib
import io
import itertools
import json
import os
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

from dms_core.triage import FileTriageResult, ShapeFingerprint, SheetClass

from dms_executor.silver_cleaner import is_dynamo_typed

_NUM_RE = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})*|\d+)(?:\.\d+)?%?$")
_THOUSANDS_RE = re.compile(r"^\d{1,3}(,\d{3})+(\.\d+)?$")


def _is_blank(cell: Any) -> bool:
    if cell is None:
        return True
    if isinstance(cell, str) and not cell.strip():
        return True
    return False


def _cell_str(cell: Any) -> str:
    if cell is None:
        return ""
    return str(cell).strip()


def _is_numericish(text: str) -> bool:
    if not text:
        return False
    t = text.replace(" ", "")
    return bool(_NUM_RE.match(t))


def _row_nonblank(row: list[Any]) -> list[str]:
    return [_cell_str(c) for c in row if not _is_blank(c)]


def _row_text_ratio(row: list[Any]) -> tuple[float, int, int]:
    cells = _row_nonblank(row)
    if not cells:
        return 0.0, 0, 0
    text_n = sum(1 for c in cells if not _is_numericish(c))
    num_n = len(cells) - text_n
    return text_n / len(cells), text_n, num_n


def _row_uniqueness(row: list[Any]) -> float:
    cells = _row_nonblank(row)
    if not cells:
        return 0.0
    return len(set(cells)) / len(cells)


def score_header_row(grid: list[list[Any]], max_scan: int = 30) -> list[tuple[int, float]]:
    """Return (row_index, score) candidates — higher is more header-like."""
    scores: list[tuple[int, float]] = []
    limit = min(len(grid), max_scan)
    for i in range(limit):
        row = grid[i]
        cells = _row_nonblank(row)
        if len(cells) < 2:
            continue
        text_ratio, text_n, _num_n = _row_text_ratio(row)
        uniq = _row_uniqueness(row)
        # Prefer earlier rows slightly; headers are usually near the top
        position_bonus = max(0.0, 1.0 - (i / max(limit, 1))) * 0.15
        # Header: mostly text labels, high uniqueness
        score = (text_ratio * 0.55) + (uniq * 0.30) + position_bonus
        if text_n >= 2 and text_ratio >= 0.5:
            scores.append((i, score))
    scores.sort(key=lambda x: x[1], reverse=True)
    return scores


def _blank_band_regions(grid: list[list[Any]]) -> list[tuple[int, int]]:
    """Return contiguous non-blank row ranges (start, end exclusive)."""
    regions: list[tuple[int, int]] = []
    start: int | None = None
    for i, row in enumerate(grid):
        blank = all(_is_blank(c) for c in row)
        if not blank and start is None:
            start = i
        elif blank and start is not None:
            regions.append((start, i))
            start = None
    if start is not None:
        regions.append((start, len(grid)))
    return regions


def _type_signature_for_column(values: list[str]) -> str:
    kinds: Counter[str] = Counter()
    for v in values:
        if not v:
            kinds["null"] += 1
        elif _THOUSANDS_RE.match(v.replace(" ", "")) or _is_numericish(v):
            kinds["num"] += 1
        else:
            kinds["text"] += 1
    if not kinds:
        return "empty"
    # dominant non-null
    non_null = {k: n for k, n in kinds.items() if k != "null"}
    if not non_null:
        return "null"
    return max(non_null, key=non_null.get)  # type: ignore[arg-type]


def _column_type_consistency(grid: list[list[Any]], header_idx: int) -> tuple[float, bool]:
    """Return (consistency 0-1, has_thousands_text_numbers)."""
    if header_idx >= len(grid) - 1:
        return 1.0, False
    data = grid[header_idx + 1 :]
    # trim trailing note-like rows (mostly long text, few cols)
    width = max((len(r) for r in grid[header_idx : header_idx + 1]), default=0)
    cols = max(width, max((len(r) for r in data), default=0))
    if cols == 0:
        return 1.0, False
    consistencies: list[float] = []
    has_thousands = False
    for c in range(cols):
        vals = [
            _cell_str(r[c]) if c < len(r) else ""
            for r in data
            if not all(_is_blank(x) for x in r)
        ]
        nonempty = [v for v in vals if v]
        if not nonempty:
            continue
        for v in nonempty:
            if _THOUSANDS_RE.match(v.replace(" ", "")):
                has_thousands = True
        sigs = [_type_signature_for_column([v]) for v in nonempty]
        if not sigs:
            continue
        dominant = Counter(sigs).most_common(1)[0][1]
        consistencies.append(dominant / len(sigs))
    if not consistencies:
        return 1.0, has_thousands
    # Use the worst column — one dirty column makes the sheet dirty
    return min(consistencies), has_thousands


def _looks_unstructured(grid: list[list[Any]]) -> bool:
    if not grid:
        return True
    nonempty_rows = [r for r in grid if _row_nonblank(r)]
    if not nonempty_rows:
        return True
    widths = [len(_row_nonblank(r)) for r in nonempty_rows]
    avg_w = sum(widths) / len(widths)
    cells = sum(widths)
    # Tiny note / single token sheet
    if cells <= 2 and avg_w <= 1.0:
        return True
    long_text = 0
    for r in nonempty_rows:
        for c in _row_nonblank(r):
            if len(c) > 40 and not _is_numericish(c):
                long_text += 1
    if avg_w <= 1.5 and long_text >= max(2, len(nonempty_rows) // 2):
        return True
    if cells <= 3 and len(nonempty_rows) >= 3 and long_text >= 2:
        return True
    return False


def _has_trailing_notes(grid: list[list[Any]], header_idx: int) -> bool:
    if header_idx >= len(grid) - 2:
        return False
    # After a solid block, a short wide-gap then a sparse text row
    data = grid[header_idx + 1 :]
    if len(data) < 3:
        return False
    # Find last dense row vs sparse
    dense = 0
    for r in data:
        if len(_row_nonblank(r)) >= 2:
            dense += 1
        else:
            # single cell long text after dense rows
            cells = _row_nonblank(r)
            if dense >= 2 and cells and len(cells[0]) > 20:
                return True
    return False


def _merged_header_heuristic(grid: list[list[Any]], header_idx: int) -> bool:
    """Title/merged row above header: a single-cell title within 3 rows above."""
    if header_idx <= 0:
        return False
    hdr = _row_nonblank(grid[header_idx])
    if len(hdr) < 2:
        return False
    for back in range(1, min(4, header_idx + 1)):
        above = _row_nonblank(grid[header_idx - back])
        if len(above) == 1 and len(above[0]) > 3:
            return True
    return False


def shape_fingerprint(grid: list[list[Any]], header_idx: int | None) -> ShapeFingerprint:
    if header_idx is None or header_idx >= len(grid):
        col_count = max((len(r) for r in grid), default=0)
        header_text = ""
        type_sig = "unknown"
    else:
        header = [_cell_str(c) for c in grid[header_idx]]
        while header and header[-1] == "":
            header.pop()
        col_count = len(header)
        header_text = "|".join(header).lower()
        consistency, _ = _column_type_consistency(grid, header_idx)
        # per-col signature string
        data = grid[header_idx + 1 :]
        sigs = []
        for c in range(col_count):
            vals = [
                _cell_str(r[c]) if c < len(r) else ""
                for r in data
                if not all(_is_blank(x) for x in r)
            ]
            sigs.append(_type_signature_for_column(vals))
        type_sig = ",".join(sigs) if sigs else f"consistency:{consistency:.2f}"
    h = hashlib.sha256(header_text.encode("utf-8")).hexdigest()[:16]
    return ShapeFingerprint(col_count=col_count, header_text_hash=h, type_signature=type_sig)


_FIXES = {
    "TABULAR_CLEAN": "Ready for bronze ingest as-is.",
    "TABULAR_DIRTY": (
        "Normalize types (strip thousands separators), drop trailing notes, then re-ingest."
    ),
    "MULTI_TABLE": "Split the sheet into one table per blank-band region before ingest.",
    "HEADERLESS": "Add a header row with column names, or map columns in Repair Desk.",
    "UNSTRUCTURED": "Routes to blob tier + document index — will not become a table.",
}


def classify_grid(
    grid: list[list[Any]],
    *,
    file: str = "sheet",
    sheet: str | None = None,
) -> FileTriageResult:
    if not grid or all(all(_is_blank(c) for c in r) for r in grid):
        return FileTriageResult(
            file=file,
            sheet=sheet,
            classification=SheetClass.UNSTRUCTURED,
            reason="empty_or_blank_sheet",
            fix=_FIXES["UNSTRUCTURED"],
            confidence=1.0,
            shape_fingerprint=shape_fingerprint(grid, None),
        )

    if _looks_unstructured(grid):
        return FileTriageResult(
            file=file,
            sheet=sheet,
            classification=SheetClass.UNSTRUCTURED,
            reason="prose_or_notes_not_tabular",
            fix=_FIXES["UNSTRUCTURED"],
            confidence=0.9,
            shape_fingerprint=shape_fingerprint(grid, None),
        )

    regions = _blank_band_regions(grid)
    # MULTI_TABLE: two+ substantial regions
    substantial = [r for r in regions if (r[1] - r[0]) >= 2]
    if len(substantial) >= 2:
        # confirm each region has header-like first row
        multi_ok = True
        for start, end in substantial[:3]:
            sub = grid[start:end]
            if not score_header_row(sub, max_scan=min(5, len(sub))):
                # still multi if blank band separates dense blocks
                if len(_row_nonblank(sub[0])) < 2 and len(sub) > 2:
                    multi_ok = True
        if multi_ok and len(substantial) >= 2:
            hdr_scores = score_header_row(grid)
            header_idx = hdr_scores[0][0] if hdr_scores else substantial[0][0]
            return FileTriageResult(
                file=file,
                sheet=sheet,
                classification=SheetClass.MULTI_TABLE,
                reason=f"blank_band_regions:{len(substantial)}",
                fix=_FIXES["MULTI_TABLE"],
                confidence=0.85,
                header_row=header_idx,
                shape_fingerprint=shape_fingerprint(grid, header_idx),
            )

    hdr_scores = score_header_row(grid)
    if not hdr_scores:
        # numeric/text grid without labels
        return FileTriageResult(
            file=file,
            sheet=sheet,
            classification=SheetClass.HEADERLESS,
            reason="no_header_row_scored",
            fix=_FIXES["HEADERLESS"],
            confidence=0.8,
            shape_fingerprint=shape_fingerprint(grid, None),
        )

    header_idx, hdr_score = hdr_scores[0]
    consistency, has_thousands = _column_type_consistency(grid, header_idx)
    trailing = _has_trailing_notes(grid, header_idx)
    merged = _merged_header_heuristic(grid, header_idx)
    title_above = merged

    dirty_reasons: list[str] = []
    if has_thousands:
        dirty_reasons.append("numbers_as_text_thousands_separators")
    if trailing:
        dirty_reasons.append("trailing_notes_rows")
    if title_above:
        dirty_reasons.append("title_or_merged_row_above_header")
    if consistency < 0.9:
        dirty_reasons.append("column_type_inconsistency")

    fp = shape_fingerprint(grid, header_idx)
    if dirty_reasons:
        return FileTriageResult(
            file=file,
            sheet=sheet,
            classification=SheetClass.TABULAR_DIRTY,
            reason="+".join(dirty_reasons),
            fix=_FIXES["TABULAR_DIRTY"],
            confidence=min(0.95, 0.55 + hdr_score * 0.3),
            header_row=header_idx,
            shape_fingerprint=fp,
        )

    return FileTriageResult(
        file=file,
        sheet=sheet,
        classification=SheetClass.TABULAR_CLEAN,
        reason="header_and_types_ok",
        fix=_FIXES["TABULAR_CLEAN"],
        confidence=min(0.99, 0.7 + hdr_score * 0.25),
        header_row=header_idx,
        shape_fingerprint=fp,
    )


def parse_csv_grid(data: bytes, *, encoding: str = "utf-8") -> list[list[Any]]:
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    text = data.decode(encoding, errors="replace")
    reader = csv.reader(io.StringIO(text))
    return [list(row) for row in reader]


def parse_xlsx_grids(data: bytes) -> list[tuple[str, list[list[Any]]]]:
    """Read-only openpyxl — never creates/saves a workbook."""
    from openpyxl import load_workbook

    bio = io.BytesIO(data)
    wb = load_workbook(bio, read_only=True, data_only=True)
    out: list[tuple[str, list[list[Any]]]] = []
    try:
        for name in wb.sheetnames:
            ws = wb[name]
            grid: list[list[Any]] = []
            for row in ws.iter_rows(values_only=True):
                grid.append(list(row))
            out.append((name, grid))
    finally:
        wb.close()
    return out


def classify_bytes(
    *,
    filename: str,
    data: bytes,
) -> list[FileTriageResult]:
    lower = filename.lower()
    if json_pdf_enabled() and (is_document_file(filename) or is_json_file(filename)):
        if is_document_file(filename):
            return classify_document_path(filename)
        import tempfile

        with tempfile.TemporaryDirectory(prefix="dms-triage-") as td:
            tmp = Path(td) / "in.json"
            tmp.write_bytes(data)
            return classify_json_path(filename, tmp)
    if lower.endswith(".csv") or lower.endswith(".tsv"):
        grid = parse_csv_grid(data)
        return [classify_grid(grid, file=filename, sheet=None)]
    if lower.endswith((".xlsx", ".xlsm")):
        try:
            sheets = parse_xlsx_grids(data)
        except Exception as exc:  # noqa: BLE001
            return [
                FileTriageResult(
                    file=filename,
                    sheet=None,
                    classification=SheetClass.UNSTRUCTURED,
                    reason=f"xlsx_read_error:{exc}"[:180],
                    fix="Re-export sheet as CSV or fix the workbook, then re-ingest.",
                    confidence=0.5,
                )
            ]
        if not sheets:
            return [
                FileTriageResult(
                    file=filename,
                    sheet=None,
                    classification=SheetClass.UNSTRUCTURED,
                    reason="xlsx_no_sheets",
                    fix=_FIXES["UNSTRUCTURED"],
                    confidence=1.0,
                )
            ]
        return [classify_grid(g, file=filename, sheet=name) for name, g in sheets]
    if lower.endswith(".xls"):
        return [
            FileTriageResult(
                file=filename,
                sheet=None,
                classification=SheetClass.UNSTRUCTURED,
                reason="xls_legacy_unsupported",
                fix="Save as .xlsx or CSV, then re-ingest.",
                confidence=1.0,
            )
        ]
    # plaintext / unknown
    try:
        text = data.decode("utf-8", errors="replace")
        if "\t" in text or "," in text.splitlines()[0] if text.splitlines() else False:
            grid = parse_csv_grid(data)
            return [classify_grid(grid, file=filename)]
        if json_pdf_enabled() and lower.endswith((".txt", ".md")):
            return classify_document_path(filename)
        lines = [[ln] for ln in text.splitlines()]
        return [classify_grid(lines, file=filename)]
    except Exception:  # noqa: BLE001
        return [
            FileTriageResult(
                file=filename,
                sheet=None,
                classification=SheetClass.UNSTRUCTURED,
                reason="unreadable_bytes",
                fix=_FIXES["UNSTRUCTURED"],
                confidence=0.7,
            )
        ]


_STREAM_HEAD_ROWS = 512
_CSV_FULL_SCAN_BYTES = 2 * 1024 * 1024
_CSV_SAMPLE_HEAD_ROWS = 4096
_CSV_SAMPLE_TAIL_BYTES = 64 * 1024


def classify_row_stream(
    rows: Iterable[Sequence[Any]],
    *,
    file: str = "sheet",
    sheet: str | None = None,
) -> FileTriageResult:
    """Classify a row stream in O(columns) memory without materialising the grid."""
    it = iter(rows)
    head = [list(r) for r in itertools.islice(it, _STREAM_HEAD_ROWS)]
    if len(head) < _STREAM_HEAD_ROWS:
        return classify_grid(head, file=file, sheet=sheet)

    hdr_scores = score_header_row(head)
    header_idx: int | None = hdr_scores[0][0] if hdr_scores else None
    header_cells: list[str] = []
    if header_idx is not None:
        header_cells = [_cell_str(c) for c in head[header_idx]]
        while header_cells and header_cells[-1] == "":
            header_cells.pop()
    hdr_col_count = len(header_cells)

    max_row_len = 0
    nonempty_rows_n = 0
    widths_sum = 0
    long_text = 0

    region_start: int | None = None
    region_first_row: list[Any] | None = None
    substantial_count = 0
    first_substantial_start: int | None = None
    first_substantial_row: list[Any] | None = None

    num_n: list[int] = [0] * hdr_col_count
    text_n: list[int] = [0] * hdr_col_count
    null_n: list[int] = [0] * hdr_col_count
    first_kind: list[str | None] = [None] * hdr_col_count
    has_thousands = False
    dense = 0
    trailing_cand = False
    data_rows = 0
    total_rows = 0

    for idx, r in enumerate(itertools.chain(head, it)):
        total_rows = idx + 1
        r_len = len(r)
        if r_len > max_row_len:
            max_row_len = r_len
        nb = _row_nonblank(r)  # type: ignore[arg-type]
        blank = not nb

        if not blank and region_start is None:
            region_start = idx
            if first_substantial_start is None:
                region_first_row = list(r)
        elif blank and region_start is not None:
            if idx - region_start >= 2:
                substantial_count += 1
                if first_substantial_start is None:
                    first_substantial_start = region_start
                    first_substantial_row = region_first_row
            region_start = None
            region_first_row = None

        if not blank:
            nonempty_rows_n += 1
            widths_sum += len(nb)
            for c in nb:
                if len(c) > 40 and not _is_numericish(c):
                    long_text += 1

        if header_idx is not None and idx > header_idx:
            data_rows += 1
            if not blank:
                if len(nb) >= 2:
                    dense += 1
                elif dense >= 2 and len(nb[0]) > 20:
                    trailing_cand = True
                need = max(hdr_col_count, r_len)
                if need > len(num_n):
                    grow = need - len(num_n)
                    num_n.extend([0] * grow)
                    text_n.extend([0] * grow)
                    null_n.extend([0] * grow)
                    first_kind.extend([None] * grow)
                for col_i in range(need):
                    v = _cell_str(r[col_i]) if col_i < r_len else ""
                    if not v:
                        null_n[col_i] += 1
                    else:
                        if _THOUSANDS_RE.match(v.replace(" ", "")):
                            has_thousands = True
                            kind = "num"
                        elif _is_numericish(v):
                            kind = "num"
                        else:
                            kind = "text"
                        if kind == "num":
                            num_n[col_i] += 1
                        else:
                            text_n[col_i] += 1
                        if first_kind[col_i] is None:
                            first_kind[col_i] = kind

    if region_start is not None and total_rows - region_start >= 2:
        substantial_count += 1
        if first_substantial_start is None:
            first_substantial_start = region_start
            first_substantial_row = region_first_row

    empty_hash = hashlib.sha256(b"").hexdigest()[:16]
    if nonempty_rows_n == 0:
        return FileTriageResult(
            file=file,
            sheet=sheet,
            classification=SheetClass.UNSTRUCTURED,
            reason="empty_or_blank_sheet",
            fix=_FIXES["UNSTRUCTURED"],
            confidence=1.0,
            shape_fingerprint=ShapeFingerprint(
                col_count=max_row_len, header_text_hash=empty_hash, type_signature="unknown"
            ),
        )

    avg_w = widths_sum / nonempty_rows_n
    is_unstructured = (
        (widths_sum <= 2 and avg_w <= 1.0)
        or (avg_w <= 1.5 and long_text >= max(2, nonempty_rows_n // 2))
        or (widths_sum <= 3 and nonempty_rows_n >= 3 and long_text >= 2)
    )
    if is_unstructured:
        return FileTriageResult(
            file=file,
            sheet=sheet,
            classification=SheetClass.UNSTRUCTURED,
            reason="prose_or_notes_not_tabular",
            fix=_FIXES["UNSTRUCTURED"],
            confidence=0.9,
            shape_fingerprint=ShapeFingerprint(
                col_count=max_row_len, header_text_hash=empty_hash, type_signature="unknown"
            ),
        )

    def _build_fp(hdr_cells: list[str], consistency_val: float) -> ShapeFingerprint:
        c_count = len(hdr_cells)
        h_text = "|".join(hdr_cells).lower()
        h_digest = hashlib.sha256(h_text.encode("utf-8")).hexdigest()[:16]
        sigs: list[str] = []
        for col_i in range(c_count):
            nn = num_n[col_i] if col_i < len(num_n) else 0
            tn = text_n[col_i] if col_i < len(text_n) else 0
            zn = null_n[col_i] if col_i < len(null_n) else 0
            if nn + tn + zn == 0:
                sigs.append("empty")
            elif nn + tn == 0:
                sigs.append("null")
            elif nn > tn:
                sigs.append("num")
            elif tn > nn:
                sigs.append("text")
            else:
                sigs.append(first_kind[col_i] or "text")
        t_sig = ",".join(sigs) if sigs else f"consistency:{consistency_val:.2f}"
        return ShapeFingerprint(col_count=c_count, header_text_hash=h_digest, type_signature=t_sig)

    consistencies = [
        max(nn, tn) / (nn + tn)
        for nn, tn in zip(num_n, text_n, strict=True)
        if (nn + tn) > 0
    ]
    consistency = min(consistencies) if consistencies else 1.0

    if substantial_count >= 2:
        eff_hdr = header_idx if header_idx is not None else (first_substantial_start or 0)
        if header_idx is not None:
            eff_cells = header_cells
        else:
            eff_cells = [_cell_str(c) for c in (first_substantial_row or [])]
            while eff_cells and eff_cells[-1] == "":
                eff_cells.pop()
        return FileTriageResult(
            file=file,
            sheet=sheet,
            classification=SheetClass.MULTI_TABLE,
            reason=f"blank_band_regions:{substantial_count}",
            fix=_FIXES["MULTI_TABLE"],
            confidence=0.85,
            header_row=eff_hdr,
            shape_fingerprint=_build_fp(eff_cells, consistency if header_idx is not None else 1.0),
        )

    if header_idx is None:
        return FileTriageResult(
            file=file,
            sheet=sheet,
            classification=SheetClass.HEADERLESS,
            reason="no_header_row_scored",
            fix=_FIXES["HEADERLESS"],
            confidence=0.8,
            shape_fingerprint=ShapeFingerprint(
                col_count=max_row_len, header_text_hash=empty_hash, type_signature="unknown"
            ),
        )

    hdr_score = hdr_scores[0][1]
    trailing = trailing_cand and data_rows >= 3 and header_idx < total_rows - 2
    merged = _merged_header_heuristic(head, header_idx)
    fp = _build_fp(header_cells, consistency)

    dirty_reasons: list[str] = []
    if has_thousands:
        dirty_reasons.append("numbers_as_text_thousands_separators")
    if trailing:
        dirty_reasons.append("trailing_notes_rows")
    if merged:
        dirty_reasons.append("title_or_merged_row_above_header")
    if consistency < 0.9:
        dirty_reasons.append("column_type_inconsistency")

    if dirty_reasons:
        return FileTriageResult(
            file=file,
            sheet=sheet,
            classification=SheetClass.TABULAR_DIRTY,
            reason="+".join(dirty_reasons),
            fix=_FIXES["TABULAR_DIRTY"],
            confidence=min(0.95, 0.55 + hdr_score * 0.3),
            header_row=header_idx,
            shape_fingerprint=fp,
        )

    return FileTriageResult(
        file=file,
        sheet=sheet,
        classification=SheetClass.TABULAR_CLEAN,
        reason="header_and_types_ok",
        fix=_FIXES["TABULAR_CLEAN"],
        confidence=min(0.99, 0.7 + hdr_score * 0.25),
        header_row=header_idx,
        shape_fingerprint=fp,
    )


def _iter_csv_triage_rows(path: Path) -> Iterator[list[str]]:
    size = path.stat().st_size
    if size <= _CSV_FULL_SCAN_BYTES:
        with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
            yield from csv.reader(handle)
        return

    seen = 0
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        for row in csv.reader(handle):
            yield row
            seen += 1
            if seen >= _CSV_SAMPLE_HEAD_ROWS:
                break

    if seen < _CSV_SAMPLE_HEAD_ROWS:
        return

    with path.open("rb") as raw_handle:
        raw_handle.seek(max(0, size - _CSV_SAMPLE_TAIL_BYTES))
        tail_bytes = raw_handle.read()
    nl = tail_bytes.find(b"\n")
    if nl == -1 or nl + 1 >= len(tail_bytes):
        return
    tail_text = tail_bytes[nl + 1 :].decode("utf-8", errors="replace")
    try:
        for row in csv.reader(io.StringIO(tail_text)):
            yield row
    except csv.Error:
        return


# ---------------------------------------------------------------------------
# JSON / documents (FM-05, FM-06). Default off: DMS_INGEST_JSON_PDF=1 turns on
# JSON/NDJSON tabular loading and clean document routing for PDF / image files.

_JSON_EXTS = (".json", ".ndjson", ".jsonl")
_DOC_EXTS = (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp")
_JSON_MAX_BYTES = 256 * 1024 * 1024


def json_pdf_enabled() -> bool:
    return os.environ.get("DMS_INGEST_JSON_PDF", "").strip().lower() in ("1", "true", "yes", "on")


def is_json_file(filename: str) -> bool:
    return filename.lower().endswith(_JSON_EXTS)


def is_document_file(filename: str) -> bool:
    return filename.lower().endswith(_DOC_EXTS)


def _flatten_record(rec: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in rec.items():
        name = f"{prefix}{key}"
        if isinstance(val, dict) and val and not is_dynamo_typed(val):
            out.update(_flatten_record(val, f"{name}."))
        elif isinstance(val, (dict, list)):
            # Typed attributes and arrays stay as JSON text; the silver cleaner
            # (DMS_AUTO_SILVER_CLEAN) decides whether to unwrap them.
            out[name] = json.dumps(val, sort_keys=True, ensure_ascii=False)
        else:
            out[name] = val
    return out


def _records_from_json_value(doc: Any) -> list[dict[str, Any]]:
    if isinstance(doc, list):
        return [r for r in doc if isinstance(r, dict)]
    if isinstance(doc, dict):
        best: list[dict[str, Any]] = []
        for val in doc.values():
            if isinstance(val, list):
                recs = [r for r in val if isinstance(r, dict)]
                if len(recs) > len(best):
                    best = recs
        return best or [doc]
    return []


def load_json_records(path: Path) -> list[dict[str, Any]]:
    """Flat records from a JSON array / wrapper object / NDJSON file.

    DynamoDB export lines (``{"Item": {...}}``) are opened one level. Raises
    ``ValueError`` when nothing tabular is found.
    """
    if path.stat().st_size > _JSON_MAX_BYTES:
        raise ValueError("json_too_large")
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    records: list[dict[str, Any]]
    try:
        records = _records_from_json_value(json.loads(text))
    except ValueError:
        records = []
        for ln in text.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
            except ValueError as exc:
                raise ValueError("json_parse_error") from exc
            if isinstance(obj, dict):
                records.append(obj)
    opened: list[dict[str, Any]] = []
    for rec in records:
        if len(rec) == 1 and isinstance(rec.get("Item"), dict):
            rec = rec["Item"]
        opened.append(_flatten_record(rec))
    if not opened:
        raise ValueError("json_no_records")
    return opened


def _json_cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def json_records_to_grid(records: list[dict[str, Any]]) -> list[list[Any]]:
    cols: list[str] = []
    seen: set[str] = set()
    for rec in records:
        for k in rec:
            if k not in seen:
                seen.add(k)
                cols.append(k)
    return [list(cols), *([_json_cell(r.get(c)) for c in cols] for r in records)]


def json_to_csv_file(src: Path, dst: Path) -> int:
    """Write ``src`` JSON/NDJSON as a header-first CSV; returns the data-row count."""
    grid = json_records_to_grid(load_json_records(src))
    with dst.open("w", encoding="utf-8", newline="") as fh:
        csv.writer(fh).writerows(grid)
    return len(grid) - 1


def classify_json_path(filename: str, path: Path) -> list[FileTriageResult]:
    try:
        grid = json_records_to_grid(load_json_records(path))
    except Exception as exc:  # noqa: BLE001
        return [
            FileTriageResult(
                file=filename,
                sheet=None,
                classification=SheetClass.UNSTRUCTURED,
                reason=f"json_not_tabular:{exc}"[:180],
                fix=_FIXES["UNSTRUCTURED"],
                confidence=0.7,
            )
        ]
    res = classify_grid(grid, file=filename, sheet=None)
    if res.classification in (SheetClass.TABULAR_CLEAN, SheetClass.HEADERLESS):
        # A JSON key set is an explicit header row by construction.
        res.classification = SheetClass.TABULAR_CLEAN
        res.reason = "json_records_tabular"
        res.fix = _FIXES["TABULAR_CLEAN"]
        res.header_row = 0
    return [res]


def classify_document_path(filename: str) -> list[FileTriageResult]:
    kind = Path(filename).suffix.lower().lstrip(".") or "document"
    return [
        FileTriageResult(
            file=filename,
            sheet=None,
            classification=SheetClass.UNSTRUCTURED,
            reason=f"document_{kind}_routed_to_chunking",
            fix=_FIXES["UNSTRUCTURED"],
            confidence=1.0,
        )
    ]


def classify_path(*, filename: str, path: Path) -> list[FileTriageResult]:
    """Stream-classify a file on disk without holding the whole file in memory."""
    lower = filename.lower()
    if json_pdf_enabled():
        if is_document_file(filename):
            return classify_document_path(filename)
        if is_json_file(filename):
            return classify_json_path(filename, path)
    if lower.endswith((".csv", ".tsv")):
        try:
            return [classify_row_stream(_iter_csv_triage_rows(path), file=filename, sheet=None)]
        except Exception:  # noqa: BLE001
            return [
                FileTriageResult(
                    file=filename,
                    sheet=None,
                    classification=SheetClass.UNSTRUCTURED,
                    reason="unreadable_bytes",
                    fix=_FIXES["UNSTRUCTURED"],
                    confidence=0.7,
                )
            ]
    if lower.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook

        fh = None
        try:
            fh = path.open("rb")
            wb = load_workbook(fh, read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001
            if fh is not None:
                fh.close()
            return [
                FileTriageResult(
                    file=filename,
                    sheet=None,
                    classification=SheetClass.UNSTRUCTURED,
                    reason=f"xlsx_read_error:{exc}"[:180],
                    fix="Re-export sheet as CSV or fix the workbook, then re-ingest.",
                    confidence=0.5,
                )
            ]
        try:
            names = list(wb.sheetnames)
            if not names:
                return [
                    FileTriageResult(
                        file=filename,
                        sheet=None,
                        classification=SheetClass.UNSTRUCTURED,
                        reason="xlsx_no_sheets",
                        fix=_FIXES["UNSTRUCTURED"],
                        confidence=1.0,
                    )
                ]
            return [
                classify_row_stream(
                    wb[name].iter_rows(values_only=True), file=filename, sheet=name
                )
                for name in names
            ]
        except Exception as exc:  # noqa: BLE001
            return [
                FileTriageResult(
                    file=filename,
                    sheet=None,
                    classification=SheetClass.UNSTRUCTURED,
                    reason=f"xlsx_read_error:{exc}"[:180],
                    fix="Re-export sheet as CSV or fix the workbook, then re-ingest.",
                    confidence=0.5,
                )
            ]
        finally:
            wb.close()
            fh.close()
    if lower.endswith(".xls"):
        return [
            FileTriageResult(
                file=filename,
                sheet=None,
                classification=SheetClass.UNSTRUCTURED,
                reason="xls_legacy_unsupported",
                fix="Save as .xlsx or CSV, then re-ingest.",
                confidence=1.0,
            )
        ]
    try:
        with path.open("rb") as handle:
            prefix = handle.read(_CSV_FULL_SCAN_BYTES)
        text = prefix.decode("utf-8", errors="replace")
        first_line = text.splitlines()[0] if text.splitlines() else ""
        if "\t" in text or "," in first_line:
            return [classify_row_stream(_iter_csv_triage_rows(path), file=filename)]
        if json_pdf_enabled() and lower.endswith((".txt", ".md")):
            return classify_document_path(filename)
        lines = ([ln] for ln in text.splitlines())
        return [classify_row_stream(lines, file=filename)]
    except Exception:  # noqa: BLE001
        return [
            FileTriageResult(
                file=filename,
                sheet=None,
                classification=SheetClass.UNSTRUCTURED,
                reason="unreadable_bytes",
                fix=_FIXES["UNSTRUCTURED"],
                confidence=0.7,
            )
        ]
