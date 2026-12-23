"""Land a SQL source pull in bronze: read to disk first, then one short write.

The first version held a whole table in memory as text, wrote it, and then asked
DuckDB to parse every number back. On a table of 160,000 rows that took minutes,
and a table replaced mid-pull was visible half done. Here:

* ``Spool`` takes the driver's own values in batches and writes them to Parquet in
  a temporary folder. Nothing in the lake changes while the source is being read,
  so a connection that drops half way leaves yesterday's copy as it was.
* A column gets the type the SOURCE declares, and only while every value fits it
  exactly. The first value that does not fit turns the whole column to text and
  the receipt names it (dms#277 F-e). Nothing is rounded.
* ``land`` swaps every table of one pull in a single DuckDB transaction, with its
  provenance row, so a reader sees all of the old pull or all of the new one.

Lives beside ``bronze``, not in the connector: the connector never holds a DuckDB
handle (``tests/invariants/test_extract_only.py``).
"""

from __future__ import annotations

import json
import math
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from dms_executor.bronze import (
    _DECIMAL_TYPES,
    _NUMERIC_TYPES,
    _ZONED_TYPES,
    duckdb_type_for,
    prepare_pull_registry,
    quote_ident,
    record_pull_in,
    table_name_refusal,
    warehouse_path,
)
from dms_executor.demo_warehouse import connect_file, ensure_demo_warehouse

#: Rows handed over by the driver at a time. Memory is one batch, not one table.
BATCH_ROWS = 10_000
#: Binary cells are shown as hex up to this many bytes, then as their size.
_BINARY_SHOWN = 64
_BINARY_TYPES = frozenset(
    {"bytea", "blob", "tinyblob", "mediumblob", "longblob", "binary", "varbinary", "image"}
)
_INT64 = (-(2**63), 2**63 - 1)

Declared = dict[str, tuple[str, int | None, int | None]]


class _Misfit(Exception):
    """This value is not exactly the declared type."""


def clock(value: timedelta) -> str:
    """A MySQL TIME as MySQL writes it: ``08:05:00``, ``-01:30:00``, ``30:00:00``."""
    sign = "-" if value < timedelta(0) else ""
    seconds, micros = divmod(abs(value) // timedelta(microseconds=1), 1_000_000)
    text = f"{sign}{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
    return f"{text}.{micros:06d}" if micros else text


def source_text(value: Any) -> str | None:
    """The value as the source would show it. JSON stays JSON, a decimal stays plain."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, Decimal):
        return format(value, "f") if value.is_finite() else str(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        return "0x" + raw.hex() if len(raw) <= _BINARY_SHOWN else f"[binary, {len(raw)} bytes]"
    if isinstance(value, timedelta):
        return clock(value)
    return str(value)


def _decimal(value: Any) -> Decimal:
    if isinstance(value, bool) or isinstance(value, (bytes, bytearray, memoryview)):
        raise _Misfit
    try:
        out = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except InvalidOperation:
        raise _Misfit from None
    if not out.is_finite():
        raise _Misfit
    return out


def _to_int(value: Any) -> int:
    if type(value) is not int:
        if isinstance(value, bool):
            value = int(value)
        else:
            exact = _decimal(value)
            if exact != exact.to_integral_value():
                raise _Misfit
            value = int(exact)
    if not _INT64[0] <= value <= _INT64[1]:
        raise _Misfit
    return int(value)


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = int.from_bytes(value, "big")  # MySQL BIT arrives as bytes
    if value in (0, 1):
        return bool(value)
    word = str(value).strip().lower()
    if word in {"true", "t", "1"}:
        return True
    if word in {"false", "f", "0"}:
        return False
    raise _Misfit


def _to_float(value: Any) -> float:
    if isinstance(value, float):
        return value
    try:
        return float(value)
    except (TypeError, ValueError):
        raise _Misfit from None


def _to_date(value: Any) -> date:
    if type(value) is date:
        return value
    if isinstance(value, datetime):
        if value.time() != time(0):
            raise _Misfit
        return value.date()
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise _Misfit from None


def _to_datetime(value: Any) -> datetime:
    if type(value) is date:
        return datetime(value.year, value.month, value.day)
    if not isinstance(value, datetime):
        try:
            value = datetime.fromisoformat(str(value).strip())
        except ValueError:
            raise _Misfit from None
    if value.tzinfo is not None:
        raise _Misfit
    return value


def _to_time(value: Any) -> time:
    if isinstance(value, timedelta):  # MySQL TIME; it may hold more than a day
        if not timedelta(0) <= value < timedelta(days=1):
            raise _Misfit
        return (datetime.min + value).time()
    if not isinstance(value, time):
        try:
            value = time.fromisoformat(str(value).strip())
        except ValueError:
            raise _Misfit from None
    if value.tzinfo is not None:
        raise _Misfit
    return value


def _decimal_fitter(precision: int, scale: int) -> Any:
    limit = Decimal(10) ** (precision - scale)

    def fit(value: Any) -> Decimal:
        out = _decimal(value)
        exponent = out.as_tuple().exponent
        if abs(out) >= limit:
            raise _Misfit
        if isinstance(exponent, int) and -exponent > scale:
            stripped = out.normalize()
            if -int(stripped.as_tuple().exponent) > scale:  # type: ignore[arg-type]
                raise _Misfit
            return stripped
        return out

    return fit


_PLAIN: dict[str, tuple[Any, Any]] = {
    "BIGINT": (_to_int, pa.int64()),
    "DOUBLE": (_to_float, pa.float64()),
    "BOOLEAN": (_to_bool, pa.bool_()),
    "DATE": (_to_date, pa.date32()),
    "TIME": (_to_time, pa.time64("us")),
    "TIMESTAMP": (_to_datetime, pa.timestamp("us")),
}


@dataclass
class _Column:
    name: str
    kind: str  # the source's word for the type, "" when it gave none
    target: str  # DuckDB type
    numeric: bool = False
    reason: str = ""  # why it stayed text
    misfits: int = 0
    #: Bare NUMERIC (no declared digits): widest scale and whole part seen.
    bare: bool = False
    scale: int = 0
    whole: int = 0

    def convert(self, values: list[Any]) -> pa.Array:
        if self.bare:
            return pa.array(self._measure(values), type=pa.string())
        if self.target == "VARCHAR":
            return pa.array([source_text(v) for v in values], type=pa.string())
        if self.target.startswith("DECIMAL"):
            digits, scale = (int(x) for x in self.target[8:-1].split(","))
            fit, arrow = _decimal_fitter(digits, scale), pa.decimal128(digits, scale)
        else:
            fit, arrow = _PLAIN[self.target]
        out: list[Any] = []
        bad = 0
        for value in values:
            if value is None:
                out.append(None)
                continue
            try:
                out.append(fit(value))
            except _Misfit:
                bad += 1
        if bad == 0:
            return pa.array(out, type=arrow)
        self.misfits += bad
        if self.target == "BIGINT" and self.kind.startswith(("bigint", "int")):
            # An unsigned or oversized whole number still fits a 38-digit decimal.
            try:
                wide = [None if v is None else _decimal_fitter(38, 0)(v) for v in values]
            except _Misfit:
                pass
            else:
                self.misfits = 0
                self.target = "DECIMAL(38,0)"
                return pa.array(wide, type=pa.decimal128(38, 0))
        self.reason = f"value(s) do not fit declared {self.target} exactly"
        self.target = "VARCHAR"
        return pa.array([source_text(v) for v in values], type=pa.string())

    def _measure(self, values: list[Any]) -> list[str | None]:
        out: list[str | None] = []
        for value in values:
            text = source_text(value)
            out.append(text)
            if text is None:
                continue
            try:
                number = _decimal(value)
            except _Misfit:
                self.misfits += 1
                continue
            sign, digits, exponent = number.as_tuple()
            scale = max(0, -int(exponent))
            self.scale = max(self.scale, scale)
            self.whole = max(self.whole, len(digits) + int(exponent))
        return out

    def settle(self) -> None:
        """Decide a bare NUMERIC once every value has been seen."""
        if not self.bare:
            return
        self.bare = False
        if self.misfits or self.whole + self.scale > 38:
            self.reason = f"declared type {self.kind!r} has no exact DuckDB type"
        else:
            self.target = f"DECIMAL(38,{self.scale})"


def _columns(names: Sequence[str], declared: Declared | None) -> list[_Column]:
    out: list[_Column] = []
    for name in names:
        spec = (declared or {}).get(name)
        if spec is None:
            why = "source did not declare column types" if declared is None else "type not declared"
            out.append(_Column(name, "", "VARCHAR", reason=why))
            continue
        kind = " ".join(str(spec[0]).lower().split())
        numeric = kind in _NUMERIC_TYPES or kind in {"money", "smallmoney"}
        if kind in _ZONED_TYPES:
            why = (
                f"declared {spec[0]!r} kept as source text: a zoned timestamp "
                "read in the server's zone would move day boundaries"
            )
            out.append(_Column(name, kind, "VARCHAR", reason=why))
            continue
        target = duckdb_type_for(*spec)
        if kind == "bit" and spec[1] is not None and spec[1] > 1:
            target = None  # a bit field, not a yes or no
        # Undeclared digits (PostgreSQL ``numeric``), or more than DuckDB can declare (the
        # SUM of a MySQL view is DECIMAL(50,6)): the values decide.
        if target is None and kind in _DECIMAL_TYPES and (spec[1] is None or spec[1] > 38):
            out.append(_Column(name, kind, "VARCHAR", numeric=True, bare=True))
            continue
        if target is None:
            why = f"declared type {spec[0]!r} has no exact DuckDB type"
            if kind in _BINARY_TYPES:
                why += "; binary is shown as hex text"
            out.append(_Column(name, kind, "VARCHAR", numeric=numeric, reason=why))
            continue
        out.append(_Column(name, kind, target, numeric=numeric))
    return out


@dataclass
class Spool:
    """One source table on local disk, waiting to be landed."""

    folder: Path
    names: list[str]
    declared: Declared | None
    rows: int = 0
    columns: list[_Column] = field(init=False)
    _parts: list[tuple[Path, list[str]]] = field(default_factory=list)
    _writer: Any = None
    _shape: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.names:
            raise ValueError("columns required")
        self.columns = _columns(self.names, self.declared)

    def add(self, rows: Sequence[Sequence[Any]]) -> None:
        if not rows:
            return
        arrays = [
            col.convert([row[i] for row in rows]) for i, col in enumerate(self.columns)
        ]
        table = pa.table(arrays, names=[f"c{i}" for i in range(len(arrays))])
        shape = [str(a.type) for a in arrays]
        if self._writer is None or shape != self._shape:
            # A column just changed type. The rows before it keep the part they are in.
            self.done()
            path = self.folder / f"part{len(self._parts):04d}.parquet"
            self._writer = pq.ParquetWriter(path, table.schema, compression="zstd")
            self._parts.append((path, shape))
            self._shape = shape
        self._writer.write_table(table)
        self.rows += len(rows)

    def done(self) -> None:
        if self._writer is not None:
            self._writer.close()
            self._writer = None

    def finish(self) -> None:
        """Close the last part and settle columns whose digits were not declared."""
        self.done()
        settled = [i for i, col in enumerate(self.columns) if col.bare]
        for col in self.columns:
            col.settle()
        recast = [i for i in settled if self.columns[i].target != "VARCHAR"]
        if not recast:
            return
        for path, _shape in self._parts:
            fixed = path.with_suffix(".fixed")
            reader = pq.ParquetFile(path)
            writer = None
            for batch in reader.iter_batches(BATCH_ROWS):
                arrays = list(batch.columns)
                for i in recast:
                    arrow = pa.decimal128(38, self.columns[i].scale)
                    arrays[i] = pa.array(
                        [None if v is None else Decimal(v) for v in arrays[i].to_pylist()],
                        type=arrow,
                    )
                table = pa.table(arrays, names=batch.schema.names)
                writer = writer or pq.ParquetWriter(fixed, table.schema, compression="zstd")
                writer.write_table(table)
            if writer is not None:
                writer.close()
                fixed.replace(path)

    @property
    def paths(self) -> list[Path]:
        return [path for path, _shape in self._parts]

    def column_types(self) -> dict[str, str]:
        return {col.name: col.target for col in self.columns}

    def untyped(self) -> dict[str, str]:
        return {
            col.name: f"{col.misfits} {col.reason}" if col.reason.startswith("value(s)")
            else col.reason
            for col in self.columns
            if col.reason
        }

    def untyped_numeric(self) -> list[str]:
        return [c.name for c in self.columns if c.reason and c.numeric and c.target == "VARCHAR"]


class ReadyTable:
    """A table that is already typed files on disk (``object_store``). Lands as it is."""

    def __init__(self, select: str, columns: Sequence[tuple[str, str]], rows: int) -> None:
        self.select, self.rows = select, rows
        self.columns = [_Column(name, "", kind) for name, kind in columns]

    def finish(self) -> None:
        return None

    def column_types(self) -> dict[str, str]:
        return {c.name: c.target for c in self.columns}

    def untyped(self) -> dict[str, str]:
        return {}

    def untyped_numeric(self) -> list[str]:
        return []


@dataclass
class Landing:
    """What ``land`` needs to know about one table besides its rows."""

    table: str  # bare name or schema.name
    spool: Spool | ReadyTable
    source: str
    ingest_id: str
    ref_id: str
    truncated: bool
    extracted_at: str
    space_id: str | None = None
    source_name: str | None = None
    column_sources: dict[str, str] | None = None

    @property
    def parts(self) -> tuple[str, str]:
        schema, dot, name = self.table.partition(".")
        return (schema, name) if dot else ("bronze", self.table)


class SpoolFolder:
    """Temporary folder for one pull. Gone on the way out, whatever happened."""

    def __enter__(self) -> SpoolFolder:
        self.path = Path(tempfile.mkdtemp(prefix="dms-pull-"))
        self._n = 0
        return self

    def __exit__(self, *_exc: object) -> None:
        shutil.rmtree(self.path, ignore_errors=True)

    def spool(self, names: list[str], declared: Declared | None) -> Spool:
        self._n += 1
        folder = self.path / f"t{self._n:04d}"
        folder.mkdir()
        return Spool(folder, names, declared)


def _select(landing: Landing) -> str:
    spool = landing.spool
    if isinstance(spool, ReadyTable):
        return spool.select
    if not spool.paths:
        cols = ", ".join(
            f"CAST(NULL AS {c.target}) AS {quote_ident(c.name)}" for c in spool.columns
        )
        return f"SELECT {cols} WHERE false"
    cols = ", ".join(
        f"CAST(c{i} AS {c.target}) AS {quote_ident(c.name)}" for i, c in enumerate(spool.columns)
    )
    pieces = []
    for path in spool.paths:
        text = path.as_posix().replace("'", "''")
        pieces.append(f"SELECT {cols} FROM read_parquet('{text}')")
    return " UNION ALL ".join(pieces)


def land(landings: Sequence[Landing], *, path: Path | None = None) -> list[str]:
    """Swap every table in one transaction. Returns ``schema.name`` for each."""
    if not landings:
        return []
    for item in landings:
        for part in item.parts:
            refused = table_name_refusal(part)
            if refused:
                raise ValueError(refused)
        item.spool.finish()
    selects = [_select(item) for item in landings]
    db = ensure_demo_warehouse(path or warehouse_path())
    con = connect_file(db, write=True)
    out: list[str] = []
    try:
        prepare_pull_registry(con)
        con.execute("BEGIN TRANSACTION")
        try:
            for item, select in zip(landings, selects, strict=True):
                schema, name = item.parts
                rel = f"{quote_ident(schema)}.{quote_ident(name)}"
                con.execute(f"CREATE SCHEMA IF NOT EXISTS {quote_ident(schema)}")
                con.execute(f"DROP TABLE IF EXISTS {rel}")
                con.execute(
                    f"CREATE TABLE {rel} AS SELECT src.*, "
                    f"[{{'ref_id': '{item.ref_id}', 'row': row_number() OVER ()::INTEGER}}] "
                    f"AS _src, '{item.ingest_id}'::VARCHAR AS _ingest_id FROM ({select}) AS src"
                )
                record_pull_in(
                    con,
                    table_name=name,
                    source=item.source,
                    ingest_id=item.ingest_id,
                    row_count=item.spool.rows,
                    truncated=item.truncated,
                    space_id=item.space_id,
                    extracted_at=item.extracted_at,
                    untyped_numeric=item.spool.untyped_numeric(),
                    source_name=item.source_name,
                    column_sources=item.column_sources,
                )
                out.append(f"{schema}.{name}")
            con.execute("COMMIT")
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except Exception:  # noqa: BLE001 - the first error is the one to show
                pass
            raise
    finally:
        con.close()
    return out


def unland(tables: Sequence[str], *, space_id: str, path: Path | None = None) -> None:
    """Take copied tables and their provenance out, all or none. Only this Space's own."""
    from dms_executor.bronze import _REGISTRY

    db = ensure_demo_warehouse(path or warehouse_path())
    con = connect_file(db, write=True)
    try:
        con.execute("BEGIN TRANSACTION")
        try:
            for table in tables:
                schema, dot, name = table.partition(".")
                schema, name = (schema, name) if dot else ("bronze", table)
                mine = con.execute(
                    f"SELECT 1 FROM {_REGISTRY} WHERE table_name = ? AND space_id = ?",
                    [name, space_id],
                ).fetchone()
                if mine is None:
                    continue
                con.execute(f"DROP TABLE IF EXISTS {quote_ident(schema)}.{quote_ident(name)}")
                con.execute(f"DELETE FROM {_REGISTRY} WHERE table_name = ?", [name])
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
    finally:
        con.close()


def json_cell(value: Any) -> Any:
    """A cell that survives JSON and a browser without losing a digit.

    A number a float holds exactly stays a number. A whole number past 2**53, a
    decimal with more digits than a float carries, and NaN are text, because a
    browser would show another number.
    """
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int):
        return value if abs(value) <= 2**53 else str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            return str(value)
        near = float(value)
        return near if Decimal(repr(near)) == value else format(value, "f")
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "[binary]"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, timedelta):
        return clock(value)
    iso = getattr(value, "isoformat", None)
    if callable(iso):
        return iso()
    return str(value)


def distinct_names(names: Sequence[str]) -> list[str]:
    """Column names a dict can hold: the second ``id`` becomes ``id_2``."""
    seen: set[str] = set()
    out: list[str] = []
    taken = {n for n in names}
    for name in names:
        fresh, n = name, 2
        while fresh in seen or (fresh != name and fresh in taken):
            fresh, n = f"{name}_{n}", n + 1
        seen.add(fresh)
        out.append(fresh)
    return out
