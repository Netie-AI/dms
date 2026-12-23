"""Files in a bucket as tables: list, group, fetch, and query. Shared by S3 and Azure.

* A CSV or Parquet file at the top of the bucket is one table.
* The files of one folder are one table when they are the same kind. Folders named
  ``year=2025`` become columns of that table.
* Files are streamed to local disk, checked against the listed size and version, and
  kept until the bucket has another version. Nothing is summed over part of a file.
* Every cut is said: a listing that was not finished, a table over the limit, a file
  that could not be a table, a page that is not the last.

The query runs in a local DuckDB that may read the fetched files and nothing else.
DuckDB is never given a bucket address.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import unquote

from dms_executor.drivers import DriverError
from dms_executor.drivers.limits import CONNECT_TIMEOUT_S

#: Largest table, in megabytes of files, that is fetched. A steward raises it with
#: ``DMS_OBJECT_TABLE_MB`` when the disk allows.
TABLE_MB_ENV = "DMS_OBJECT_TABLE_MB"
DEFAULT_TABLE_MB = 512
#: Fetched files kept on disk, as a multiple of the largest table.
_CACHE_TABLES = 4
#: Objects read from one listing. Past it the listing is cut and says so.
LIST_CAP = 100_000
#: Tables described in one schema map.
TABLE_CAP = 1_000
COLUMN_CAP = 300
#: Rows of one page of a query. The next page is asked for by its offset, and an
#: export has no such limit.
PAGE_ROWS = 5_000
_HEAD_BYTES = 65_536
_FOOTER_BYTES = 65_536
_SUFFIXES = (".csv", ".parquet")
_WORD = re.compile(r"[^0-9A-Za-z_]+")
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_PARTITION = re.compile(r"^([A-Za-z_][A-Za-z0-9_]{0,62})=(.*)$")


def table_limit_bytes() -> int:
    """The largest table that is fetched. A value that is not a whole number is ignored."""
    raw = os.environ.get(TABLE_MB_ENV, "").strip()
    megabytes = int(raw) if raw.isdigit() and int(raw) > 0 else DEFAULT_TABLE_MB
    return megabytes * 1_000_000


@dataclass(frozen=True)
class StoredFile:
    key: str
    size: int
    version: str = ""  # ETag


class Store(Protocol):
    """What S3 and Azure each provide."""

    label: str  # where, without the login. Part of the cache key.

    def page(self, token: str) -> tuple[list[StoredFile], str]: ...

    def head(self, key: str, *, first: int = 0, last: int = 0) -> bytes: ...

    def fetch(self, file: StoredFile, path: Path, *, limit: int) -> None: ...


@dataclass(frozen=True)
class FileTable:
    name: str
    suffix: str
    files: tuple[StoredFile, ...]
    partitions: tuple[str, ...] = ()
    #: The listing stopped inside this folder, so some of its files were never seen.
    unfinished: bool = False

    @property
    def size(self) -> int:
        return sum(f.size for f in self.files)

    @property
    def problem(self) -> str:
        """Why this table cannot be read, as a code. Empty when it can."""
        if self.unfinished:
            return "listing_cut"
        return "byte_limit" if self.size > table_limit_bytes() else ""


@dataclass
class Listing:
    tables: list[FileTable]
    #: Objects that are not a table here, with the reason. Counted, never dropped quietly.
    left_out: dict[str, str] = field(default_factory=dict)
    complete: bool = True
    objects: int = 0

    def by_name(self) -> dict[str, FileTable]:
        return {t.name.lower(): t for t in self.tables}


def list_files(store: Store, *, cap: int = LIST_CAP) -> tuple[list[StoredFile], bool]:
    """Every object, page by page. The flag is false when ``cap`` stopped it."""
    found: list[StoredFile] = []
    token = ""
    seen: set[str] = set()
    while True:
        files, token = store.page(token)
        found.extend(files)
        if not token:
            return found, True
        if len(found) >= cap:
            return found, False
        if token in seen:
            raise DriverError("network")  # a server that hands out the same page for ever
        seen.add(token)


def _slug(text: str) -> str:
    word = _WORD.sub("_", text).strip("_")
    if word and word[0].isdigit():
        word = "t_" + word
    return word[:63]


def group_files(files: Sequence[StoredFile], *, complete: bool = True, prefix: str = "") -> Listing:
    """Tables from object names. ``prefix`` is the folder the source was pointed at."""
    groups: dict[tuple[str, str, tuple[str, ...]], list[StoredFile]] = {}
    left_out: dict[str, str] = {}
    last_key = files[-1].key if files else ""
    for item in files:
        key = item.key[len(prefix) :].lstrip("/") if prefix else item.key
        if not key or key.endswith("/") or item.size == 0:
            if key and not key.endswith("/"):
                left_out[item.key] = "empty_file"
            continue
        parts = key.split("/")
        base = parts[-1]
        if any(p.startswith(("_", ".")) for p in parts):
            continue  # _SUCCESS, .crc and _delta_log are bookkeeping, not data
        suffix = Path(base).suffix.lower()
        if suffix not in _SUFFIXES:
            left_out[item.key] = "not_csv_or_parquet"
            continue
        folders = parts[:-1]
        hive = tuple(m.group(1) for p in folders if (m := _PARTITION.match(p)))
        plain = [p for p in folders if not _PARTITION.match(p)]
        path = "/".join(plain) if folders else "\0" + Path(base).stem
        groups.setdefault((path, suffix, hive), []).append(item)
    kinds: dict[str, int] = {}
    for path, _suffix, _hive in groups:
        kinds[path] = kinds.get(path, 0) + 1
    tables: list[FileTable] = []
    taken: dict[str, str] = {}
    for (path, suffix, names), members in groups.items():
        single = path.startswith("\0")
        if kinds[path] > 1:
            # sales.csv beside sales.parquet, or a folder that mixes kinds: either could be
            # meant, and picking one would answer from half the data.
            for item in members:
                left_out[item.key] = "mixed_kinds_in_one_place"
            continue
        name = _slug(path.replace("/", "_") if not single else path[1:])
        if not name or not _IDENT.fullmatch(name):
            for item in members:
                left_out[item.key] = "no_usable_name"
            continue
        if name.lower() in taken:
            for item in members:
                left_out[item.key] = f"name_taken_by:{taken[name.lower()]}"
            continue
        taken[name.lower()] = members[0].key
        unfinished = not complete and any(f.key == last_key for f in members)
        tables.append(FileTable(name, suffix, tuple(members), names, unfinished))
    if not complete and tables:
        # Keys arrive in order, so only the folder the listing stopped in can be short.
        deepest = last_key.rsplit("/", 1)[0] if "/" in last_key else ""
        tables = [
            FileTable(t.name, t.suffix, t.files, t.partitions, True)
            if deepest and any(f.key.startswith(deepest.split("/", 1)[0] + "/") for f in t.files)
            else t
            for t in tables
        ]
    tables.sort(key=lambda t: t.name.lower())
    return Listing(tables=tables, left_out=left_out, complete=complete, objects=len(files))


def listing(store: Store, *, prefix: str = "") -> Listing:
    files, complete = list_files(store)
    return group_files(files, complete=complete, prefix=prefix)


# ------------------------------------------------------------------ types of plain text
_WHOLE = re.compile(r"^-?(0|[1-9][0-9]{0,17})$")
_AMOUNT = re.compile(r"^-?(0|[1-9][0-9]*)(\.[0-9]+)?$")
_DAY = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$")
_INSTANT = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?$")


def text_type(values: Iterable[str]) -> str:
    """A type every value fits as written. ``00123`` is a code, not 123, and
    ``03/04/2025`` stays text because nobody said which part is the month."""
    seen = [v for v in values if v != ""]
    if not seen:
        return "VARCHAR"
    if all(_WHOLE.match(v) for v in seen):
        return "BIGINT"
    if all(_AMOUNT.match(v) for v in seen):
        scale = max(len(v.partition(".")[2]) for v in seen)
        whole = max(len(v.partition(".")[0].lstrip("-")) for v in seen)
        return f"DECIMAL(38,{scale})" if whole + scale <= 38 else "VARCHAR"
    if all(_DAY.match(v) for v in seen):
        return "DATE"
    if all(_INSTANT.match(v) for v in seen):
        return "TIMESTAMP"
    return "VARCHAR"


def _type_sql(col: str) -> str:
    """The same rule, over a whole column in DuckDB. One row per column."""
    v = f"nullif({col}, '')"

    def every(pattern: str) -> str:
        return f"bool_and(regexp_full_match({v}, '{pattern}'))"

    return (
        f"count({v}), {every('-?(0|[1-9][0-9]{0,17})')}, "
        f"{every('-?(0|[1-9][0-9]*)([.][0-9]+)?')}, "
        f"max(length(split_part({v}, '.', 2))), "
        f"max(length(ltrim(split_part({v}, '.', 1), '-'))), "
        f"bool_and(regexp_full_match({v}, '[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}') "
        f"AND try_cast({v} AS DATE) IS NOT NULL), "
        f"bool_and(regexp_full_match({v}, '[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}[ T][0-9]{{2}}:"
        f"[0-9]{{2}}(:[0-9]{{2}}([.][0-9]+)?)?') AND try_cast({v} AS TIMESTAMP) IS NOT NULL)"
    )


def _chosen(row: Sequence[Any]) -> str:
    count, whole, amount, scale, digits, day, instant = row
    if not count:
        return "VARCHAR"
    if whole:
        return "BIGINT"
    if amount and int(scale or 0) + int(digits or 0) <= 38:
        return f"DECIMAL(38,{int(scale or 0)})"
    if day:
        return "DATE"
    return "TIMESTAMP" if instant else "VARCHAR"


# ------------------------------------------------------------------ what is in a table
def csv_columns(body: bytes, *, whole_file: bool) -> list[dict[str, str]]:
    """Names and likely types from the start of a CSV. No cell is returned."""
    import csv
    import io

    text = _decoded(body)
    if not whole_file:
        text = text[: text.rfind("\n") + 1] or text  # the last line may be cut
    try:
        dialect: Any = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    if not rows:
        return []
    sample = [r for r in rows[1:201] if len(r) == len(rows[0])]
    return [
        {"name": name.strip(), "type": text_type(r[i].strip() for r in sample)}
        for i, name in enumerate(rows[0])
        if name.strip()
    ]


def _decoded(body: bytes) -> str:
    if body.startswith((b"\xff\xfe", b"\xfe\xff")):
        return body.decode("utf-16", "replace")
    return body.decode("utf-8-sig", "replace")


class _Ranged:
    """Just enough of a file for the Parquet footer, read with range requests."""

    closed = False

    def __init__(self, store: Store, file: StoredFile) -> None:
        self._store, self._file, self._pos = store, file, 0
        tail = min(_FOOTER_BYTES, file.size)
        self._tail_at = file.size - tail
        self._tail = store.head(file.key, last=tail)

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def writable(self) -> bool:
        return False

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = 0) -> int:
        base = {0: 0, 1: self._pos, 2: self._file.size}[whence]
        self._pos = base + offset
        return self._pos

    def read(self, size: int = -1) -> bytes:
        end = self._file.size if size < 0 else min(self._file.size, self._pos + size)
        if self._pos < self._tail_at:
            # A footer larger than one tail. Take the tail that holds it.
            self._tail_at = self._pos
            self._tail = self._store.head(self._file.key, last=self._file.size - self._pos)
        out = self._tail[self._pos - self._tail_at : end - self._tail_at]
        self._pos = end
        return out

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


def describe(store: Store, table: FileTable) -> list[dict[str, str]]:
    """Columns of one table from the start or the end of one file. Names and types."""
    first = table.files[0]
    if table.suffix == ".csv":
        body = store.head(first.key, first=_HEAD_BYTES)
        columns = csv_columns(body, whole_file=first.size <= _HEAD_BYTES)
    else:
        import pyarrow.parquet as pq

        try:
            schema = pq.read_schema(_Ranged(store, first))
        except DriverError:
            raise
        except Exception:
            raise DriverError("bad_parquet") from None
        columns = [{"name": str(f.name), "type": str(f.type)[:80]} for f in schema]
    have = {c["name"].lower() for c in columns}
    for i, name in enumerate(table.partitions):
        if name.lower() not in have:
            columns.append({"name": name, "type": text_type(_partition_values(table, i))})
    return columns


def _partition_values(table: FileTable, index: int) -> set[str]:
    out = set()
    for item in table.files:
        out.add(_pairs(item.key)[index][1])
    return out


# ------------------------------------------------------------------ files on local disk
_CACHE_LOCK = threading.Lock()
_FETCHING: dict[str, threading.Lock] = {}
_cache_root: Path | None = None


def cache_root() -> Path:
    """A private folder of this process. Another start fetches again."""
    global _cache_root
    with _CACHE_LOCK:
        if _cache_root is None or not _cache_root.is_dir():
            _cache_root = Path(tempfile.mkdtemp(prefix="dms-objects-"))
        return _cache_root


def reset_cache() -> None:
    global _cache_root
    with _CACHE_LOCK:
        if _cache_root is not None:
            shutil.rmtree(_cache_root, ignore_errors=True)
        _cache_root = None
        _FETCHING.clear()


def _fingerprint(store: Store, table: FileTable) -> str:
    body = json.dumps([store.label, table.name, [(f.key, f.size, f.version) for f in table.files]])
    return hashlib.sha256(body.encode()).hexdigest()[:32]


@dataclass(frozen=True)
class LocalTable:
    """One table on local disk: how to read it, and what it holds."""

    name: str
    folder: Path
    select: str
    columns: tuple[tuple[str, str], ...]


def fetch_table(store: Store, table: FileTable) -> LocalTable:
    """Bring one table to local disk, or refuse it. Never part of one."""
    if table.problem:
        raise DriverError(table.problem)
    root = cache_root()
    mark = _fingerprint(store, table)
    with _CACHE_LOCK:
        gate = _FETCHING.setdefault(mark, threading.Lock())
    with gate:
        folder = root / mark
        ready = folder / "table.json"
        if ready.is_file():
            os.utime(ready)
            return _load(folder)
        shutil.rmtree(folder, ignore_errors=True)
        _make_room(root, table.size)
        raw = folder / "files"
        raw.mkdir(parents=True)
        try:
            for index, item in enumerate(table.files):
                path = raw / _local_name(index, table)
                store.fetch(item, path, limit=item.size)
                if path.stat().st_size != item.size:
                    raise DriverError("changed_while_reading")
            out = _prepare(table, folder, raw)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return out


def _pairs(key: str) -> list[tuple[str, str]]:
    """``year=2025`` folders of a key, as name and value."""
    found = [m for p in key.split("/")[:-1] if (m := _PARTITION.match(p))]
    return [(m.group(1), unquote(m.group(2))) for m in found]


def _local_name(index: int, table: FileTable) -> str:
    """A number, so no object name ever becomes a local path."""
    return f"{index:07d}{table.suffix}"


def _make_room(root: Path, incoming: int) -> None:
    allowed = table_limit_bytes() * _CACHE_TABLES
    entries = []
    for folder in root.iterdir():
        ready = folder / "table.json"
        if ready.is_file():
            size = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
            entries.append((ready.stat().st_mtime, size, folder))
    held = sum(size for _t, size, _f in entries)
    for _stamp, size, folder in sorted(entries, key=lambda e: e[0]):
        if held + incoming <= allowed:
            return
        shutil.rmtree(folder, ignore_errors=True)
        held -= size


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _prepare(table: FileTable, folder: Path, raw: Path) -> LocalTable:
    import duckdb

    con = duckdb.connect(":memory:", config={"temp_directory": str(folder / "tmp")})
    try:
        if table.suffix == ".parquet":
            out = _prepare_parquet(con, table, folder, raw)
        else:
            out = _prepare_csv(con, table, folder, raw)
    except DriverError:
        raise
    except duckdb.Error:
        raise DriverError(f"bad_{table.suffix[1:]}") from None
    finally:
        con.close()
        shutil.rmtree(folder / "tmp", ignore_errors=True)
    (folder / "table.json").write_text(
        json.dumps({"name": out.name, "select": out.select, "columns": list(out.columns)}),
        encoding="utf-8",
    )
    return out


def _load(folder: Path) -> LocalTable:
    body = json.loads((folder / "table.json").read_text(encoding="utf-8"))
    return LocalTable(
        body["name"], folder, body["select"], tuple((c[0], c[1]) for c in body["columns"])
    )


def _by_partition(table: FileTable, raw: Path) -> list[tuple[tuple[str, ...], list[str]]]:
    """Local paths grouped by their partition values, in listing order."""
    out: dict[tuple[str, ...], list[str]] = {}
    for index, item in enumerate(table.files):
        values = tuple(value for _name, value in _pairs(item.key))
        out.setdefault(values, []).append((raw / _local_name(index, table)).as_posix())
    return list(out.items())


def _partition_columns(table: FileTable, have: Iterable[str]) -> list[tuple[int, str, str]]:
    held = {h.lower() for h in have}
    out = []
    for i, name in enumerate(table.partitions):
        if name.lower() in held:
            continue  # the file carries the column itself
        out.append((i, name, text_type(_partition_values(table, i) - {_HIVE_NULL})))
    return out


_HIVE_NULL = "__HIVE_DEFAULT_PARTITION__"


def _partition_picks(extra: Sequence[tuple[int, str, str]], values: tuple[str, ...]) -> str:
    picks = []
    for i, name, kind in extra:
        value = "NULL" if values[i] in ("", _HIVE_NULL) else _lit(values[i])
        picks.append(f", CAST({value} AS {kind}) AS {_q(name)}")
    return "".join(picks)


def _prepare_parquet(con: Any, table: FileTable, folder: Path, raw: Path) -> LocalTable:
    shapes: dict[tuple[tuple[str, str], ...], str] = {}
    groups = _by_partition(table, raw)
    for _values, paths in groups:
        for path in paths:
            rows = con.execute(
                f"DESCRIBE SELECT * FROM read_parquet({_lit(path)}, hive_partitioning=false)"
            ).fetchall()
            shapes.setdefault(tuple(sorted((str(r[0]).lower(), str(r[1])) for r in rows)), path)
            if len(shapes) > 1:
                raise DriverError("files_do_not_match")
    first = groups[0][1][0]
    columns = [
        (str(r[0]), str(r[1]))
        for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet({_lit(first)}, hive_partitioning=false)"
        ).fetchall()
    ]
    extra = _partition_columns(table, [c for c, _t in columns])
    names = ", ".join(_q(c) for c, _t in columns)
    pieces = [
        f"SELECT {names}{_partition_picks(extra, values)} FROM read_parquet("
        f"[{', '.join(_lit(p) for p in paths)}], hive_partitioning=false, union_by_name=true)"
        for values, paths in groups
    ]
    return LocalTable(
        table.name,
        folder,
        " UNION ALL ".join(pieces),
        (*columns, *((name, kind) for _i, name, kind in extra)),
    )


def _prepare_csv(con: Any, table: FileTable, folder: Path, raw: Path) -> LocalTable:
    """Read as text, then give each column a type every one of its values fits."""
    groups = _by_partition(table, raw)
    header: list[str] = []
    # Files written the same way are read in one call: a folder may hold thousands.
    sources: list[tuple[tuple[str, ...], str, list[str]]] = []
    for values, paths in groups:
        for path in paths:
            _to_utf8(Path(path))
            options = _csv_options(con, path)
            shown = con.execute(
                f"DESCRIBE SELECT * FROM read_csv({_lit(path)}, {options})"
            ).fetchall()
            found = [str(r[0]) for r in shown]
            header = header or found
            if [h.lower() for h in found] != [h.lower() for h in header]:
                raise DriverError("files_do_not_match")
            if sources and sources[-1][:2] == (values, options):
                sources[-1][2].append(path)
            else:
                sources.append((values, options, [path]))
    extra = _partition_columns(table, header)
    names = ", ".join(_q(c) for c in header)
    text = (folder / "text.parquet").as_posix()
    pieces = [
        f"SELECT {names}{_partition_picks(extra, values)} FROM read_csv("
        f"[{', '.join(_lit(p) for p in paths)}], {options})"
        for values, options, paths in sources
    ]
    con.execute(f"COPY ({' UNION ALL '.join(pieces)}) TO {_lit(text)} (FORMAT parquet)")
    shutil.rmtree(raw, ignore_errors=True)
    held = f"read_parquet({_lit(text)})"
    columns: list[tuple[str, str]] = []
    picks = []
    for name in header:
        kind = _chosen(con.execute(f"SELECT {_type_sql(_q(name))} FROM {held}").fetchone())
        columns.append((name, kind))
        cell = f"nullif({_q(name)}, '')"
        picks.append(
            f"{cell} AS {_q(name)}"
            if kind == "VARCHAR"
            else f"CAST({cell} AS {kind}) AS {_q(name)}"
        )
    for _i, name, kind in extra:
        columns.append((name, kind))
        picks.append(_q(name))
    typed = (folder / "typed.parquet").as_posix()
    con.execute(
        f"COPY (SELECT {', '.join(picks)} FROM {held}) TO {_lit(typed)} "
        "(FORMAT parquet, COMPRESSION zstd)"
    )
    Path(text).unlink()
    return LocalTable(
        table.name, folder, f"SELECT * FROM read_parquet({_lit(typed)})", tuple(columns)
    )


def _csv_options(con: Any, path: str) -> str:
    """How this file is written: its separator and quote, worked out by DuckDB."""
    row = con.execute(
        f"SELECT Delimiter, Quote, Escape FROM sniff_csv({_lit(path)}, header=true, "
        "all_varchar=true, sample_size=20480)"
    ).fetchone()
    delimiter, quote, escape = (str(v or "") for v in (row or (",", '"', '"')))
    quote = '"' if quote in ("", "(empty)") else quote
    escape = quote if escape in ("", "(empty)") else escape
    return (
        f"header=true, all_varchar=true, delim={_lit(delimiter or ',')}, "
        f"quote={_lit(quote)}, escape={_lit(escape)}"
    )


def _to_utf8(path: Path) -> None:
    """Excel saves CSV as UTF-16 or as the machine's code page. DuckDB reads UTF-8.

    Only what is certain is converted: UTF-16 has a mark. Anything else that is not
    UTF-8 is refused by name rather than read as the wrong letters.
    """
    import codecs

    with path.open("rb") as src:
        start = src.read(2)
        src.seek(0)
        if start in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
            fixed = path.with_suffix(".utf8")
            reader = codecs.getreader("utf-16")(src)
            with fixed.open("w", encoding="utf-8", newline="") as dst:
                shutil.copyfileobj(reader, dst, 1 << 20)
            fixed.replace(path)
            return
        decoder = codecs.getincrementaldecoder("utf-8")()
        try:
            while chunk := src.read(1 << 20):
                decoder.decode(chunk)
            decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            raise DriverError("not_utf8") from None


# ------------------------------------------------------------------ query
@contextmanager
def opened(tables: Sequence[LocalTable]) -> Iterator[Any]:
    """A DuckDB that holds these tables as views and can read nothing else."""
    import duckdb

    con = duckdb.connect(":memory:")
    try:
        for item in tables:
            con.execute(f"CREATE VIEW {_q(item.name)} AS {item.select}")
        folders = ", ".join(_lit(t.folder.as_posix() + "/") for t in tables)
        if folders:
            con.execute(f"SET allowed_directories=[{folders}]")
        con.execute("SET enable_external_access=false")
        con.execute("SET lock_configuration=true")
        yield con
    finally:
        con.close()


def fetch_named(store: Store, found: Listing, names: Iterable[str]) -> list[LocalTable]:
    have = found.by_name()
    out = []
    for name in sorted({n.lower() for n in names}):
        table = have.get(name)
        if table is None:
            raise DriverError("table_gone" if found.complete else "listing_cut")
        out.append(fetch_table(store, table))
    return out


def _interrupted(con: Any, work: Callable[[], Any], timeout_s: float) -> Any:
    """Run on this thread. A statement over ``timeout_s`` is stopped, and says so."""
    fired = threading.Event()

    def _stop() -> None:
        fired.set()
        con.interrupt()

    timer = threading.Timer(timeout_s, _stop)
    timer.daemon = True
    timer.start()
    try:
        return work()
    except Exception as exc:
        if fired.is_set():
            raise DriverError("timeout") from None
        raise exc
    finally:
        timer.cancel()


def run_page(
    tables: Sequence[LocalTable], sql: str, *, offset: int, page_size: int, timeout_s: float
) -> tuple[list[str], list[tuple[Any, ...]], bool]:
    """Columns, one page, and whether another page follows."""
    import duckdb

    from dms_executor.connectors import _paged
    from dms_executor.demo_warehouse import SERVING_DIALECT

    with opened(tables) as con:

        def _work() -> tuple[list[str], list[tuple[Any, ...]]]:
            cur = con.execute(_paged(con, SERVING_DIALECT, sql, page_size, offset))
            return [str(d[0]) for d in cur.description or []], cur.fetchall()

        try:
            columns, rows = _interrupted(con, _work, timeout_s)
        except duckdb.Error:
            raise DriverError("bad_request") from None
    return columns, [tuple(r) for r in rows[:page_size]], len(rows) > page_size


def stream(tables: Sequence[LocalTable], sql: str) -> Iterator[Any]:
    """Column names, then batches of rows, to the end. One execution, no cap."""
    import duckdb

    with opened(tables) as con:
        try:
            cur = con.execute(sql)
            yield [str(d[0]) for d in cur.description or []]
            while batch := cur.fetchmany(1_000):
                yield [tuple(r) for r in batch]
        except duckdb.Error:
            raise DriverError("bad_request") from None


def schema_of(store: Store, found: Listing, *, dialect: str) -> dict[str, Any]:
    """The schema map: names, types, and everything that was left out."""
    from dms_executor.drivers.schema_map import compact_schema

    built = []
    not_read: list[str] = []
    started = time.monotonic()
    for table in found.tables[:TABLE_CAP]:
        entry: dict[str, Any] = {"name": table.name, "columns": []}
        if time.monotonic() - started < 6 * CONNECT_TIMEOUT_S:
            entry["columns"] = describe(store, table)
        else:
            not_read.append(table.name)
        if table.problem == "byte_limit":
            entry["over_byte_cap"] = True
        built.append(entry)
    out = compact_schema(dialect, built, tables=TABLE_CAP, columns=COLUMN_CAP)
    if not found.complete or len(found.tables) > TABLE_CAP:
        out["truncated_catalog"] = True
    by = {t.name: t for t in found.tables}
    for obj in out["objects"]:
        table = by[obj["name"]]
        obj["files"], obj["bytes"] = len(table.files), table.size
        if table.problem:
            obj["problem"] = table.problem
    if not_read:
        out["columns_not_read"] = not_read
    out["listed_objects"] = found.objects
    out["left_out"] = dict(list(found.left_out.items())[:50])
    out["left_out_count"] = len(found.left_out)
    out["table_limit_bytes"] = table_limit_bytes()
    return out


# ------------------------------------------------------------------ the driver surface
class Session:
    """What ``connectors`` holds while it reads the catalog. No socket stays open."""

    def __init__(self, version: str, schema: dict[str, Any]) -> None:
        self.version = version
        self.schema = schema
        self.tables = [str(o["name"]) for o in schema["objects"]]

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


def split_place(database: str) -> tuple[str, str]:
    """``bucket`` or ``bucket/folder`` as the bucket and the folder inside it."""
    bucket, _, prefix = database.strip().strip("/").partition("/")
    return bucket, prefix.strip("/") + "/" if prefix.strip("/") else ""


def referenced(sql: str, dialect: str) -> set[str]:
    import sqlglot
    from sqlglot import exp

    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except Exception:
        return set()
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    return {
        str(t.name).lower()
        for t in tree.find_all(exp.Table)
        if t.name and (t.db or str(t.name).lower() not in ctes)
    }


def _granted(sql: str, grantable: Iterable[str], dialect: str) -> set[str]:
    held = {g.strip().rsplit(".", 1)[-1].lower() for g in grantable}
    wanted = referenced(sql, dialect)
    if not wanted or not wanted <= held:
        raise DriverError("bad_request")
    return wanted


def _statement(sql: str) -> str:
    text = sql.strip()
    return text[:-1].rstrip() if text.endswith(";") else text


def ask(
    store: Store,
    prefix: str,
    sql: str,
    grantable: Iterable[str],
    *,
    dialect: str,
    offset: int = 0,
    page_size: int = PAGE_ROWS,
    timeout_s: float,
) -> dict[str, Any]:
    """One page of a granted read, over the whole of every table it names."""
    from dms_executor.connectors import _cell, _columns

    wanted = _granted(sql, grantable, dialect)
    found = listing(store, prefix=prefix)
    local = fetch_named(store, found, wanted)
    size = max(1, min(int(page_size), PAGE_ROWS))
    names, rows, more = run_page(
        local, _statement(sql), offset=offset, page_size=size, timeout_s=timeout_s
    )
    columns = _columns([(n,) for n in names])
    return {
        "ok": True,
        "error": None,
        "warning": None,
        "estimate": None,
        "columns": columns,
        "rows": [{c: _cell(v) for c, v in zip(columns, row, strict=True)} for row in rows],
        "complete": not more,
        "next_offset": offset + size if more else None,
        "cancelled": False,
        # Rows are left, and the next page has them. The figures are over whole tables.
        "truncated": more,
        "bounded": more,
        "schema_map": {
            "dialect": dialect,
            "read_only": True,
            "objects": [
                {"name": t.name, "columns": [{"name": c, "type": k} for c, k in t.columns]}
                for t in local
            ],
            "truncated_catalog": not found.complete,
        },
    }


def export(
    store: Store, prefix: str, sql: str, grantable: Iterable[str], *, dialect: str
) -> Iterator[dict[str, Any]]:
    """Every row, one execution, no cap."""
    from dms_executor.connectors import _cell, _columns

    wanted = _granted(sql, grantable, dialect)
    local = fetch_named(store, listing(store, prefix=prefix), wanted)
    batches = stream(local, _statement(sql))
    columns = _columns([(n,) for n in next(batches)])
    for batch in batches:
        for row in batch:
            yield {c: _cell(v) for c, v in zip(columns, row, strict=True)}
