"""SPACE-CLEAN-01 (PRD 1b): find what is wrong in a Space's tables, propose, apply, undo.

Finding is automatic. Applying is one press by a person: nothing is applied
unapproved (dms#541). A scan reads each granted table in rowid slices through
serving leases, so the page can say how many rows were really read, and the
lake stays free for ingest between slices.

What a scan finds, each with a column, one before and after example, and a row
count:

- ``duplicate_rows``: exact copies of a row (lineage columns aside). One is
  kept, the others are set aside.
- ``blank_key``: a column whose filled values are all different, with blanks.
  The blank rows are set aside: a row with no key cannot be told apart.
- ``extra_spaces`` and ``letter_case``: spaces around a value, and one value
  written in several letter cases. Each spelling becomes the most used one.
- ``number_as_text`` and ``date_as_text``: a text column whose values read as
  numbers (``RM 1,234.50``) or ISO dates. A value that does not read is set
  aside, never made empty.
- ``mixed_date_order``: ``03/04/2024`` style dates. DMS asks day first or
  month first; it does not guess. A value the chosen order cannot read is set
  aside.
- ``negative_values`` and ``cancelled_lines``: named, kept. Never set aside by
  DMS itself.
- ``impossible_dates`` and ``impossible_numbers``: before 1900, more than a
  hundred years ahead, or not a finite number. Set aside on Apply.

One thing spelled several ways (``KL`` and ``Kuala Lumpur``) is not checked:
those mappings belong to the value-mapping proposals of dms#1121, which are
not on main. The scan says so on every table (``NOT_CHECKED``).

Apply writes two new tables and never touches the source:
``silver.<table>_clean_<space>`` (rows kept, fixed) and
``quarantine.<table>_clean_<space>`` (rows set aside, as they were, with the
reason and the column). ``rows in = rows kept + rows set aside`` is checked
before commit, and so is "no filled cell became empty"; either failing rolls
the whole apply back. The receipt is a ``PromoteReceipt`` in
``main._promote_receipts`` (``promote.py``), so ``PromoteReceiptPanel`` shows
it. Undo drops both tables; the Space reads its source again.

A daily copy that lands after Apply gets the same approved fixes
(``after_copy``), and a fresh scan proposes any kind of defect not seen before.

Behind ``DMS_SPACE_CLEAN`` (default off, digit ``1`` only). Swap scenario for
the flag (rule 6): a new steward surface that writes to the lake; it stays off
until the founder has seen it on a customer copy.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from dms_core.pii import column_is_pii
from dms_core.pipelines import PromoteReceipt

from dms_executor.demo_warehouse import connect_file, connect_serving, warehouse_path
from dms_executor.lake_registry import lake_memory_limit
from dms_executor.lake_schema import ensure_lake_schemas
from dms_executor.promote import _record_promote_receipt, latest_promote_receipt

logger = logging.getLogger(__name__)

FLAG = "DMS_SPACE_CLEAN"

#: Rows per serving lease while a scan reads. Each slice reports rows read.
SCAN_SLICE_ROWS = 250_000
#: Columns per aggregate statement, so one statement stays small at 200 columns.
COLUMNS_PER_READ = 32
#: Share of filled values that must read as a number or a date to propose it.
READ_SHARE = 0.95
#: A column this close to all-different is a key, not a name: its case is kept.
KEY_SHARE = 0.9
#: A key-like text value longer than this is free text, not a key.
KEY_MAX_LENGTH = 64
#: Most decimals a number fix keeps. More would change the value, so no fix.
MAX_SCALE = 10
#: Columns that carry where a row came from. Never checked, never part of a repeat.
LINEAGE_COLUMNS = frozenset({"_src", "_ingest_id", "_source_file", "_lineage"})
#: Status values that name a cancelled line. Naming only: nothing is set aside
#: and nothing in the ask path reads this list.
CANCELLED_WORDS = (
    "cancelled",
    "canceled",
    "cancel",
    "void",
    "voided",
    "refunded",
    "returned",
    "dibatalkan",
    "batal",
    "取消",
    "已取消",
    "作废",
)

_STATE = "main._space_clean_state"
_ORD = "__dms_clean_ord"
_REASON = "_set_aside_reason"
_REASON_COLUMN = "_set_aside_column"
_RUN = "_set_aside_run"

#: What a scan does not check, said on every table.
NOT_CHECKED = [
    {
        "kind": "spelled_several_ways",
        "why": "needs the value mapping proposals of dms#1121, which are not on main yet",
    }
]

#: What each kind does on Apply.
ACTIONS = {
    "duplicate_rows": "set_aside",
    "blank_key": "set_aside",
    "extra_spaces": "fix",
    "letter_case": "fix",
    "number_as_text": "fix",
    "date_as_text": "fix",
    "mixed_date_order": "ask",
    "negative_values": "name",
    "cancelled_lines": "name",
    "impossible_dates": "set_aside",
    "impossible_numbers": "set_aside",
}
ORDERS = {"day_first": "%d/%m/%Y", "month_first": "%m/%d/%Y"}

PROBLEMS: dict[str, tuple[str, str]] = {
    "not_granted": (
        "This Space cannot read that table.",
        "Pick a table that is connected to this Space.",
    ),
    "table_missing": (
        "That table is no longer in the data.",
        "Copy the source again, then look at the data again.",
    ),
    "scan_first": (
        "DMS has not looked at this table since it last started.",
        "Press Look at the data, then apply.",
    ),
    "changed": (
        "The table changed after DMS looked at it, so nothing was changed.",
        "Press Look at the data again, then apply.",
    ),
    "nothing_chosen": (
        "No fix was chosen, so nothing was changed.",
        "Tick at least one fix, then press Apply.",
    ),
    "unknown_fix": (
        "A chosen fix is not on the latest list, so nothing was changed.",
        "Press Look at the data again, then apply.",
    ),
    "choice_needed": (
        "Some dates can be read two ways, so nothing was changed.",
        "Choose day first or month first for each date column, then press Apply.",
    ),
    "lost_value": (
        "A fix would have left a filled cell empty, so nothing was changed.",
        "Untick that fix and apply again, and tell your administrator.",
    ),
    "not_balanced": (
        "The rows kept and set aside did not add up to the rows read, so nothing was changed.",
        "Try again. If it happens again, tell your administrator.",
    ),
    "nothing_to_undo": (
        "There is no applied cleaning on this table to undo.",
        "Nothing needs doing.",
    ),
    "lake_busy": (
        "The data is being copied right now, so nothing was changed.",
        "Try again in a minute.",
    ),
    "no_lake": (
        "There is no data in this Space yet.",
        "Add a file or connect a source first.",
    ),
    "scan_unknown": (
        "That check is not running any more.",
        "Press Look at the data again.",
    ),
    "failed": (
        "DMS could not finish reading this table.",
        "Try again. If it happens again, tell your administrator.",
    ),
}


def enabled() -> bool:
    """The exact digit 1. ``" 1"``, ``true`` and ``on`` stay off."""
    return os.environ.get(FLAG, "") == "1"


class CleanProblem(Exception):
    """One plain sentence of what happened, and one of what to do."""

    def __init__(self, code: str, column: str | None = None) -> None:
        super().__init__(code)
        self.code = code if code in PROBLEMS else "failed"
        self.column = column

    def to_dict(self) -> dict[str, Any]:
        said, fix = PROBLEMS[self.code]
        out: dict[str, Any] = {"code": self.code, "said": said, "fix": fix}
        if self.column is not None:
            out["column"] = self.column
        return out


# --- names and SQL pieces --------------------------------------------------------


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _lit(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _rel(schema: str, table: str) -> str:
    return f"{_q(schema)}.{_q(table)}"


def _space_key(space_id: str) -> str:
    return hashlib.sha256(space_id.encode("utf-8")).hexdigest()[:8]


def output_names(space_id: str, table: str) -> tuple[str, str]:
    """(kept, set aside) for one Space's cleaning of one source table."""
    name = f"{table}_clean_{_space_key(space_id)}"
    return f"silver.{name}", f"quarantine.{name}"


def _split(qual: str) -> tuple[str, str]:
    schema, _, table = qual.partition(".")
    return (schema, table) if table else ("main", schema)


def _family(data_type: str) -> str:
    t = data_type.upper()
    if t.startswith(("VARCHAR", "TEXT", "STRING", "CHAR")):
        return "text"
    if t.startswith(("DOUBLE", "FLOAT", "REAL")):
        return "float"
    if t.startswith(
        (
            "TINYINT",
            "SMALLINT",
            "INTEGER",
            "BIGINT",
            "HUGEINT",
            "UTINYINT",
            "USMALLINT",
            "UINTEGER",
            "UBIGINT",
            "DECIMAL",
            "NUMERIC",
        )
    ):
        return "number"
    if t.startswith(("DATE", "TIMESTAMP")):
        return "date"
    return "other"


#: Currency marks a number may start with. Only these: a code like ``A1`` or
#: ``SKU 12`` is not a number, and stripping any letters would make it one.
CURRENCY_MARKS = (
    "RM",
    "MYR",
    "SGD",
    "S$",
    "USD",
    "US$",
    "$",
    "RMB",
    "CNY",
    "¥",
    "IDR",
    "Rp",
    "THB",
    "฿",
    "EUR",
    "€",
    "GBP",
    "£",
    "JPY",
    "HKD",
    "HK$",
    "AUD",
    "A$",
    "INR",
    "₹",
    "PHP",
    "₱",
    "VND",
    "₫",
)
_MARKS = "|".join(
    "".join(f"\\{ch}" if ch in "$.^*+?()[]{}|\\" else ch for ch in m)
    for m in sorted(CURRENCY_MARKS, key=len, reverse=True)
)


def _stripped(col: str) -> str:
    """The text of a value without a leading currency mark, as the number fix reads it."""
    return f"regexp_replace(trim({col}), '^({_MARKS})\\s*', '')"


def _number(col: str) -> str:
    """The number a text value holds, or NULL. Commas only in thousands places."""
    return _number_of(_stripped(col))


_SLASH = "'^[0-9]{1,2}[/.-][0-9]{1,2}[/.-][0-9]{4}$'"


def _slashed(col: str) -> str:
    return f"regexp_replace(trim({col}), '[.-]', '/', 'g')"


def _ordered_date(col: str, order: str) -> str:
    fmt = ORDERS[order]
    return (
        f"COALESCE(TRY_CAST(trim({col}) AS DATE), "
        f"CASE WHEN regexp_matches(trim({col}), {_SLASH}) "
        f"THEN CAST(try_strptime({_slashed(col)}, {_lit(fmt)}) AS DATE) END)"
    )


def _filled(col: str) -> str:
    return f"({col} IS NOT NULL AND trim(CAST({col} AS VARCHAR)) <> '')"


_LOW = "DATE '1900-01-01'"
_HIGH = "(current_date + INTERVAL 100 YEAR)"


def _impossible_date(expr: str) -> str:
    return f"({expr} < {_LOW} OR {expr} > {_HIGH})"


# --- reading the table -----------------------------------------------------------


@dataclass
class Column:
    name: str
    data_type: str
    family: str
    lineage: bool


@dataclass
class Finding:
    id: str
    kind: str
    column: str | None
    rows: int
    before: str | None
    after: str | None
    action: str
    choices: dict[str, str] = field(default_factory=dict)
    detail: dict[str, Any] = field(default_factory=dict)


def _resolve(con: Any, grant: str) -> tuple[str, str, bool]:
    """(schema, table, is a base table) of a granted name, matched as the catalog has it."""
    schema, table = _split(grant)
    row = con.execute(
        """
        SELECT table_schema, table_name, table_type FROM information_schema.tables
         WHERE lower(table_schema) = lower(?) AND table_name = ?
         ORDER BY table_schema = ? DESC
         LIMIT 1
        """,
        [schema, table, schema],
    ).fetchone()
    if row is None:
        raise CleanProblem("table_missing")
    return str(row[0]), str(row[1]), str(row[2]).upper() == "BASE TABLE"


def _columns(con: Any, schema: str, table: str) -> list[Column]:
    rows = con.execute(
        """
        SELECT column_name, data_type FROM information_schema.columns
         WHERE table_schema = ? AND table_name = ?
         ORDER BY ordinal_position
        """,
        [schema, table],
    ).fetchall()
    return [Column(str(n), str(t), _family(str(t)), str(n) in LINEAGE_COLUMNS) for n, t in rows]


def _count(con: Any, rel: str) -> int:
    row = con.execute(f"SELECT COUNT(*) FROM {rel}").fetchone()
    return int(row[0]) if row else 0


def _number_of(s: str, target: str = "DOUBLE") -> str:
    """The number in a value already trimmed and stripped of its currency mark.

    The look reads through DOUBLE: it only asks "is this a number, is it below
    0", and a DECIMAL(38, s) cast is many times slower. Apply casts to the exact
    type the column needs.
    """
    return (
        f"CASE WHEN regexp_matches({s}, '^[+-]?([0-9]{{1,3}}(,[0-9]{{3}})+|[0-9]+)(\\.[0-9]+)?$') "
        f"THEN TRY_CAST(replace({s}, ',', '') AS {target}) END"
    )


Metrics = tuple[list[str], list[str], list[tuple[str, str]]]


def _text_metrics(c: str, a: str) -> Metrics:
    """(first level, second level, aggregates) of one text column.

    Each derived value is written once, in a nested select, and named ``a_*``.
    Inlined (an alias is inlined too), the number reading appeared a dozen
    times per column, and a statement over 32 columns took seconds to plan.
    """
    v, t, s, n, d, sl, f1, f2, lw = (
        f"{a}_{k}" for k in ("v", "t", "s", "n", "d", "sl", "f1", "f2", "lw")
    )
    first = [
        f"{c} AS {v}",
        f"trim({c}) AS {t}",
        f"{_stripped(c)} AS {s}",
    ]
    second = [
        v,
        t,
        f"{_number_of(s)} AS {n}",
        f"TRY_CAST({t} AS DATE) AS {d}",
        f"regexp_matches({t}, {_SLASH}) AS {sl}",
        f"CASE WHEN regexp_matches({t}, {_SLASH}) THEN "
        f"TRY_CAST(regexp_extract({t}, '^([0-9]{{1,2}})', 1) AS INTEGER) END AS {f1}",
        f"CASE WHEN regexp_matches({t}, {_SLASH}) THEN "
        f"TRY_CAST(regexp_extract({t}, '^[0-9]{{1,2}}[/.-]([0-9]{{1,2}})', 1) AS INTEGER) "
        f"END AS {f2}",
        f"lower({t}) AS {lw}",
    ]
    words = ", ".join(_lit(w) for w in CANCELLED_WORDS)
    filled = f"{t} <> ''"
    padded = f"{filled} AND {v} <> {t}"
    bad = _impossible_date(d)
    both = f"{sl} AND {f1} <= 12 AND {f2} <= 12 AND {f1} <> {f2}"
    return (
        first,
        second,
        [
            ("blank", f"count_if({v} IS NULL OR {t} = '')"),
            ("filled", f"count_if({filled})"),
            ("padded", f"count_if({padded})"),
            ("padded_ex", f"min({v}) FILTER (WHERE {padded})"),
            ("num", f"count_if({filled} AND {n} IS NOT NULL)"),
            # A value with a currency mark or a comma shows the fix best; a plain one otherwise.
            (
                "num_ex",
                f"min({t}) FILTER (WHERE {n} IS NOT NULL "
                f"AND NOT regexp_matches({t}, '^[+-]?[0-9]+$'))",
            ),
            ("num_any_ex", f"min({t}) FILTER (WHERE {n} IS NOT NULL)"),
            ("lead0", f"count_if(regexp_matches({t}, '^[+-]?0[0-9]'))"),
            ("neg", f"count_if({n} < 0)"),
            ("neg_ex", f"min({t}) FILTER (WHERE {n} < 0)"),
            ("iso", f"count_if({filled} AND {d} IS NOT NULL)"),
            ("iso_ex", f"min({t}) FILTER (WHERE {d} IS NOT NULL AND NOT {bad})"),
            ("iso_bad", f"count_if({bad})"),
            ("iso_bad_ex", f"min({t}) FILTER (WHERE {bad})"),
            ("slash", f"count_if({sl})"),
            ("day_only", f"count_if({sl} AND {f1} > 12)"),
            ("month_only", f"count_if({sl} AND {f2} > 12)"),
            ("both_ex", f"min({t}) FILTER (WHERE {both})"),
            ("slash_ex", f"min({t}) FILTER (WHERE {sl})"),
            ("cancel", f"count_if({lw} IN ({words}))"),
            ("cancel_ex", f"min({t}) FILTER (WHERE {lw} IN ({words}))"),
            ("maxlen", f"max(length({v}))"),
        ],
    )


def _value_metrics(col: Column, c: str, a: str) -> Metrics:
    if col.family == "text":
        return _text_metrics(c, a)
    v = f"{a}_v"
    out = [("blank", f"count_if({v} IS NULL)"), ("filled", f"count_if({v} IS NOT NULL)")]
    if col.family in {"number", "float"}:
        out += [("neg", f"count_if({v} < 0)"), ("neg_ex", f"CAST(min({v}) AS VARCHAR)")]
    if col.family == "float":
        out += [
            ("nonfinite", f"count_if(isinf({v}) OR isnan({v}))"),
            ("nonfinite_ex", f"CAST(min({v}) FILTER (WHERE isinf({v}) OR isnan({v})) AS VARCHAR)"),
        ]
    if col.family == "date":
        bad = _impossible_date(v)
        out += [
            ("date_bad", f"count_if({bad})"),
            ("date_bad_ex", f"CAST(min({v}) FILTER (WHERE {bad}) AS VARCHAR)"),
        ]
    return [f"{c} AS {v}"], [v], out


_EXAMPLES = ("_ex",)


def _merge(into: dict[str, Any], key: str, value: Any) -> None:
    if key.endswith(_EXAMPLES):
        if into.get(key) is None and value is not None:
            into[key] = str(value)
        return
    if key == "maxlen":
        into[key] = max(int(into.get(key) or 0), int(value or 0))
        return
    into[key] = int(into.get(key) or 0) + int(value or 0)


Progress = Callable[[dict[str, Any]], None]


class _Held:
    """A borrowed serving cursor. ``close`` gives it back to the lease, not the lake."""

    def __init__(self, con: Any) -> None:
        self._con = con

    def execute(self, *args: Any) -> Any:
        return self._con.execute(*args)

    def close(self) -> None:
        return None


class _Lease:
    """One serving lease for a table's look, opened when first used.

    Opening the lake file is the slow part, so the many small reads of one
    table share one lease. ``let_go`` returns it; the next read opens again.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._con: Any = None

    def open(self) -> _Held:
        if self._con is None:
            self._con = connect_serving(self.path)
        return _Held(self._con)

    def let_go(self) -> None:
        if self._con is not None:
            con, self._con = self._con, None
            con.close()


def _read_stats(
    rd: _Lease,
    schema: str,
    table: str,
    cols: list[Column],
    rows: int,
    base: bool,
    progress: Progress,
) -> dict[str, dict[str, Any]]:
    """Per-column counts over every row, one serving lease per slice of rows."""
    rel = _rel(schema, table)
    checked = [c for c in cols if not c.lineage]
    stats: dict[str, dict[str, Any]] = {c.name: {} for c in checked}
    slices = [""]
    if base and rows > SCAN_SLICE_ROWS:
        con = rd.open()
        try:
            row = con.execute(f"SELECT max(rowid) FROM {rel}").fetchone()
        finally:
            con.close()
        # rowids can have gaps after a delete, so the slices run to the last rowid.
        last = int(row[0]) + 1 if row and row[0] is not None else rows
        slices = [
            f"WHERE rowid >= {lo} AND rowid < {lo + SCAN_SLICE_ROWS}"
            for lo in range(0, last, SCAN_SLICE_ROWS)
        ]
    read = 0
    for where in slices:
        con = rd.open()
        try:
            for start in range(0, len(checked), COLUMNS_PER_READ):
                batch = checked[start : start + COLUMNS_PER_READ]
                names: list[tuple[str, str]] = []
                parts: list[str] = []
                one: list[str] = []
                two: list[str] = []
                for j, col in enumerate(batch):
                    first, second, aggs = _value_metrics(col, _q(col.name), f"_m{j}")
                    one.extend(first)
                    two.extend(second)
                    for key, sql in aggs:
                        if key.endswith(_EXAMPLES):
                            continue  # read after, only where there is something to show
                        names.append((col.name, key))
                        parts.append(sql)
                got = con.execute(
                    f"SELECT {', '.join(parts)} FROM (SELECT {', '.join(two)} "
                    f"FROM (SELECT {', '.join(one)} FROM {rel} {where}))"
                ).fetchone()
                for (name, key), value in zip(names, got or (), strict=False):
                    _merge(stats[name], key, value)
            if where:
                row = con.execute(f"SELECT COUNT(*) FROM {rel} {where}").fetchone()
                read += int(row[0]) if row else 0
            else:
                read = rows
        finally:
            con.close()
            if len(slices) > 1:
                # Between slices of a big table an ingest waiting for the lake gets in.
                rd.let_go()
        progress({"step": "reading", "rows_read": read})
    _read_examples(rd, rel, checked, stats)
    return stats


#: The count an example belongs to. An example is read only when its count is not 0.
_EXAMPLE_OF = {
    "padded_ex": "padded",
    "num_ex": "num",
    "num_any_ex": "num",
    "neg_ex": "neg",
    "iso_ex": "iso",
    "iso_bad_ex": "iso_bad",
    "both_ex": "slash",
    "slash_ex": "slash",
    "cancel_ex": "cancel",
    "nonfinite_ex": "nonfinite",
    "date_bad_ex": "date_bad",
}


def _read_examples(
    rd: _Lease, rel: str, cols: list[Column], stats: dict[str, dict[str, Any]]
) -> None:
    """One before example per defect found. A filtered ``min`` per column is slow to
    plan, so only the ones with something to show are asked for."""
    wanted: list[tuple[int, Column, list[tuple[str, str]], list[str], list[str]]] = []
    for j, col in enumerate(cols):
        first, second, aggs = _value_metrics(col, _q(col.name), f"_m{j}")
        need = [
            (k, sql)
            for k, sql in aggs
            if k in _EXAMPLE_OF and int(stats[col.name].get(_EXAMPLE_OF[k]) or 0)
        ]
        if need:
            wanted.append((j, col, need, first, second))
    for start in range(0, len(wanted), COLUMNS_PER_READ):
        batch = wanted[start : start + COLUMNS_PER_READ]
        one = [x for _j, _c, _n, first, _s in batch for x in first]
        two = [x for _j, _c, _n, _f, second in batch for x in second]
        names = [(col.name, k) for _j, col, need, _f, _s in batch for k, _sql in need]
        parts = [sql for _j, _c, need, _f, _s in batch for _k, sql in need]
        con = rd.open()
        got = con.execute(
            f"SELECT {', '.join(parts)} FROM (SELECT {', '.join(two)} "
            f"FROM (SELECT {', '.join(one)} FROM {rel}))"
        ).fetchone()
        for (name, key), value in zip(names, got or (), strict=False):
            _merge(stats[name], key, value)


def _distincts(rd: _Lease, rel: str, cols: list[Column]) -> dict[str, int]:
    out: dict[str, int] = {}
    checked = [c for c in cols if not c.lineage and c.family in {"text", "number"}]
    for start in range(0, len(checked), COLUMNS_PER_READ):
        batch = checked[start : start + COLUMNS_PER_READ]
        sql = ", ".join(
            f"approx_count_distinct(trim(CAST({_q(c.name)} AS VARCHAR)))" for c in batch
        )
        con = rd.open()
        try:
            got = con.execute(f"SELECT {sql} FROM {rel}").fetchone() or ()
        finally:
            con.close()
        for col, value in zip(batch, got, strict=False):
            out[col.name] = int(value or 0)
    return out


def _business(cols: list[Column]) -> list[Column]:
    return [c for c in cols if not c.lineage]


def _duplicates(rd: _Lease, rel: str, cols: list[Column]) -> tuple[int, str | None]:
    biz = _business(cols)
    if not biz:
        return 0, None
    keys = ", ".join(_q(c.name) for c in biz)
    con = rd.open()
    try:
        row = con.execute(f"SELECT COUNT(*) - COUNT(DISTINCT hash({keys})) FROM {rel}").fetchone()
        extra = int(row[0]) if row else 0
        example = None
        if extra:
            shown = ", ".join(f"CAST({_q(c.name)} AS VARCHAR)" for c in biz[:4])
            got = con.execute(
                f"SELECT {shown} FROM {rel} GROUP BY {keys} HAVING COUNT(*) > 1 LIMIT 1"
            ).fetchone()
            if got is not None:
                example = ", ".join("blank" if v is None else str(v) for v in got)
    finally:
        con.close()
    return extra, example


def _case_variants(rd: _Lease, rel: str, col: str) -> tuple[int, str | None, str | None]:
    c = _q(col)
    sql = f"""
        SELECT COALESCE(SUM(n - top), 0), first(other ORDER BY n DESC), first(keep ORDER BY n DESC)
          FROM (
            SELECT k, SUM(n) AS n, MAX(n) AS top,
                   first(v ORDER BY n DESC, v) AS keep,
                   first(v ORDER BY n ASC, v) AS other
              FROM (
                SELECT lower(trim({c})) AS k, trim({c}) AS v, COUNT(*) AS n
                  FROM {rel} WHERE trim({c}) <> '' GROUP BY 1, 2
              )
             GROUP BY k HAVING COUNT(*) > 1
          )
    """
    con = rd.open()
    try:
        row = con.execute(sql).fetchone()
    finally:
        con.close()
    if row is None:
        return 0, None, None
    return int(row[0] or 0), row[1], row[2]


def _all_different(rd: _Lease, rel: str, col: Column, cols: list[Column]) -> bool:
    """Each filled value belongs to one row. Exact repeats of a row count once:
    they are set aside as repeats, and the key is whole without them."""
    c = _q(col.name)
    expr = f"trim({c})" if col.family == "text" else c
    where = f"trim({c}) <> ''" if col.family == "text" else f"{c} IS NOT NULL"
    rows = ", ".join(_q(x.name) for x in _business(cols))
    con = rd.open()
    try:
        row = con.execute(
            f"SELECT COUNT(DISTINCT {expr}), COUNT(DISTINCT hash({rows})) FROM {rel} WHERE {where}"
        ).fetchone()
    finally:
        con.close()
    return bool(row) and int(row[0]) == int(row[1])


def _fmt_number(value: Any) -> str | None:
    if value is None:
        return None
    return format(Decimal(str(value)).normalize(), "f")


def _example_number(rd: _Lease, raw: str | None) -> str | None:
    if raw is None:
        return None
    con = rd.open()
    try:
        exact = _number_of(_stripped("v"), f"DECIMAL(38,{MAX_SCALE})")
        row = con.execute(f"SELECT {exact} FROM (SELECT {_lit(raw)} AS v)").fetchone()
    finally:
        con.close()
    return _fmt_number(row[0]) if row else None


def _example_date(rd: _Lease, raw: str | None, order: str | None) -> str | None:
    if raw is None:
        return None
    expr = _ordered_date("v", order) if order else "TRY_CAST(trim(v) AS DATE)"
    con = rd.open()
    try:
        row = con.execute(
            f"SELECT CAST({expr} AS VARCHAR) FROM (SELECT {_lit(raw)} AS v)"
        ).fetchone()
    finally:
        con.close()
    return str(row[0]) if row and row[0] is not None else None


def _findings(
    rd: _Lease,
    rel: str,
    cols: list[Column],
    rows: int,
    stats: dict[str, dict[str, Any]],
    progress: Progress,
) -> list[Finding]:
    out: list[Finding] = []
    if rows == 0:
        return out
    progress({"step": "repeats", "rows_read": rows})
    extra, example = _duplicates(rd, rel, cols)
    if extra:
        out.append(
            Finding("duplicate_rows", "duplicate_rows", None, extra, example, None, "set_aside")
        )
    progress({"step": "values", "rows_read": rows})
    distinct = _distincts(rd, rel, cols)
    for col in _business(cols):
        s = stats.get(col.name, {})
        name = col.name
        filled = int(s.get("filled") or 0)
        blank = int(s.get("blank") or 0)
        many = distinct.get(name, 0)
        # Repeated rows repeat their key too; they are set aside, so they do not count here.
        key_like = filled >= 2 and many >= KEY_SHARE * max(filled - extra, 1)
        if (
            blank
            and key_like
            and (col.family != "text" or int(s.get("maxlen") or 0) <= KEY_MAX_LENGTH)
            and col.family in {"text", "number"}
            and _all_different(rd, rel, col, cols)
        ):
            out.append(
                Finding(f"blank_key:{name}", "blank_key", name, blank, None, None, "set_aside")
            )
        if col.family == "text" and filled:
            padded = int(s.get("padded") or 0)
            if padded:
                raw = s.get("padded_ex")
                out.append(
                    Finding(
                        f"extra_spaces:{name}",
                        "extra_spaces",
                        name,
                        padded,
                        raw,
                        raw.strip() if isinstance(raw, str) else None,
                        "fix",
                    )
                )
            num, iso, slash = (int(s.get(k) or 0) for k in ("num", "iso", "slash"))
            # A leading zero is a code (00123), and a number would lose it.
            numeric = num >= READ_SHARE * filled and not int(s.get("lead0") or 0)
            datey = not numeric and iso + slash >= READ_SHARE * filled
            if numeric:
                raw = s.get("num_ex") or s.get("num_any_ex")
                out.append(
                    Finding(
                        f"number_as_text:{name}",
                        "number_as_text",
                        name,
                        filled,
                        raw,
                        _example_number(rd, raw),
                        "fix",
                        detail={"not_read": filled - num},
                    )
                )
            elif datey and slash:
                both = s.get("both_ex") or s.get("slash_ex")
                out.append(
                    Finding(
                        f"mixed_date_order:{name}",
                        "mixed_date_order",
                        name,
                        slash,
                        both,
                        None,
                        "ask",
                        choices={o: _example_date(rd, both, o) or "" for o in ORDERS},
                        detail={
                            "day_first_only": int(s.get("day_only") or 0),
                            "month_first_only": int(s.get("month_only") or 0),
                            "iso": iso,
                            "not_read": filled - iso - slash,
                        },
                    )
                )
            elif datey:
                raw = s.get("iso_ex")
                out.append(
                    Finding(
                        f"date_as_text:{name}",
                        "date_as_text",
                        name,
                        filled,
                        raw,
                        _example_date(rd, raw, None),
                        "fix",
                        detail={"not_read": filled - iso},
                    )
                )
            if datey and int(s.get("iso_bad") or 0):
                out.append(
                    Finding(
                        f"impossible_dates:{name}",
                        "impossible_dates",
                        name,
                        int(s["iso_bad"]),
                        s.get("iso_bad_ex"),
                        None,
                        "set_aside",
                    )
                )
            if numeric and int(s.get("neg") or 0):
                out.append(
                    Finding(
                        f"negative_values:{name}",
                        "negative_values",
                        name,
                        int(s["neg"]),
                        s.get("neg_ex"),
                        None,
                        "name",
                    )
                )
            if int(s.get("cancel") or 0):
                out.append(
                    Finding(
                        f"cancelled_lines:{name}",
                        "cancelled_lines",
                        name,
                        int(s["cancel"]),
                        s.get("cancel_ex"),
                        None,
                        "name",
                    )
                )
            if not (numeric or datey) and many < KEY_SHARE * filled:
                changed, other, keep = _case_variants(rd, rel, name)
                if changed:
                    out.append(
                        Finding(
                            f"letter_case:{name}", "letter_case", name, changed, other, keep, "fix"
                        )
                    )
        if col.family in {"number", "float"} and int(s.get("neg") or 0):
            out.append(
                Finding(
                    f"negative_values:{name}",
                    "negative_values",
                    name,
                    int(s["neg"]),
                    s.get("neg_ex"),
                    None,
                    "name",
                )
            )
        if col.family == "float" and int(s.get("nonfinite") or 0):
            out.append(
                Finding(
                    f"impossible_numbers:{name}",
                    "impossible_numbers",
                    name,
                    int(s["nonfinite"]),
                    s.get("nonfinite_ex"),
                    None,
                    "set_aside",
                )
            )
        if col.family == "date" and int(s.get("date_bad") or 0):
            out.append(
                Finding(
                    f"impossible_dates:{name}",
                    "impossible_dates",
                    name,
                    int(s["date_bad"]),
                    s.get("date_bad_ex"),
                    None,
                    "set_aside",
                )
            )
    return out


_DATE_KINDS = frozenset({"date_as_text", "mixed_date_order", "impossible_dates"})


def _withhold(f: Finding, table: str) -> Finding:
    """A personal value is not shown as an example. The count and the fix stay."""
    shown = [v for v in (f.before, f.after, *f.choices.values()) if v]
    if f.column is None:
        # A repeated row's example spans columns; any personal one hides it all.
        personal = bool(f.before) and column_is_pii("", [f.before], table=table)
    elif f.kind in _DATE_KINDS:
        # Any date can look like a birth date by its value alone. The question
        # "day first or month first" cannot be answered without seeing one, so a
        # date is withheld when its column is named as personal (a birth date).
        personal = column_is_pii(f.column, [], table=table)
    else:
        personal = column_is_pii(f.column, shown, table=table)
    if personal:
        f.before = f.after = None
        f.choices = {k: "" for k in f.choices}
        f.detail["example_withheld"] = "personal"
    return f


def scan_table(path: Path, grant: str, *, progress: Progress | None = None) -> dict[str, Any]:
    """Every finding on one granted table. Reads only; writes nothing."""
    tell: Progress = progress or (lambda _p: None)
    rd = _Lease(path)
    try:
        con = rd.open()
        schema, table, base = _resolve(con, grant)
        cols = _columns(con, schema, table)
        rel = _rel(schema, table)
        rows = _count(con, rel)
        tell({"step": "counted", "rows_read": 0, "rows_total": rows})
        stats = _read_stats(rd, schema, table, cols, rows, base, tell)
        found = [_withhold(f, table) for f in _findings(rd, rel, cols, rows, stats, tell)]
    finally:
        rd.let_go()
    return {
        "table": grant,
        "relation": f"{schema}.{table}",
        "rows": rows,
        "columns": len(cols),
        "findings": [asdict(f) for f in found],
        "not_checked": NOT_CHECKED,
        "scanned_at": _now(),
    }


# --- the store of what was approved ---------------------------------------------


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ensure_state(con: Any) -> None:
    con.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_STATE} (
          space_id VARCHAR,
          source_table VARCHAR,
          run_id VARCHAR,
          state VARCHAR,
          fixes_json VARCHAR,
          seen_json VARCHAR,
          pending_json VARCHAR,
          kept_table VARCHAR,
          aside_table VARCHAR,
          actor VARCHAR,
          applied_at VARCHAR,
          undone_at VARCHAR
        )
        """
    )


def _state_exists(con: Any) -> bool:
    row = con.execute(
        "SELECT COUNT(*) FROM information_schema.tables "
        "WHERE table_schema = 'main' AND table_name = '_space_clean_state'"
    ).fetchone()
    return bool(row) and int(row[0]) > 0


def _state_row(con: Any, space_id: str, table: str) -> dict[str, Any] | None:
    if not _state_exists(con):
        return None
    cur = con.execute(
        f"SELECT * FROM {_STATE} WHERE space_id = ? AND source_table = ?", [space_id, table]
    )
    row = cur.fetchone()
    if row is None:
        return None
    names = [d[0] for d in cur.description]
    held = dict(zip(names, row, strict=True))
    for key in ("fixes_json", "seen_json", "pending_json"):
        held[key[: -len("_json")]] = json.loads(held.pop(key) or "[]")
    return held


def _put_state(con: Any, space_id: str, table: str, **values: Any) -> None:
    _ensure_state(con)
    held = _state_row(con, space_id, table) or {}
    merged = {**held, **values}
    con.execute(f"DELETE FROM {_STATE} WHERE space_id = ? AND source_table = ?", [space_id, table])
    con.execute(
        f"INSERT INTO {_STATE} VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            space_id,
            table,
            merged.get("run_id"),
            merged.get("state"),
            json.dumps(merged.get("fixes") or []),
            json.dumps(merged.get("seen") or []),
            json.dumps(merged.get("pending") or []),
            merged.get("kept_table"),
            merged.get("aside_table"),
            merged.get("actor"),
            merged.get("applied_at"),
            merged.get("undone_at"),
        ],
    )


def read_state(path: Path, space_id: str, table: str) -> dict[str, Any] | None:
    if not Path(path).is_file():
        return None
    con = connect_serving(path)
    try:
        return _state_row(con, space_id, table)
    finally:
        con.close()


# --- apply ------------------------------------------------------------------------


@dataclass(frozen=True)
class Fix:
    """One approved fix. The rule, never the values: a daily copy is fixed by the same rule."""

    id: str
    kind: str
    column: str | None
    choice: str | None = None


def _plan(cols: list[Column], fixes: list[Fix]) -> dict[str, Any]:
    names = {c.name for c in cols}
    for f in fixes:
        if f.column is not None and f.column not in names:
            raise CleanProblem("changed", f.column)
        if f.kind == "mixed_date_order" and f.choice not in ORDERS:
            raise CleanProblem("choice_needed", f.column)
    return {
        "dup": any(f.kind == "duplicate_rows" for f in fixes),
        "by_column": {c.name: [f for f in fixes if f.column == c.name] for c in cols},
    }


def _apply_sql(
    con: Any,
    rel: str,
    cols: list[Column],
    fixes: list[Fix],
    run_id: str,
) -> tuple[str, list[tuple[str, str, str]], list[tuple[str, Fix, str, str]]]:
    """(scored view SQL, set-aside conditions, fixed columns).

    Every fixed column is ``(name, fix, old expr, new expr)``. A condition is
    ``(sql, reason, column)``; the first that holds sets the row aside.
    """
    plan = _plan(cols, fixes)
    joins: list[str] = []
    select: list[str] = []
    fixed: list[tuple[str, Fix, str, str]] = []
    aside: list[tuple[str, str, str]] = []
    if plan["dup"]:
        keys = ", ".join(f"s.{_q(c.name)}" for c in _business(cols))
        aside.append(
            (f"row_number() OVER (PARTITION BY {keys} ORDER BY s.{_ORD}) > 1", "duplicate_row", "")
        )
    for i, col in enumerate(cols):
        old = f"s.{_q(col.name)}"
        new = old
        mine: list[Fix] = plan["by_column"].get(col.name, [])
        kinds = {f.kind: f for f in mine}
        if "blank_key" in kinds:
            aside.append((f"NOT {_filled(old)}", "blank_key", col.name))
        if col.family == "text":
            as_date = f"TRY_CAST(trim({old}) AS DATE)"
            if "extra_spaces" in kinds:
                new = f"CASE WHEN trim({old}) <> '' THEN trim({old}) ELSE {old} END"
            if "letter_case" in kinds:
                m = f"_dms_case_{i}"
                con.execute(f"DROP TABLE IF EXISTS {m}")
                con.execute(
                    f"""
                    CREATE TEMP TABLE {m} AS
                    SELECT k, first(v ORDER BY n DESC, v) AS v FROM (
                      SELECT lower(trim({_q(col.name)})) AS k, trim({_q(col.name)}) AS v,
                             COUNT(*) AS n
                        FROM {rel} WHERE trim({_q(col.name)}) <> '' GROUP BY 1, 2
                    ) GROUP BY k HAVING COUNT(*) > 1
                    """
                )
                joins.append(f"LEFT JOIN {m} ON {m}.k = lower(trim({old}))")
                spaced = "TRUE" if "extra_spaces" in kinds else f"{old} = trim({old})"
                new = f"CASE WHEN {m}.v IS NOT NULL AND {spaced} THEN {m}.v ELSE {new} END"
            if "number_as_text" in kinds:
                num = _number(old)
                c = _q(col.name)
                decimals = f"length(split_part({_stripped(c)}, '.', 2))"
                got = con.execute(
                    f"SELECT max({decimals}) FILTER (WHERE {_number(c)} IS NOT NULL "
                    f"AND {decimals} <= {MAX_SCALE}), max(abs({_number(c)})) FROM {rel}"
                ).fetchone() or (0, 0)
                scale = int(got[0] or 0)
                biggest = float(got[1] or 0)
                # The narrowest exact type the column fits. DECIMAL(38, s) casts are
                # far slower than DECIMAL(18, s), so 38 digits only when needed.
                if scale == 0:
                    target = "BIGINT" if biggest < 2.0**62 else "DECIMAL(38,0)"
                elif biggest < 10.0 ** (17 - scale):
                    target = f"DECIMAL(18,{scale})"
                else:
                    target = f"DECIMAL(38,{scale})"
                new = _number_of(_stripped(old), target)
                aside.append((f"trim({old}) <> '' AND {num} IS NULL", "not_a_number", col.name))
                # More decimals than a fix keeps would change the value: set aside, not rounded.
                aside.append(
                    (
                        f"{num} IS NOT NULL "
                        f"AND length(split_part({_stripped(old)}, '.', 2)) > {MAX_SCALE}",
                        "too_many_decimals",
                        col.name,
                    )
                )
            elif "mixed_date_order" in kinds:
                order = kinds["mixed_date_order"].choice or ""
                new = as_date = _ordered_date(old, order)
                aside.append(
                    (f"trim({old}) <> '' AND {new} IS NULL", f"date_not_{order}", col.name)
                )
            elif "date_as_text" in kinds:
                new = as_date
                aside.append((f"trim({old}) <> '' AND {new} IS NULL", "not_a_date", col.name))
            if "impossible_dates" in kinds:
                aside.append((_impossible_date(as_date), "impossible_date", col.name))
        elif "impossible_dates" in kinds:
            aside.append((_impossible_date(old), "impossible_date", col.name))
        if "impossible_numbers" in kinds:
            aside.append((f"(isinf({old}) OR isnan({old}))", "impossible_number", col.name))
        if new != old:
            fixed.extend((col.name, f, old, new) for f in mine if ACTIONS[f.kind] in {"fix", "ask"})
        select.append(f"{new} AS {_q(f'__dms_new_{i}')}")
    reason = (
        "CASE " + " ".join(f"WHEN {c} THEN {_lit(r)}" for c, r, _ in aside) + " END"
        if aside
        else "NULL"
    )
    column = (
        "CASE " + " ".join(f"WHEN {c} THEN {_lit(n)}" for c, _, n in aside) + " END"
        if aside
        else "NULL"
    )
    olds = ", ".join([*(f"s.{_q(c.name)}" for c in cols), f"s.{_q(_ORD)}"])
    sql = (
        f"SELECT {olds}, {', '.join(select)}, {reason} AS {_q(_REASON)}, "
        f"{column} AS {_q(_REASON_COLUMN)}, {_lit(run_id)} AS {_q(_RUN)} "
        f"FROM _dms_clean_src s {' '.join(joins)}"
    )
    return sql, aside, fixed


def _limits(con: Any, path: Path) -> None:
    """Spill to disk instead of growing past the lake memory limit."""
    spill = Path(path).parent / "_duck_tmp_clean"
    for stmt in (
        f"SET memory_limit='{lake_memory_limit()}'",
        f"SET temp_directory={_lit(spill.as_posix())}",
    ):
        try:
            con.execute(stmt)
        except Exception:  # noqa: BLE001 - a parent that already spilled keeps its own
            logger.debug("space_clean: %s not set", stmt.split("=")[0])


def _run_apply(
    con: Any,
    path: Path,
    *,
    space_id: str,
    grant: str,
    fixes: list[Fix],
    expect_rows: int | None,
) -> dict[str, Any]:
    """Build kept and set-aside tables inside the caller's transaction."""
    schema, table, base = _resolve(con, grant)
    cols = _columns(con, schema, table)
    rel = _rel(schema, table)
    rows_in = _count(con, rel)
    if expect_rows is not None and rows_in != expect_rows:
        raise CleanProblem("changed")
    run_id = str(uuid.uuid4())
    kept, aside_table = output_names(space_id, table)
    con.execute("DROP TABLE IF EXISTS _dms_clean_src")
    if base:
        con.execute(f"CREATE TEMP VIEW _dms_clean_src AS SELECT *, rowid AS {_ORD} FROM {rel}")
    else:
        con.execute(
            f"CREATE TEMP TABLE _dms_clean_src AS "
            f"SELECT *, row_number() OVER () AS {_ORD} FROM {rel}"
        )
    scored_sql, _aside, fixed = _apply_sql(con, rel, cols, fixes, run_id)
    # Scored once, then read three times. As a view the window over every column and
    # every conversion ran again for each read. Past the memory limit it spills.
    con.execute("DROP TABLE IF EXISTS _dms_clean_scored")
    con.execute(f"CREATE TEMP TABLE _dms_clean_scored AS {scored_sql}")
    out_cols = ", ".join(f"{_q(f'__dms_new_{i}')} AS {_q(c.name)}" for i, c in enumerate(cols))
    old_cols = ", ".join(_q(c.name) for c in cols)
    ks, kt = _split(kept)
    qs, qt = _split(aside_table)
    con.execute(
        f"CREATE OR REPLACE TABLE {_rel(ks, kt)} AS SELECT {out_cols} FROM _dms_clean_scored "
        f"WHERE {_q(_REASON)} IS NULL ORDER BY {_q(_ORD)}"
    )
    con.execute(
        f"CREATE OR REPLACE TABLE {_rel(qs, qt)} AS SELECT {old_cols}, {_q(_REASON)}, "
        f"{_q(_REASON_COLUMN)}, {_q(_RUN)} FROM _dms_clean_scored WHERE {_q(_REASON)} IS NOT NULL"
    )
    kept_n = _count(con, _rel(ks, kt))
    aside_n = _count(con, _rel(qs, qt))
    if kept_n + aside_n != rows_in:
        raise CleanProblem("not_balanced")
    reasons = con.execute(
        f"SELECT {_q(_REASON)}, {_q(_REASON_COLUMN)}, COUNT(*) FROM {_rel(qs, qt)} "
        "GROUP BY 1, 2 ORDER BY 3 DESC, 1, 2"
    ).fetchall()
    changed: list[dict[str, Any]] = []
    if fixed:
        parts: list[str] = []
        for name, f, _old, _new in fixed:
            i = [c.name for c in cols].index(name)
            o, n = _q(name), _q(f"__dms_new_{i}")
            if f.kind in {"number_as_text", "date_as_text", "mixed_date_order"}:
                # The type changed: every filled value was read into the new type.
                parts.append(f"count_if({_filled(o)})")
            else:
                parts.append(f"count_if({o} IS DISTINCT FROM CAST({n} AS VARCHAR))")
            parts.append(f"count_if({_filled(o)} AND {n} IS NULL)")
        got = (
            con.execute(
                f"SELECT {', '.join(parts)} FROM _dms_clean_scored WHERE {_q(_REASON)} IS NULL"
            ).fetchone()
            or ()
        )
        for j, (name, f, _old, _new) in enumerate(fixed):
            lost = int(got[2 * j + 1] or 0)
            if lost:
                raise CleanProblem("lost_value", name)
            changed.append(
                {"id": f.id, "kind": f.kind, "column": name, "rows_changed": int(got[2 * j] or 0)}
            )
    con.execute("DROP TABLE IF EXISTS _dms_clean_scored")
    con.execute("DROP VIEW IF EXISTS _dms_clean_src")
    con.execute("DROP TABLE IF EXISTS _dms_clean_src")
    counts: dict[str, int] = {}
    for reason, column, n in reasons:
        key = f"{reason}:{column}" if column else str(reason)
        counts[key] = counts.get(key, 0) + int(n)
    receipt = PromoteReceipt(
        run_id=run_id,
        target=kept,
        sources=[f"{schema}.{table}"],
        source_rows=rows_in,
        passed=kept_n,
        quarantined=aside_n,
        counts_by_reason=counts,
        dedup_key=[],
        lineage="propagate",
        table=kept,
        quarantine_table=aside_table,
    )
    _record_promote_receipt(con, receipt)
    return {
        "run_id": run_id,
        "table": grant,
        "source": f"{schema}.{table}",
        "kept_table": kept,
        "aside_table": aside_table,
        "rows_in": rows_in,
        "rows_kept": kept_n,
        "rows_set_aside": aside_n,
        "set_aside": [
            {"reason": str(r), "column": c or None, "rows": int(n)} for r, c, n in reasons
        ],
        "changed": changed,
    }


def _write(path: Path, run: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    from dms_executor.lake_registry import IngestWaitTimeout

    try:
        con = connect_file(path, write=True)
    except IngestWaitTimeout:
        raise CleanProblem("lake_busy") from None
    started = False
    try:
        _limits(con, path)
        ensure_lake_schemas(con)
        con.execute("BEGIN")
        started = True
        out = run(con)
        con.execute("COMMIT")
        started = False
        return out
    except Exception:
        if started:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def _fixes_from(
    findings: list[dict[str, Any]], chosen: Iterable[str], choices: dict[str, str]
) -> list[Fix]:
    by_id = {str(f["id"]): f for f in findings}
    out: list[Fix] = []
    for fid in dict.fromkeys(chosen):
        f = by_id.get(fid)
        if f is None:
            raise CleanProblem("unknown_fix")
        if f["action"] == "name":
            continue
        out.append(Fix(fid, str(f["kind"]), f.get("column"), choices.get(fid)))
    return out


def apply_fixes(
    path: Path,
    *,
    space_id: str,
    grant: str,
    scan: dict[str, Any],
    chosen: list[str],
    choices: dict[str, str],
    actor: str,
) -> dict[str, Any]:
    """The one press. ``scan`` is the latest scan the person saw."""
    fixes = _fixes_from(list(scan.get("findings") or []), chosen, choices)
    if not fixes:
        raise CleanProblem("nothing_chosen")
    seen = [str(f["id"]) for f in scan.get("findings") or []]

    def run(con: Any) -> dict[str, Any]:
        out = _run_apply(
            con, path, space_id=space_id, grant=grant, fixes=fixes, expect_rows=int(scan["rows"])
        )
        _put_state(
            con,
            space_id,
            grant,
            run_id=out["run_id"],
            state="applied",
            fixes=[asdict(f) for f in fixes],
            seen=seen,
            pending=[],
            kept_table=out["kept_table"],
            aside_table=out["aside_table"],
            actor=actor,
            applied_at=_now(),
            undone_at=None,
        )
        return out

    return _write(path, run)


def undo(path: Path, *, space_id: str, grant: str, actor: str) -> dict[str, Any]:
    """Drop the kept and set-aside tables. The source was never changed."""

    def run(con: Any) -> dict[str, Any]:
        held = _state_row(con, space_id, grant)
        if held is None or held.get("state") != "applied":
            raise CleanProblem("nothing_to_undo")
        for qual in (held.get("kept_table"), held.get("aside_table")):
            if qual:
                s, t = _split(str(qual))
                con.execute(f"DROP TABLE IF EXISTS {_rel(s, t)}")
        _put_state(con, space_id, grant, state="undone", undone_at=_now(), actor=actor)
        return {"table": grant, "state": "undone", "run_id": held.get("run_id")}

    return _write(path, run)


def figure(path: Path, *, space_id: str, grant: str) -> dict[str, Any]:
    """How many rows the Space reads for this table, and which table it read."""
    con = connect_serving(path)
    try:
        held = _state_row(con, space_id, grant)
        schema, table, _base = _resolve(con, grant)
        read = f"{schema}.{table}"
        if held is not None and held.get("state") == "applied" and held.get("kept_table"):
            s, t = _split(str(held["kept_table"]))
            exists = con.execute(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema = ? AND table_name = ?",
                [s, t],
            ).fetchone()
            if exists and int(exists[0]):
                read = f"{s}.{t}"
        s, t = _split(read)
        return {"table": grant, "table_read": read, "rows": _count(con, _rel(s, t))}
    finally:
        con.close()


def receipt(path: Path, *, space_id: str, grant: str) -> dict[str, Any]:
    _schema, table = _split(grant)
    kept, _aside = output_names(space_id, table)
    return latest_promote_receipt(kept, path=path)


# --- a daily copy after Apply ------------------------------------------------------


def after_copy(
    space_id: str, tables: Iterable[str], *, path: Path | None = None
) -> list[dict[str, Any]]:
    """The same approved fixes on a fresh copy, and a fresh look for new kinds."""
    if not enabled():
        return []
    db = Path(path or warehouse_path())
    done: list[dict[str, Any]] = []
    for name in tables:
        grant = _match_state(db, space_id, str(name))
        if grant is None:
            continue
        held = read_state(db, space_id, grant) or {}
        if held.get("state") != "applied":
            continue
        fixes = [Fix(**f) for f in held.get("fixes") or []]
        seen = set(held.get("seen") or [])
        try:
            fresh = scan_table(db, grant)
            pending = [f for f in fresh["findings"] if f["id"] not in seen]
            done.append(_write(db, _reapply(space_id, grant, fixes, pending, db)))
            with _LOCK:
                for f in fresh["findings"]:
                    f["new_since_apply"] = f["id"] not in seen
                _LAST[(space_id, grant)] = fresh
        except CleanProblem as exc:
            logger.warning("space_clean after copy %s: %s", grant, exc.code)
            done.append({"table": grant, "problem": exc.to_dict()})
    return done


def _reapply(
    space_id: str, grant: str, fixes: list[Fix], pending: list[dict[str, Any]], db: Path
) -> Callable[[Any], dict[str, Any]]:
    def run(con: Any) -> dict[str, Any]:
        out = _run_apply(con, db, space_id=space_id, grant=grant, fixes=fixes, expect_rows=None)
        _put_state(
            con,
            space_id,
            grant,
            run_id=out["run_id"],
            pending=pending,
            applied_at=_now(),
            actor="daily copy",
        )
        out["new_findings"] = pending
        return out

    return run


def _match_state(path: Path, space_id: str, name: str) -> str | None:
    """The cleaned grant a copied table name stands for, bare or with its schema."""
    if not Path(path).is_file():
        return None
    con = connect_serving(path)
    try:
        if not _state_exists(con):
            return None
        rows = con.execute(
            f"SELECT source_table FROM {_STATE} WHERE space_id = ?", [space_id]
        ).fetchall()
    finally:
        con.close()
    want = _split(name)
    for (held,) in rows:
        if _split(str(held))[1] == want[1]:
            return str(held)
    return None


# --- scans in the background, with real progress ------------------------------------

_JOBS: dict[str, dict[str, Any]] = {}
_LAST: dict[tuple[str, str], dict[str, Any]] = {}
_LOCK = threading.Lock()
_JOB_CAP = 200


def start_scan(path: Path, *, space_id: str, tables: list[str]) -> dict[str, Any]:
    """Look at each table in turn. The page reads ``scan_status`` for progress."""
    job_id = uuid.uuid4().hex
    job: dict[str, Any] = {
        "job_id": job_id,
        "space_id": space_id,
        "state": "running",
        "started_at": _now(),
        "tables": [
            {"table": t, "state": "waiting", "step": None, "rows_read": 0, "rows_total": None}
            for t in tables
        ],
    }
    with _LOCK:
        _JOBS[job_id] = job
        while len(_JOBS) > _JOB_CAP:
            _JOBS.pop(next(iter(_JOBS)))

    def _run() -> None:
        for entry in job["tables"]:
            name = entry["table"]

            def tell(p: dict[str, Any], entry: dict[str, Any] = entry) -> None:
                with _LOCK:
                    entry.update(p)

            with _LOCK:
                entry["state"] = "reading"
            try:
                got = scan_table(Path(path), name, progress=tell)
                held = read_state(Path(path), space_id, name)
                if held is not None and held.get("state") == "applied":
                    seen = set(held.get("seen") or [])
                    for f in got["findings"]:
                        f["new_since_apply"] = f["id"] not in seen
                with _LOCK:
                    _LAST[(space_id, name)] = got
                    entry.update(
                        state="done", rows_read=got["rows"], rows_total=got["rows"], result=got
                    )
            except CleanProblem as exc:
                with _LOCK:
                    entry.update(state="failed", problem=exc.to_dict())
            except Exception as exc:  # noqa: BLE001 - the page gets one sentence, the log the type
                logger.warning("space_clean scan %s: %s", name, type(exc).__name__)
                with _LOCK:
                    entry.update(state="failed", problem=CleanProblem("failed").to_dict())
        with _LOCK:
            job["state"] = "done"
            job["finished_at"] = _now()

    threading.Thread(target=_run, name=f"dms-clean-{job_id[:8]}", daemon=True).start()
    return scan_status(job_id, space_id=space_id)


def scan_status(job_id: str, *, space_id: str) -> dict[str, Any]:
    with _LOCK:
        job = _JOBS.get(job_id)
        if job is None or job["space_id"] != space_id:
            raise CleanProblem("scan_unknown")
        return json.loads(json.dumps(job))


def last_scan(space_id: str, table: str) -> dict[str, Any] | None:
    with _LOCK:
        got = _LAST.get((space_id, table))
        return json.loads(json.dumps(got)) if got is not None else None


def wait_for(job_id: str, *, space_id: str, timeout_s: float = 60.0) -> dict[str, Any]:
    """For tests and the CLI: block until the scan is done."""
    stop = time.monotonic() + timeout_s
    while True:
        got = scan_status(job_id, space_id=space_id)
        if got["state"] == "done" or time.monotonic() > stop:
            return got
        time.sleep(0.02)


def reset() -> None:
    with _LOCK:
        _JOBS.clear()
        _LAST.clear()
