"""Land a folder or a zip of spreadsheets into a Parquet lake, file by file.

DMS-INGEST-01. Stage 1 (Land) of the large-data harness. ``batch_ingest`` takes
whole-file bytes and writes one bronze table per sheet. That does not reach a
1,000-file dump or a 10 GB folder. This module does:

* **Raw zone and manifest.** Every input file (zip members included) is
  streamed once through SHA-256 and copied into ``raw/sha256/aa/bb/<sha>``.
  ``manifest.jsonl`` holds one line per input: source path, sha256, bytes, raw
  path, and the first source with the same bytes when it is a duplicate.
* **Sheet triage reuse.** Each sheet is classified with
  ``dms_executor.triage.classify_grid`` on its first ``TRIAGE_HEAD_ROWS`` rows,
  and every row is given its fate by ``batch_ingest.iter_row_fates``, the same
  trim rule bronze ingest uses. UNSTRUCTURED and HEADERLESS never become a table.
* **Same-shape union.** Sheets whose normalised column names are the same set
  land in one logical table, whatever the column order, under
  ``lake/<table>/part-NNNNN.parquet``. Each row carries ``_source_file``,
  ``_sheet`` and ``_source_row``. Data columns are VARCHAR, so nothing is lost
  to a guessed type (``007`` stays ``007``); typing is the Profile stage.
* **Receipts.** One per sheet (or per file, when the file is refused before any
  sheet is read): rows in, rows landed, and rows dropped by named reason. Rows in
  always equals rows landed plus named drops. A duplicate file's rows are
  dropped as ``duplicate_file`` so a total is never doubled.
* **Bounded memory.** Rows are pulled one at a time (openpyxl read-only, csv
  reader) and flushed to Parquet in row groups. A DuckDB connection with
  ``memory_limit``, ``threads``, ``temp_directory`` and
  ``preserve_insertion_order=false`` then re-counts every landed row from the
  Parquet files, per source file and sheet, and the receipt is only
  ``verified`` when that count equals the receipt's own. Peak RSS is recorded
  and checked against ``rss_limit_bytes``; crossing it stops the land with a
  named reason instead of being OOM-killed.

Not here: wiring the lake into serving (the serving connection has external
access off, so a view over Parquet needs its own decision), PDF tables, and
nested archives (named ``nested_archive_not_expanded``).

Swap scenario: pyarrow ParquetWriter -> DuckDB COPY or Polars sink, if a faster
writer is measured. The raw zone is a local directory (ObjectStorePort swap:
MinIO or S3).
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import resource
import shutil
import time
import uuid
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, field
from itertools import chain, islice
from pathlib import Path, PurePosixPath
from typing import IO, Any

from dms_core.triage import SheetClass

from dms_executor.batch_ingest import iter_row_fates
from dms_executor.lake_registry import _MEMORY_LIMIT_RE, lake_memory_limit
from dms_executor.triage import classify_grid

#: Lineage columns every landed row carries. Source names can never take them:
#: a normalised source name never starts with an underscore.
LINEAGE_COLUMNS = ("_source_file", "_sheet", "_source_row")

#: Rows read into memory to triage a sheet. The rest stream past. A sheet no
#: longer than this is triaged exactly as ``classify_bytes`` would.
TRIAGE_HEAD_ROWS = 2000

_TABULAR_EXT = {".xlsx", ".xlsm", ".csv", ".tsv"}
_ZIP_EXT = {".zip"}
_COPY_CHUNK = 1 << 20

DUPLICATE_FILE = "duplicate_file"
CELLS_BEYOND_HEADER = "cells_beyond_header"
HEADER_ROW = "header_row"


class LandAborted(RuntimeError):
    """The land stopped on a limit. The report on disk says which and where."""


@dataclass
class LandLimits:
    """Every knob that bounds a land. Defaults are safe for a shared box."""

    #: DuckDB ``memory_limit`` for the verification pass. Defaults to
    #: ``DMS_LAKE_MEMORY_LIMIT`` (``lake_registry.lake_memory_limit``).
    memory_limit: str = field(default_factory=lake_memory_limit)
    threads: int = 2
    #: DuckDB spill directory. Defaults to ``<out>/.spill``.
    temp_directory: Path | None = None
    #: Rows buffered per table before a Parquet row group is written.
    batch_rows: int = 20_000
    #: Rows buffered across all tables before every buffer is flushed.
    max_buffered_rows: int = 100_000
    #: Rows per Parquet part file before a new part starts.
    rows_per_part: int = 2_000_000
    #: Stop the land (``LandAborted``) when resident memory passes this.
    rss_limit_bytes: int | None = None
    #: Refuse a zip member larger than this (declared or streamed).
    max_member_bytes: int = 4 << 30
    #: Copy every input into the raw zone. Off: hash only, read in place.
    keep_raw: bool = True

    def checked_memory_limit(self) -> str:
        raw = self.memory_limit.strip().replace(" ", "")
        if not _MEMORY_LIMIT_RE.match(raw):
            raise ValueError(f"memory_limit is not a size: {self.memory_limit!r}")
        return raw.upper()


@dataclass
class ManifestEntry:
    source_file: str
    sha256: str
    bytes: int
    raw_path: str | None
    duplicate_of: str | None = None


@dataclass
class Receipt:
    """What happened to every row of one sheet (or one refused file)."""

    source_file: str
    sheet: str | None
    sha256: str | None
    status: str
    classification: str | None = None
    triage_reason: str = ""
    header_row: int | None = None
    table: str | None = None
    rows_in: int = 0
    rows_landed: int = 0
    rows_dropped: dict[str, int] = field(default_factory=dict)
    elapsed_ms: float = 0.0
    #: Rows DuckDB counted in the Parquet for this source file and sheet.
    rows_verified: int | None = None

    @property
    def rows_dropped_total(self) -> int:
        return sum(self.rows_dropped.values())

    @property
    def conserved(self) -> bool:
        return self.rows_in == self.rows_landed + self.rows_dropped_total

    @property
    def verified(self) -> bool:
        return self.rows_verified is not None and self.rows_verified == self.rows_landed

    def drop(self, reason: str, n: int = 1) -> None:
        self.rows_dropped[reason] = self.rows_dropped.get(reason, 0) + n

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["rows_dropped_total"] = self.rows_dropped_total
        out["conserved"] = self.conserved
        out["verified"] = self.verified
        return out


@dataclass
class LandReport:
    land_id: str
    source: str
    out_dir: str
    status: str = "running"
    status_detail: str = ""
    files_seen: int = 0
    duplicate_files: int = 0
    sheets_seen: int = 0
    rows_in: int = 0
    rows_landed: int = 0
    rows_dropped: dict[str, int] = field(default_factory=dict)
    rows_verified: int = 0
    receipts_conserved: int = 0
    receipts_verified: int = 0
    receipts_total: int = 0
    #: Receipts that put rows into a table (and so must be verified).
    receipts_landing: int = 0
    tables: list[dict[str, Any]] = field(default_factory=list)
    duckdb_settings: dict[str, str] = field(default_factory=dict)
    rss_limit_bytes: int | None = None
    peak_rss_bytes: int = 0
    land_s: float = 0.0
    verify_s: float = 0.0
    elapsed_s: float = 0.0

    @property
    def conserved(self) -> bool:
        return self.rows_in == self.rows_landed + sum(self.rows_dropped.values())

    @property
    def ok(self) -> bool:
        return (
            self.status == "landed"
            and self.conserved
            and self.receipts_conserved == self.receipts_total
            and self.receipts_verified == self.receipts_landing
            and self.rows_verified == self.rows_landed
            and (self.rss_limit_bytes is None or self.peak_rss_bytes <= self.rss_limit_bytes)
        )

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["rows_dropped_total"] = sum(self.rows_dropped.values())
        out["conserved"] = self.conserved
        out["rss_within_limit"] = (
            self.rss_limit_bytes is None or self.peak_rss_bytes <= self.rss_limit_bytes
        )
        out["ok"] = self.ok
        return out


# ---------------------------------------------------------------- helpers


def normalise_column(text: str) -> str:
    """Lower snake case. ``Revenue (MYR)`` and ``revenue myr`` are one name."""
    return re.sub(r"[^0-9a-z]+", "_", text.strip().lower()).strip("_")


def column_names(header: list[str]) -> list[str]:
    """Safe, unique column names for a header row (trailing blanks removed).

    A blank header cell is ``col_<n>``, a leading digit gets ``c_``, and a
    repeat gets ``_2``, ``_3``. The result is always a plain identifier, so a
    hostile header cannot become SQL (INGEST-COLNAME-01).
    """
    trimmed = list(header)
    while trimmed and not trimmed[-1]:
        trimmed.pop()
    used: set[str] = set(LINEAGE_COLUMNS)
    names: list[str] = []
    for i, cell in enumerate(trimmed, start=1):
        base = normalise_column(cell) or f"col_{i}"
        if base[0].isdigit():
            base = f"c_{base}"
        name, n = base, 2
        while name in used:
            name = f"{base}_{n}"
            n += 1
        used.add(name)
        names.append(name)
    return names


def _cell_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def current_rss_bytes() -> int:
    """Resident set size now. Linux ``/proc``; elsewhere the peak so far."""
    try:
        with open("/proc/self/statm", encoding="ascii") as fh:
            pages = int(fh.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return peak_rss_bytes()


def peak_rss_bytes() -> int:
    """Peak resident set size of this process's own address space.

    Linux: ``VmHWM`` from ``/proc/self/status``. Not ``ru_maxrss``: across
    fork (or vfork) and exec, Linux folds the parent's high-water mark into the
    child's ``ru_maxrss``, so a land started by a 1 GB parent (a pytest shard,
    an API worker) would report the parent's peak and fail its own RSS limit.
    Elsewhere: ``ru_maxrss`` (KiB on Linux, bytes on macOS).
    """
    try:
        with open("/proc/self/status", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(peak) * 1024 if os.uname().sysname != "Darwin" else int(peak)


def _sql_text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


# ---------------------------------------------------------------- table sinks


class _TableSink:
    """One logical table: column order, a row buffer, and its Parquet parts."""

    def __init__(self, name: str, columns: list[str], root: Path, limits: LandLimits) -> None:
        self.name = name
        self.columns = columns
        self.dir = root / name
        self.dir.mkdir(parents=True, exist_ok=False)
        self.limits = limits
        self.buffer: dict[str, list[Any]] = {c: [] for c in (*columns, *LINEAGE_COLUMNS)}
        self.buffered = 0
        self.rows_written = 0
        self.part_rows = 0
        self.parts: list[Path] = []
        self.sources: set[tuple[str, str | None]] = set()
        self._writer: Any = None
        self._schema: Any = None

    def schema(self) -> Any:
        if self._schema is None:
            import pyarrow as pa

            fields = [pa.field(c, pa.string()) for c in self.columns]
            fields += [
                pa.field("_source_file", pa.string()),
                pa.field("_sheet", pa.string()),
                pa.field("_source_row", pa.int64()),
            ]
            self._schema = pa.schema(fields)
        return self._schema

    def append(
        self, positions: list[str], cells: list[str], source: str, sheet: str | None, row: int
    ) -> None:
        width = len(positions)
        for name, value in zip(positions, cells[:width], strict=False):
            self.buffer[name].append(value or None)
        for name in positions[len(cells) :]:
            self.buffer[name].append(None)
        self.buffer["_source_file"].append(source)
        self.buffer["_sheet"].append(sheet)
        self.buffer["_source_row"].append(row)
        self.buffered += 1
        self.sources.add((source, sheet))

    def flush(self) -> None:
        if not self.buffered:
            return
        import pyarrow as pa
        import pyarrow.parquet as pq

        if self._writer is None:
            path = self.dir / f"part-{len(self.parts):05d}.parquet"
            self._writer = pq.ParquetWriter(str(path), self.schema(), compression="zstd")
            self.parts.append(path)
            self.part_rows = 0
        table = pa.table(self.buffer, schema=self.schema())
        self._writer.write_table(table)
        self.rows_written += self.buffered
        self.part_rows += self.buffered
        self.buffer = {c: [] for c in self.buffer}
        self.buffered = 0
        if self.part_rows >= self.limits.rows_per_part:
            self.close()

    def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
            self._writer = None


class _Lake:
    def __init__(self, root: Path, limits: LandLimits) -> None:
        self.root = root
        self.limits = limits
        self.by_shape: dict[tuple[str, ...], _TableSink] = {}
        self.names: set[str] = set()

    def sink_for(self, base: str, columns: list[str]) -> _TableSink:
        key = tuple(sorted(columns))
        sink = self.by_shape.get(key)
        if sink is not None:
            return sink
        stem = normalise_column(base) or "sheet"
        if stem[0].isdigit():
            stem = f"t_{stem}"
        name, n = stem, 2
        while name in self.names:
            name = f"{stem}_{n}"
            n += 1
        self.names.add(name)
        sink = _TableSink(name, list(columns), self.root, self.limits)
        self.by_shape[key] = sink
        return sink

    def buffered(self) -> int:
        return sum(s.buffered for s in self.by_shape.values())

    def after_row(self, sink: _TableSink) -> None:
        if sink.buffered >= self.limits.batch_rows:
            sink.flush()
        elif self.buffered() >= self.limits.max_buffered_rows:
            for s in self.by_shape.values():
                s.flush()

    def close(self) -> None:
        for s in self.by_shape.values():
            s.flush()
            s.close()


# ---------------------------------------------------------------- inputs


@dataclass
class _Input:
    """One file to land: a label for receipts and a local path to read."""

    source_file: str
    path: Path
    sha256: str
    size: int
    raw_path: str | None


def _hash_copy(src: IO[bytes], dest: Path | None, max_bytes: int | None) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    out = open(dest, "wb") if dest is not None else None  # noqa: SIM115
    try:
        while True:
            chunk = src.read(_COPY_CHUNK)
            if not chunk:
                break
            size += len(chunk)
            if max_bytes is not None and size > max_bytes:
                raise ValueError("member_too_large")
            digest.update(chunk)
            if out is not None:
                out.write(chunk)
    finally:
        if out is not None:
            out.close()
    return digest.hexdigest(), size


class _RawZone:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.tmp = root / "tmp"
        self.tmp.mkdir(parents=True, exist_ok=True)

    def path_for(self, sha: str, suffix: str) -> Path:
        return self.root / "sha256" / sha[:2] / sha[2:4] / f"{sha}{suffix}"

    def store(self, src: IO[bytes], suffix: str, max_bytes: int | None) -> tuple[str, int, Path]:
        tmp = self.tmp / uuid.uuid4().hex
        try:
            sha, size = _hash_copy(src, tmp, max_bytes)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        dest = self.path_for(sha, suffix)
        if dest.exists():
            tmp.unlink()
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp, dest)
        return sha, size, dest


# ---------------------------------------------------------------- the lander


class _Lander:
    def __init__(self, source: Path, out_dir: Path, limits: LandLimits) -> None:
        self.source = source
        self.out = out_dir
        self.limits = limits
        self.lake = _Lake(out_dir / "lake", limits)
        self.raw = _RawZone(out_dir / "raw")
        self.manifest_fh = open(out_dir / "manifest.jsonl", "w", encoding="utf-8")  # noqa: SIM115
        self.receipts: list[Receipt] = []
        self.first_by_sha: dict[str, str] = {}
        self.sheet_rows_by_sha: dict[str, list[tuple[str | None, int]]] = {}
        self.report = LandReport(
            land_id=str(uuid.uuid4()),
            source=str(source),
            out_dir=str(out_dir),
            rss_limit_bytes=limits.rss_limit_bytes,
        )

    # -- memory guard

    def _check_rss(self, where: str) -> None:
        limit = self.limits.rss_limit_bytes
        if limit is not None and current_rss_bytes() > limit:
            raise LandAborted(f"rss_limit_exceeded:{where}")

    # -- walking

    def inputs(self) -> Iterator[_Input | Receipt]:
        if self.source.is_file() and self.source.suffix.lower() in _ZIP_EXT:
            archive = self._file_input(self.source, self.source.name)
            self._manifest(archive, None)
            yield from self._zip_inputs(archive.path, self.source.name, depth=0)
            return
        if not self.source.is_dir():
            raise ValueError(f"source is not a folder or a .zip: {self.source}")
        for dirpath, dirnames, filenames in os.walk(self.source, followlinks=False):
            dirnames.sort()
            for fn in sorted(filenames):
                full = Path(dirpath) / fn
                rel = full.relative_to(self.source).as_posix()
                if full.is_symlink():
                    yield Receipt(
                        source_file=rel,
                        sheet=None,
                        sha256=None,
                        status="refused",
                        triage_reason="symlink_not_followed",
                    )
                    continue
                if full.suffix.lower() in _ZIP_EXT:
                    archive = self._file_input(full, rel)
                    self._manifest(archive, None)
                    yield from self._zip_inputs(archive.path, rel, depth=1)
                    continue
                yield self._file_input(full, rel)

    def _file_input(self, full: Path, rel: str) -> _Input:
        suffix = full.suffix.lower()
        with open(full, "rb") as fh:
            if self.limits.keep_raw:
                sha, size, dest = self.raw.store(fh, suffix, None)
                return _Input(rel, dest, sha, size, dest.relative_to(self.out).as_posix())
            sha, size = _hash_copy(fh, None, None)
        return _Input(rel, full, sha, size, None)

    def _zip_inputs(self, archive: Path, label: str, *, depth: int) -> Iterator[_Input | Receipt]:
        # Member names are labels only. Nothing is ever written to a path taken
        # from inside the archive, so ``../`` in a member name goes nowhere.
        try:
            zf = zipfile.ZipFile(archive)
        except (zipfile.BadZipFile, OSError) as exc:
            yield Receipt(
                source_file=label,
                sheet=None,
                sha256=None,
                status="unreadable",
                triage_reason=f"zip_read_error:{type(exc).__name__}",
            )
            return
        with zf:
            for info in sorted(zf.infolist(), key=lambda i: i.filename):
                if info.is_dir():
                    continue
                member = f"{label}!{PurePosixPath(info.filename).as_posix()}"
                suffix = PurePosixPath(info.filename).suffix.lower()
                if suffix in _ZIP_EXT and depth >= 1:
                    yield Receipt(
                        source_file=member,
                        sheet=None,
                        sha256=None,
                        status="refused",
                        triage_reason="nested_archive_not_expanded",
                    )
                    continue
                if info.file_size > self.limits.max_member_bytes:
                    yield Receipt(
                        source_file=member,
                        sheet=None,
                        sha256=None,
                        status="refused",
                        triage_reason="member_too_large",
                    )
                    continue
                try:
                    with zf.open(info) as fh:
                        sha, size, dest = self.raw.store(fh, suffix, self.limits.max_member_bytes)
                except ValueError:
                    yield Receipt(
                        source_file=member,
                        sheet=None,
                        sha256=None,
                        status="refused",
                        triage_reason="member_too_large",
                    )
                    continue
                except (RuntimeError, zipfile.BadZipFile, OSError, EOFError) as exc:
                    yield Receipt(
                        source_file=member,
                        sheet=None,
                        sha256=None,
                        status="unreadable",
                        triage_reason=f"zip_member_error:{type(exc).__name__}",
                    )
                    continue
                if suffix in _ZIP_EXT:
                    item = _Input(member, dest, sha, size, dest.relative_to(self.out).as_posix())
                    self._manifest(item, None)
                    yield from self._zip_inputs(dest, member, depth=depth + 1)
                    continue
                yield _Input(member, dest, sha, size, dest.relative_to(self.out).as_posix())

    def _manifest(self, item: _Input, duplicate_of: str | None) -> None:
        entry = ManifestEntry(item.source_file, item.sha256, item.size, item.raw_path, duplicate_of)
        self.manifest_fh.write(json.dumps(asdict(entry), sort_keys=True) + "\n")

    # -- per file

    def land_input(self, item: _Input) -> None:
        self.report.files_seen += 1
        first = self.first_by_sha.get(item.sha256)
        self._manifest(item, first)
        if first is not None:
            self.report.duplicate_files += 1
            sheets = self.sheet_rows_by_sha.get(item.sha256, [])
            if not sheets:
                self._add(
                    Receipt(
                        source_file=item.source_file,
                        sheet=None,
                        sha256=item.sha256,
                        status="duplicate",
                        triage_reason=f"{DUPLICATE_FILE}_of:{first}",
                    )
                )
            for sheet, rows_in in sheets:
                r = Receipt(
                    source_file=item.source_file,
                    sheet=sheet,
                    sha256=item.sha256,
                    status="duplicate",
                    triage_reason=f"{DUPLICATE_FILE}_of:{first}",
                    rows_in=rows_in,
                )
                if rows_in:
                    r.drop(DUPLICATE_FILE, rows_in)
                self._add(r)
            return
        self.first_by_sha[item.sha256] = item.source_file
        suffix = item.path.suffix.lower()
        if suffix not in _TABULAR_EXT:
            reason = "xls_legacy_unsupported" if suffix == ".xls" else "not_tabular_file_type"
            self.sheet_rows_by_sha[item.sha256] = []
            self._add(
                Receipt(
                    source_file=item.source_file,
                    sheet=None,
                    sha256=item.sha256,
                    status="refused",
                    triage_reason=reason,
                )
            )
            return
        if suffix in {".csv", ".tsv"}:
            landed = [self._land_csv(item, delimiter="\t" if suffix == ".tsv" else ",")]
        else:
            landed = self._land_xlsx(item)
        self.sheet_rows_by_sha[item.sha256] = [(r.sheet, r.rows_in) for r in landed]

    def _land_csv(self, item: _Input, *, delimiter: str) -> Receipt:
        started = time.perf_counter()
        with open(item.path, encoding="utf-8-sig", errors="replace", newline="") as fh:
            rows: Iterable[list[Any]] = csv.reader(fh, delimiter=delimiter)
            receipt = self._land_sheet(item, None, rows, item.path.stem)
        receipt.elapsed_ms = (time.perf_counter() - started) * 1000
        self._add(receipt)
        return receipt

    def _land_xlsx(self, item: _Input) -> list[Receipt]:
        from openpyxl import load_workbook

        out: list[Receipt] = []
        try:
            wb = load_workbook(item.path, read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001 - every unreadable file is named
            r = Receipt(
                source_file=item.source_file,
                sheet=None,
                sha256=item.sha256,
                status="unreadable",
                triage_reason=f"xlsx_read_error:{type(exc).__name__}",
            )
            self._add(r)
            return [r]
        try:
            if not wb.sheetnames:
                r = Receipt(
                    source_file=item.source_file,
                    sheet=None,
                    sha256=item.sha256,
                    status="refused",
                    triage_reason="xlsx_no_sheets",
                )
                self._add(r)
                return [r]
            for name in wb.sheetnames:
                started = time.perf_counter()
                ws = wb[name]
                receipt = self._land_sheet(item, name, ws.iter_rows(values_only=True), name)
                receipt.elapsed_ms = (time.perf_counter() - started) * 1000
                self._add(receipt)
                out.append(receipt)
        finally:
            wb.close()
        return out

    def _land_sheet(
        self, item: _Input, sheet: str | None, rows: Iterable[Any], table_base: str
    ) -> Receipt:
        receipt = Receipt(
            source_file=item.source_file, sheet=sheet, sha256=item.sha256, status="landed"
        )
        self.report.sheets_seen += 1
        it = iter(rows)
        try:
            head = [list(r) for r in islice(it, TRIAGE_HEAD_ROWS)]
        except Exception as exc:  # noqa: BLE001
            receipt.status = "unreadable"
            receipt.triage_reason = f"sheet_read_error:{type(exc).__name__}"
            return receipt
        tr = classify_grid(head, file=item.source_file, sheet=sheet)
        receipt.classification = tr.classification.value
        receipt.triage_reason = tr.reason
        receipt.header_row = tr.header_row
        refused = tr.classification in (SheetClass.UNSTRUCTURED, SheetClass.HEADERLESS)
        if refused or tr.header_row is None:
            # Never a table. Every row is still counted, under the triage reason.
            receipt.status = "refused"
            reason = f"{tr.classification.value.lower()}:{tr.reason}"
            try:
                n = len(head) + sum(1 for _ in it)
            except Exception as exc:  # noqa: BLE001
                n = len(head)
                receipt.triage_reason += f"+read_error_after_row_{n}:{type(exc).__name__}"
            receipt.rows_in = n
            if n:
                receipt.drop(reason, n)
            return receipt

        header_cells = [_cell_text(c) for c in head[tr.header_row]]
        names = column_names(header_cells)
        if not names:
            receipt.status = "refused"
            receipt.triage_reason += "+empty_header"
            n = len(head) + sum(1 for _ in it)
            receipt.rows_in = n
            receipt.drop("empty_header", n)
            return receipt
        sink = self.lake.sink_for(table_base, names)
        receipt.table = sink.name
        width = len(names)
        receipt.rows_in = 0
        try:
            for row_id, status, reason, cells in iter_row_fates(chain(head, it), tr.header_row):
                receipt.rows_in += 1
                if status != "accepted" or cells is None:
                    receipt.drop(reason)
                    continue
                if any(c for c in cells[width:]):
                    receipt.drop(CELLS_BEYOND_HEADER)
                    continue
                sink.append(names, cells, item.source_file, sheet, row_id)
                receipt.rows_landed += 1
                self.lake.after_row(sink)
                if receipt.rows_landed % 50_000 == 0:
                    self._check_rss(f"{item.source_file}#{sheet}")
        except LandAborted:
            raise
        except Exception as exc:  # noqa: BLE001 - rows read so far keep their fates
            receipt.status = "partial"
            receipt.triage_reason += f"+read_error_after_row_{receipt.rows_in}:{type(exc).__name__}"
        # iter_row_fates gives the header row no fate: it is the schema line.
        # Triage found it inside ``head``, so it was read. It is counted as a
        # named drop, and rows_in still equals landed plus drops.
        receipt.rows_in += 1
        receipt.drop(HEADER_ROW)
        return receipt

    def _add(self, receipt: Receipt) -> None:
        self.receipts.append(receipt)

    # -- verification

    def verify(self) -> None:
        import duckdb

        spill = self.limits.temp_directory or (self.out / ".spill")
        spill.mkdir(parents=True, exist_ok=True)
        con = duckdb.connect(":memory:")
        try:
            con.execute(f"SET memory_limit={_sql_text(self.limits.checked_memory_limit())}")
            con.execute(f"SET threads={int(self.limits.threads)}")
            con.execute(f"SET temp_directory={_sql_text(str(spill))}")
            con.execute("SET preserve_insertion_order=false")
            for key in ("memory_limit", "threads", "temp_directory", "preserve_insertion_order"):
                row = con.execute("SELECT current_setting(?)", [key]).fetchone()
                self.report.duckdb_settings[key] = str(row[0]) if row else ""
            counted: dict[tuple[str, str | None], int] = {}
            for sink in self.lake.by_shape.values():
                if not sink.parts:
                    continue
                files = [str(p) for p in sink.parts]
                rows = con.execute(
                    "SELECT _source_file, _sheet, count(*) FROM read_parquet(?) GROUP BY ALL",
                    [files],
                ).fetchall()
                total = 0
                for src, sheet, n in rows:
                    counted[(str(src), sheet)] = counted.get((str(src), sheet), 0) + int(n)
                    total += int(n)
                self.report.tables.append(
                    {
                        "table": sink.name,
                        "columns": sink.columns,
                        "lineage_columns": list(LINEAGE_COLUMNS),
                        "rows": total,
                        "rows_written": sink.rows_written,
                        "sources": len(sink.sources),
                        "parts": [
                            {
                                "path": p.relative_to(self.out).as_posix(),
                                "sha256": _file_sha256(p),
                                "bytes": p.stat().st_size,
                            }
                            for p in sink.parts
                        ],
                    }
                )
            for r in self.receipts:
                if r.table is not None:
                    r.rows_verified = counted.get((r.source_file, r.sheet), 0)
        finally:
            con.close()

    # -- totals and files

    def finish(self, status: str, detail: str = "") -> LandReport:
        rep = self.report
        rep.status = status
        rep.status_detail = detail
        rep.receipts_total = len(self.receipts)
        for r in self.receipts:
            rep.rows_in += r.rows_in
            rep.rows_landed += r.rows_landed
            for reason, n in r.rows_dropped.items():
                rep.rows_dropped[reason] = rep.rows_dropped.get(reason, 0) + n
            rep.receipts_conserved += 1 if r.conserved else 0
            if r.table is not None:
                rep.receipts_landing += 1
                rep.receipts_verified += 1 if r.verified else 0
                rep.rows_verified += r.rows_verified or 0
        rep.peak_rss_bytes = peak_rss_bytes()
        with open(self.out / "receipts.jsonl", "w", encoding="utf-8") as fh:
            for r in self.receipts:
                fh.write(json.dumps(r.to_dict(), sort_keys=True) + "\n")
        self.manifest_fh.close()
        shutil.rmtree(self.raw.tmp, ignore_errors=True)
        return rep


def _file_sha256(path: Path) -> str:
    with open(path, "rb") as fh:
        return _hash_copy(fh, None, None)[0]


def land_folder(source: Path, out_dir: Path, limits: LandLimits | None = None) -> LandReport:
    """Land every file under ``source`` (a folder or a .zip) into ``out_dir``.

    ``out_dir`` must be new or empty and must not sit inside ``source``. Writes
    ``manifest.jsonl``, ``receipts.jsonl``, ``land_report.json``, ``raw/`` and
    ``lake/<table>/part-NNNNN.parquet``. Raises ``LandAborted`` after writing
    the report when a limit stops the land.
    """
    limits = limits or LandLimits()
    limits.checked_memory_limit()
    source = Path(source).resolve()
    out_dir = Path(out_dir).resolve()
    if out_dir == source or source in out_dir.parents:
        raise ValueError("out_dir must not be inside the source folder")
    if out_dir.exists() and any(out_dir.iterdir()):
        raise ValueError(f"out_dir is not empty: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)

    started = time.perf_counter()
    lander = _Lander(source, out_dir, limits)
    status, detail = "landed", ""
    aborted: LandAborted | None = None
    try:
        for item in lander.inputs():
            if isinstance(item, Receipt):
                lander.report.files_seen += 1
                lander._add(item)
                continue
            lander.land_input(item)
            lander._check_rss(item.source_file)
    except LandAborted as exc:
        status, detail, aborted = "aborted", str(exc), exc
    finally:
        lander.lake.close()
    lander.report.land_s = round(time.perf_counter() - started, 3)
    verify_started = time.perf_counter()
    lander.verify()
    lander.report.verify_s = round(time.perf_counter() - verify_started, 3)
    report = lander.finish(status, detail)
    report.elapsed_s = round(time.perf_counter() - started, 3)
    (out_dir / "land_report.json").write_text(
        json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    if aborted is not None:
        raise aborted
    return report
