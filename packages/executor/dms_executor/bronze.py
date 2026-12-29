"""Bronze writer — every row gets _src STRUCT[] + _ingest_id (Appendix A)."""

from __future__ import annotations

import codecs
import hashlib
import json
import os
import re
import shutil
import threading
import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

from dms_executor.demo_warehouse import (
    connect_file,
    connect_readonly,
    connect_serving,
    ensure_demo_warehouse,
    warehouse_path,
)
from dms_executor.duckdb_scalar import scalar_int
from dms_executor.lake_registry import IngestWaitTimeout, forget_lake, lake_memory_limit
from dms_executor.lake_schema import ensure_lake_schemas


@dataclass
class IngestReceipt:
    files_seen: int
    ingested: int
    quarantined: int
    reasons: list[dict[str, str]]
    ingest_id: str
    source_ref_id: str
    table: str | None = None
    #: Original file stem. Set only when ``DMS_UNICODE_IDENT`` is on.
    source_name: str | None = None
    #: Landed column identifier -> original header. Same flag.
    column_sources: dict[str, str] | None = None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def unicode_ident_enabled() -> bool:
    """``DMS_UNICODE_IDENT=1`` keeps a stable ASCII id plus the original name."""
    return os.environ.get("DMS_UNICODE_IDENT", "0").strip() == "1"


def has_non_ascii(name: str) -> bool:
    return any(not c.isascii() for c in name)


def _ascii_stem(name: str) -> str:
    """ASCII letters and digits from ``name``, or ``t`` when none remain."""
    kept = "".join(c for c in name if c.isascii() and c.isalnum())[:40]
    if not kept:
        return "t"
    if not kept[0].isalpha():
        kept = f"t_{kept}"[:40]
    return kept


def stable_suffix_ident(source: str) -> str:
    """``<ascii stem or t>_<8 hex of sha256(source)>``. The hash is the full name."""
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()[:8]
    return f"{_ascii_stem(source)}_{digest}"


def ident_safe(stem: str) -> str:
    """A bronze name every layer accepts: ASCII ``[A-Za-z_][A-Za-z0-9_]*``.

    ``str.isalnum`` keeps ``é`` and a name may start with a digit
    (``2024_sales``). Either breaks the SHARED NAMING RULE, and
    ``cortex_row_predicates`` then refuses the whole Space's manifest, so one
    such table made every ask on the Space abstain ``submit_failed``.

    With ``DMS_UNICODE_IDENT`` off this is that fold and nothing else. On, a
    name that still contains a non-ASCII character lands as
    ``stable_suffix_ident`` so two different headers cannot share one id.
    """
    out = "".join(c if (c.isascii() and c.isalnum()) else "_" for c in stem)
    if not out or not (out[0].isalpha() or out[0] == "_"):
        out = f"t_{out}"
    if unicode_ident_enabled() and has_non_ascii(stem):
        return stable_suffix_ident(stem)
    return out


def quote_ident(name: str) -> str:
    """``name`` as ONE DuckDB quoted identifier: every ``"`` doubled, nothing else read.

    A source column name is whatever the source's author typed. Interpolated as
    ``"{name}"`` a ``"`` closes the identifier and the rest runs as SQL, and DuckDB's
    ``execute`` runs a multi-statement string, so a column name could create a table,
    ``COPY ... TO`` a file or ``ATTACH`` a database on the lake. NUL and the empty string
    are not identifiers DuckDB can parse at all; they are refused here, by name, instead
    of surfacing as a ``ParserException``.
    """
    if not isinstance(name, str) or not name or "\x00" in name:
        raise ValueError(f"not a usable identifier: {name!r}")
    return '"' + name.replace('"', '""') + '"'


def table_name_refusal(name: str) -> str | None:
    """Plain reason a lake table name is refused, or None (GRANT-IDENT-01).

    ``ident_safe`` already folds a file, sheet or source-table name to ASCII
    letters, digits and ``_``. A caller that hands its own name to a sink
    (``ingest_csv_bytes(table_name=)``, ``write_bronze_rows``) skips that
    fold, so the sink refuses a name holding a Unicode space, separator,
    format or control character: the grant check would read ``zz<U+00A0>``
    as ``zz`` while the engine reads another table.
    """
    from dms_executor.grant_struct import hidden_ident_char

    bad = hidden_ident_char(name)
    if bad is None:
        return None
    return (
        f"table_name_refused: the name holds U+{ord(bad):04X} "
        f"({unicodedata.name(bad, 'unnamed')}), a hidden character"
    )


# CSV-HEADER-01 (dms#541): kinds no real header cell ever holds. A date is not
# here: date-pivot sheets ("region,2024-01-01,2024-02-01") have date headers.
_HEADER_PII_KINDS = frozenset({"email", "phone", "nric", "account", "passport"})


def personal_first_row(text: str) -> str | None:
    """The PII kind of a first-row cell no header would hold, or None.

    Column names reach the model even with value samples off, so a first row
    that is really data (a headerless export) would leave as names. The
    content detectors decide, not a word list: "Customer Name" or "2023" is
    never flagged. Errors fail closed: the row is then landed as data.
    """
    import csv
    import io

    from dms_core.pii import classify_column

    try:
        first = next(csv.reader(io.StringIO(text)), [])
        for cell in first:
            value = cell.strip()
            kind = classify_column("", [value]) if value else None
            if kind in _HEADER_PII_KINDS:
                return str(kind)
    except Exception:  # noqa: BLE001 -- doubt: land the row as data
        return "unknown"
    return None


def csv_header_detected(con: Any, path: Path) -> bool | None:
    """DuckDB's own header verdict (``sniff_csv`` HasHeader), or None if it fails.

    A note on the receipt only, never the decision. The sniffer cannot tell a
    headerless typed file ("Siti,42,2024-01-01") from a year pivot
    ("region,2023,2024"): both read False. It also reads every all-text file
    as headed. Landing on its verdict would turn real pivot headers into data.
    """
    try:
        row = con.execute(
            "SELECT HasHeader FROM sniff_csv(?, delim := ',', quote := '\"')",
            [Path(path).as_posix()],
        ).fetchone()
    except Exception:  # noqa: BLE001
        return None
    if not row or row[0] is None:
        return None
    return bool(row[0])


def _safe_table_stem(filename: str) -> str:
    raw = Path(filename).stem
    if unicode_ident_enabled() and has_non_ascii(raw):
        return ident_safe(raw)
    return ident_safe("".join(c if c.isalnum() else "_" for c in raw)[:40])


def bronze_table_for_sheet(filename: str, sheet: str | None = None) -> str:
    """Ident ingest writes: ``{stem}_{sheet}``, alnum/underscore, 40 chars, ``bronze.`` prefix."""
    stem = Path(filename).stem
    if sheet:
        stem = f"{stem}_{sheet}"
    if unicode_ident_enabled() and has_non_ascii(stem):
        return f"bronze.{ident_safe(stem)}"
    ident = ident_safe("".join(c if c.isalnum() else "_" for c in stem)[:40])
    return f"bronze.{ident}"


#: Which source file each bronze table was built from. Bronze tables carry
#: ``_ingest_id`` per row but nothing recorded the *file*, so a second upload
#: could take over an existing table's name with no way to tell afterwards that
#: it had ever belonged to something else.
_REGISTRY = "bronze._ingest_registry"
_REGISTRY_LOCK = threading.Lock()


def mint_extracted_at() -> str:
    """One UTC clock for a pull. Same string on the receipt, preview, tree, and envelope."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def classify_source_kind(filename: str | None) -> str:
    """SQL pulls use SourceConfig.describe() as filename; everything else is a file."""
    if filename and filename.startswith(("sqlserver://", "mysql://", "postgresql://")):
        return "sql"
    return "file"


def _ensure_registry(con: duckdb.DuckDBPyConnection) -> None:
    # Library fires /tree twice. Two ALTER ADD COLUMN on the same catalog 500s.
    with _REGISTRY_LOCK:
        con.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_REGISTRY} (
              table_name VARCHAR PRIMARY KEY,
              filename   VARCHAR,
              sha256     VARCHAR,
              ingest_id  VARCHAR,
              created_at TIMESTAMPTZ
            )
            """
        )
        cols = {
            r[0]
            for r in con.execute(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = 'bronze' AND table_name = '_ingest_registry'
                """
            ).fetchall()
        }
        if "space_id" not in cols:
            con.execute(f"ALTER TABLE {_REGISTRY} ADD COLUMN space_id VARCHAR")
        # Source provenance for SQL pulls (DR-0005 part 4). These were folded into the
        # sha256 fingerprint and nothing could read them back - a one-way function is
        # not a field. Same widen-if-missing idiom as space_id above.
        if "row_count" not in cols:
            con.execute(f"ALTER TABLE {_REGISTRY} ADD COLUMN row_count INTEGER")
        if "truncated" not in cols:
            con.execute(f"ALTER TABLE {_REGISTRY} ADD COLUMN truncated BOOLEAN")
        # VARCHAR, not TIMESTAMPTZ: DuckDB's str(created_at) is not the Python mint, and
        # the four artifacts have to show one identical string (SQLSRC-05).
        if "extracted_at" not in cols:
            con.execute(f"ALTER TABLE {_REGISTRY} ADD COLUMN extracted_at VARCHAR")
        if "source_kind" not in cols:
            con.execute(f"ALTER TABLE {_REGISTRY} ADD COLUMN source_kind VARCHAR")
        # Columns the source declared numeric that landed VARCHAR (dms#277 F-e),
        # comma-separated. The ask path refuses SQL reading them: text compares
        # '9.50' > '100.25'.
        if "untyped_numeric" not in cols:
            con.execute(f"ALTER TABLE {_REGISTRY} ADD COLUMN untyped_numeric VARCHAR")
        # Original table and column names. NULL when the flag is off, so the
        # insert column list above stays the one every existing caller uses.
        if "source_name" not in cols:
            con.execute(f"ALTER TABLE {_REGISTRY} ADD COLUMN source_name VARCHAR")
        if "column_sources" not in cols:
            con.execute(f"ALTER TABLE {_REGISTRY} ADD COLUMN column_sources VARCHAR")
        if "shape_sig" not in cols:
            con.execute(f"ALTER TABLE {_REGISTRY} ADD COLUMN shape_sig VARCHAR")
        if "group_table" not in cols:
            con.execute(f"ALTER TABLE {_REGISTRY} ADD COLUMN group_table VARCHAR")


#: Tail of the receipt reason a name collision writes. Batch ingest matches on
#: it to carry the note into the batch receipt, so both sides share one spelling.
COLLISION_NOTE_SUFFIX = "; stored separately"


def _claim_table_name(
    con: duckdb.DuckDBPyConnection,
    *,
    stem: str,
    filename: str,
    digest: str,
    space_scoped: bool = False,
    space_id: str | None = None,
    reserved: dict[str, tuple[Any, Any]] | None = None,
    legacy_owner: str | None = None,
) -> tuple[str, str | None]:
    """Return (table_name, collision_note) for this file.

    ``_safe_table_stem`` keys on ``Path(filename).stem``, so ``2023/sales.csv``
    and ``2024/sales.csv`` both resolve to ``sales`` — and ingest then ran an
    unconditional ``DROP TABLE``. Uploading a folder destroyed one file with the
    other while the receipt reported both as ingested, and the shipped folder
    picker makes that a single click.

    Re-uploading the *same* file keeps overwriting its own table, which is what
    a person means by re-ingesting. A *different* file gets its own name,
    disambiguated by a digest of the full path, and the collision is reported
    rather than resolved in silence.

    ``legacy_owner`` is an older spelling of the same owner. Workbook sheets
    were registered as ``{stem}_{sheet}.csv`` before F-TBD-111 keyed them
    ``{workbook}#{sheet}``; without it the first re-upload after deploy would
    land beside the table its grant, ontology and verified queries point at.
    ``_record_ingest`` then rewrites the row to the new key.
    """
    _ensure_registry(con)

    def _owner(name: str) -> tuple[Any, Any] | None:
        # Names claimed earlier in this same batch, not yet in the registry.
        if reserved and name in reserved:
            return reserved[name]
        row = con.execute(
            f"SELECT filename, space_id FROM {_REGISTRY} WHERE table_name = ?", [name]
        ).fetchone()
        return None if row is None else (row[0], row[1])

    def _mine(owner: tuple[Any, Any] | None) -> bool:
        if owner is None:
            return True
        if owner[0] != filename and (legacy_owner is None or owner[0] != legacy_owner):
            return False
        # ONTO-DERIVE-01 (F-d): the same SQL source pulled into another Space is
        # another owner. Keyed on the source alone, Space B's pull rewrote Space
        # A's table and re-tagged it B's, so A's grant and stored ontology
        # pointed at rows it no longer owned.
        return not space_scoped or _canonical_space(owner[1]) == (space_id or None)

    first = _owner(stem)
    if _mine(first):
        return stem, None
    key = f"{filename}|{space_id or ''}" if space_scoped else filename
    suffix = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
    alt = f"{stem[:31]}_{suffix}"
    assert first is not None
    held = first[0] if not space_scoped or first[0] != filename else f"{first[0]} (another Space)"
    if not _mine(_owner(alt)):
        raise ValueError(f"bronze names {stem!r} and {alt!r} are both held by other sources")
    return alt, f"name {stem!r} already holds {held!r}{COLLISION_NOTE_SUFFIX}"


def _record_ingest(
    con: duckdb.DuckDBPyConnection,
    *,
    table_name: str,
    filename: str,
    digest: str,
    ingest_id: str,
    space_id: str | None = None,
    row_count: int | None = None,
    truncated: bool | None = None,
    extracted_at: str | None = None,
    source_kind: str | None = None,
) -> None:
    con.execute(f"DELETE FROM {_REGISTRY} WHERE table_name = ?", [table_name])
    kind = source_kind or classify_source_kind(filename)
    stamp = extracted_at or mint_extracted_at()
    # Named columns, not positional VALUES. The registry has been widened three
    # times; a positional insert silently misaligns the moment a column is added.
    # created_at is the same mint so CSV and SQL share one clock; now() is not used.
    con.execute(
        f"INSERT INTO {_REGISTRY} "
        "(table_name, filename, sha256, ingest_id, created_at, space_id, row_count, "
        "truncated, extracted_at, source_kind) "
        "VALUES (?, ?, ?, ?, CAST(? AS TIMESTAMPTZ), ?, ?, ?, ?, ?)",
        [
            table_name,
            filename,
            digest,
            ingest_id,
            stamp,
            space_id,
            row_count,
            truncated,
            stamp,
            kind,
        ],
    )


def claim_source_table_name(
    *,
    stem: str,
    source: str,
    path: Path | None = None,
    space_id: str | None = None,
    reserved: dict[str, tuple[Any, Any]] | None = None,
) -> tuple[str, str | None]:
    """Reserve a bronze name for a SQL-sourced table without taking another table's.

    The connector's name sanitiser is lossy: ``dbo.a-b`` and ``dbo.a_b`` both become
    ``dbo_a_b``, and any two names sharing a 60-character prefix collide. The parked
    connector wrote straight to that name, so the second pull DROPped the first while the
    receipt reported both as landed - a silent overwrite (R-0011). The file path already
    had the answer in ``_claim_table_name``: same stem held by a *different* source gets a
    suffix and a note. This is that claim, keyed on the credential-free source string.

    Returns ``(table_name, collision_note)``. The note is ``None`` when nothing collided.
    """
    db = ensure_demo_warehouse(path or warehouse_path())
    con = connect_file(db, write=True)
    try:
        ensure_lake_schemas(con)
        _ensure_registry(con)
        return _claim_table_name(
            con,
            stem=ident_safe(stem),
            filename=source,
            digest="",
            space_scoped=True,
            space_id=_canonical_space(space_id),
            reserved=reserved,
        )
    finally:
        con.close()


def _canonical_space(space_id: str | None) -> str | None:
    if not space_id:
        return None
    from dms_executor.demo_grants import canonical_space_id

    return canonical_space_id(space_id)


def record_source_pull(
    *,
    table_name: str,
    source: str,
    ingest_id: str,
    row_count: int,
    truncated: bool,
    space_id: str | None = None,
    path: Path | None = None,
    extracted_at: str | None = None,
    untyped_numeric: list[str] | None = None,
    source_name: str | None = None,
    column_sources: dict[str, str] | None = None,
) -> str:
    """Name the SQL source a bronze table was pulled from (DR-0005 part 4).

    The registry was built for files: ``filename`` and a content ``sha256``. A SQL pull
    has neither, and the parked connector wrote none of this, so a SQL-sourced table
    carried row provenance (``_src``) and no source provenance - half an answer.

    ``filename`` holds the credential-free source string
    (``sqlserver://`` / ``mysql://`` / ``postgresql://host:port/db#schema.table``).
    ``sha256`` holds a fingerprint of the pull - source, row count, truncation -
    so a re-pull that landed a different number of rows is detectable as a
    different ingest rather than silently the same one.
    ``extracted_at`` / ``source_kind`` / ``row_count`` / ``truncated`` are real columns
    (widened, not a sidecar) because a one-way fingerprint cannot be read back.

    Lives here, not in the connector, because the connector must never hold a DuckDB
    handle: extract-only is asserted on its source text
    (``tests/invariants/test_extract_only.py``).
    """
    db = ensure_demo_warehouse(path or warehouse_path())
    con = connect_file(db, write=True)
    try:
        prepare_pull_registry(con)
        return record_pull_in(
            con,
            table_name=table_name,
            source=source,
            ingest_id=ingest_id,
            row_count=row_count,
            truncated=truncated,
            space_id=space_id,
            extracted_at=extracted_at,
            untyped_numeric=untyped_numeric,
            source_name=source_name,
            column_sources=column_sources,
        )
    finally:
        con.close()


def prepare_pull_registry(con: Any) -> None:
    """The schemas and registry columns a pull writes to. Not part of the pull's swap."""
    ensure_lake_schemas(con)
    _ensure_registry(con)


def record_pull_in(
    con: Any,
    *,
    table_name: str,
    source: str,
    ingest_id: str,
    row_count: int,
    truncated: bool,
    space_id: str | None = None,
    extracted_at: str | None = None,
    untyped_numeric: list[str] | None = None,
    source_name: str | None = None,
    column_sources: dict[str, str] | None = None,
) -> str:
    """``record_source_pull`` on a connection the caller holds, so rows and
    provenance land together or not at all."""
    fingerprint = hashlib.sha256(
        f"{source}|rows={row_count}|truncated={truncated}".encode()
    ).hexdigest()
    _record_ingest(
        con,
        table_name=table_name,
        filename=source,
        digest=fingerprint,
        ingest_id=ingest_id,
        space_id=space_id,
        row_count=row_count,
        truncated=truncated,
        extracted_at=extracted_at or mint_extracted_at(),
        source_kind="sql",
    )
    con.execute(
        f"UPDATE {_REGISTRY} SET untyped_numeric = ? WHERE table_name = ?",
        [",".join(untyped_numeric or []) or None, table_name],
    )
    if unicode_ident_enabled() and (source_name is not None or column_sources):
        _write_source_names(con, table_name, source_name, column_sources)
    return fingerprint


def lookup_ingest_watermarks(*, path: Path | None) -> dict[str, dict[str, Any]]:
    """One read-only pass over the registry. Does not seed a warehouse (P-DMS-34).

    ``path`` is required (pass ``warehouse_path()`` when the default lake is
    the one you mean). Omitting it used to read the process default file and
    miss the Space warehouse under test.
    """
    db = path or warehouse_path()
    if not Path(db).is_file():
        return {}
    from dms_executor.lake_registry import (
        ServingDeadlineExceeded,
        ServingDeadlineReserve,
        ServingLeaseCap,
        ServingLeaseQueueFull,
        ServingWaitCancelled,
        serving_lease_blocked,
    )

    # The ask already failed to take a lease. Do not wait the cap out again.
    if serving_lease_blocked():
        return {}
    try:
        con = connect_serving(db)
    except (
        ServingLeaseCap,
        ServingLeaseQueueFull,
        ServingWaitCancelled,
        ServingDeadlineReserve,
    ):
        return {}
    try:
        rows = con.execute(
            f"SELECT table_name, filename, extracted_at, truncated, source_kind, row_count "
            f"FROM {_REGISTRY}"
        ).fetchall()
    except (ServingDeadlineExceeded, ServingWaitCancelled):
        raise
    except Exception:  # noqa: BLE001 - registry or columns may not exist yet
        return {}
    finally:
        con.close()
    out: dict[str, dict[str, Any]] = {}
    for name, filename, extracted_at, truncated, source_kind, row_count in rows:
        rec = {
            "source": None if filename is None else str(filename),
            "extracted_at": None if extracted_at is None else str(extracted_at),
            "truncated": None if truncated is None else bool(truncated),
            "row_count": None if row_count is None else int(row_count),
            "source_kind": source_kind or classify_source_kind(
                None if filename is None else str(filename)
            ),
        }
        for alias in (name, f"bronze.{name}", f"bronze:{name}"):
            out[alias] = rec
    return out


def stamp_contributing_source_watermarks(
    sources: list[dict[str, Any]],
    *,
    path: Path | None,
) -> list[dict[str, Any]]:
    """Attach extracted_at / source_kind after Cortex normalisation. Unknown -> null."""
    marks = lookup_ingest_watermarks(path=path)
    stamped: list[dict[str, Any]] = []
    for src in sources:
        item = dict(src)
        container = str(item.get("container") or "")
        rec = marks.get(container)
        if rec is None and container.startswith("bronze:"):
            rec = marks.get(container.removeprefix("bronze:"))
        if rec is None and container.startswith("bronze."):
            rec = marks.get(container.removeprefix("bronze."))
        if rec is None and "." in container:
            rec = marks.get(container.rsplit(".", 1)[-1])
        item["extracted_at"] = rec["extracted_at"] if rec else None
        item["source_kind"] = rec["source_kind"] if rec else None
        if rec and rec.get("truncated"):
            # CONNECT-TRUTH-01 (#762): the landing hit its row cap, so this
            # table is a prefix of the source. Only set when true, so a whole
            # landing's source card is unchanged.
            item["truncated"] = True
            item["landed_rows"] = rec.get("row_count")
        stamped.append(item)
    return stamped


def _write_source_names(
    con: duckdb.DuckDBPyConnection,
    table_name: str,
    source_name: str | None,
    column_sources: dict[str, str] | None,
) -> None:
    """Store the original names beside the landed ASCII identifiers."""
    if not unicode_ident_enabled():
        return
    payload = None
    if column_sources:
        payload = json.dumps(column_sources, ensure_ascii=False, sort_keys=True)
    con.execute(
        f"UPDATE {_REGISTRY} SET source_name = ?, column_sources = ? WHERE table_name = ?",
        [source_name, payload, table_name],
    )


def _rewrite_unicode_columns(
    con: duckdb.DuckDBPyConnection, table: str
) -> dict[str, str]:
    """Rename non-ASCII columns on a bronze staging table. ``{landed: source}``."""
    rows = con.execute(
        """
        SELECT column_name FROM information_schema.columns
        WHERE table_schema = 'bronze' AND table_name = ?
        ORDER BY ordinal_position
        """,
        [table],
    ).fetchall()
    names = [str(row[0]) for row in rows]
    keep = {"_src", "_ingest_id"}
    used = {name.lower() for name in names}
    mapping: dict[str, str] = {}
    for name in names:
        if name in keep:
            continue
        landed = ident_safe(name) if has_non_ascii(name) else name
        base, n = landed, 2
        # ponytail: an 8-hex clash inside one table gets a numeric tail.
        # Ceiling: one table. Upgrade: longer digest if a warehouse ever hits it.
        while landed.lower() in used and landed.lower() != name.lower():
            landed = f"{base}_{n}"
            n += 1
        if landed != name:
            used.discard(name.lower())
            con.execute(
                f"ALTER TABLE bronze.{quote_ident(table)} "
                f"RENAME COLUMN {quote_ident(name)} TO {quote_ident(landed)}"
            )
        used.add(landed.lower())
        mapping[landed] = name
    return mapping


def column_source_maps(con: duckdb.DuckDBPyConnection) -> dict[str, dict[str, str]]:
    """``{table: {landed identifier: original header}}`` from the registry."""
    if not unicode_ident_enabled():
        return {}
    try:
        rows = con.execute(
            f"SELECT table_name, column_sources FROM {_REGISTRY}"
        ).fetchall()
    except Exception:  # noqa: BLE001 - registry or the column may not exist yet
        return {}
    out: dict[str, dict[str, str]] = {}
    for table_name, raw in rows:
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            out[str(table_name)] = {str(key): str(val) for key, val in parsed.items()}
    return out


def load_column_source_index(path: Path | None = None) -> dict[str, str]:
    """Flat ``{landed identifier: original header}`` for answer headers."""
    if not unicode_ident_enabled():
        return {}
    db = Path(path or warehouse_path())
    if not db.is_file():
        return {}
    try:
        con = connect_serving(db)
    except Exception:  # noqa: BLE001 - a locked or missing lake has no labels
        return {}
    try:
        grouped = column_source_maps(con)
    finally:
        con.close()
    flat: dict[str, str] = {}
    for mapping in grouped.values():
        flat.update(mapping)
    return flat


def relabel_row_headers(
    rows: list[dict[str, Any]], *, path: Path | None = None
) -> list[dict[str, Any]]:
    """Show the original header on answer rows. Flag off returns ``rows`` unchanged."""
    if not unicode_ident_enabled() or not rows:
        return rows
    mapping = load_column_source_index(path)
    if not mapping:
        return rows
    changed = False
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            out.append(row)
            continue
        new: dict[str, Any] = {}
        row_changed = False
        for key, value in row.items():
            label = mapping.get(str(key), str(key))
            if label in new:
                label = str(key)
            if label != key:
                row_changed = True
            new[label] = value
        out.append(new if row_changed else row)
        changed = changed or row_changed
    return out if changed else rows


_OFF_LAKE_STAGE_BYTES = 1 * 1024 * 1024
_PUBLISH_SLICE_ROWS = 1_500_000
_FILE_SCAN_CHUNK_BYTES = 1024 * 1024


def _inspect_csv_file(csv_path: Path) -> tuple[bool, str, str | None, bool]:
    """Stream-inspect ``csv_path`` in bounded chunks without loading the whole file.

    Returns ``(is_empty, sha256_hex_without_bom, personal_first_row_kind, has_nul)``.
    """
    digest = hashlib.sha256()
    has_non_ws = False
    has_nul = False
    first_chunk = b""
    with csv_path.open("rb") as handle:
        head3 = handle.read(3)
        body_prefix = b"" if head3 == b"\xef\xbb\xbf" else head3
        if body_prefix:
            digest.update(body_prefix)
            if body_prefix.strip():
                has_non_ws = True
            if b"\x00" in body_prefix:
                has_nul = True
        first_chunk = body_prefix + handle.read(_FILE_SCAN_CHUNK_BYTES)
        if first_chunk[len(body_prefix) :]:
            rest = first_chunk[len(body_prefix) :]
            digest.update(rest)
            if not has_non_ws and rest.strip():
                has_non_ws = True
            if not has_nul and b"\x00" in rest:
                has_nul = True
        while True:
            chunk = handle.read(_FILE_SCAN_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
            if not has_non_ws and chunk.strip():
                has_non_ws = True
            if not has_nul and b"\x00" in chunk:
                has_nul = True

    if not has_non_ws:
        return True, digest.hexdigest(), None, has_nul

    prefix_text = (
        first_chunk.decode("utf-8", errors="replace")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
    )
    personal = personal_first_row(prefix_text)
    return False, digest.hexdigest(), personal, has_nul


def _transcode_utf8_replace(src: Path, dst: Path) -> None:
    """Stream-replace invalid UTF-8 sequences in 1 MiB chunks."""
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    with src.open("rb") as reader, dst.open("w", encoding="utf-8", newline="") as writer:
        first = True
        while True:
            chunk = reader.read(_FILE_SCAN_CHUNK_BYTES)
            if not chunk:
                tail = decoder.decode(b"", final=True)
                if tail:
                    writer.write(tail)
                break
            if first and chunk.startswith(b"\xef\xbb\xbf"):
                chunk = chunk[3:]
            first = False
            text = decoder.decode(chunk, final=False)
            if text:
                writer.write(text)


def _build_staged_csv_table(
    con: Any,
    csv_path: Path,
    target_rel: str,
    *,
    header: str,
    ref_id: str,
    ingest_id: str,
) -> tuple[dict[str, str], list[str]]:
    """Read ``csv_path`` into ``target_rel`` with exact decimal typing and ``_src``."""
    sql_path = csv_path.as_posix().replace("'", "''")
    desc_rows = con.execute(
        f"""
        DESCRIBE SELECT * FROM read_csv(
          '{sql_path}', header := {header}, auto_detect := true,
          delim := ',', quote := '\"', sample_size := -1
        )
        """
    ).fetchall()
    col_names = [str(r[0]) for r in desc_rows]
    float_cols = [str(r[0]) for r in desc_rows if str(r[1]).upper() in _FLOAT_SNIFFED]
    text_types = ", ".join("'" + c.replace("'", "''") + "': 'VARCHAR'" for c in float_cols)
    typed = f", types := {{{text_types}}}" if text_types else ""

    con.execute("DROP TABLE IF EXISTS _raw_csv")
    try:
        con.execute(
            f"""
            CREATE TEMP TABLE _raw_csv AS
            SELECT * FROM read_csv(
              '{sql_path}',
              header := {header},
              auto_detect := true,
              delim := ',',
              quote := '\"',
              sample_size := -1{typed}
            )
            """
        )

        kept_float: dict[str, str] = {}
        float_exprs: dict[str, str] = {}
        if float_cols:
            plain = r"[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)"
            agg_parts: list[str] = []
            for col in float_cols:
                q = quote_ident(col)
                t = f"trim({q})"
                agg_parts.append(
                    f"COUNT(*) FILTER (WHERE {q} IS NOT NULL "
                    f"AND NOT regexp_full_match({t}, '{plain}')), "
                    f"COALESCE(MAX(length(split_part({t}, '.', 2))) "
                    f"FILTER (WHERE {q} IS NOT NULL), 0), "
                    f"COALESCE(MAX(length(ltrim(split_part({t}, '.', 1), '+-'))) "
                    f"FILTER (WHERE {q} IS NOT NULL), 0)"
                )
            stats = con.execute(f"SELECT {', '.join(agg_parts)} FROM _raw_csv").fetchone()
            for idx, col in enumerate(float_cols):
                q = quote_ident(col)
                bad = int(stats[3 * idx]) if stats else 1
                scale = int(stats[3 * idx + 1]) if stats else 0
                whole = int(stats[3 * idx + 2]) if stats else 0
                why: str | None = None
                if bad:
                    why = "a value is not a plain decimal (exponent, nan, hex or text)"
                elif scale > CSV_DECIMAL_MAX_SCALE:
                    why = f"scale {scale} is over {CSV_DECIMAL_MAX_SCALE}"
                elif whole + scale > 38:
                    why = f"a value has {whole + scale} digits; DECIMAL holds 38"
                if why:
                    kept_float[col] = why
                    float_exprs[col] = f"CAST(r.{q} AS DOUBLE) AS {q}"
                else:
                    target = f"DECIMAL(38,{scale})"
                    float_exprs[col] = f"CAST(trim(r.{q}) AS {target}) AS {q}"

        select_cols = [
            float_exprs[col] if col in float_exprs else f"r.{quote_ident(col)}"
            for col in col_names
        ]
        has_user_rowid = any(c.lower() == "rowid" for c in col_names)
        row_expr = (
            "row_number() OVER ()::INTEGER" if has_user_rowid else "(r.rowid + 1)::INTEGER"
        )
        projected = ", ".join(select_cols)
        select_prefix = f"{projected}," if projected else ""
        con.execute(
            f"""
            CREATE TABLE {target_rel} AS
            SELECT
              {select_prefix}
              [{{'ref_id': '{ref_id}', 'row': {row_expr}}}] AS _src,
              '{ingest_id}'::VARCHAR AS _ingest_id
            FROM _raw_csv AS r
            """
        )
    finally:
        try:
            con.execute("DROP TABLE IF EXISTS _raw_csv")
        except Exception:  # noqa: BLE001
            pass
    return kept_float, col_names


def _build_staged_with_utf8_fallback(
    con: Any,
    csv_path: Path,
    target_rel: str,
    *,
    header: str,
    ref_id: str,
    ingest_id: str,
    has_nul: bool,
    scratch_dir: Path,
) -> tuple[dict[str, str], list[str], Path]:
    """Run ``_build_staged_csv_table``, streaming UTF-8 replacement only if needed."""
    try:
        kept, cols = _build_staged_csv_table(
            con,
            csv_path,
            target_rel,
            header=header,
            ref_id=ref_id,
            ingest_id=ingest_id,
        )
        return kept, cols, csv_path
    except Exception as exc:  # noqa: BLE001
        if has_nul or "unicode" not in str(exc).lower():
            raise
        repaired = scratch_dir / f"_utf8_{ingest_id}.csv"
        _transcode_utf8_replace(csv_path, repaired)
        try:
            kept, cols = _build_staged_csv_table(
                con,
                repaired,
                target_rel,
                header=header,
                ref_id=ref_id,
                ingest_id=ingest_id,
            )
            return kept, cols, repaired
        except Exception:
            repaired.unlink(missing_ok=True)
            raise


def ingest_csv_file(
    *,
    filename: str,
    file_path: Path,
    path: Path | None = None,
    table_name: str | None = None,
    space_id: str | None = None,
    claim_name: str | None = None,
    owner: str | None = None,
) -> IngestReceipt:
    """Stream-ingest a CSV file on disk into ``bronze.<table>`` with bounded memory."""
    return ingest_csv_bytes(
        filename=filename,
        file_path=file_path,
        path=path,
        table_name=table_name,
        space_id=space_id,
        claim_name=claim_name,
        owner=owner,
    )


def ingest_csv_bytes(
    *,
    filename: str,
    data: bytes | None = None,
    file_path: Path | None = None,
    path: Path | None = None,
    table_name: str | None = None,
    space_id: str | None = None,
    claim_name: str | None = None,
    owner: str | None = None,
) -> IngestReceipt:
    """Write CSV into bronze.<table> with _src array provenance.

    Accepts either ``file_path`` on disk (zero whole-file copy in memory) or
    in-memory ``data`` bytes.

    ``table_name`` is a fixed name that skips the name claim. ``claim_name`` is a
    proposed name that still goes through it, and ``owner`` is the key the claim
    and the registry record (default ``filename``). A workbook sheet passes
    ``claim_name={stem}_{sheet}`` and ``owner=f"{workbook}#{sheet}"``.

    BRONZE-SPACE-NAME-01 (F-TBD-111, dms#874): the claim is Space-scoped, as the
    SQL-source claim has been since F-d (#316). Keyed on the file name alone, a
    second Space's ``customers.csv`` was "mine", so the swap below DROPped the
    first Space's table and moved its registry row to the second Space. Now the
    same Space re-uploading keeps its name; another Space gets a suffixed name
    and the receipt says so.
    """
    ingest_id = str(uuid.uuid4())
    ref_id = str(uuid.uuid4())
    files_seen = 1
    lower = filename.lower()

    fixed_or_proposed = table_name if table_name is not None else claim_name
    refused = (
        table_name_refusal(fixed_or_proposed) if fixed_or_proposed is not None else None
    )
    if refused:
        return IngestReceipt(
            files_seen=1,
            ingested=0,
            quarantined=1,
            reasons=[{"file": filename, "reason": refused}],
            ingest_id=ingest_id,
            source_ref_id=ref_id,
        )

    db: Path | None = None
    owned_tmp: Path | None = None
    repaired_tmp: Path | None = None
    stage_db: Path | None = None
    stage_tmp_dir: Path | None = None

    try:
        if file_path is not None:
            csv_src = Path(file_path)
            is_empty, digest, personal, has_nul = _inspect_csv_file(csv_src)
        else:
            raw = data or b""
            if raw.startswith(b"\xef\xbb\xbf"):
                raw = raw[3:]
            is_empty = not raw.strip()
            digest = _sha256(raw) if not is_empty else ""
            has_nul = b"\x00" in raw
            personal = None
            csv_src = Path()

        if is_empty:
            return IngestReceipt(
                files_seen=1,
                ingested=0,
                quarantined=1,
                reasons=[{"file": filename, "reason": "empty_file"}],
                ingest_id=ingest_id,
                source_ref_id=ref_id,
            )
        if lower.endswith((".xlsx", ".xls")):
            return IngestReceipt(
                files_seen=1,
                ingested=0,
                quarantined=1,
                reasons=[
                    {
                        "file": filename,
                        "reason": (
                            "xlsx_pending_triage — use batch ingest triage "
                            "(Excel is source-only; no outbound write)"
                        ),
                    }
                ],
                ingest_id=ingest_id,
                source_ref_id=ref_id,
            )
        if not lower.endswith(".csv"):
            return IngestReceipt(
                files_seen=1,
                ingested=0,
                quarantined=1,
                reasons=[{"file": filename, "reason": "unsupported_kind"}],
                ingest_id=ingest_id,
                source_ref_id=ref_id,
            )

        db = ensure_demo_warehouse(path or warehouse_path())
        if file_path is None:
            raw = data or b""
            if raw.startswith(b"\xef\xbb\xbf"):
                raw = raw[3:]
            owned_tmp = db.parent / f"_ingest_{ingest_id}.csv"
            owned_tmp.write_bytes(raw)
            csv_src = owned_tmp
            prefix_text = (
                raw[:_FILE_SCAN_CHUNK_BYTES]
                .decode("utf-8", errors="replace")
                .replace("\r\n", "\n")
                .replace("\r", "\n")
            )
            personal = personal_first_row(prefix_text)

        safe = table_name or claim_name or _safe_table_stem(filename)
        owner_key = owner or filename
        canon_space = _canonical_space(space_id)
        collision_note: str | None = None
        column_sources: dict[str, str] = {}
        table_source: str | None = None
        table_qual = f"bronze.{safe}"
        header_note: str | None = None
        header = "false" if personal else "true"
        staging = f"_ing_{ingest_id.replace('-', '')[:16]}"
        csv_size = csv_src.stat().st_size

        if csv_size < _OFF_LAKE_STAGE_BYTES:
            con = connect_file(db, write=True)
            try:
                if personal:
                    header_note = "csv_header_personal"
                elif csv_header_detected(con, csv_src) is False:
                    header_note = "csv_header_unconfirmed"
                ensure_lake_schemas(con)
                _ensure_registry(con)
                if table_name is None:
                    safe, collision_note = _claim_table_name(
                        con,
                        stem=safe,
                        filename=owner_key,
                        digest=digest,
                        space_scoped=True,
                        space_id=canon_space,
                        legacy_owner=filename if owner_key != filename else None,
                    )
                    table_qual = f"bronze.{safe}"
                con.execute(f'DROP TABLE IF EXISTS bronze."{staging}"')
                kept_float, _cols, used_csv = _build_staged_with_utf8_fallback(
                    con,
                    csv_src,
                    f'bronze."{staging}"',
                    header=header,
                    ref_id=ref_id,
                    ingest_id=ingest_id,
                    has_nul=has_nul,
                    scratch_dir=db.parent,
                )
                if used_csv != csv_src:
                    repaired_tmp = used_csv
                if unicode_ident_enabled():
                    table_source = Path(filename).stem
                    column_sources = _rewrite_unicode_columns(con, staging)
                con.execute("BEGIN TRANSACTION")
                try:
                    con.execute(f'DROP TABLE IF EXISTS bronze."{safe}"')
                    con.execute(f'ALTER TABLE bronze."{staging}" RENAME TO "{safe}"')
                    _record_ingest(
                        con,
                        table_name=safe,
                        filename=owner_key,
                        digest=digest,
                        ingest_id=ingest_id,
                        space_id=canon_space,
                    )
                    if unicode_ident_enabled():
                        _write_source_names(con, safe, table_source, column_sources)
                except Exception:  # noqa: BLE001
                    con.execute("ROLLBACK")
                    raise
                con.execute("COMMIT")
                n = scalar_int(con.execute(f'SELECT COUNT(*) FROM bronze."{safe}"').fetchone())
                # DMS-JOBS-01: summary tables that read this table are rebuilt on the
                # same write lease. Flag off returns before touching ``con``. A failed
                # rebuild is marked stale on the rollup and never fails the ingest.
                try:
                    from dms_executor.summary_tables import refresh_on_ingest

                    refresh_on_ingest(con, [table_qual], ingest_id=ingest_id)
                except Exception:  # noqa: BLE001
                    pass
            except IngestWaitTimeout:
                raise
            except Exception as exc:  # noqa: BLE001
                try:
                    con.execute(f'DROP TABLE IF EXISTS bronze."{staging}"')
                except Exception:  # noqa: BLE001
                    pass
                return IngestReceipt(
                    files_seen=files_seen,
                    ingested=0,
                    quarantined=1,
                    reasons=[{"file": filename, "reason": f"parse_error:{exc}"[:200]}],
                    ingest_id=ingest_id,
                    source_ref_id=ref_id,
                )
            finally:
                con.close()
        else:
            # Stage off-lake so CSV sniffing, decimal checks, and column casts
            # hold zero write lock on the serving warehouse.
            stage_db = db.parent / f"_stage_{ingest_id}.duckdb"
            stage_tmp_dir = db.parent / f"_duck_tmp_{ingest_id}"
            mem_limit = lake_memory_limit()
            try:
                scon = connect_file(stage_db, write=True)
                try:
                    scon.execute("SET enable_progress_bar=false")
                    scon.execute(f"SET memory_limit='{mem_limit}'")
                    scon.execute(f"SET temp_directory='{stage_tmp_dir.as_posix()}'")
                    if personal:
                        header_note = "csv_header_personal"
                    elif csv_header_detected(scon, csv_src) is False:
                        header_note = "csv_header_unconfirmed"
                    scon.execute("CREATE SCHEMA IF NOT EXISTS bronze")
                    kept_float, col_names, used_csv = _build_staged_with_utf8_fallback(
                        scon,
                        csv_src,
                        f'bronze."{staging}"',
                        header=header,
                        ref_id=ref_id,
                        ingest_id=ingest_id,
                        has_nul=has_nul,
                        scratch_dir=db.parent,
                    )
                    if used_csv != csv_src:
                        repaired_tmp = used_csv
                    if unicode_ident_enabled():
                        table_source = Path(filename).stem
                        column_sources = _rewrite_unicode_columns(scon, staging)
                    staged_rows = scalar_int(
                        scon.execute(f'SELECT COUNT(*) FROM bronze."{staging}"').fetchone()
                    )
                finally:
                    scon.close()

                stg_sql = stage_db.as_posix().replace("'", "''")
                can_slice = staged_rows > _PUBLISH_SLICE_ROWS and not any(
                    c.lower() == "rowid" for c in col_names
                )
                created_on_lake = False
                try:
                    if can_slice:
                        for offset in range(0, staged_rows, _PUBLISH_SLICE_ROWS):
                            end_row = offset + _PUBLISH_SLICE_ROWS
                            with connect_file(db, write=True) as con:
                                con.execute("SET enable_progress_bar=false")
                                con.execute(f"SET memory_limit='{mem_limit}'")
                                ensure_lake_schemas(con)
                                con.execute(f"ATTACH '{stg_sql}' AS _ing_stg (READ_ONLY)")
                                try:
                                    if offset == 0:
                                        con.execute(f'DROP TABLE IF EXISTS bronze."{staging}"')
                                        con.execute(
                                            f'CREATE TABLE bronze."{staging}" AS '
                                            f'SELECT * FROM _ing_stg.bronze."{staging}" '
                                            f"WHERE rowid >= {offset} AND rowid < {end_row}"
                                        )
                                        created_on_lake = True
                                    else:
                                        con.execute(
                                            f'INSERT INTO bronze."{staging}" '
                                            f'SELECT * FROM _ing_stg.bronze."{staging}" '
                                            f"WHERE rowid >= {offset} AND rowid < {end_row}"
                                        )
                                finally:
                                    con.execute("DETACH _ing_stg")

                    with connect_file(db, write=True) as con:
                        con.execute("SET enable_progress_bar=false")
                        con.execute(f"SET memory_limit='{mem_limit}'")
                        ensure_lake_schemas(con)
                        _ensure_registry(con)
                        if table_name is None:
                            safe, collision_note = _claim_table_name(
                                con,
                                stem=safe,
                                filename=owner_key,
                                digest=digest,
                                space_scoped=True,
                                space_id=canon_space,
                                legacy_owner=filename if owner_key != filename else None,
                            )
                            table_qual = f"bronze.{safe}"
                        if not can_slice:
                            con.execute(f'DROP TABLE IF EXISTS bronze."{staging}"')
                            con.execute(f"ATTACH '{stg_sql}' AS _ing_stg (READ_ONLY)")
                            try:
                                con.execute(
                                    f'CREATE TABLE bronze."{staging}" AS '
                                    f'SELECT * FROM _ing_stg.bronze."{staging}"'
                                )
                                created_on_lake = True
                            finally:
                                con.execute("DETACH _ing_stg")
                        con.execute("BEGIN TRANSACTION")
                        try:
                            con.execute(f'DROP TABLE IF EXISTS bronze."{safe}"')
                            con.execute(f'ALTER TABLE bronze."{staging}" RENAME TO "{safe}"')
                            _record_ingest(
                                con,
                                table_name=safe,
                                filename=owner_key,
                                digest=digest,
                                ingest_id=ingest_id,
                                space_id=canon_space,
                            )
                            if unicode_ident_enabled():
                                _write_source_names(con, safe, table_source, column_sources)
                        except Exception:  # noqa: BLE001
                            con.execute("ROLLBACK")
                            raise
                        con.execute("COMMIT")
                        created_on_lake = False
                        n = scalar_int(
                            con.execute(f'SELECT COUNT(*) FROM bronze."{safe}"').fetchone()
                        )
                        # DMS-JOBS-01: summary tables that read this table are rebuilt on the
                        # same write lease. Flag off returns before touching ``con``. A failed
                        # rebuild is marked stale on the rollup and never fails the ingest.
                        try:
                            from dms_executor.summary_tables import refresh_on_ingest

                            refresh_on_ingest(con, [table_qual], ingest_id=ingest_id)
                        except Exception:  # noqa: BLE001
                            pass
                except BaseException as exc:
                    if created_on_lake and not isinstance(exc, IngestWaitTimeout):
                        try:
                            with connect_file(db, write=True) as cleanup_con:
                                cleanup_con.execute(f'DROP TABLE IF EXISTS bronze."{staging}"')
                        except Exception:  # noqa: BLE001
                            pass
                    raise
            except IngestWaitTimeout:
                raise
            except Exception as exc:  # noqa: BLE001
                return IngestReceipt(
                    files_seen=files_seen,
                    ingested=0,
                    quarantined=1,
                    reasons=[{"file": filename, "reason": f"parse_error:{exc}"[:200]}],
                    ingest_id=ingest_id,
                    source_ref_id=ref_id,
                )
    finally:
        if owned_tmp is not None:
            owned_tmp.unlink(missing_ok=True)
        if repaired_tmp is not None:
            repaired_tmp.unlink(missing_ok=True)
        if stage_db is not None:
            forget_lake(stage_db)
            stage_db.unlink(missing_ok=True)
            Path(f"{stage_db}.wal").unlink(missing_ok=True)
        if stage_tmp_dir is not None:
            shutil.rmtree(stage_tmp_dir, ignore_errors=True)

    if space_id:
        try:
            from dms_executor.schema_context import note_serving_source

            note_serving_source(db, space_id)
        except Exception:  # noqa: BLE001 -- ingest must not fail closed on the index
            pass
    return IngestReceipt(
        files_seen=files_seen,
        ingested=n,
        quarantined=0,
        reasons=[
            {"file": filename, "reason": note}
            for note in (
                collision_note,
                header_note,
                *(f"column {col} kept DOUBLE: {why}" for col, why in kept_float.items()),
            )
            if note
        ],
        ingest_id=ingest_id,
        source_ref_id=ref_id,
        table=table_qual,
        source_name=table_source,
        column_sources=column_sources or None,
    )


#: Largest scale a CSV decimal column is typed with (dms#540 acceptance 1).
CSV_DECIMAL_MAX_SCALE = 18
_FLOAT_SNIFFED = frozenset({"DOUBLE", "FLOAT", "REAL"})


def _sniffed_float_columns(con: Any, csv_path: Path, header: str) -> list[str]:
    """Columns DuckDB's CSV sniffer would type as a binary float."""
    rows = con.execute(
        f"""
        DESCRIBE SELECT * FROM read_csv(
          '{csv_path.as_posix()}', header := {header}, auto_detect := true,
          delim := ',', quote := '\"', sample_size := -1
        )
        """
    ).fetchall()
    return [str(r[0]) for r in rows if str(r[1]).upper() in _FLOAT_SNIFFED]


def _type_float_columns(con: Any, rel: str, cols: list[str]) -> dict[str, str]:
    """Type each column (read as text) DECIMAL(38, s), or DOUBLE with the reason.

    DECIMAL only when every non-NULL value is a plain decimal (``-12.50``)
    and the largest scale is at most ``CSV_DECIMAL_MAX_SCALE``. Anything else
    (an exponent, ``nan``, a wider scale) keeps the type the sniffer gave it,
    and the reason is returned for the receipt. Nothing is rounded.
    """
    kept: dict[str, str] = {}
    plain = r"[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)"
    for col in cols:
        q = '"' + col.replace('"', '""') + '"'
        t = f"trim({q})"
        row = con.execute(
            f"SELECT COUNT(*) FILTER (WHERE NOT regexp_full_match({t}, '{plain}')), "
            f"COALESCE(MAX(length(split_part({t}, '.', 2))), 0), "
            f"COALESCE(MAX(length(ltrim(split_part({t}, '.', 1), '+-'))), 0) "
            f"FROM {rel} WHERE {q} IS NOT NULL"
        ).fetchone()
        bad, scale, whole = (int(v) for v in row) if row else (1, 0, 0)
        why = None
        if bad:
            why = "a value is not a plain decimal (exponent, nan, hex or text)"
        elif scale > CSV_DECIMAL_MAX_SCALE:
            why = f"scale {scale} is over {CSV_DECIMAL_MAX_SCALE}"
        elif whole + scale > 38:
            why = f"a value has {whole + scale} digits; DECIMAL holds 38"
        if why:
            # CAST, not TRY_CAST: a value DOUBLE cannot read fails the ingest,
            # as it did before, rather than landing as NULL.
            con.execute(f"ALTER TABLE {rel} ALTER {q} TYPE DOUBLE USING CAST({q} AS DOUBLE)")
            kept[col] = why
            continue
        target = f"DECIMAL(38,{scale})"
        con.execute(f"ALTER TABLE {rel} ALTER {q} TYPE {target} USING CAST({t} AS {target})")
    return kept


_INT64_MIN, _INT64_MAX = -(2**63), 2**63 - 1


def _varchar_text(value: Any) -> str | None | bool:
    """The text DuckDB's VARCHAR cast gives ``value`` on the executemany path.

    Returns ``False`` for a value whose cast is not reproduced here exactly, so the
    caller keeps the row-at-a-time path for that table (FDE-BULK-LAND-01). Covered
    shapes were checked against DuckDB's own cast: str, int64, naive datetime,
    date, finite plain-notation float and Decimal (``-0.00`` lands as ``0.00``).
    """
    if value is None:
        return None
    kind = type(value)
    if kind is str:
        return value
    if kind is int:
        return str(value) if _INT64_MIN <= value <= _INT64_MAX else False
    if kind is datetime:
        if value.tzinfo is not None:
            return False
        text = value.strftime("%Y-%m-%d %H:%M:%S")
        if value.microsecond:
            text += f".{value.microsecond:06d}".rstrip("0")
        return text
    if kind is date:
        return value.isoformat()
    if kind is float:
        text = repr(value)
        return False if ("e" in text or "n" in text) else text
    if kind is Decimal:
        if not value.is_finite():
            return False
        text = str(abs(value) if value.is_zero() else value)
        return False if "E" in text else text
    return False


def _bulk_text_columns(rows: list[list[Any]], width: int) -> list[list[str | None]] | None:
    """Column-major text for a columnar insert, or None to keep executemany."""
    cols: list[list[str | None]] = [[] for _ in range(width)]
    for row in rows:
        if len(row) != width:
            return None
        for i, value in enumerate(row):
            text = _varchar_text(value)
            if text is False:
                return None
            cols[i].append(text)  # type: ignore[arg-type]
    return cols


def _insert_text_columns(con: Any, cols: list[list[str | None]], names: list[str]) -> None:
    """One INSERT ... SELECT from an Arrow table. Row order is preserved, so the
    ``row_number()`` provenance below numbers rows as the executemany path did."""
    import pyarrow as pa

    batch = pa.table({f"c{i}": pa.array(col, type=pa.string()) for i, col in enumerate(cols)})
    con.register("_bronze_bulk", batch)
    try:
        con.execute("INSERT INTO _bronze_raw SELECT * FROM _bronze_bulk")
    finally:
        con.unregister("_bronze_bulk")


def write_bronze_rows(
    *,
    table: str,
    columns: list[str],
    rows: list[list[Any]],
    ref_id: str | None = None,
    ingest_id: str | None = None,
    path: Path | None = None,
) -> str:
    """Test/helper: write rows into bronze.<table> with provenance."""
    ingest_id = ingest_id or str(uuid.uuid4())
    ref_id = ref_id or str(uuid.uuid4())
    if "." in table:
        schema, name = table.split(".", 1)
    else:
        schema, name = "bronze", table
    if not columns:
        raise ValueError("columns required")
    for part in (schema, name):
        refused = table_name_refusal(part)
        if refused:
            raise ValueError(refused)
    # Every name is quoted (and refused when it cannot be an identifier) BEFORE the lake is
    # opened, so a refused write leaves the existing table in place.
    rel = f"{quote_ident(schema)}.{quote_ident(name)}"
    col_defs = ", ".join(f"{quote_ident(c)} VARCHAR" for c in columns)
    db = ensure_demo_warehouse(path or warehouse_path())
    con = connect_file(db, write=True)
    try:
        ensure_lake_schemas(con)
        con.execute(f"DROP TABLE IF EXISTS {rel}")
        con.execute(f"CREATE TEMP TABLE _bronze_raw ({col_defs})")
        if rows:
            text_cols = _bulk_text_columns(rows, len(columns))
            if text_cols is not None:
                _insert_text_columns(con, text_cols, columns)
            else:
                con.executemany(
                    f"INSERT INTO _bronze_raw VALUES ({', '.join(['?'] * len(columns))})",
                    rows,
                )
        con.execute(
            f"""
            CREATE TABLE {rel} AS
            SELECT
              src.*,
              [{{'ref_id': '{ref_id}', 'row': row_number() OVER ()::INTEGER}}] AS _src,
              '{ingest_id}'::VARCHAR AS _ingest_id
            FROM _bronze_raw AS src
            """
        )
        return f"{schema}.{name}"
    finally:
        con.close()


#: Source DATA_TYPE (lower-cased) -> DuckDB type. Declared types only; anything
#: not listed stays VARCHAR and is named on the receipt.
_INT_TYPES = frozenset(
    {
        "int",
        "integer",
        "int2",
        "int4",
        "int8",
        "smallint",
        "bigint",
        "tinyint",
        "mediumint",
        "serial",
        "bigserial",
        "smallserial",
    }
)
_FLOAT_TYPES = frozenset({"real", "float", "float4", "float8", "double", "double precision"})
_TEXT_TYPES = frozenset(
    {
        "varchar",
        "character varying",
        "text",
        "char",
        "character",
        "nvarchar",
        "nchar",
        "ntext",
        "bpchar",
        "citext",
        "uuid",
        "uniqueidentifier",
        "longtext",
        "mediumtext",
        "tinytext",
        "enum",
    }
)
_DECIMAL_TYPES = frozenset({"numeric", "decimal", "money", "smallmoney", "number"})
_SIMPLE_TYPES = {
    "boolean": "BOOLEAN",
    "bool": "BOOLEAN",
    "bit": "BOOLEAN",
    "date": "DATE",
    "time": "TIME",
    "time without time zone": "TIME",
    "timestamp": "TIMESTAMP",
    "timestamp without time zone": "TIMESTAMP",
    "datetime": "TIMESTAMP",
    "datetime2": "TIMESTAMP",
    "smalldatetime": "TIMESTAMP",
}
#: Kept VARCHAR on purpose (adversary round 4): the driver writes these with the
#: source session's offset (``05:00+08:00``) and a DuckDB TIMESTAMPTZ reads them in
#: the server zone, so a day bucket moves (2024-01-01 becomes 2023-12-31). The text
#: keeps the source's own clock, which is what the pre-typing answers used.
_ZONED_TYPES = frozenset({"timestamptz", "timestamp with time zone", "datetimeoffset"})


def duckdb_type_for(data_type: str, precision: int | None, scale: int | None) -> str | None:
    """The DuckDB type a declared source type lands as, or None to stay VARCHAR."""
    t = " ".join(str(data_type).lower().split())
    if t in _TEXT_TYPES:
        return "VARCHAR"
    if t in _INT_TYPES:
        return "BIGINT"
    if t in _FLOAT_TYPES:
        return "DOUBLE"
    if t in {"money", "smallmoney"}:
        return "DECIMAL(19,4)"
    if t in _DECIMAL_TYPES:
        # DuckDB DECIMAL holds 38 digits. Wider, or undeclared precision
        # (Postgres bare NUMERIC), cannot be held exactly: stays VARCHAR.
        if precision is None or not 1 <= precision <= 38:
            return None
        s = scale or 0
        return f"DECIMAL({precision},{s})" if 0 <= s <= precision else None
    return _SIMPLE_TYPES.get(t)


_NUMERIC_TYPES = _INT_TYPES | _FLOAT_TYPES | _DECIMAL_TYPES


def _bare_decimal(con: Any, rel: str, q: str) -> str | None:
    """DECIMAL(38, s) for an undeclared-precision numeric, or None.

    ``s`` is the largest scale the values carry. Plain decimal notation only (an
    exponent is refused, not reinterpreted); the exactness check in the caller
    still has to pass before anything is converted.
    """
    row = con.execute(
        f"SELECT COUNT(*) FILTER (WHERE NOT regexp_full_match(trim({q}), '-?[0-9]+(\\.[0-9]+)?')), "
        f"COALESCE(MAX(length(split_part(trim({q}), '.', 2))), 0), "
        f"COALESCE(MAX(length(ltrim(split_part(trim({q}), '.', 1), '-'))), 0) "
        f"FROM {rel} WHERE {q} IS NOT NULL"
    ).fetchone()
    if row is None or int(row[0]):
        return None
    scale, whole = int(row[1]), int(row[2])
    if whole + scale > 38 or scale > 38:
        return None
    return f"DECIMAL(38,{scale})"


def type_bronze_columns(
    *,
    table: str,
    declared: dict[str, tuple[str, int | None, int | None]] | None,
    path: Path | None = None,
) -> dict[str, Any]:
    """Give landed bronze columns their source-declared types (dms#277 F-e).

    Rows land as VARCHAR (``write_bronze_rows``), which made every generated
    ``SUM``/``AVG`` over a numeric SQL-source column fail validation: the
    largest known BIRD cost. A column with a mapped declared type is converted
    only if EVERY non-NULL value converts AND, for a numeric target, converts
    to the same number (DuckDB rounds ``'1.5'`` to an integer 2 instead of
    failing). Otherwise it stays VARCHAR and is named, never half-converted.

    ``untyped_numeric`` lists columns declared numeric that stayed VARCHAR; the
    ask path refuses SQL that reads them, because text compares ``'9.50' >
    '100.25'``.
    """
    column_types: dict[str, str] = {}
    untyped: dict[str, str] = {}
    untyped_numeric: list[str] = []
    schema, _, name = table.partition(".")
    rel = f'"{schema}"."{name}"'
    db = ensure_demo_warehouse(path or warehouse_path())
    con = connect_file(db)
    try:
        cols = [
            str(r[0])
            for r in con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()
            if str(r[0]) not in {"_src", "_ingest_id"}
        ]
        for col in cols:
            column_types[col] = "VARCHAR"
            if declared is None:
                untyped[col] = "source did not declare column types"
                continue
            spec = declared.get(col)
            if spec is None:
                untyped[col] = "type not declared"
                continue
            kind = " ".join(str(spec[0]).lower().split())
            numeric = kind in _NUMERIC_TYPES
            q = '"' + col.replace('"', '""') + '"'
            if kind in _ZONED_TYPES:
                untyped[col] = (
                    f"declared {spec[0]!r} kept as source text: a zoned timestamp "
                    "read in the server's zone would move day boundaries"
                )
                continue
            target = duckdb_type_for(*spec)
            if target is None and kind in _DECIMAL_TYPES and spec[1] is None:
                target = _bare_decimal(con, rel, q)
            if target is None:
                untyped[col] = f"declared type {spec[0]!r} has no exact DuckDB type"
                if numeric or kind in {"money", "smallmoney"}:
                    untyped_numeric.append(col)
                continue
            if target == "VARCHAR":
                continue
            exact = (
                f" OR TRY_CAST(TRY_CAST({q} AS {target}) AS DECIMAL(38,18)) "
                f"IS DISTINCT FROM TRY_CAST({q} AS DECIMAL(38,18))"
                if target == "BIGINT" or target.startswith("DECIMAL")
                else ""
            )
            bad = con.execute(
                f"SELECT COUNT(*) FROM {rel} WHERE {q} IS NOT NULL "
                f"AND (TRY_CAST({q} AS {target}) IS NULL{exact})"
            ).fetchone()
            if bad is None or int(bad[0]):
                untyped[col] = (
                    f"{int(bad[0]) if bad else '?'} value(s) do not fit declared {target} exactly"
                )
                if numeric or kind in {"money", "smallmoney"}:
                    untyped_numeric.append(col)
                continue
            con.execute(f"ALTER TABLE {rel} ALTER {q} TYPE {target} USING CAST({q} AS {target})")
            column_types[col] = target
    finally:
        con.close()
    return {
        "column_types": column_types,
        "untyped_columns": untyped,
        "untyped_numeric": untyped_numeric,
    }


def untyped_numeric_columns(tables: set[str], *, path: Path | None = None) -> dict[str, set[str]]:
    """``bronze.<t>`` -> declared-numeric columns that landed VARCHAR, for ``tables``.

    Raises when the registry cannot be read; the caller refuses rather than
    answering over columns it cannot vouch for. A missing warehouse, or a
    registry that has no ``untyped_numeric`` column yet, flags nothing.
    """
    bare = {t.split(".", 1)[-1].lower() for t in tables if t.lower().startswith("bronze.")}
    if not bare:
        return {}
    db = path or warehouse_path()
    if not Path(db).is_file():
        return {}
    # Do not call ensure_demo_warehouse: that reseeds the file the ask just
    # validated, and a demo multi-grain compile then submits against the demo
    # shipments table instead of the caller's.
    con = connect_serving(Path(db))
    try:
        present = con.execute(
            """
            SELECT 1 FROM information_schema.columns
             WHERE table_schema = 'bronze'
               AND table_name = '_ingest_registry'
               AND column_name = 'untyped_numeric'
            """
        ).fetchone()
        if present is None:
            return {}
        rows = con.execute(
            f"SELECT table_name, untyped_numeric FROM {_REGISTRY} "
            "WHERE untyped_numeric IS NOT NULL"
        ).fetchall()
    except duckdb.Error as exc:
        raise RuntimeError("untyped_numeric registry unreadable") from exc
    finally:
        con.close()
    out: dict[str, set[str]] = {}
    for name, cols in rows:
        key = str(name).lower()
        if key in bare and cols:
            out[f"bronze.{key}"] = {c.lower() for c in str(cols).split(",") if c}
    return out


def list_bronze_tables(
    *,
    path: Path | None = None,
    space_id: str | None = None,
) -> list[dict[str, Any]]:
    from dms_executor.demo_grants import canonical_space_id

    canon_space = canonical_space_id(space_id) if space_id else None
    # Serving cursor only. Creating the registry is an ingest write. A missing
    # registry is an empty list, which is what an empty registry would return.
    con = connect_readonly(path)
    try:
        return _list_bronze_rows(con, canon_space)
    except (duckdb.CatalogException, duckdb.BinderException):
        return []
    finally:
        con.close()


def list_source_pulls(
    *,
    space_id: str | None = None,
    path: Path | None = None,
) -> list[dict[str, Any]]:
    """SQL-source pulls for one Space: ``ref``, ``bronze_table``, ``truncated``.

    Re-derive matches a connection to tables already landed from that source.
    Only rows the registry classifies as SQL are returned.
    """
    out: list[dict[str, Any]] = []
    for row in list_bronze_tables(path=path, space_id=space_id):
        kind = row.get("source_kind") or classify_source_kind(
            None if row.get("source") is None else str(row.get("source"))
        )
        if kind != "sql":
            continue
        table = str(row["table"])
        bronze = table if "." in table else f"bronze.{table}"
        out.append(
            {
                "ref": row.get("source"),
                "bronze_table": bronze,
                "truncated": bool(row.get("truncated")),
                "space_id": row.get("space_id"),
            }
        )
    return out


def _list_bronze_rows(
    con: duckdb.DuckDBPyConnection, canon_space: str | None
) -> list[dict[str, Any]]:
    # Internal bookkeeping tables are named with a leading underscore and
    # must not reach the file picker. _ingest_registry used to exist only
    # after a CSV ingest, and now that it is created up front it would
    # otherwise appear as a tickable "file" in Studio.
    if canon_space:
        rows = con.execute(
            f"""
            SELECT t.table_schema, t.table_name, r.space_id
              FROM information_schema.tables t
              INNER JOIN {_REGISTRY} r ON r.table_name = t.table_name
             WHERE ((t.table_schema = 'bronze')
                 OR (t.table_schema = 'main' AND t.table_name LIKE 'bronze_%'))
               AND t.table_name NOT LIKE '\\_%' ESCAPE '\\'
               AND r.space_id = ?
             ORDER BY t.table_schema, t.table_name
            """,
            [canon_space],
        ).fetchall()
    else:
        rows = [
            (*row, None)
            for row in con.execute(
                """
                SELECT table_schema, table_name FROM information_schema.tables
                WHERE ((table_schema = 'bronze')
                    OR (table_schema = 'main' AND table_name LIKE 'bronze_%'))
                  AND table_name NOT LIKE '\\_%' ESCAPE '\\'
                ORDER BY table_schema, table_name
                """
            ).fetchall()
        ]
    watermarks: dict[str, tuple[Any, ...]] = {}
    try:
        for reg in con.execute(
            f"SELECT table_name, filename, extracted_at, truncated, source_kind, group_table "
            f"FROM {_REGISTRY}"
        ).fetchall():
            watermarks[str(reg[0])] = reg
    except Exception:  # noqa: BLE001 - registry missing, or old columns
        try:
            for reg in con.execute(
                f"SELECT table_name, filename, extracted_at, truncated, source_kind "
                f"FROM {_REGISTRY}"
            ).fetchall():
                watermarks[str(reg[0])] = (*reg, None)
        except Exception:  # noqa: BLE001
            watermarks = {}
    out = []
    for schema, name, row_space in rows:
        cnt = scalar_int(con.execute(f'SELECT COUNT(*) FROM "{schema}"."{name}"').fetchone())
        label = f"{schema}.{name}" if schema != "main" else name
        entry: dict[str, Any] = {"table": label, "row_count": cnt}
        if row_space:
            entry["space_id"] = row_space
        wm = watermarks.get(name)
        if wm is not None:
            filename, extracted_at, truncated, source_kind, group_tbl = (
                wm[1],
                wm[2],
                wm[3],
                wm[4],
                wm[5],
            )
            entry["source"] = None if filename is None else str(filename)
            entry["extracted_at"] = None if extracted_at is None else str(extracted_at)
            entry["truncated"] = None if truncated is None else bool(truncated)
            entry["source_kind"] = source_kind or classify_source_kind(
                None if filename is None else str(filename)
            )
            if group_tbl:
                entry["group_table"] = f"bronze.{group_tbl}"
        else:
            entry["source"] = None
            entry["extracted_at"] = None
            entry["truncated"] = None
            entry["source_kind"] = None
        out.append(entry)
    return out


_MONTH_PAT = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_MONTH_YEAR_RE = re.compile(
    rf"^(?:{_MONTH_PAT}(?:\d{{2}}|\d{{4}})?|(?:\d{{2}}|\d{{4}}){_MONTH_PAT})$",
    re.IGNORECASE,
)
_PERIOD_TOKEN_RE = re.compile(
    r"^(?:(?:fy|cy)?(?:\d{2}|\d{4})?(?:q[1-4]|h[1-2]|m(?:0?[1-9]|1[0-2])|"
    r"w(?:0?[1-9]|[1-4]\d|5[0-3]))(?:\d{2}|\d{4})?|(?:fy|cy)(?:\d{2}|\d{4}))$",
    re.IGNORECASE,
)
_GLUED_TAIL_RE = re.compile(
    rf"^([a-z]{{3,}})((?:19|20)\d{{2}}(?:0[1-9]|1[0-2])(?:\d{{2}})?|"
    rf"{_MONTH_PAT}(?:\d{{2}}|\d{{4}})|(?:\d{{2}}|\d{{4}}){_MONTH_PAT}|"
    rf"(?:19|20)\d{{2}}q[1-4]|q[1-4](?:\d{{2}}|\d{{4}}))$",
    re.IGNORECASE,
)
_GENERIC_SHEET_RE = re.compile(r"^(sheet|tab|data|page|table)\d*$", re.IGNORECASE)
_GROUP_PROVENANCE = frozenset({"_src", "_ingest_id", "_source_file", "_lineage"})


def _is_partition_token(tok: str) -> bool:
    low = tok.lower()
    if low.isdigit():
        return True
    if _MONTH_YEAR_RE.match(low):
        return True
    if _PERIOD_TOKEN_RE.match(low):
        return True
    if re.fullmatch(r"[a-z]{1,4}\d+", low):
        return True
    if re.fullmatch(r"\d{2,4}[a-z]\d{1,2}", low):
        return True
    return False


def _strip_partition_tokens(text: str) -> tuple[str, bool, list[str]]:
    tokens = [t.lower() for t in re.split(r"[^A-Za-z0-9]+", text) if t]
    stripped: list[str] = []
    while len(tokens) > 1 and any(any(c.isalpha() for c in t) for t in tokens[:-1]):
        if _is_partition_token(tokens[-1]):
            stripped.append(tokens.pop())
        else:
            break
    if len(tokens) == 1 and not stripped:
        glued = _GLUED_TAIL_RE.match(tokens[0])
        if glued:
            tokens = [glued.group(1).lower()]
            stripped.append(glued.group(2).lower())
    stem = "_".join(tokens) if tokens else "t"
    return stem, bool(stripped), stripped


def upload_group_stem(filename: str, sheet: str | None = None) -> tuple[str, bool]:
    """Return ``(group_stem, has_partition_suffix)`` for multi-file grouping."""
    file_part = filename.split("#", 1)[0]
    sheet_part = sheet if sheet is not None else (
        filename.split("#", 1)[1] if "#" in filename else None
    )
    raw_file = Path(file_part).stem
    file_stem, file_stripped, removed = _strip_partition_tokens(raw_file)
    if sheet_part:
        sheet_clean = re.sub(r"[^A-Za-z0-9]+", "", sheet_part).lower()
        sheet_tokens = [t.lower() for t in re.split(r"[^A-Za-z0-9]+", sheet_part) if t]
        sheet_all_part = bool(sheet_tokens) and all(
            _is_partition_token(t) for t in sheet_tokens
        )
        sheet_stem, sheet_stripped, _ = _strip_partition_tokens(sheet_part)
        if (
            _GENERIC_SHEET_RE.match(sheet_clean)
            or sheet_all_part
            or sheet_clean == file_stem.replace("_", "")
            or sheet_stem == file_stem
            or sheet_clean in {r.lower() for r in removed}
        ):
            return (
                ident_safe(file_stem[:40]),
                (file_stripped or sheet_all_part or sheet_stripped),
            )
        return ident_safe(f"{file_stem}_{sheet_stem}"[:40]), (file_stripped or sheet_stripped)
    return ident_safe(file_stem[:40]), file_stripped


def _shapes_compatible(sig_a: str, sig_b: str) -> bool:
    """True when two fingerprints share a column count.

    The triage header hash is the headers joined in file order, so ``a|b``
    and ``b|a`` differ. Same-name monthly files must still group; the bucket
    key is the sorted name set, and this check must not split them.
    """
    if not sig_a or not sig_b:
        return True
    pa = sig_a.split(":", 2)
    pb = sig_b.split(":", 2)
    if not pa[0] or not pb[0]:
        return True
    return pa[0] == pb[0]


def _col_by_name(cols: list[str], wanted: str) -> str | None:
    """The source column whose name matches ``wanted``, ignoring case."""
    low = wanted.lower()
    hits = [c for c in cols if c.lower() == low]
    return hits[0] if len(hits) == 1 else None


def refresh_upload_groups(
    *,
    path: Path | None = None,
    space_id: str | None = None,
    shape_hashes: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Group compatible same-shape uploaded tables into one logical bronze table.

    Keeps ``_source_file`` and ``_lineage`` alongside ``_src`` and ``_ingest_id``
    so multi-file series (e.g. ``sales_orders_2023_01..06``, ``inventory_wh1..8``)
    are queryable as a single table while preserving row-level file lineage.
    Returns ``(member_to_logical, group_summaries)``.
    """
    db = ensure_demo_warehouse(path or warehouse_path())
    canon_space = _canonical_space(space_id)
    con = connect_file(db, write=True)
    member_to_group: dict[str, str] = {}
    summaries: list[dict[str, Any]] = []
    try:
        ensure_lake_schemas(con)
        _ensure_registry(con)
        if shape_hashes:
            for qual_or_name, sig in shape_hashes.items():
                bare = qual_or_name.split(".", 1)[-1] if "." in qual_or_name else qual_or_name
                con.execute(
                    f"UPDATE {_REGISTRY} SET shape_sig = ? WHERE table_name = ?",
                    [sig, bare],
                )

        if canon_space:
            rows = con.execute(
                f"""
                SELECT r.table_name, r.filename, r.sha256, r.shape_sig, r.created_at
                  FROM {_REGISTRY} r
                  INNER JOIN information_schema.tables t
                    ON t.table_schema = 'bronze' AND t.table_name = r.table_name
                 WHERE r.space_id = ?
                   AND COALESCE(r.source_kind, 'file') = 'file'
                 ORDER BY r.created_at DESC, r.table_name
                """,
                [canon_space],
            ).fetchall()
        else:
            rows = con.execute(
                f"""
                SELECT r.table_name, r.filename, r.sha256, r.shape_sig, r.created_at
                  FROM {_REGISTRY} r
                  INNER JOIN information_schema.tables t
                    ON t.table_schema = 'bronze' AND t.table_name = r.table_name
                 WHERE r.space_id IS NULL
                   AND COALESCE(r.source_kind, 'file') = 'file'
                 ORDER BY r.created_at DESC, r.table_name
                """
            ).fetchall()

        # Deduplicate re-uploads of the same source file (preferring newest over stale _part_).
        seen_owners: set[str] = set()
        deduped_rows: list[tuple[Any, ...]] = []
        for row_item in rows:
            tname_s = str(row_item[0])
            fname_s = str(row_item[1] or tname_s)
            if fname_s in seen_owners and tname_s.startswith("_part_"):
                con.execute(f'DROP TABLE IF EXISTS bronze.{quote_ident(tname_s)}')
                con.execute(f"DELETE FROM {_REGISTRY} WHERE table_name = ?", [tname_s])
                continue
            seen_owners.add(fname_s)
            deduped_rows.append(row_item)
        deduped_rows.sort(key=lambda r: (str(r[1] or ""), str(r[0])))

        buckets: dict[tuple[str, tuple[str, ...]], list[dict[str, Any]]] = {}
        for tname_raw, fname_raw, sha_raw, sig_raw, _created in deduped_rows:
            tname = str(tname_raw)
            fname = str(fname_raw or tname)
            cols = [
                str(c[0])
                for c in con.execute(
                    """
                    SELECT column_name FROM information_schema.columns
                     WHERE table_schema = 'bronze' AND table_name = ?
                     ORDER BY ordinal_position
                    """,
                    [tname],
                ).fetchall()
                if str(c[0]) not in _GROUP_PROVENANCE
            ]
            if not cols:
                continue
            col_key = tuple(sorted(c.lower() for c in cols))
            hdr_hash = hashlib.sha256("|".join(col_key).encode("utf-8")).hexdigest()[:16]
            sig = str(sig_raw or f"{len(cols)}:{hdr_hash}:")
            if not sig_raw:
                con.execute(
                    f"UPDATE {_REGISTRY} SET shape_sig = ? WHERE table_name = ?",
                    [sig, tname],
                )
            g_stem, has_part = upload_group_stem(fname)
            f_base = Path(fname.split("#", 1)[0]).name.lower()
            f_sheet = fname.split("#", 1)[1].lower() if "#" in fname else ""
            buckets.setdefault((g_stem, col_key), []).append(
                {
                    "table_name": tname,
                    "orig_name": tname,
                    "filename": fname,
                    "sha256": str(sha_raw or ""),
                    "shape_sig": sig,
                    "cols": cols,
                    "has_part": has_part,
                    "file_id": (f_base, f_sheet),
                }
            )

        for (g_stem, _col_key), members in sorted(buckets.items()):
            if len(members) < 2:
                continue
            if not any(m["has_part"] for m in members):
                continue
            if len({m["file_id"] for m in members}) < 2:
                continue
            first_sig = members[0]["shape_sig"]
            if not all(_shapes_compatible(first_sig, m["shape_sig"]) for m in members[1:]):
                continue

            canon_cols = members[0]["cols"]
            aligned = True
            for m in members:
                mapped: list[str] = []
                for dest in canon_cols:
                    src = _col_by_name(m["cols"], dest)
                    if src is None:
                        aligned = False
                        break
                    mapped.append(src)
                if not aligned:
                    break
                m["src_cols"] = mapped
            if not aligned:
                continue

            # Move member tables to internal _part_* tables so only bronze.<stem>
            # appears as the user-visible bronze table while keeping partitions
            # replaceable on later uploads.
            con.execute("BEGIN TRANSACTION")
            try:
                for m in members:
                    cur_name = m["table_name"]
                    if not cur_name.startswith("_part_"):
                        part_name = f"_part_{cur_name}"[:60]
                        con.execute(f"DROP TABLE IF EXISTS bronze.{quote_ident(part_name)}")
                        con.execute(
                            f"ALTER TABLE bronze.{quote_ident(cur_name)} "
                            f"RENAME TO {quote_ident(part_name)}"
                        )
                        con.execute(f"DELETE FROM {_REGISTRY} WHERE table_name = ?", [part_name])
                        con.execute(
                            f"UPDATE {_REGISTRY} SET table_name = ? WHERE table_name = ?",
                            [part_name, cur_name],
                        )
                        m["table_name"] = part_name
            except Exception:  # noqa: BLE001
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")

            owner_key = f"group://{g_stem}"
            digest = hashlib.sha256(
                "|".join(f"{m['table_name']}:{m['sha256']}" for m in members).encode("utf-8")
            ).hexdigest()
            group_tbl, _note = _claim_table_name(
                con,
                stem=ident_safe(g_stem),
                filename=owner_key,
                digest=digest,
                space_scoped=True,
                space_id=canon_space,
            )

            staging = f"_grp_{uuid.uuid4().hex[:16]}"
            con.execute(f'DROP TABLE IF EXISTS bronze."{staging}"')
            selects_typed: list[str] = []
            selects_text: list[str] = []
            for m in members:
                src_cols = m["src_cols"]
                src_lit = "'" + m["filename"].replace("'", "''") + "'"
                mt_q = quote_ident(m["table_name"])
                proj_typed = ", ".join(
                    f"m.{quote_ident(src)} AS {quote_ident(dest)}"
                    for src, dest in zip(src_cols, canon_cols, strict=True)
                )
                proj_text = ", ".join(
                    f"CAST(m.{quote_ident(src)} AS VARCHAR) AS {quote_ident(dest)}"
                    for src, dest in zip(src_cols, canon_cols, strict=True)
                )
                tail = (
                    f"{src_lit}::VARCHAR AS _source_file, "
                    f"({src_lit} || ':row=' || "
                    f"COALESCE(CAST(m._src[1].row AS VARCHAR), '0'))::VARCHAR AS _lineage, "
                    f"m._src, m._ingest_id "
                    f"FROM bronze.{mt_q} AS m"
                )
                selects_typed.append(f"SELECT {proj_typed}, {tail}")
                selects_text.append(f"SELECT {proj_text}, {tail}")

            try:
                con.execute(
                    f'CREATE TABLE bronze."{staging}" AS ' + "\nUNION ALL\n".join(selects_typed)
                )
            except duckdb.Error:
                con.execute(f'DROP TABLE IF EXISTS bronze."{staging}"')
                con.execute(
                    f'CREATE TABLE bronze."{staging}" AS ' + "\nUNION ALL\n".join(selects_text)
                )

            grp_ingest_id = str(uuid.uuid4())
            total_rows = scalar_int(
                con.execute(f'SELECT COUNT(*) FROM bronze."{staging}"').fetchone()
            )
            con.execute("BEGIN TRANSACTION")
            try:
                con.execute(f'DROP TABLE IF EXISTS bronze."{group_tbl}"')
                con.execute(f'ALTER TABLE bronze."{staging}" RENAME TO "{group_tbl}"')
                _record_ingest(
                    con,
                    table_name=group_tbl,
                    filename=owner_key,
                    digest=digest,
                    ingest_id=grp_ingest_id,
                    space_id=canon_space,
                    row_count=total_rows,
                    truncated=False,
                    source_kind="file_group",
                )
                con.execute(
                    f"UPDATE {_REGISTRY} SET shape_sig = ? WHERE table_name = ?",
                    [first_sig, group_tbl],
                )
                placeholders = ", ".join("?" * len(members))
                con.execute(
                    f"UPDATE {_REGISTRY} SET group_table = ? WHERE table_name IN ({placeholders})",
                    [group_tbl, *[m["table_name"] for m in members]],
                )
            except Exception:  # noqa: BLE001
                con.execute("ROLLBACK")
                con.execute(f'DROP TABLE IF EXISTS bronze."{staging}"')
                raise
            con.execute("COMMIT")

            qual_group = f"bronze.{group_tbl}"
            orig_quals = [f"bronze.{m['orig_name']}" for m in members]
            for mq in orig_quals:
                member_to_group[mq] = qual_group
            summaries.append(
                {
                    "table": qual_group,
                    "members": orig_quals,
                    "files": [m["filename"] for m in members],
                    "row_count": total_rows,
                }
            )
    finally:
        con.close()
    return member_to_group, summaries


def grouped_member_map(
    *, path: Path | None, space_id: str | None = None
) -> tuple[set[str], dict[str, list[str]]]:
    """Return ``(member_tables_lower, {group_table_lower: [source_files]})``."""
    db = Path(path or warehouse_path())
    if not db.is_file():
        return set(), {}
    canon_space = _canonical_space(space_id) if space_id else None
    try:
        con = connect_serving(db)
    except Exception:  # noqa: BLE001
        return set(), {}
    try:
        cols = {
            str(r[0])
            for r in con.execute(
                """
                SELECT column_name FROM information_schema.columns
                 WHERE table_schema = 'bronze' AND table_name = '_ingest_registry'
                """
            ).fetchall()
        }
        if "group_table" not in cols:
            return set(), {}
        if canon_space:
            rows = con.execute(
                f"""
                SELECT r.table_name, r.filename, r.group_table
                  FROM {_REGISTRY} r
                  INNER JOIN information_schema.tables g
                    ON g.table_schema = 'bronze' AND g.table_name = r.group_table
                 WHERE r.space_id = ? AND r.group_table IS NOT NULL
                 ORDER BY r.filename, r.table_name
                """,
                [canon_space],
            ).fetchall()
        else:
            rows = con.execute(
                f"""
                SELECT r.table_name, r.filename, r.group_table
                  FROM {_REGISTRY} r
                  INNER JOIN information_schema.tables g
                    ON g.table_schema = 'bronze' AND g.table_name = r.group_table
                 WHERE r.group_table IS NOT NULL
                 ORDER BY r.filename, r.table_name
                """
            ).fetchall()
    except Exception:  # noqa: BLE001
        return set(), {}
    finally:
        con.close()
    members: set[str] = set()
    groups: dict[str, list[str]] = {}
    for tname, fname, gname in rows:
        members.add(f"bronze.{str(tname).lower()}")
        gkey = f"bronze.{str(gname).lower()}"
        groups.setdefault(gkey, []).append(str(fname or tname))
    return members, groups


def bronze_source_counts_by_space(*, path: Path | None = None) -> dict[str, tuple[int, int]]:
    """Return ``{canon_space_id: (uploaded_file_tables, distinct_sql_sources)}``."""
    db = Path(path or warehouse_path())
    if not db.is_file():
        return {}
    from dms_executor.lake_registry import (
        ServingDeadlineExceeded,
        ServingDeadlineReserve,
        ServingLeaseCap,
        ServingLeaseQueueFull,
        ServingWaitCancelled,
        serving_lease_blocked,
    )

    if serving_lease_blocked():
        return {}
    try:
        con = connect_serving(db)
    except (
        ServingLeaseCap,
        ServingLeaseQueueFull,
        ServingWaitCancelled,
        ServingDeadlineReserve,
    ):
        return {}
    except Exception:  # noqa: BLE001
        return {}
    try:
        reg_cols = {
            str(r[0])
            for r in con.execute(
                """
                SELECT column_name FROM information_schema.columns
                 WHERE table_schema = 'bronze' AND table_name = '_ingest_registry'
                """
            ).fetchall()
        }
        has_grp = "group_table" in reg_cols
        grp_clause = (
            "OR (r.group_table IS NOT NULL AND EXISTS ("
            "SELECT 1 FROM information_schema.tables g "
            "WHERE g.table_schema = 'bronze' AND g.table_name = r.group_table))"
            if has_grp
            else ""
        )
        rows = con.execute(
            f"""
            SELECT r.space_id, r.filename, r.source_kind
              FROM {_REGISTRY} r
             WHERE r.space_id IS NOT NULL
               AND (
                 EXISTS (
                   SELECT 1 FROM information_schema.tables t
                    WHERE ((t.table_schema = 'bronze')
                       OR (t.table_schema = 'main' AND t.table_name LIKE 'bronze_%'))
                      AND t.table_name NOT LIKE '\\_%' ESCAPE '\\'
                      AND t.table_name = r.table_name
                 )
                 {grp_clause}
               )
            """
        ).fetchall()
    except (ServingDeadlineExceeded, ServingWaitCancelled):
        raise
    except Exception:  # noqa: BLE001
        return {}
    finally:
        con.close()
    file_counts: dict[str, int] = {}
    sql_sources: dict[str, set[str]] = {}
    for sid_raw, fname_raw, kind_raw in rows:
        sid = str(sid_raw or "").strip()
        if not sid:
            continue
        fname = None if fname_raw is None else str(fname_raw)
        kind = str(kind_raw or "") or classify_source_kind(fname)
        if kind == "file_group":
            continue
        if kind == "sql":
            sql_sources.setdefault(sid, set()).add((fname or "").split("#", 1)[0] or "sql")
        else:
            file_counts[sid] = file_counts.get(sid, 0) + 1
    all_sids = set(file_counts) | set(sql_sources)
    return {
        sid: (file_counts.get(sid, 0), len(sql_sources.get(sid, set())))
        for sid in all_sids
    }
