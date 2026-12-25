"""PROFILE-CARD-01 part (a) (dms#647): a typed profile card for one Space's lake.

One catalog row per granted object, and per column either stats or a named
``skip_reason``. Nothing is cut without a name: past a cap, past the build
budget, a cut statement, a name the reader refuses, or a figure the PII pass
withholds each says so on the row.

Three tiers, cheapest first:

- metadata: ``information_schema``, declared keys, the engine's row estimate;
- sampled stats: null fraction, approximate distinct, and min/max for
  numeric, date and boolean columns. A table past ``PROFILE_SAMPLE_ROWS`` is
  read through a system sample, and the row says ``sampled``. A system
  sample keeps or drops whole vectors, so it can read no row at all; that
  read is redone as a fixed-size reservoir sample, and ``sample_method``
  says which one the stats came from;
- top-k values: not here. That is part (c), for cleared columns only.

A text column stores no value at all: no min, no max, no sample. Its card
carries a null fraction and a distinct count, which are counts. A numeric or
date min/max is kept only when the PII pass clears both ends.

Cached per Space and catalog fingerprint, so an unchanged lake is not
rescanned. Read-only serving leases, one table at a time, each statement cut
at ``INDEX_SCAN_BUDGET_S``.

Behind ``DMS_PROFILE_CARD`` (default off, digit ``1`` only). Swap scenario
for the flag (rule 6): the card is new steward-visible surface, and it stays
off until NON-ANSWER-JUDGE-01 can show it does not cost answers. Nothing here
widens the ask context.
"""

from __future__ import annotations

import os
import threading
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from dms_core.pii import is_mask_token

from dms_executor.schema_context import (
    _LINEAGE_COLUMNS,
    _MAIN_SCHEMA,
    _ascii_key,
    _catalog_label,
    _fingerprint,
    _grant_labels,
    _ident,
    _quote,
    _quote_relation,
    _scan_budget,
    _stored_values,
    _type_family,
)

FLAG = "DMS_PROFILE_CARD"

# Objects profiled per card. Past it an object keeps its metadata row.
PROFILE_OBJECT_CAP = 500
# Columns profiled per object. Past it a column keeps its name and type.
PROFILE_COLUMN_CAP = 200
# Columns per aggregate statement, so one statement stays inside the scan cut.
PROFILE_COLUMNS_PER_READ = 32
# A table past this many estimated rows is read through a system sample.
# A system sample that reads no row is redone as a reservoir of this many rows.
PROFILE_SAMPLE_ROWS = 100_000
# Seed for the reservoir fallback, so the fallback reads the same rows again.
PROFILE_SAMPLE_SEED = 7
# Wall clock for one card. Past it the rest is named ``build_budget``.
PROFILE_BUILD_BUDGET_S = 20.0

SKIP_REASONS = (
    "object_cap",
    "column_cap",
    "build_budget",
    "scan_cut",
    "name_not_identifier",
)

_CACHE: dict[tuple[str, str], dict[str, Any]] = {}
_CACHE_LOCK = threading.Lock()


def enabled() -> bool:
    return os.environ.get(FLAG, "").strip() == "1"


@dataclass
class ColumnProfile:
    name: str
    type: str
    family: str
    primary_key: bool = False
    profile_status: str = "metadata"  # profiled | metadata
    skip_reason: str | None = None
    null_fraction: float | None = None
    approx_distinct: int | None = None
    min: str | None = None
    max: str | None = None
    # "pii" when the PII pass would not clear a min or max. Never a value.
    withheld: str | None = None
    unique_in_read: bool = False


@dataclass
class ObjectCard:
    object: str
    schema: str
    table: str
    row_count: int | None = None
    row_count_exact: bool = False
    sampled: bool = False
    rows_read: int | None = None
    sample_method: str | None = None  # system | reservoir, when sampled
    primary_key: list[str] = field(default_factory=list)
    pk_guess: list[str] = field(default_factory=list)
    profile_status: str = "metadata"  # profiled | partial | metadata
    skip_reason: str | None = None
    columns: list[ColumnProfile] = field(default_factory=list)


def reset() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _connect(serving: Path) -> Any:
    from dms_executor.demo_warehouse import connect_serving

    return connect_serving(Path(serving))


def _read_metadata(
    con: Any, grantable: set[str] | None
) -> tuple[list[ObjectCard], dict[str, int], list[tuple[str, str, str]]]:
    """Catalog rows for every granted object. No table-body reads."""
    labels = _grant_labels(grantable)
    schemas = [_MAIN_SCHEMA] if labels is None else sorted(labels)
    if not schemas:
        return [], {}, []
    marks = ", ".join("?" for _ in schemas)
    rows = con.execute(
        "SELECT table_schema, table_name, column_name, data_type "
        "FROM information_schema.columns "
        f"WHERE table_schema IN ({marks}) "
        "ORDER BY table_schema, table_name, ordinal_position",
        schemas,
    ).fetchall()
    sizes: dict[str, int] = {}
    try:
        for schema_name, table_name, estimate in con.execute(
            "SELECT schema_name, table_name, estimated_size FROM duckdb_tables() "
            f"WHERE schema_name IN ({marks})",
            schemas,
        ).fetchall():
            label = _catalog_label(str(schema_name), str(table_name), labels)
            if label is not None:
                sizes[label] = int(estimate or 0)
    except Exception:  # noqa: BLE001 -- no estimate; the row says row_count None
        sizes = {}
    keys: dict[str, set[str]] = {}
    try:
        for schema_name, table_name, kind, cols in con.execute(
            "SELECT schema_name, table_name, constraint_type, constraint_column_names "
            f"FROM duckdb_constraints() WHERE schema_name IN ({marks})",
            schemas,
        ).fetchall():
            if str(kind or "").upper() != "PRIMARY KEY":
                continue
            label = _catalog_label(str(schema_name), str(table_name), labels)
            if label is not None:
                keys.setdefault(label, set()).update(str(c) for c in (cols or ()))
    except Exception:  # noqa: BLE001 -- no declared keys; pk stays empty
        keys = {}
    cards: dict[str, ObjectCard] = {}
    fp_rows: list[tuple[str, str, str]] = []
    for schema_name, table_name, column_name, data_type in rows:
        schema, table, column = str(schema_name), str(table_name), str(column_name)
        if _ascii_key(schema) != _MAIN_SCHEMA and column in _LINEAGE_COLUMNS:
            continue  # writer lineage, not a column the source declared
        label = _catalog_label(schema, table, labels)
        if label is None:
            continue
        data = str(data_type or "")
        fp_rows.append((label, column, data))
        card = cards.get(label)
        if card is None:
            card = cards[label] = ObjectCard(
                object=label,
                schema=schema,
                table=table,
                row_count=sizes.get(label),
                primary_key=sorted(keys.get(label, set())),
            )
            if not (_ident(schema) and _ident(table)):
                card.skip_reason = "name_not_identifier"
        col = ColumnProfile(
            name=column,
            type=data,
            family=_type_family(data),
            primary_key=column in keys.get(label, set()),
        )
        if not _ident(column):
            col.skip_reason = "name_not_identifier"
        card.columns.append(col)
    return [cards[name] for name in sorted(cards)], sizes, fp_rows


def _relation(card: ObjectCard) -> str:
    if _ascii_key(card.schema) == _MAIN_SCHEMA:
        return _quote(card.table)
    return _quote_relation(f"{card.schema}.{card.table}")


def _read_stats(con: Any, card: ObjectCard, cols: list[ColumnProfile], deadline: float) -> bool:
    """One aggregate over ``cols``. False when the statement was cut or failed."""
    relation = _relation(card)
    estimate = card.row_count or 0
    sampled = estimate > PROFILE_SAMPLE_ROWS
    source = relation
    method = None
    if sampled:
        percent = max(0.01, min(100.0, 100.0 * PROFILE_SAMPLE_ROWS / estimate))
        source = f"{relation} USING SAMPLE {percent:.4f} PERCENT (system)"
        method = "system"
    parts = ["count(*)"]
    for col in cols:
        cell = _quote(col.name)
        parts.append(f"count({cell})")
        parts.append(f"approx_count_distinct(CAST({cell} AS VARCHAR))")
        if col.family == "text":
            parts.append("NULL")
            parts.append("NULL")
        else:
            parts.append(f"CAST(min({cell}) AS VARCHAR)")
            parts.append(f"CAST(max({cell}) AS VARCHAR)")
    select = f"SELECT {', '.join(parts)} FROM "
    try:
        with _scan_budget(con, deadline):
            row = con.execute(select + source).fetchone()
        if sampled and row and not int(row[0] or 0):
            # A system sample keeps or drops whole vectors: on a table of a
            # few dozen vectors it reads no row at all a few percent of the
            # time. A card of nothing is not a profile, so read a fixed-size,
            # seeded reservoir instead, under its own scan cut.
            source = (
                f"{relation} USING SAMPLE reservoir({int(PROFILE_SAMPLE_ROWS)} ROWS) "
                f"REPEATABLE ({int(PROFILE_SAMPLE_SEED)})"
            )
            method = "reservoir"
            with _scan_budget(con, deadline):
                row = con.execute(select + source).fetchone()
    except Exception:  # noqa: BLE001 -- a cut or failed read is a named skip
        return False
    if not row:
        return False
    total = int(row[0] or 0)
    card.rows_read = total
    card.sampled = sampled
    card.sample_method = method
    if not card.sampled:
        card.row_count = total
        card.row_count_exact = True
    for i, col in enumerate(cols):
        filled, distinct, low, high = row[1 + 4 * i : 5 + 4 * i]
        filled = int(filled or 0)
        col.profile_status = "profiled"
        col.null_fraction = round((total - filled) / total, 4) if total else None
        col.approx_distinct = int(distinct) if distinct is not None else None
        col.unique_in_read = (
            bool(total)
            and filled == total
            and (col.approx_distinct is not None and col.approx_distinct >= 0.98 * total)
        )
        if col.family != "text" and (low is not None or high is not None):
            ends = [str(v) for v in (low, high) if v is not None]
            kept = _stored_values(ends, table=card.object, column=col.name)
            if (
                len(kept) == len(ends)
                and not any(is_mask_token(v) for v in kept)
                and kept == [" ".join(v.split()) for v in ends]
            ):
                col.min = None if low is None else str(low)
                col.max = None if high is None else str(high)
            else:
                col.withheld = "pii"
    return True


def _profile_object(con: Any, card: ObjectCard, deadline: float) -> None:
    if card.skip_reason:
        for col in card.columns:
            col.skip_reason = col.skip_reason or card.skip_reason
        return
    readable = [c for c in card.columns if c.skip_reason is None]
    for col in readable[PROFILE_COLUMN_CAP:]:
        col.skip_reason = "column_cap"
    readable = readable[:PROFILE_COLUMN_CAP]
    for start in range(0, len(readable), PROFILE_COLUMNS_PER_READ):
        chunk = readable[start : start + PROFILE_COLUMNS_PER_READ]
        if time.monotonic() >= deadline:
            for col in chunk:
                col.skip_reason = "build_budget"
            continue
        if not _read_stats(con, card, chunk, deadline):
            for col in chunk:
                col.skip_reason = "build_budget" if time.monotonic() >= deadline else "scan_cut"
    profiled = [c for c in card.columns if c.profile_status == "profiled"]
    if profiled and len(profiled) == len(card.columns):
        card.profile_status = "profiled"
    elif profiled:
        card.profile_status = "partial"
    if not card.primary_key and not card.sampled:
        card.pk_guess = [c.name for c in profiled if c.unique_in_read]


def build_card(
    serving: Path | None,
    space_id: str | None,
    grantable: set[str] | None,
    *,
    refresh: bool = False,
) -> dict[str, Any]:
    """The Space's card. Cached by catalog fingerprint; ``refresh`` rereads."""
    started = time.monotonic()
    out: dict[str, Any] = {
        "space_id": space_id,
        "fingerprint": "",
        "status": "empty",
        "cached": False,
        "objects": [],
        "skip_reasons": {},
        "caps": {
            "objects": PROFILE_OBJECT_CAP,
            "columns": PROFILE_COLUMN_CAP,
            "sample_rows": PROFILE_SAMPLE_ROWS,
            "build_budget_s": PROFILE_BUILD_BUDGET_S,
        },
    }
    if serving is None or not Path(serving).is_file():
        out["status"] = "no_lake"
        return out
    con = _connect(Path(serving))
    try:
        cards, sizes, fp_rows = _read_metadata(con, grantable)
    finally:
        con.close()
    if not cards:
        return out
    fingerprint = _fingerprint(fp_rows, sizes)
    key = (str(space_id or ""), fingerprint)
    if not refresh:
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
        if hit is not None:
            return {**hit, "cached": True}
    deadline = started + PROFILE_BUILD_BUDGET_S
    for card in cards[PROFILE_OBJECT_CAP:]:
        card.skip_reason = "object_cap"
    for card in cards:
        if card.skip_reason is None and time.monotonic() >= deadline:
            card.skip_reason = "build_budget"
        if card.skip_reason is not None:
            _profile_object(None, card, deadline)
            continue
        # One serving lease per object, so an ingest waits for one table at most.
        con = _connect(Path(serving))
        try:
            _profile_object(con, card, deadline)
        finally:
            con.close()
    reasons = Counter(col.skip_reason for card in cards for col in card.columns if col.skip_reason)
    out.update(
        fingerprint=fingerprint,
        status="ready" if not reasons else "partial",
        objects=[asdict(card) for card in cards],
        skip_reasons=dict(sorted(reasons.items())),
        built_ms=int((time.monotonic() - started) * 1000),
    )
    with _CACHE_LOCK:
        _CACHE[key] = out
    return out
