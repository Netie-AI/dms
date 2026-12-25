"""Materialize every executed result. No row cap, no injected LIMIT.

Each run writes Parquet plus a sidecar: exact row_count, sha256 of the
canonical row bytes, schema, and a 50-row preview for chat and the model.
Paging and download read the store. Slow queries time out; the harness
never wraps the statement in LIMIT.

Swap: local directory -> object_store port (MinIO / S3). DuckDB stays the
writer because duckdb.execute lives only in this package.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dms_core.ids import mint_id

PREVIEW_ROWS = 50
STORE_ENV = "DMS_RESULT_STORE"
#: Days a stored result is kept. Unset is 30; 0 keeps every file.
RETENTION_ENV = "DMS_RESULT_RETENTION_DAYS"
RETENTION_DAYS = 30
_PURGE_EVERY_S = 3600.0
#: Only names this module writes. Nothing else in the folder is ever removed.
_OWN_FILE = re.compile(r"res[a-z]{28}\.(json|parquet)")
_PURGED: dict[str, float] = {}
_INJECT_MARKS = ("_dms_bounded", "_dms_cap")
_META_NAME = "{id}.json"
_PARQUET_NAME = "{id}.parquet"
_LOCK = threading.Lock()
#: Sidecar JSON and Parquet are the source of truth. This is a hot cache.
_INDEX_CAP = 32
_INDEX: OrderedDict[str, StoredResult] = OrderedDict()


class ResultNotFound(KeyError):
    """No materialized result for this id."""


class ResultStoreError(RuntimeError):
    """Store write or read failed. The query itself may still have rows."""


@dataclass(frozen=True)
class StoredResult:
    result_id: str
    parquet_path: Path
    row_count: int
    sha256: str
    columns: tuple[str, ...]
    dtypes: tuple[str, ...]
    preview: tuple[dict[str, Any], ...]
    sql: str
    file_sha256: str = ""

    def public(self) -> dict[str, Any]:
        return {
            "id": self.result_id,
            "row_count": self.row_count,
            "sha256": self.sha256,
            "file_sha256": self.file_sha256,
            "preview_rows": len(self.preview),
            "columns": list(self.columns),
            "dtypes": list(self.dtypes),
        }

    def model_payload(self, rows: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
        """What the model sees: preview, exact count, schema. Never a silent cut."""
        shown = list(rows) if rows is not None else list(self.preview)
        return {
            "columns": list(self.columns),
            "dtypes": list(self.dtypes),
            "row_count": self.row_count,
            "preview_rows": len(shown),
            "rows": shown,
            "result_id": self.result_id,
            "truncated": False,
        }


def store_dir(path: Path | str | None = None) -> Path:
    raw = path if path is not None else os.environ.get(STORE_ENV, "").strip()
    root = Path(raw) if raw else Path(os.environ.get("TMPDIR") or "/tmp") / "dms_results"
    root.mkdir(parents=True, exist_ok=True)
    return root


def purge_expired(root: Path) -> int:
    """Delete this store's own files older than the retention time."""
    raw = os.environ.get(RETENTION_ENV, "").strip()
    try:
        days = float(raw) if raw else float(RETENTION_DAYS)
    except ValueError:
        days = float(RETENTION_DAYS)
    if days <= 0:
        return 0
    oldest = time.time() - days * 86400
    removed = 0
    for path in root.iterdir():
        if not _OWN_FILE.fullmatch(path.name):
            continue
        try:
            if path.is_file() and not path.is_symlink() and path.stat().st_mtime < oldest:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def _purge_now_and_then(root: Path) -> None:
    now = time.monotonic()
    with _LOCK:
        last = _PURGED.get(str(root))
        if last is not None and now - last < _PURGE_EVERY_S:
            return
        _PURGED[str(root)] = now
    purge_expired(root)


def _remember(stored: StoredResult) -> None:
    """Hot cache only. Sidecar JSON plus Parquet stay the source of truth."""
    with _LOCK:
        _INDEX[stored.result_id] = stored
        _INDEX.move_to_end(stored.result_id)
        while len(_INDEX) > _INDEX_CAP:
            _INDEX.popitem(last=False)


def reset(path: Path | str | None = None) -> None:
    """Drop the process index. Tests call this between cases."""
    with _LOCK:
        _INDEX.clear()
    if path is not None:
        os.environ[STORE_ENV] = str(path)


def sql_injects_row_cap(sql: str) -> bool:
    """True when a harness wrapper injected a LIMIT. A model LIMIT is not this."""
    text = sql or ""
    folded = text.casefold()
    return any(mark in folded for mark in _INJECT_MARKS)


def canonical_sha256(
    columns: Sequence[str], rows: Sequence[Any]
) -> str:
    """Stable hash of column order plus every cell, in result order."""
    digest = hashlib.sha256()
    digest.update(json.dumps(list(columns), separators=(",", ":")).encode("utf-8"))
    for row in rows:
        digest.update(b"\n")
        digest.update(_row_bytes(columns, row))
    return digest.hexdigest()


def store_rows(
    columns: Sequence[str],
    rows: Sequence[Any],
    *,
    sql: str = "",
    dtypes: Sequence[str] | None = None,
) -> StoredResult:
    """Write Parquet for this result. ``rows`` is the full set, never a cap."""
    cols = [str(name) if name else f"col_{i}" for i, name in enumerate(columns)]
    dict_rows = [_as_dict(cols, row) for row in rows]
    types = tuple(str(t) for t in dtypes) if dtypes else _infer_types(cols, dict_rows)
    result_id = mint_id("res")
    root = store_dir()
    _purge_now_and_then(root)
    parquet_path = root / _PARQUET_NAME.format(id=result_id)
    _write_parquet(parquet_path, cols, dict_rows, types)
    file_sha = hashlib.sha256(parquet_path.read_bytes()).hexdigest()
    stored = StoredResult(
        result_id=result_id,
        parquet_path=parquet_path,
        row_count=len(dict_rows),
        sha256=canonical_sha256(cols, dict_rows),
        columns=tuple(cols),
        dtypes=types,
        preview=tuple(dict_rows[:PREVIEW_ROWS]),
        sql=sql,
        file_sha256=file_sha,
    )
    meta_path = root / _META_NAME.format(id=result_id)
    meta_path.write_text(
        json.dumps(
            {
                **stored.public(),
                "sql": sql,
                "parquet": str(parquet_path),
            },
            default=str,
        ),
        encoding="utf-8",
    )
    _remember(stored)
    return stored


def get(result_id: str) -> StoredResult:
    with _LOCK:
        hit = _INDEX.get(result_id)
        if hit is not None:
            _INDEX.move_to_end(result_id)
            return hit
    loaded = _load_sidecar(result_id)
    if loaded is None:
        raise ResultNotFound(result_id)
    _remember(loaded)
    return loaded


def page(
    result_id: str, *, offset: int = 0, limit: int = PREVIEW_ROWS
) -> dict[str, Any]:
    stored = get(result_id)
    off = 0 if offset is None else int(offset)
    lim = PREVIEW_ROWS if limit is None else int(limit)
    if off < 0 or lim < 1:
        raise ValueError("page_invalid")
    rows = _read_slice(stored.parquet_path, stored.columns, off, lim)
    return {
        **stored.public(),
        "offset": off,
        "limit": lim,
        "rows": rows,
    }


def download(result_id: str, fmt: str) -> tuple[bytes, str, str]:
    """Return (body, filename, media_type) for csv, xlsx, or parquet."""
    stored = get(result_id)
    kind = (fmt or "parquet").strip().lower()
    if kind == "parquet":
        return (
            stored.parquet_path.read_bytes(),
            f"{stored.result_id}.parquet",
            "application/vnd.apache.parquet",
        )
    rows = _read_slice(stored.parquet_path, stored.columns, 0, stored.row_count or 1)
    if stored.row_count == 0:
        rows = []
    if kind == "csv":
        return _csv_bytes(stored.columns, rows), f"{stored.result_id}.csv", "text/csv"
    if kind in {"xlsx", "xls"}:
        from dms_core.xlsx_ooxml import xlsx_workbook_bytes

        grid: list[list[object]] = [list(stored.columns)]
        for row in rows:
            grid.append([row.get(col) for col in stored.columns])
        return (
            xlsx_workbook_bytes([("rows", grid)]),
            f"{stored.result_id}.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    raise ValueError("format_unsupported")


def execute_and_store(
    con: Any,
    sql: str,
    *,
    timeout_s: float | None = None,
) -> tuple[StoredResult | None, list[dict[str, Any]] | None, str | None]:
    """Run ``sql`` unchanged. Store every row. Timeout is an error, not a LIMIT.

    Returns ``(stored, rows, None)`` or ``(None, None, code)``.
    """
    if sql_injects_row_cap(sql):
        return None, None, "injected_limit"
    fired = {"hit": False}
    timer: threading.Timer | None = None
    if timeout_s is not None and timeout_s > 0:

        def _arm() -> None:
            fired["hit"] = True
            interrupt = getattr(con, "interrupt", None)
            if callable(interrupt):
                try:
                    interrupt()
                except Exception:
                    return

        timer = threading.Timer(timeout_s, _arm)
        timer.daemon = True
        timer.start()
    try:
        cur = con.execute(sql)
        desc = cur.description or []
        cols = [str(item[0]) for item in desc]
        types = [_dtype(item) for item in desc]
        raw = _fetch_all(cur)
    except Exception as exc:
        if fired["hit"] or "interrupt" in type(exc).__name__.lower():
            return None, None, "statement_timeout"
        raise
    finally:
        if timer is not None:
            timer.cancel()
    if fired["hit"]:
        return None, None, "statement_timeout"
    rows = [_as_dict(cols, row) for row in raw]
    stored = store_rows(cols, rows, sql=sql, dtypes=types)
    return stored, rows, None


def _fetch_all(cur: Any) -> list[Any]:
    fetchall = getattr(cur, "fetchall", None)
    if callable(fetchall):
        return list(fetchall())
    fetchmany = getattr(cur, "fetchmany", None)
    if not callable(fetchmany):
        return []
    out: list[Any] = []
    while True:
        batch = list(fetchmany(8192) or ())
        if not batch:
            break
        out.extend(batch)
        if len(batch) < 8192:
            break
    return out


def _dtype(item: Any) -> str:
    if item is None:
        return ""
    if isinstance(item, (tuple, list)) and len(item) > 1 and item[1] is not None:
        return str(item[1])
    return ""


def _as_dict(columns: Sequence[str], row: Any) -> dict[str, Any]:
    if isinstance(row, Mapping):
        return {str(col): row.get(col) for col in columns}
    values = list(row)
    return {
        str(col): values[i] if i < len(values) else None for i, col in enumerate(columns)
    }


def _row_bytes(columns: Sequence[str], row: Any) -> bytes:
    if isinstance(row, Mapping):
        vals = [row.get(col) for col in columns]
    else:
        vals = list(row)
    return json.dumps(vals, default=str, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def _infer_types(columns: Sequence[str], rows: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    if not rows:
        return tuple("" for _ in columns)
    out: list[str] = []
    first = rows[0]
    for col in columns:
        val = first.get(col)
        out.append(type(val).__name__ if val is not None else "")
    return tuple(out)


def _sql_str(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _write_parquet(
    path: Path,
    columns: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    dtypes: Sequence[str],
) -> None:
    import duckdb

    con = duckdb.connect(":memory:")
    try:
        names = [str(col).replace('"', '""') for col in columns] or ["_empty"]
        kinds = _duck_types(columns, rows, dtypes) if columns else ("VARCHAR",)
        specs = ", ".join(f'"{name}" {kind}' for name, kind in zip(names, kinds, strict=True))
        con.execute(f"CREATE TABLE r ({specs})")
        if columns and rows and not _bulk_insert(con, columns, rows, kinds):
            marks = ",".join("?" for _ in columns)
            payload = [[_cell(row.get(col)) for col in columns] for row in rows]
            con.executemany(f"INSERT INTO r VALUES ({marks})", payload)
        elif not columns:
            con.execute("DELETE FROM r")
        con.execute(
            f"COPY r TO {_sql_str(str(path))} (FORMAT PARQUET, COMPRESSION UNCOMPRESSED)"
        )
    finally:
        con.close()


def _bulk_insert(
    con: Any,
    columns: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    kinds: Sequence[str],
) -> bool:
    """Insert every row as one Arrow table. False when a column does not fit its type.

    ``executemany`` costs one statement per row (minutes for ten thousand
    rows). This is the same cells and the same table types in one insert.
    On False nothing was inserted and the caller uses ``executemany``, so a
    mixed column keeps the cast it had before.
    """
    try:
        import pyarrow as pa
    except ImportError:
        return False
    arrow = {"BOOLEAN": pa.bool_(), "BIGINT": pa.int64(), "DOUBLE": pa.float64()}
    arrays = []
    try:
        for col, kind in zip(columns, kinds, strict=True):
            cells = [_cell(row.get(col)) for row in rows]
            want = arrow.get(kind, pa.string())
            if kind == "DOUBLE":
                if any(isinstance(cell, (bool, str)) for cell in cells):
                    return False
            elif kind == "BIGINT":
                if any(isinstance(cell, (bool, float, str)) for cell in cells):
                    return False
            elif kind == "BOOLEAN":
                if any(cell is not None and not isinstance(cell, bool) for cell in cells):
                    return False
            elif any(cell is not None and not isinstance(cell, str) for cell in cells):
                return False
            arrays.append(pa.array(cells, type=want))
        table = pa.Table.from_arrays(arrays, names=[f"c{i}" for i in range(len(arrays))])
    except (pa.ArrowException, OverflowError, TypeError, ValueError):
        return False
    con.register("_dms_rows_src", table)
    try:
        con.execute("INSERT INTO r SELECT * FROM _dms_rows_src")
    finally:
        con.unregister("_dms_rows_src")
    return True


def _duck_types(
    columns: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    dtypes: Sequence[str],
) -> tuple[str, ...]:
    out: list[str] = []
    for i, col in enumerate(columns):
        sample = None
        for row in rows:
            val = row.get(col)
            if val is not None:
                sample = val
                break
        declared = dtypes[i] if i < len(dtypes) else ""
        out.append(_duck_type(declared, sample))
    return tuple(out)


def _duck_type(declared: str, sample: Any) -> str:
    if isinstance(sample, bool):
        return "BOOLEAN"
    if isinstance(sample, int):
        return "BIGINT"
    if isinstance(sample, float):
        return "DOUBLE"
    text = (declared or "").lower()
    if sample is None:
        if "int" in text or text in {"bigint", "tinyint", "smallint", "hugeint"}:
            return "BIGINT"
        if "bool" in text:
            return "BOOLEAN"
        if any(token in text for token in ("float", "double", "decimal", "numeric", "real")):
            return "DOUBLE"
    return "VARCHAR"


def _cell(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (bool, int, float, str)):
        return value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _read_slice(
    parquet_path: Path, columns: Sequence[str], offset: int, limit: int
) -> list[dict[str, Any]]:
    import duckdb

    if not parquet_path.is_file():
        raise ResultNotFound(parquet_path.name)
    con = duckdb.connect(":memory:")
    try:
        cur = con.execute(
            f"SELECT * FROM read_parquet({_sql_str(str(parquet_path))}) "
            f"LIMIT {int(limit)} OFFSET {int(offset)}"
        )
        desc = cur.description or []
        cols = [str(item[0]) for item in desc] or list(columns)
        return [_as_dict(cols, row) for row in cur.fetchall()]
    finally:
        con.close()


def _load_sidecar(result_id: str) -> StoredResult | None:
    if not result_id.startswith("res") or not result_id[3:].isalpha():
        return None
    meta_path = store_dir() / _META_NAME.format(id=result_id)
    parquet_path = store_dir() / _PARQUET_NAME.format(id=result_id)
    if not meta_path.is_file() or not parquet_path.is_file():
        return None
    try:
        blob = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    columns = tuple(str(c) for c in (blob.get("columns") or ()))
    preview = _read_slice(parquet_path, columns, 0, PREVIEW_ROWS)
    return StoredResult(
        result_id=result_id,
        parquet_path=parquet_path,
        row_count=int(blob.get("row_count") or 0),
        sha256=str(blob.get("sha256") or ""),
        columns=columns,
        dtypes=tuple(str(t) for t in (blob.get("dtypes") or ())),
        preview=tuple(preview),
        sql=str(blob.get("sql") or ""),
        file_sha256=str(blob.get("file_sha256") or ""),
    )


def _csv_bytes(columns: Sequence[str], rows: Sequence[Mapping[str, Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(list(columns))
    for row in rows:
        writer.writerow([row.get(col) for col in columns])
    return buf.getvalue().encode("utf-8")
