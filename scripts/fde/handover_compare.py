"""Handover check engine: prove every record of an old system arrived in the new one.

Read-only. No AI model. No write to either system. Both sides are DuckDB files
attached READ_ONLY: a landed copy of each system (``kits/handover.py`` lands a
live source through ``dms_executor.db_connector`` first). Scratch tables live
in an in-memory DuckDB that spills under a temp folder the caller names.

A person writes and approves the mapping (old table and column to new table
and column). The engine never guesses a key, a column pair or a format rule:

* a table with no declared key is BLOCKED, never compared;
* a side that was cut (``truncated``) or could not be read is BLOCKED, and no
  missing or extra row is reported for it;
* a format difference matches only when the mapping declares a rule for that
  column (``trim``, ``case``, ``leading_zeros``, ``value_map``, ``date_format``,
  ``scale``), and the report counts the rows that matched only because of it;
* duplicate and NULL keys already on the old side are reported as already
  there. Their rows are compared as whole rows, not blamed on the move.

Findings carry keys, column names and counts. Old and new values are written
only with ``show_values``; a ``dms_core.pii`` column stays masked even then.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

SOURCE = "scripts/fde/handover_compare.py"
PROVENANCE = frozenset({"_src", "_ingest_id"})
REGISTRY = "_ingest_registry"
TEXT_RULES = ("trim", "case", "leading_zeros", "value_map")
RULES = (*TEXT_RULES, "date_format", "scale")
FILTER_OPS = ("=", "!=", "<", "<=", ">", ">=", "in", "not_in", "is_null", "not_null")
MAX_SCALE = 10
#: Characters ``trim`` removes: space, tab, CR, LF and the no-break space.
TRIM_CHARS = " \t\r\n "
#: A double total is equal when it is this close, relative to its size.
APPROX_REL = Decimal("1e-9")
SAMPLE = 10

#: Finding kinds that fail a table. The rest are information.
FAIL_KINDS = (
    "missing_row",
    "extra_row",
    "changed_value",
    "duplicate_row",
    "duplicate_key_rows_differ",
    "null_key_row_missing",
    "null_key_row_extra",
)
INFO_KINDS = ("old_duplicate_key", "old_null_key", "new_null_key")
CSV_HEADER = ("kind", "key", "column", "new_column", "count", "old_value", "new_value", "note")

_TOP_KEYS = frozenset(
    {
        "schema",
        "approved_by",
        "approved_at",
        "tables",
        "not_moved_tables",
        "new_only_tables",
        "links",
    }
)
_TABLE_KEYS = frozenset(
    {
        "old",
        "new",
        "key",
        "columns",
        "not_moved",
        "new_only",
        "filter_old",
        "filter_new",
        "discriminator",
    }
)
_COLUMN_KEYS = frozenset({"new", "rules", "unit"})
_NUMERIC = re.compile(
    r"^(TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT|UTINYINT|USMALLINT|UINTEGER|UBIGINT|UHUGEINT"
    r"|FLOAT|DOUBLE|REAL|DECIMAL(\(.*\))?|NUMERIC(\(.*\))?)$"
)
_APPROX = re.compile(r"^(FLOAT|DOUBLE|REAL)$")
_TEMPORAL = re.compile(r"^(DATE|TIMESTAMP.*|DATETIME)$")


class MappingError(ValueError):
    """The mapping file cannot be read as a mapping. ``problems`` lists why."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


# --------------------------------------------------------------------------- SQL text


def q(name: str) -> str:
    """A quoted identifier."""
    return '"' + str(name).replace('"', '""') + '"'


def lit(value: Any) -> str:
    """A string literal. DuckDB casts it to the column's type where it is compared."""
    if isinstance(value, bool):
        value = "true" if value else "false"
    return "'" + str(value).replace("'", "''") + "'"


# --------------------------------------------------------------------------- mapping


@dataclass(frozen=True)
class Rule:
    name: str
    arg: Any = None


@dataclass
class ColumnMap:
    old: str
    new: str
    rules: tuple[Rule, ...] = ()
    unit: str | None = None

    def rule(self, name: str) -> Rule | None:
        return next((r for r in self.rules if r.name == name), None)


@dataclass(frozen=True)
class Cond:
    column: str
    op: str
    value: Any = None


@dataclass
class TableMap:
    index: int
    old: str
    new: str
    key: list[str]
    columns: dict[str, ColumnMap]
    not_moved: dict[str, str] = field(default_factory=dict)
    new_only: dict[str, str] = field(default_factory=dict)
    filter_old: list[Cond] = field(default_factory=list)
    filter_new: list[Cond] = field(default_factory=list)
    discriminator: Cond | None = None

    @property
    def label(self) -> str:
        return f"{self.old} -> {self.new}"

    @property
    def slug(self) -> str:
        raw = f"{self.index:02d}-{self.old}-{self.new}"
        return re.sub(r"[^A-Za-z0-9_.-]+", "_", raw)[:120]


@dataclass(frozen=True)
class Link:
    child: str
    column: str
    parent: str
    parent_column: str


@dataclass
class Mapping:
    approved_by: str
    approved_at: str
    tables: list[TableMap]
    not_moved_tables: dict[str, str]
    new_only_tables: dict[str, str]
    links: list[Link]
    sha256: str = ""


def _reasons(raw: Any, where: str, problems: list[str]) -> dict[str, str]:
    """``{name: reason}``. A list of names has no reason and is refused."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        problems.append(f"{where}: give each name a reason ({{name: reason}})")
        return {}
    out: dict[str, str] = {}
    for name, reason in raw.items():
        if not str(reason or "").strip():
            problems.append(f"{where}.{name}: a reason is required")
        out[str(name)] = str(reason or "")
    return out


def _rule(raw: Any, where: str, problems: list[str]) -> Rule | None:
    if isinstance(raw, str):
        if raw in ("trim", "case", "leading_zeros"):
            return Rule(raw)
        problems.append(f"{where}: unknown rule {raw!r}")
        return None
    if not isinstance(raw, dict) or len(raw) != 1:
        problems.append(f"{where}: a rule is a name or a one-key mapping")
        return None
    name, arg = next(iter(raw.items()))
    if name == "case":
        if arg != "ignore":
            problems.append(f"{where}: case takes 'ignore'")
            return None
        return Rule("case")
    if name == "value_map":
        if not isinstance(arg, dict) or not arg:
            problems.append(f"{where}: value_map needs {{old value: new value}}")
            return None
        # YAML reads yes, no, on, off, 01 and 1.50 as other things. Quoted text only.
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in arg.items()):
            problems.append(f"{where}: quote every value_map key and value ('Y': 'Active')")
            return None
        return Rule("value_map", tuple((str(k), str(v)) for k, v in arg.items()))
    if name == "date_format":
        fmts = {"old": arg, "new": arg} if isinstance(arg, str) else arg
        if not isinstance(fmts, dict) or not fmts or set(fmts) - {"old", "new"}:
            problems.append(f"{where}: date_format is a format or {{old: fmt, new: fmt}}")
            return None
        if any(not isinstance(v, str) or "%" not in v for v in fmts.values()):
            problems.append(f"{where}: date_format needs strptime codes such as %d/%m/%Y")
            return None
        return Rule("date_format", (("old", fmts.get("old")), ("new", fmts.get("new"))))
    if name == "scale":
        if not isinstance(arg, int) or isinstance(arg, bool) or not 0 <= arg <= MAX_SCALE:
            problems.append(f"{where}: scale is a whole number of decimals, 0 to {MAX_SCALE}")
            return None
        return Rule("scale", arg)
    problems.append(f"{where}: unknown rule {name!r}")
    return None


def _conds(raw: Any, where: str, problems: list[str]) -> list[Cond]:
    if raw is None:
        return []
    items = raw if isinstance(raw, list) else [raw]
    out: list[Cond] = []
    for i, item in enumerate(items):
        spot = f"{where}[{i}]"
        if not isinstance(item, dict) or not str(item.get("column") or "").strip():
            problems.append(f"{spot}: a filter is {{column, op, value}}")
            continue
        if set(item) - {"column", "op", "value"}:
            problems.append(f"{spot}: unknown keys {sorted(set(item) - {'column', 'op', 'value'})}")
            continue
        op = str(item.get("op") or "=")
        if op not in FILTER_OPS:
            problems.append(f"{spot}: op must be one of {', '.join(FILTER_OPS)}")
            continue
        value = item.get("value")
        if op in ("in", "not_in"):
            if not isinstance(value, list) or not value:
                problems.append(f"{spot}: {op} needs a list of values")
                continue
            value = tuple(value)
        elif op in ("is_null", "not_null"):
            value = None
        elif value is None or isinstance(value, (dict, list)):
            problems.append(f"{spot}: {op} needs one plain value")
            continue
        values = value if isinstance(value, tuple) else (value,)
        plain = all(v is not None and not isinstance(v, (bool, dict, list)) for v in values)
        if op not in ("is_null", "not_null") and not plain:
            problems.append(f"{spot}: plain values only; quote yes, no, true and false")
            continue
        out.append(Cond(str(item["column"]), op, value))
    return out


def _table(index: int, raw: Any, problems: list[str]) -> TableMap | None:
    where = f"tables[{index}]"
    if not isinstance(raw, dict):
        problems.append(f"{where}: must be a mapping")
        return None
    extra = set(raw) - _TABLE_KEYS
    if extra:
        problems.append(f"{where}: unknown keys {sorted(extra)}")
    old, new = str(raw.get("old") or "").strip(), str(raw.get("new") or "").strip()
    if not old or not new:
        problems.append(f"{where}: old and new table names are required")
        return None
    where = f"tables[{index}] ({old} -> {new})"
    key = raw.get("key")
    if key is None:
        key = []
    if isinstance(key, str):
        key = [key]
    if not isinstance(key, list) or not all(isinstance(k, str) and k for k in key):
        problems.append(f"{where}: key is a list of old column names ([] if there is none)")
        key = []
    cols_raw = raw.get("columns")
    if not isinstance(cols_raw, dict) or not cols_raw:
        problems.append(f"{where}: columns is {{old column: new column}}")
        cols_raw = {}
    columns: dict[str, ColumnMap] = {}
    for old_col, spec in cols_raw.items():
        spot = f"{where}.columns.{old_col}"
        if isinstance(spec, str):
            columns[str(old_col)] = ColumnMap(str(old_col), spec)
            continue
        if not isinstance(spec, dict) or not str(spec.get("new") or "").strip():
            problems.append(f"{spot}: a new column name or {{new, rules, unit}}")
            continue
        if set(spec) - _COLUMN_KEYS:
            problems.append(f"{spot}: unknown keys {sorted(set(spec) - _COLUMN_KEYS)}")
        rules: list[Rule] = []
        for j, item in enumerate(spec.get("rules") or []):
            rule = _rule(item, f"{spot}.rules[{j}]", problems)
            if rule is None:
                continue
            if any(r.name == rule.name for r in rules):
                problems.append(f"{spot}: rule {rule.name} given twice")
                continue
            rules.append(rule)
        names = {r.name for r in rules}
        if {"date_format", "scale"} <= names:
            problems.append(f"{spot}: date_format and scale cannot both apply")
        if names & {"date_format", "scale"} and names & {"case", "leading_zeros", "value_map"}:
            problems.append(f"{spot}: date_format and scale combine with trim only")
        vm = next((r for r in rules if r.name == "value_map"), None)
        if vm is not None:
            folded = [
                (k.strip(TRIM_CHARS) if "trim" in names else k).casefold()
                if "case" in names
                else (k.strip(TRIM_CHARS) if "trim" in names else k)
                for k, _v in vm.arg
            ]
            if len(set(folded)) != len(folded):
                problems.append(f"{spot}: value_map has two keys that trim or case make one")
        unit = spec.get("unit")
        columns[str(old_col)] = ColumnMap(
            str(old_col), str(spec["new"]), tuple(rules), str(unit) if unit else None
        )
    for k in key:
        if k not in columns:
            problems.append(f"{where}: key column {k} is not in columns")
    for c in columns.values():
        if c.unit and c.unit not in columns:
            problems.append(f"{where}: unit {c.unit} of {c.old} is not a mapped column")
    news = [c.new for c in columns.values()]
    dupes = sorted({n for n in news if news.count(n) > 1})
    if dupes:
        problems.append(f"{where}: new columns mapped twice: {dupes}")
    disc = raw.get("discriminator")
    discriminator = None
    if disc is not None:
        if (
            not isinstance(disc, dict)
            or set(disc) != {"column", "value"}
            or isinstance(disc.get("value"), (dict, list, bool))
            or disc.get("value") is None
        ):
            problems.append(f"{where}: discriminator is {{column: new column, value: constant}}")
        else:
            discriminator = Cond(str(disc["column"]), "=", disc["value"])
    not_moved = _reasons(raw.get("not_moved"), f"{where}.not_moved", problems)
    for c in not_moved:
        if c in columns:
            problems.append(f"{where}: {c} is both mapped and not_moved")
    return TableMap(
        index=index,
        old=old,
        new=new,
        key=list(key),
        columns=columns,
        not_moved=not_moved,
        new_only=_reasons(raw.get("new_only"), f"{where}.new_only", problems),
        filter_old=_conds(raw.get("filter_old"), f"{where}.filter_old", problems),
        filter_new=_conds(raw.get("filter_new"), f"{where}.filter_new", problems),
        discriminator=discriminator,
    )


def parse_mapping(data: Any, raw: bytes = b"") -> Mapping:
    """A mapping, or ``MappingError`` listing every problem found. Approval is checked apart."""
    problems: list[str] = []
    if not isinstance(data, dict):
        raise MappingError(["the mapping file must be a mapping"])
    extra = set(data) - _TOP_KEYS
    if extra:
        problems.append(f"unknown top-level keys {sorted(extra)}")
    tables_raw = data.get("tables")
    if not isinstance(tables_raw, list) or not tables_raw:
        problems.append("tables is a non-empty list")
        tables_raw = []
    tables = [t for i, item in enumerate(tables_raw) if (t := _table(i, item, problems))]
    by_new: dict[str, list[TableMap]] = {}
    for t in tables:
        by_new.setdefault(t.new, []).append(t)
    for new, group in by_new.items():
        if len(group) < 2:
            continue
        values = [t.discriminator.value if t.discriminator else None for t in group]
        cols = {t.discriminator.column for t in group if t.discriminator}
        if None in values or len(cols) != 1:
            problems.append(
                f"{new} is fed by {len(group)} old tables: each needs a discriminator "
                "on the same new column"
            )
        elif len({str(v) for v in values}) != len(values):
            problems.append(f"{new}: two old tables share one discriminator value")
    links: list[Link] = []
    olds = [t.old for t in tables]
    for i, item in enumerate(data.get("links") or []):
        spot = f"links[{i}]"
        if not isinstance(item, dict) or set(item) != {
            "child",
            "column",
            "parent",
            "parent_column",
        }:
            problems.append(
                f"{spot}: a link is {{child, column, parent, parent_column}} (old names)"
            )
            continue
        link = Link(*(str(item[k]) for k in ("child", "column", "parent", "parent_column")))
        for name in (link.child, link.parent):
            if olds.count(name) != 1:
                problems.append(f"{spot}: {name} must be the old table of exactly one entry")
        links.append(link)
    not_moved = _reasons(data.get("not_moved_tables"), "not_moved_tables", problems)
    new_only = _reasons(data.get("new_only_tables"), "new_only_tables", problems)
    if problems:
        raise MappingError(problems)
    return Mapping(
        approved_by=str(data.get("approved_by") or "").strip(),
        approved_at=str(data.get("approved_at") or "").strip(),
        tables=tables,
        not_moved_tables=not_moved,
        new_only_tables=new_only,
        links=links,
        sha256=hashlib.sha256(raw).hexdigest() if raw else "",
    )


def load_mapping(path: Path) -> Mapping:
    import yaml

    raw = path.read_bytes()
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise MappingError([f"{path.name} is not YAML or JSON ({type(exc).__name__})"]) from None
    return parse_mapping(data, raw)


def approval_problems(mapping: Mapping, now: datetime | None = None) -> list[str]:
    """Why the mapping is not approved. Empty means a named person approved it on a real date."""
    out: list[str] = []
    if not mapping.approved_by:
        out.append("approved_by is empty: the person who checked the mapping signs it")
    when = _when(mapping.approved_at)
    if when is None:
        out.append("approved_at is missing or not an ISO date (2026-12-20 or 2026-12-20T10:00Z)")
    else:
        value, zoned = when
        if value > (now or datetime.now(UTC)) + (timedelta(0) if zoned else _AHEAD):
            out.append("approved_at is in the future")
    return out


#: A date or time with no zone may be local time anywhere: UTC+14 is the furthest ahead.
_AHEAD = timedelta(hours=14)


def _when(text: str) -> tuple[datetime, bool] | None:
    """The approval moment, and whether it named its zone."""
    if not text:
        return None
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            day = date.fromisoformat(text)
        except ValueError:
            return None
        value = datetime(day.year, day.month, day.day)
    if value.tzinfo:
        return value, True
    return value.replace(tzinfo=UTC), False


# --------------------------------------------------------------------------- catalogue


@dataclass
class TableInfo:
    """One readable relation on one side."""

    name: str
    relation: str = ""
    columns: dict[str, str] = field(default_factory=dict)  # name -> DuckDB type
    truncated: bool = False
    error: str = ""


Catalog = dict[str, TableInfo]


def resolve(name: str, names: Iterable[str]) -> str | None:
    """Exact name, else the one name whose last part matches, else one case-insensitive match."""
    pool = list(names)
    if name in pool:
        return name
    for fold in (False, True):
        hits = [
            n
            for n in pool
            if (
                n.rsplit(".", 1)[-1].casefold() == name.casefold()
                if fold
                else n.rsplit(".", 1)[-1] == name
            )
            or (fold and n.casefold() == name.casefold())
        ]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            return None
    return None


def column_of(name: str, info: TableInfo) -> str | None:
    if name in info.columns:
        return name
    hits = [c for c in info.columns if c.casefold() == name.casefold()]
    return hits[0] if len(hits) == 1 else None


def catalog_duckdb(con: Any, alias: str, schema: str | None = None) -> Catalog:
    """Base tables and views of one attached file. Provenance columns are left out.

    ``schema`` None means ``bronze`` when it holds a table, else ``main``.
    A table the landing registry marks ``truncated`` comes back truncated.
    """
    rows = con.execute(
        "SELECT schema_name, table_name FROM duckdb_tables() WHERE database_name = ? "
        "UNION SELECT schema_name, view_name FROM duckdb_views() "
        "WHERE database_name = ? AND NOT internal",
        [alias, alias],
    ).fetchall()
    if schema is None:
        schema = (
            "bronze" if any(s == "bronze" and not t.startswith("_") for s, t in rows) else "main"
        )
    cut: dict[str, bool] = {}
    if any(s == "bronze" and t == REGISTRY for s, t in rows):
        cols = {
            r[0]
            for r in con.execute(
                "SELECT column_name FROM duckdb_columns() WHERE database_name = ? "
                "AND schema_name = 'bronze' AND table_name = ?",
                [alias, REGISTRY],
            ).fetchall()
        }
        if "truncated" in cols:
            for name, flag in con.execute(
                f"SELECT table_name, truncated FROM {alias}.bronze.{q(REGISTRY)}"
            ).fetchall():
                cut[str(name)] = bool(flag)
    typed: dict[str, dict[str, str]] = {}
    for t, c, ty in con.execute(
        "SELECT table_name, column_name, data_type FROM duckdb_columns() "
        "WHERE database_name = ? AND schema_name = ? ORDER BY table_name, column_index",
        [alias, schema],
    ).fetchall():
        if c not in PROVENANCE:
            typed.setdefault(t, {})[c] = ty
    out: Catalog = {}
    for s, t in sorted(rows):
        if s != schema or t.startswith("_"):
            continue
        out[t] = TableInfo(
            name=t,
            relation=f"{alias}.{q(s)}.{q(t)}",
            columns=typed.get(t, {}),
            truncated=cut.get(t, False),
        )
    return out


def completeness(mapping: Mapping, old: Catalog, new: Catalog) -> dict[str, Any]:
    """What is unmapped or missing on either side. Every list empty means complete."""
    out: dict[str, Any] = {
        "unmapped_old_tables": [],
        "unmapped_new_tables": [],
        "unmapped_old_columns": {},
        "unmapped_new_columns": {},
        "missing_old_tables": [],
        "missing_new_tables": [],
        "missing_old_columns": {},
        "missing_new_columns": {},
        "tables_on_both_lists": [],
    }
    seen_old: set[str] = set()
    seen_new: set[str] = set()
    covered_new: dict[str, set[str]] = {}
    for name in mapping.not_moved_tables:
        hit = resolve(name, old)
        if hit is None:
            out["missing_old_tables"].append(name)
        else:
            seen_old.add(hit)
    for name in mapping.new_only_tables:
        hit = resolve(name, new)
        if hit is None:
            out["missing_new_tables"].append(name)
        else:
            seen_new.add(hit)
    for t in mapping.tables:
        o, n = resolve(t.old, old), resolve(t.new, new)
        if o is None:
            out["missing_old_tables"].append(t.old)
        if n is None:
            out["missing_new_tables"].append(t.new)
        if o is not None:
            if o in seen_old and t.old in mapping.not_moved_tables:
                out["tables_on_both_lists"].append(t.old)
            seen_old.add(o)
            info = old[o]
            named = [*t.columns, *t.not_moved, *(c.column for c in t.filter_old)]
            gone = [c for c in named if column_of(c, info) is None]
            if gone:
                out["missing_old_columns"][t.label] = sorted(set(gone))
            used = {column_of(c, info) for c in [*t.columns, *t.not_moved]}
            left = [c for c in info.columns if c not in used]
            if left:
                out["unmapped_old_columns"][t.label] = left
        if n is not None:
            seen_new.add(n)
            info = new[n]
            named = [c.new for c in t.columns.values()]
            named += [*t.new_only, *(c.column for c in t.filter_new)]
            if t.discriminator:
                named.append(t.discriminator.column)
            gone = [c for c in named if column_of(c, info) is None]
            if gone:
                out["missing_new_columns"][t.label] = sorted(set(gone))
            cover = covered_new.setdefault(n, set())
            cover |= {
                column_of(c, info) or "" for c in named if c not in (x.column for x in t.filter_new)
            }
    for n, cover in covered_new.items():
        left = [c for c in new[n].columns if c not in cover]
        if left:
            out["unmapped_new_columns"][n] = left
    out["unmapped_old_tables"] = [n for n in old if n not in seen_old]
    out["unmapped_new_tables"] = [n for n in new if n not in seen_new]
    return out


def is_complete(gaps: dict[str, Any]) -> bool:
    return not any(gaps.values())


# --------------------------------------------------------------------------- values


def tclass(duck_type: str) -> str:
    t = duck_type.upper()
    if _NUMERIC.match(t):
        return "num"
    if _TEMPORAL.match(t):
        return "time"
    if t == "BOOLEAN":
        return "bool"
    return "text"


def _text(expr: str, side: str, rules: tuple[Rule, ...]) -> str:
    x = f"CAST({expr} AS VARCHAR)"
    names = {r.name for r in rules}
    if "trim" in names:
        x = f"trim({x}, {lit(TRIM_CHARS)})"
    if "case" in names:
        x = f"lower({x})"
    if "leading_zeros" in names:
        x = f"(CASE WHEN regexp_full_match({x}, '0+') THEN '0' ELSE ltrim({x}, '0') END)"
    vm = next((r for r in rules if r.name == "value_map"), None)
    if vm is not None and side == "old":
        # The map's own keys and values go through the same chain, so trim and case apply.
        bare = tuple(r for r in rules if r.name != "value_map")
        arms = " ".join(
            f"WHEN {_text(lit(k), side, bare)} THEN {_text(lit(v), 'new', bare)}" for k, v in vm.arg
        )
        x = f"(CASE {x} {arms} ELSE {x} END)"
    return x


def _kept(expr: str, value: str) -> str:
    """NULL stays NULL. A value a rule cannot read keeps its own text and never matches NULL."""
    return (
        f"(CASE WHEN {expr} IS NULL THEN NULL ELSE "
        f"COALESCE({value}, chr(1) || 'unread:' || CAST({expr} AS VARCHAR)) END)"
    )


def canon(expr: str, side: str, own: str, other: str, rules: tuple[Rule, ...]) -> tuple[str, str]:
    """The comparable form of one value and its class. Both sides of a pair get the same class.

    No rule: equal types compare typed (10.5 equals 10.50); different types compare as text.
    """
    names = {r.name for r in rules}
    trim_only = tuple(r for r in rules if r.name == "trim")
    if "scale" in names:
        n = next(r.arg for r in rules if r.name == "scale")
        src = expr if own == "num" else _text(expr, side, trim_only)
        wide = f"TRY_CAST({src} AS DECIMAL(38,{MAX_SCALE}))"
        value = f"CAST(CAST(round({wide}, {n}) AS DECIMAL(38,{n})) AS VARCHAR)"
        return _kept(expr, value), "str"
    if "date_format" in names:
        fmt = dict(next(r.arg for r in rules if r.name == "date_format")).get(side)
        if own == "time":
            value = f"CAST(TRY_CAST({expr} AS TIMESTAMP) AS VARCHAR)"
        elif fmt:
            value = f"CAST(try_strptime({_text(expr, side, trim_only)}, {lit(fmt)}) AS VARCHAR)"
        else:
            value = f"CAST(TRY_CAST({_text(expr, side, trim_only)} AS TIMESTAMP) AS VARCHAR)"
        return _kept(expr, value), "str"
    if not (names & set(TEXT_RULES)) and own == other and own != "text":
        return expr, own
    return _text(expr, side, rules), "str"


@dataclass
class Pair:
    """One mapped column: old and new comparable forms, plus the no-rule forms."""

    old: str
    new: str
    cls: str
    o: str
    n: str
    base_o: str
    base_n: str
    ruled: bool
    approx: bool
    rules: tuple[Rule, ...]


def pair(c: ColumnMap, o_col: str, n_col: str, o_type: str, n_type: str) -> Pair:
    oc, nc = tclass(o_type), tclass(n_type)
    co, cls = canon(f"a.{q(o_col)}", "old", oc, nc, c.rules)
    cn, _ = canon(f"b.{q(n_col)}", "new", nc, oc, c.rules)
    bo, _ = canon(f"a.{q(o_col)}", "old", oc, nc, ())
    bn, _ = canon(f"b.{q(n_col)}", "new", nc, oc, ())
    approx = bool(_APPROX.match(o_type.upper()) or _APPROX.match(n_type.upper()))
    return Pair(c.old, c.new, cls, co, cn, bo, bn, bool(c.rules), approx, c.rules)


def where(conds: list[Cond], alias: str, info: TableInfo) -> str:
    parts = []
    for c in conds:
        col = f"{alias}.{q(column_of(c.column, info) or c.column)}"
        if c.op == "is_null":
            parts.append(f"{col} IS NULL")
        elif c.op == "not_null":
            parts.append(f"{col} IS NOT NULL")
        elif c.op in ("in", "not_in"):
            neg = "NOT " if c.op == "not_in" else ""
            parts.append(f"{col} {neg}IN ({', '.join(lit(v) for v in c.value)})")
        else:
            parts.append(f"{col} {c.op} {lit(c.value)}")
    return " AND ".join(parts) if parts else "TRUE"


def disc_sql(d: Cond, alias: str, info: TableInfo) -> str:
    col = f"{alias}.{q(column_of(d.column, info) or d.column)}"
    return f"CAST({col} AS VARCHAR) = {lit(d.value)}"


# --------------------------------------------------------------------------- masking


class Masker:
    """``DMSMASK_<kind>_<nn>``: the same value gets the same token within one run."""

    def __init__(self) -> None:
        self._seen: dict[tuple[str, str], str] = {}
        self._n: dict[str, int] = {}

    def __call__(self, kind: str, value: Any) -> str:
        if value is None:
            return ""
        k = (kind, str(value))
        if k not in self._seen:
            self._n[kind] = self._n.get(kind, 0) + 1
            self._seen[k] = f"DMSMASK_{kind}_{self._n[kind]:02d}"
        return self._seen[k]


def pii_kind(con: Any, info: TableInfo, column: str, table: str) -> str | None:
    """``dms_core.pii`` reading of one column: its name and up to 50 values. Errors mask."""
    try:
        from dms_core.pii import classify_column
    except Exception:  # noqa: BLE001 - no detector means every column is treated as personal
        return "unknown"
    try:
        values = [
            r[0]
            for r in con.execute(
                f"SELECT CAST({q(column)} AS VARCHAR) FROM {info.relation} "
                f"WHERE {q(column)} IS NOT NULL LIMIT 50"
            ).fetchall()
        ]
        return classify_column(column, values, table=table)
    except Exception:  # noqa: BLE001 - fail closed
        return "unknown"


# --------------------------------------------------------------------------- compare


@dataclass
class TableResult:
    entry: TableMap
    status: str = "PASS"
    blocked: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    rows: dict[str, int] = field(default_factory=dict)
    matched_by_rule: dict[str, int] = field(default_factory=dict)
    samples: dict[str, list[Any]] = field(default_factory=dict)
    totals: list[dict[str, Any]] = field(default_factory=list)
    totals_status: str = ""
    not_totalled: dict[str, str] = field(default_factory=dict)
    csv: str = ""
    pii_columns: list[str] = field(default_factory=list)
    pii: dict[str, str] = field(default_factory=dict)
    seconds: float = 0.0
    # Kept for the link check: canonical key exprs over alias ``a`` / ``b``.
    key_o: list[str] = field(default_factory=list)
    key_n: list[str] = field(default_factory=list)
    old_info: TableInfo | None = None
    new_info: TableInfo | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "old": self.entry.old,
            "new": self.entry.new,
            "status": self.status,
            "blocked": self.blocked,
            "rows": self.rows,
            "findings": self.counts,
            "matched_by_rule": self.matched_by_rule,
            "samples": self.samples,
            "totals_status": self.totals_status,
            "totals": self.totals,
            "not_totalled": self.not_totalled,
            "pii_columns": self.pii_columns,
            "findings_csv": self.csv,
            "seconds": self.seconds,
        }


_FORMULA = ("=", "+", "-", "@", "\t", "\r")
_PLAIN_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


def cell(text: str) -> str:
    """A spreadsheet opens ``=...`` as a formula. Such a cell gets a leading apostrophe."""
    if text and text.startswith(_FORMULA) and not _PLAIN_NUMBER.match(text):
        return "'" + text
    return text


class _Writer:
    def __init__(self, path: Path, res: TableResult) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = path.open("w", newline="", encoding="utf-8")
        self._w = csv.writer(self._fh)
        self._w.writerow(CSV_HEADER)
        self._res = res

    def add(
        self,
        kind: str,
        key: list[str] | None,
        column: str = "",
        new_column: str = "",
        count: int = 1,
        old_value: str = "",
        new_value: str = "",
        note: str = "",
    ) -> None:
        self._res.counts[kind] = self._res.counts.get(kind, 0) + 1
        sample = self._res.samples.setdefault(kind, [])
        if len(sample) < SAMPLE:
            sample.append({"key": key, "column": column} if column else {"key": key})
        self._w.writerow(
            (
                kind,
                json.dumps(key, ensure_ascii=False) if key is not None else "",
                cell(column),
                cell(new_column),
                count,
                cell(old_value),
                cell(new_value),
                note,
            )
        )

    def close(self) -> None:
        self._fh.close()


def _batches(cur: Any, size: int = 20_000) -> Iterator[tuple[Any, ...]]:
    while True:
        chunk = cur.fetchmany(size)
        if not chunk:
            return
        yield from chunk


def _dec(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _same_total(a: Decimal | None, b: Decimal | None, approx: bool) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if not (a.is_finite() and b.is_finite()):
        return str(a) == str(b)  # NaN and Infinity total equal only to themselves
    if not approx:
        return a == b
    return abs(a - b) <= APPROX_REL * max(Decimal(1), abs(a), abs(b))


def _dangling(
    info: TableInfo, pinfo: TableInfo, keys: list[str], fk: str, pk: str, x: str, cond: str
) -> str:
    """Child keys whose link value is set and finds no parent row on that side."""
    return (
        f"SELECT {', '.join(f'{k} AS k{i}' for i, k in enumerate(keys))} "
        f"FROM {info.relation} {x} WHERE {cond} AND {x}.{q(fk)} IS NOT NULL "
        f"AND NOT EXISTS (SELECT 1 FROM {pinfo.relation} p WHERE p.{q(pk)} = {x}.{q(fk)})"
    )


class Comparer:
    """Compares mapped tables between two attached sides on one DuckDB connection."""

    def __init__(
        self,
        con: Any,
        old: Catalog,
        new: Catalog,
        out_dir: Path,
        *,
        show_values: bool = False,
    ) -> None:
        self.con = con
        self.old = old
        self.new = new
        self.out_dir = out_dir
        self.show_values = show_values
        self.mask = Masker()

    # ---- one table
    def table(self, t: TableMap) -> TableResult:
        res = TableResult(entry=t)
        started = time.perf_counter()
        path = self.out_dir / "findings" / f"{t.slug}.csv"
        res.csv = f"findings/{path.name}"
        out = _Writer(path, res)
        try:
            self._table(t, res, out)
        except Exception as exc:  # noqa: BLE001 - an unreadable table is BLOCKED, never PASS
            res.blocked.append(f"could not be compared ({type(exc).__name__})")
            res.counts = {}
            res.samples = {}
            res.totals = []
        finally:
            out.close()
        if res.blocked:
            res.status = "BLOCKED"
            res.counts, res.samples, res.totals, res.matched_by_rule = {}, {}, [], {}
            res.totals_status = "BLOCKED" if res.totals_status else ""
            with path.open("w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(CSV_HEADER)
                for reason in res.blocked:
                    w.writerow(("blocked", "", "", "", 0, "", "", reason))
        elif any(res.counts.get(k) for k in FAIL_KINDS):
            res.status = "FAIL"
        res.seconds = round(time.perf_counter() - started, 3)
        return res

    def _table(self, t: TableMap, res: TableResult, out: _Writer) -> None:
        o_name, n_name = resolve(t.old, self.old), resolve(t.new, self.new)
        if o_name is None or n_name is None:
            res.blocked.append("table not found")
            return
        oi, ni = self.old[o_name], self.new[n_name]
        res.old_info, res.new_info = oi, ni
        for side, info in (("old", oi), ("new", ni)):
            if info.error:
                res.blocked.append(f"{side} side could not be read: {info.error}")
            if info.truncated:
                res.blocked.append(
                    f"{side} side was cut by max_rows: the read is incomplete, so no row "
                    "count, missing or extra row is claimed"
                )
        if not t.key:
            res.blocked.append("no usable key: the mapping declares none for this table")
        if res.blocked:
            if any(tclass(oi.columns.get(c, "")) == "num" for c in t.columns):
                res.totals_status = "BLOCKED"
            return
        pairs: list[Pair] = []
        for c in t.columns.values():
            oc, nc = column_of(c.old, oi), column_of(c.new, ni)
            if oc is None or nc is None:
                res.blocked.append(f"column {c.old} -> {c.new} not found")
                return
            pairs.append(pair(c, oc, nc, oi.columns[oc], ni.columns[nc]))
        keys = [p for p in pairs if p.old in t.key]
        keys.sort(key=lambda p: t.key.index(p.old))
        vals = [p for p in pairs if p.old not in t.key]
        res.key_o = [p.o for p in keys]
        res.key_n = [p.n for p in keys]
        pii: dict[str, str] = {}
        for p in pairs:
            kind = pii_kind(self.con, oi, column_of(p.old, oi) or p.old, t.old)
            kind = kind or pii_kind(self.con, ni, column_of(p.new, ni) or p.new, t.new)
            if kind:
                pii[p.old] = kind
        res.pii_columns = sorted(pii)
        res.pii = pii

        self._stage(t, oi, ni, keys, vals)
        con = self.con
        res.rows = {
            "old_read": con.execute(f"SELECT count(*) FROM {oi.relation}").fetchone()[0],
            "new_read": con.execute(f"SELECT count(*) FROM {ni.relation}").fetchone()[0],
            "old_in_scope": con.execute("SELECT count(*) FROM hv_o").fetchone()[0],
            "new_in_scope": con.execute("SELECT count(*) FROM hv_n").fetchone()[0],
        }
        res.rows["old_left_out_by_filter"] = res.rows["old_read"] - res.rows["old_in_scope"]
        res.rows["new_left_out_by_filter"] = res.rows["new_read"] - res.rows["new_in_scope"]
        # An old-side filter that keeps nothing is most often a misspelt value, and an
        # empty scope proves nothing. (A new-side filter that keeps nothing is loud
        # already: every old row in scope is reported missing.)
        if t.filter_old and res.rows["old_read"] and not res.rows["old_in_scope"]:
            res.blocked.append(
                f"the declared old-side filter keeps no row of {res.rows['old_read']}: "
                "check the value as the column stores it"
            )
            return

        nk = len(keys)
        kcols = ", ".join(f"k{i}" for i in range(nk))
        rk = [f"rk{i}" for i in range(nk)]
        eq = " AND ".join(f"o.k{i} = n.k{i}" for i in range(nk))
        eq_d = " AND ".join(f"d.k{i} = {{x}}.k{i}" for i in range(nk))

        def show_key(raw: tuple[Any, ...]) -> list[str]:
            return [
                self.mask(pii[p.old], v) if p.old in pii else ("" if v is None else str(v))
                for p, v in zip(keys, raw, strict=True)
            ]

        def show_val(p: Pair, v: Any) -> str:
            if not self.show_values:
                return ""
            if p.old in pii:
                return self.mask(pii[p.old], v)
            return "" if v is None else str(v)

        # Duplicate keys already in the old system.
        con.execute(
            f"CREATE OR REPLACE TEMP TABLE hv_od AS SELECT {kcols}, count(*) AS c, "
            f"{', '.join(f'any_value({r}) AS {r}' for r in rk)} FROM hv_o WHERE NOT _nk "
            f"GROUP BY ALL HAVING count(*) > 1"
        )
        if nk == 0:  # pragma: no cover - a key is required above
            return
        cur = con.execute(f"SELECT {', '.join(rk)}, c FROM hv_od ORDER BY {kcols}")
        for row in _batches(cur):
            out.add("old_duplicate_key", show_key(row[:nk]), count=row[nk], note="already there")

        # Rows with a NULL key: compared as whole rows, not by key.
        all_cols = [f"k{i}" for i in range(nk)] + [f"v{j}" for j in range(len(vals))]
        sel = ", ".join(all_cols)
        null_o = con.execute("SELECT count(*) FROM hv_o WHERE _nk").fetchone()[0]
        null_n = con.execute("SELECT count(*) FROM hv_n WHERE _nk").fetchone()[0]
        if null_o:
            out.add("old_null_key", None, count=null_o, note="already there")
        if null_n:
            out.add("new_null_key", None, count=null_n)
        if null_o or null_n:
            gone = con.execute(
                f"SELECT count(*) FROM (SELECT {sel} FROM hv_o WHERE _nk "
                f"EXCEPT ALL SELECT {sel} FROM hv_n WHERE _nk)"
            ).fetchone()[0]
            more = con.execute(
                f"SELECT count(*) FROM (SELECT {sel} FROM hv_n WHERE _nk "
                f"EXCEPT ALL SELECT {sel} FROM hv_o WHERE _nk)"
            ).fetchone()[0]
            if gone:
                out.add("null_key_row_missing", None, count=gone, note="no whole-row match in new")
            if more:
                out.add("null_key_row_extra", None, count=more, note="no whole-row match in old")

        # Missing: an old key with no row in new.
        cur = con.execute(
            f"SELECT {', '.join(f'any_value(o.{r})' for r in rk)}, count(*) FROM hv_o o "
            f"WHERE NOT o._nk AND NOT EXISTS (SELECT 1 FROM hv_n n WHERE NOT n._nk AND {eq}) "
            f"GROUP BY {', '.join(f'o.k{i}' for i in range(nk))} ORDER BY 1"
        )
        for row in _batches(cur):
            out.add("missing_row", show_key(row[:nk]), count=row[nk])
        # Extra: a new key with no row in old.
        cur = con.execute(
            f"SELECT {', '.join(f'any_value(n.{r})' for r in rk)}, count(*) FROM hv_n n "
            f"WHERE NOT n._nk AND NOT EXISTS (SELECT 1 FROM hv_o o WHERE NOT o._nk AND {eq}) "
            f"GROUP BY {', '.join(f'n.k{i}' for i in range(nk))} ORDER BY 1"
        )
        for row in _batches(cur):
            out.add("extra_row", show_key(row[:nk]), count=row[nk])
        # Duplicates the move made: a key that is unique in old and repeated in new.
        cur = con.execute(
            f"SELECT {', '.join(f'any_value(n.{r})' for r in rk)}, count(*) FROM hv_n n "
            f"WHERE NOT n._nk AND NOT EXISTS (SELECT 1 FROM hv_od d WHERE {eq_d.format(x='n')}) "
            f"GROUP BY {', '.join(f'n.k{i}' for i in range(nk))} HAVING count(*) > 1 ORDER BY 1"
        )
        for row in _batches(cur):
            out.add("duplicate_row", show_key(row[:nk]), count=row[nk], note="copies in new")
        # Keys repeated in old: their rows must arrive as the same whole rows.
        pairs_xy = " AND ".join(f"y.k{i} = x.k{i}" for i in range(nk))
        for a, b, note in (
            ("hv_o", "hv_n", "old rows with no whole-row match"),
            ("hv_n", "hv_o", "new rows with no whole-row match"),
        ):
            cur = con.execute(
                f"SELECT {', '.join(f'd.{r}' for r in rk)}, e.c FROM (SELECT {kcols}, "
                f"count(*) AS c FROM (SELECT {sel} FROM {a} x WHERE NOT _nk AND EXISTS "
                f"(SELECT 1 FROM hv_od d WHERE {eq_d.format(x='x')}) AND EXISTS "
                f"(SELECT 1 FROM {b} y WHERE NOT y._nk AND {pairs_xy}) "
                f"EXCEPT ALL SELECT {sel} FROM {b} WHERE NOT _nk) GROUP BY ALL) e "
                f"JOIN hv_od d ON {eq_d.format(x='e')} ORDER BY 1"
            )
            for row in _batches(cur):
                out.add("duplicate_key_rows_differ", show_key(row[:nk]), count=row[nk], note=note)

        # Changed values, and rows that matched only because of a declared rule.
        if vals:
            diff = [f"(o.v{j} IS DISTINCT FROM n.v{j})" for j in range(len(vals))]
            extra = ""
            if self.show_values:
                extra = ", " + ", ".join(
                    f"any_value(o.r{j}), any_value(n.r{j})" for j in range(len(vals))
                )
            cur = con.execute(
                f"SELECT {', '.join(f'any_value(o.{r})' for r in rk)}, "
                f"{', '.join(f'bool_or({d})' for d in diff)}{extra} "
                f"FROM hv_o o JOIN hv_n n ON {eq} "
                f"WHERE NOT o._nk AND NOT n._nk AND NOT EXISTS "
                f"(SELECT 1 FROM hv_od d WHERE {eq_d.format(x='o')}) "
                f"GROUP BY {', '.join(f'o.k{i}' for i in range(nk))} "
                f"HAVING {' OR '.join(f'bool_or({d})' for d in diff)} ORDER BY 1"
            )
            for row in _batches(cur):
                key = show_key(row[:nk])
                for j, p in enumerate(vals):
                    if not row[nk + j]:
                        continue
                    ov = nv = ""
                    if self.show_values:
                        base = nk + len(vals) + 2 * j
                        ov, nv = show_val(p, row[base]), show_val(p, row[base + 1])
                    out.add("changed_value", key, p.old, p.new, 1, ov, nv)
        ruled = [(j, p) for j, p in enumerate(vals) if p.ruled]
        key_ruled = [i for i, p in enumerate(keys) if p.ruled]
        if ruled or key_ruled:
            parts = [
                f"count(*) FILTER (WHERE (o.b{j} IS DISTINCT FROM n.b{j}) "
                f"AND NOT (o.v{j} IS DISTINCT FROM n.v{j}))"
                for j, _p in ruled
            ]
            if key_ruled:
                parts.append(
                    "count(*) FILTER (WHERE "
                    + " OR ".join(f"o.bk{i} IS DISTINCT FROM n.bk{i}" for i in key_ruled)
                    + ")"
                )
            got = con.execute(
                f"SELECT {', '.join(parts)} FROM hv_o o JOIN hv_n n ON {eq} "
                f"WHERE NOT o._nk AND NOT n._nk"
            ).fetchone()
            for (_j, p), n in zip(ruled, got, strict=False):
                res.matched_by_rule[p.old] = int(n)
            if key_ruled:
                res.matched_by_rule["(key)"] = int(got[-1])

        self._totals(t, res, keys, vals, pii)

    def _stage(
        self, t: TableMap, oi: TableInfo, ni: TableInfo, keys: list[Pair], vals: list[Pair]
    ) -> None:
        """``hv_o`` / ``hv_n``: comparable key and values per row, in scope only."""
        for name, info, side, conds in (
            ("hv_o", oi, "old", t.filter_old),
            ("hv_n", ni, "new", t.filter_new),
        ):
            alias = "a" if side == "old" else "b"
            cols: list[str] = []
            for i, p in enumerate(keys):
                cols.append(f"{p.o if side == 'old' else p.n} AS k{i}")
                raw = f"{alias}.{q(column_of(p.old if side == 'old' else p.new, info) or '')}"
                cols.append(f"CAST({raw} AS VARCHAR) AS rk{i}")
                if p.ruled:
                    cols.append(f"{p.base_o if side == 'old' else p.base_n} AS bk{i}")
            for j, p in enumerate(vals):
                cols.append(f"{p.o if side == 'old' else p.n} AS v{j}")
                if p.ruled:
                    cols.append(f"{p.base_o if side == 'old' else p.base_n} AS b{j}")
                if self.show_values:
                    raw = f"{alias}.{q(column_of(p.old if side == 'old' else p.new, info) or '')}"
                    cols.append(f"CAST({raw} AS VARCHAR) AS r{j}")
            nulls = " OR ".join(f"({p.o if side == 'old' else p.n}) IS NULL" for p in keys)
            cols.append(f"({nulls}) AS _nk")
            cond = where(conds, alias, info)
            if side == "new" and t.discriminator is not None:
                cond = f"({cond}) AND {disc_sql(t.discriminator, alias, info)}"
            self.con.execute(
                f"CREATE OR REPLACE TEMP TABLE {name} AS SELECT {', '.join(cols)} "
                f"FROM {info.relation} {alias} WHERE {cond}"
            )

    def _totals(
        self, t: TableMap, res: TableResult, keys: list[Pair], vals: list[Pair], pii: dict[str, str]
    ) -> None:
        cols = {p.old: (f"v{j}", p) for j, p in enumerate(vals)}
        cols.update({p.old: (f"k{i}", p) for i, p in enumerate(keys)})
        wanted = []
        for j, p in enumerate(vals):
            scale = next((r.arg for r in p.rules if r.name == "scale"), None)
            if p.cls == "num":
                wanted.append((j, p, f"v{j}"))
            elif scale is not None:
                wanted.append((j, p, f"TRY_CAST(v{j} AS DECIMAL(38,{scale}))"))
            elif tclass((res.old_info.columns if res.old_info else {}).get(p.old, "")) == "num":
                res.not_totalled[p.old] = "types differ and no scale rule: compared row by row only"
        if not wanted:
            return
        res.totals_status = "PASS"
        for _j, p, expr in wanted:
            unit_col = t.columns[p.old].unit
            unit = f"CAST({cols[unit_col][0]} AS VARCHAR)" if unit_col else "NULL"
            got: dict[str, dict[Any, tuple[Any, int]]] = {}
            for side, tab in (("old", "hv_o"), ("new", "hv_n")):
                got[side] = {
                    u: (s, int(n))
                    for u, s, n in self.con.execute(
                        f"SELECT {unit} AS u, sum({expr}), count({expr}) FROM {tab} GROUP BY u"
                    ).fetchall()
                }
            for u in sorted(set(got["old"]) | set(got["new"]), key=lambda x: (x is None, str(x))):
                os_, oc = got["old"].get(u, (None, 0))
                ns_, nc = got["new"].get(u, (None, 0))
                a, b = _dec(os_), _dec(ns_)
                same = _same_total(a, b, p.approx) and oc == nc
                row: dict[str, Any] = {
                    "column": p.old,
                    "new_column": p.new,
                    "unit_column": unit_col,
                    "unit": None if u is None else str(u),
                    "match": same,
                    "old_count": oc,
                    "new_count": nc,
                }
                if unit_col and unit_col in pii:
                    row["unit"] = self.mask(pii[unit_col], u)
                if p.old in pii:
                    row["masked"] = pii[p.old]
                else:
                    row["old_total"] = None if a is None else str(a)
                    row["new_total"] = None if b is None else str(b)
                    if a is not None and b is not None:
                        row["difference"] = str(b - a)
                res.totals.append(row)
                if not same:
                    res.totals_status = "FAIL"

    # ---- links and merges
    def links(self, links: list[Link], results: dict[str, TableResult]) -> dict[str, Any]:
        found: list[dict[str, Any]] = []
        blocked: list[str] = []
        for link in links:
            child, parent = results.get(link.child), results.get(link.parent)
            if (
                child is None
                or parent is None
                or child.status == "BLOCKED"
                or parent.status == "BLOCKED"
            ):
                blocked.append(f"{link.child}.{link.column} -> {link.parent}: a table is BLOCKED")
                continue
            if not child.key_o or child.old_info is None or child.new_info is None:
                blocked.append(f"{link.child}: no key")
                continue
            if parent.old_info is None or parent.new_info is None:
                blocked.append(f"{link.parent}: not read")
                continue
            ce, pe = child.entry, parent.entry
            fk_o = column_of(link.column, child.old_info)
            pk_o = column_of(link.parent_column, parent.old_info)
            fk_n = (
                column_of(ce.columns[link.column].new, child.new_info)
                if link.column in ce.columns
                else None
            )
            pk_n = (
                column_of(pe.columns[link.parent_column].new, parent.new_info)
                if link.parent_column in pe.columns
                else None
            )
            if None in (fk_o, pk_o, fk_n, pk_n):
                blocked.append(f"{link.child}.{link.column} -> {link.parent}: column not mapped")
                continue

            cond_n = where(ce.filter_new, "b", child.new_info)
            if ce.discriminator is not None:
                cond_n = f"({cond_n}) AND {disc_sql(ce.discriminator, 'b', child.new_info)}"
            cond_o = where(ce.filter_old, "a", child.old_info)
            now = _dangling(
                child.new_info, parent.new_info, child.key_n, str(fk_n), str(pk_n), "b", cond_n
            )
            before = _dangling(
                child.old_info, parent.old_info, child.key_o, str(fk_o), str(pk_o), "a", cond_o
            )
            cur = self.con.execute(f"{now} EXCEPT {before} ORDER BY 1")
            for r in _batches(cur):
                key = [
                    self.mask(child.pii[ce.key[i]], v) if ce.key[i] in child.pii else str(v)
                    for i, v in enumerate(r)
                ]
                found.append(
                    {"child": link.child, "column": link.column, "parent": link.parent, "key": key}
                )
        path = self.out_dir / "findings" / "links.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(CSV_HEADER)
            for item in found:
                w.writerow(
                    (
                        "broken_link",
                        json.dumps(item["key"], ensure_ascii=False),
                        cell(item["column"]),
                        "",
                        1,
                        "",
                        "",
                        cell(f"{item['child']} -> {item['parent']}"),
                    )
                )
            for reason in blocked:
                w.writerow(("blocked", "", "", "", 0, "", "", reason))
        status = "FAIL" if found else ("BLOCKED" if blocked else "PASS")
        counts: dict[str, int] = {}
        for item in found:
            label = f"{item['child']}.{item['column']} -> {item['parent']}"
            counts[label] = counts.get(label, 0) + 1
        return {
            "status": status,
            "broken": len(found),
            "by_link": counts,
            "sample": found[:SAMPLE],
            "blocked": blocked,
            "findings_csv": "findings/links.csv",
        }

    def merges(self, mapping: Mapping) -> dict[str, Any]:
        by_new: dict[str, list[TableMap]] = {}
        for t in mapping.tables:
            if t.discriminator is not None:
                by_new.setdefault(t.new, []).append(t)
        out: dict[str, Any] = {}
        for new, group in by_new.items():
            name = resolve(new, self.new)
            if name is None:
                out[new] = {"status": "BLOCKED", "reason": "table not found"}
                continue
            info = self.new[name]
            if info.error or info.truncated:
                out[new] = {"status": "BLOCKED", "reason": "new side read incomplete"}
                continue
            assert group[0].discriminator is not None
            col = column_of(group[0].discriminator.column, info) or group[0].discriminator.column
            values = [str(t.discriminator.value) for t in group if t.discriminator]
            n = self.con.execute(
                f"SELECT count(*) FROM {info.relation} b WHERE b.{q(col)} IS NULL "
                f"OR CAST(b.{q(col)} AS VARCHAR) NOT IN ({', '.join(lit(v) for v in values)})"
            ).fetchone()[0]
            out[new] = {
                "status": "FAIL" if n else "PASS",
                "fed_by": [t.old for t in group],
                "discriminator": group[0].discriminator.column,
                "unexplained_rows": int(n),
            }
        return out


def open_sides(
    old_path: Path,
    new_path: Path,
    *,
    memory_limit: str = "2GB",
    threads: int = 2,
    temp_dir: Path | None = None,
) -> Any:
    """In-memory DuckDB with both files attached READ_ONLY as ``o`` and ``n``."""
    import duckdb

    con = duckdb.connect(":memory:")
    con.execute(f"SET memory_limit = {lit(memory_limit)}")
    con.execute(f"SET threads = {int(threads)}")
    con.execute("SET preserve_insertion_order = false")
    con.execute("SET TimeZone = 'UTC'")
    if temp_dir is not None:
        temp_dir.mkdir(parents=True, exist_ok=True)
        con.execute(f"SET temp_directory = {lit(str(temp_dir))}")
    con.execute(f"ATTACH {lit(str(old_path))} AS o (READ_ONLY)")
    con.execute(f"ATTACH {lit(str(new_path))} AS n (READ_ONLY)")
    return con


def compare(
    con: Any,
    mapping: Mapping,
    old: Catalog,
    new: Catalog,
    out_dir: Path,
    *,
    show_values: bool = False,
) -> dict[str, Any]:
    """Every mapped table, then links and merges. Writes ``findings/*.csv`` under ``out_dir``."""
    cmp = Comparer(con, old, new, out_dir, show_values=show_values)
    results = [cmp.table(t) for t in mapping.tables]
    by_old = {r.entry.old: r for r in results}
    links = cmp.links(mapping.links, by_old) if mapping.links else None
    merges = cmp.merges(mapping)
    return {"tables": results, "links": links, "merges": merges}
