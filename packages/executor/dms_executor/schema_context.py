"""SCHEMA-RETRIEVE: schema context for the SQL the model writes.

The input is a source description any connector can supply. It is not one
database. Datasets (or tables), columns, types, keys,
relationships, descriptions, samples, and the SQL dialect all come from that
description. Synonyms and extra joins come only from an ontology payload.
A curated ``Ontology`` and a later model-built mapping use one shape.
An empty ontology still yields a prompt from the connector description.

Text columns send no sample values unless the ontology payload marks the
column ``non_personal`` with ``source`` and ``field``. A tag on the column
dict is ignored. This module never sets that tag. Numeric, date, and
boolean columns may send samples. Descriptions are masked against the
value index before ``fail_closed_mask_payload``. Every sample,
description, and filter hint still passes that call. If it fails, the
prompt goes out with no samples, no hints, and no descriptions. The ask
still runs.

Untagged hints come from the question's word n-grams looked up exactly,
after case, whitespace, and punctuation are folded, in that column's
granted values. Only the longest matching span is kept. If that span is a
strict prefix or substring of any other granted value in the column, no
hint is sent. The model prompt shows the question's own characters for
that span, not the stored casing. A model span is never consulted.
A hint is emitted only from a column that is positively cleared: an
ontology ``non_personal`` tag with source and field, or a column name the
mask's own metric skip treats as non-personal. An unknown column such as
``col1`` is not cleared, so it sends no hint even when the value probe
would leave the cell raw. Value hints are looked up on the masker's
output for the question, never on the raw question. That output is
``fail_closed_mask_payload``. Only a column the classifier marks as a
person-name column contributes values to that mask. A cleared non-person
column stays typed and may hint, including when the question has words
around the stored value. A column the classifier has not decided is
unsure: its values stay typed and are not hints. On a cleared column the value probe is the
second layer. It flags a cell the detector already flags, including a
repeated Title-Case word. It does not re-title a one-word or hyphenated
code, because that drop removes a cleared metric code. If any check
flags, or the detector raises, nothing is sent. Doubt or a mask failure
sends nothing and the ask continues. Fuzzy hints stay on a tagged
column; that tag does not re-title a multi-word phrase into a name.
Fuzzy or partial hints exist only for a tagged column, and those
candidates are capped. Hints and the columns they cite
take token budget before measures. The value index is built in the
background when a source connects or its catalog fingerprint changes,
and kept in memory per Space. The file next to the serving store records
status and catalog shape only, with no cell values. The ask path only
looks the in-memory index up. A missing or failed index still answers,
with catalog names and types and a named stamp. The model prompt is per
request. Each picked table, column, and join carries a short reason.
The customer envelope gets the same text with each hint value replaced
by a token taken from the hint list. When the flag is off this module
is not called. The background build stops when the process shuts down.

Cortex pin 279cbd85 ``InsightsAskIn`` does not read this text. The wire field
is ``schema_context`` and leaves the box only when ``DMS_SCHEMA_CONTEXT`` is
on.
"""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from cortex_client.insights import (
    SCHEMA_CONTEXT_FIELD,
    schema_context_enabled,
    schema_context_is_empty,
)
from dms_core.pii import (
    _ACCOUNT_COL,
    _ADDRESS_COL,
    _DOB_COL,
    _EMAIL_COL,
    _METRIC_SKIP,
    _NAME_COL,
    _NRIC_COL,
    _PERSON_TABLE,
    _PHONE_COL,
    NAME_MASK_KEY,
    classify_column,
    fail_closed_mask_payload,
    is_mask_token,
)

from dms_executor.bronze import column_source_maps, unicode_ident_enabled
from dms_executor.grant_struct import relation_gap, sqlglot_dialect
from dms_executor.ontology import Ontology, relation_tables

# ponytail: 4 characters per token. Ceiling: a model tokenizer disagrees.
# Upgrade: count with the tokenizer of the model that writes the SQL.
CHARS_PER_TOKEN = 4
# Old ranker cap. A fitted schema plus table descriptions overflowed this and
# the prompt was replaced with a header-only SCHEMA. Callers that pass it
# still get a schema: names, then key columns, never that header.
MAX_PROMPT_TOKENS = 480
# Schema uses one eighth of the model window. The rest is the question,
# the SQL, and the rows. Cap matches the big-schema slice.
# Swap: another vault that stamps the same integer under one of these keys.
_CONTEXT_KEYS = ("context_tokens", "max_context_tokens", "context_window")
CONTEXT_HEADER = "X-OpenVault-Context-Tokens"
_SCHEMA_SHARE = 8
_SCHEMA_CAP = 8000
# Measured on a 50-table catalog: descriptions survive at 4000.
_SCHEMA_WHEN_UNKNOWN = 4000
_FLOOR_TABLES = 6
_noted_context: ContextVar[int | None] = ContextVar(
    "dms_schema_context_tokens", default=None
)
_SAMPLE_LIMIT = 3
_SAMPLE_CHARS = 80
# Partial hints on a tagged text column. Untagged columns never use this.
# ponytail: 3 candidates per span. Ceiling: a tagged column with many
# near-matches keeps only the first 3 in normalised order. Upgrade: the
# tagging model ranks them.
HINT_CANDIDATE_CAP = 3
# ponytail: a column over the cap is omitted whole, not truncated, so a
# missing longer value cannot unlock a short hint. Ceiling: a wide text
# column sends no hint. Upgrade: an equality index that still knows the
# longest value without holding every string.
INDEX_COLUMN_CAP = 500
# A count above this skips the exact distinct read. The note by SAMPLE_ROWS
# says why twice the cap is the line.
_APPROX_CLEAR = INDEX_COLUMN_CAP * 2
INDEX_TOTAL_CAP = 5000
# Rows pulled per non-text column (samples), and across the whole build. A text
# column reads DISTINCT values up to INDEX_COLUMN_CAP + 1: one past the cap is
# how a column proves it is wider than the cap. The count that decides whether
# to start that read is approx_count_distinct. Twice the cap is outside the
# error of a column at the cap, and far below a multi-million-value column,
# so a wide column does not hash every distinct value.
SAMPLE_ROWS = 20
INDEX_ROW_BUDGET = 8000
# Background build ceiling.
INDEX_BUILD_BUDGET_S = 20.0
# The build reads under a serving (read-only) lease, shared with live asks, so
# an ask's serving read never queues behind it. Each statement is interrupted
# after INDEX_SCAN_BUDGET_S, or at the build deadline if that is sooner; a cut
# column indexes nothing. The lease is handed back between columns once held
# INDEX_LEASE_HOLD_S, so a waiting ingest (and the asks a waiting ingest holds
# back) waits INDEX_LEASE_HOLD_S plus one column's reads at most, never the
# whole build.
# Ceiling: a text column whose distinct scan needs longer than the budget sends
# no hint. Upgrade: an approximate distinct count kept by ingest.
INDEX_SCAN_BUDGET_S = 1.0
INDEX_LEASE_HOLD_S = 0.2
_SCAN_CUT_POLL_S = 0.05
# Columns considered when packing a prompt. Cited hint columns are kept first.
_SHORTLIST = 48
_SPAN_WIDTH = 6
_PARTIAL_MIN_CHARS = 3
# A value under this many letters or digits is never a description mask.
_MASK_MIN_ALNUM = 3
_LOG = logging.getLogger("dms_executor.schema_context")
_COLUMN_CLASS_LOG = logging.getLogger("dms_executor.column_class")
_BOOL_TYPES = frozenset({"bool", "boolean"})
_DATE_TYPES = frozenset(
    {"date", "time", "timestamp", "datetime", "timestamptz", "timetz"}
)
_NUM_TYPES = frozenset(
    {
        "int",
        "integer",
        "bigint",
        "smallint",
        "tinyint",
        "int2",
        "int4",
        "int8",
        "decimal",
        "numeric",
        "float",
        "double",
        "real",
        "number",
        "money",
        "serial",
        "bigserial",
        "float4",
        "float8",
        "dec",
        "fixed",
        # DuckDB whole numbers the catalog stores under these names.
        # ``uint*`` is already numeric via the prefix check; these are not.
        "hugeint",
        "ubigint",
        "uinteger",
        "uhugeint",
        "utinyint",
        "usmallint",
    }
)
_INDEX_LOCK = threading.Lock()
_SPACE_INDEX: dict[str, dict[str, tuple[str, ...]]] = {}
_SPACE_SAMPLES: dict[str, dict[str, tuple[str, ...]]] = {}
_SPACE_CAPPED: dict[str, frozenset[str]] = {}
_SPACE_FP: dict[str, str] = {}
# SILENT-CAPS-01: columns the build never reached before its budget ran out.
# Empty when the build read every column. Catalog names only, never cells.
_SPACE_COVERAGE: dict[str, dict[str, Any]] = {}
# How many skipped column names the envelope lists. The count is always whole.
INDEX_SKIPPED_SHOWN = 10
# True when the slot was built under the Space's own grants (the ask path).
_SPACE_GRANTED: dict[str, bool] = {}
_STOP = threading.Event()
_WORKER_LOCK = threading.Lock()
_WORKERS: list[threading.Thread] = []


def estimate_tokens(text: str) -> int:
    """Upper bound used to keep the schema prompt inside its token budget."""
    if not text:
        return 0
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def _as_context_tokens(value: Any) -> int | None:
    if isinstance(value, bool) or isinstance(value, float):
        return None
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return number if number > 0 else None
    return None


def read_context_tokens(
    metadata: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> int | None:
    """Context window from OpenVault metadata. No model id."""
    if isinstance(metadata, Mapping):
        for key in _CONTEXT_KEYS:
            found = _as_context_tokens(metadata.get(key))
            if found is not None:
                return found
        nested = metadata.get("metadata")
        if isinstance(nested, Mapping):
            for key in _CONTEXT_KEYS:
                found = _as_context_tokens(nested.get(key))
                if found is not None:
                    return found
    if headers:
        want = CONTEXT_HEADER.lower()
        for key, value in headers.items():
            if str(key).lower() == want:
                return _as_context_tokens(value)
    return None


def note_openvault_context(
    metadata: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> None:
    """Remember a window OpenVault already returned, for the next schema pack."""
    found = read_context_tokens(metadata, headers)
    if found is not None:
        _noted_context.set(found)


def reset_openvault_context() -> None:
    """Drop a remembered window. Tests use this so cases do not leak."""
    _noted_context.set(None)


def schema_token_budget(
    metadata: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> int:
    """Tokens of schema the model can hold.

    OpenVault metadata wins. A missing window uses the size that keeps
    table descriptions. It is not the old 480 cap.
    """
    window = read_context_tokens(metadata, headers)
    if window is None:
        window = _noted_context.get()
    if window is not None:
        share = max(window // _SCHEMA_SHARE, 1)
        return min(_SCHEMA_CAP, share)
    return _SCHEMA_WHEN_UNKNOWN


def cached_value_index(space_id: str) -> dict[str, tuple[str, ...]]:
    """Copy of one Space's in-memory text-value index. Empty if that Space has none."""
    with _INDEX_LOCK:
        found = _SPACE_INDEX.get(space_id or "")
        if not found:
            return {}
        return {key: tuple(vals) for key, vals in found.items()}


def _remember_index(space_id: str | None, index: dict[str, tuple[str, ...]]) -> None:
    if not space_id:
        return
    snap = {key: tuple(vals) for key, vals in index.items()}
    with _INDEX_LOCK:
        _SPACE_INDEX[space_id] = snap


def _remember_built(
    space_id: str,
    fingerprint: str,
    index: dict[str, tuple[str, ...]],
    samples: dict[str, tuple[str, ...]],
    capped: Collection[str] = (),
    *,
    granted: bool = True,
    coverage: Mapping[str, Any] | None = None,
) -> None:
    """Fill the Space's one slot.

    A prewarm built with no grants (ingest's ``note_serving_source``) reads a
    different catalog than the ask does, so it never replaces a slot an ask
    build filled. Whichever finished last used to win, and the ask then found
    a fingerprint it did not build and sent the bare catalog.
    """
    snap = {key: tuple(vals) for key, vals in index.items()}
    held = {key: tuple(vals) for key, vals in samples.items()}
    with _INDEX_LOCK:
        if not granted and _SPACE_GRANTED.get(space_id):
            return
        _SPACE_GRANTED[space_id] = granted
        _SPACE_INDEX[space_id] = snap
        _SPACE_SAMPLES[space_id] = held
        _SPACE_CAPPED[space_id] = frozenset(capped)
        _SPACE_FP[space_id] = fingerprint
        if coverage:
            _SPACE_COVERAGE[space_id] = dict(coverage)
        else:
            _SPACE_COVERAGE.pop(space_id, None)


def _forget_index(space_id: str) -> None:
    with _INDEX_LOCK:
        _SPACE_INDEX.pop(space_id, None)
        _SPACE_SAMPLES.pop(space_id, None)
        _SPACE_CAPPED.pop(space_id, None)
        _SPACE_FP.pop(space_id, None)
        _SPACE_GRANTED.pop(space_id, None)
        _SPACE_COVERAGE.pop(space_id, None)


def _space_fingerprint(space_id: str) -> str:
    with _INDEX_LOCK:
        return _SPACE_FP.get(space_id, "")


def _space_samples(space_id: str) -> dict[str, tuple[str, ...]]:
    with _INDEX_LOCK:
        found = _SPACE_SAMPLES.get(space_id)
        if not found:
            return {}
        return {key: tuple(vals) for key, vals in found.items()}


def _space_capped(space_id: str) -> frozenset[str]:
    with _INDEX_LOCK:
        return _SPACE_CAPPED.get(space_id, frozenset())


def index_coverage(space_id: str | None) -> dict[str, Any]:
    """What the Space's last build left unread, or ``{}`` when it read every column.

    ``read`` and ``total`` count columns; ``skipped`` is the number never
    reached and ``first_skipped`` names up to ``INDEX_SKIPPED_SHOWN`` of them
    as ``table.column``.
    """
    with _INDEX_LOCK:
        found = _SPACE_COVERAGE.get(space_id or "")
        if not found:
            return {}
        out = dict(found)
    out["first_skipped"] = list(out.get("first_skipped") or [])
    return out


def _coverage_stamp(coverage: Mapping[str, Any]) -> str:
    return f"index_partial:{int(coverage.get('read') or 0)}/{int(coverage.get('total') or 0)}"


@dataclass(frozen=True)
class ColumnFact:
    table: str
    name: str
    data_type: str
    primary_key: bool
    foreign_key: str
    description: str
    samples: tuple[str, ...]
    distinct: int | str | None
    score: float
    reason: str = ""
    source_name: str = ""


@dataclass(frozen=True)
class MeasureFact:
    name: str
    grain: str
    expression: str
    description: str
    aliases: tuple[str, ...]
    score: float


@dataclass(frozen=True)
class JoinFact:
    left_table: str
    left_col: str
    right_table: str
    right_col: str
    label: str
    reason: str = ""


@dataclass(frozen=True)
class HintFact:
    table: str
    column: str
    value: str
    fuzzy: bool
    span_id: str = ""


@dataclass(frozen=True)
class SchemaContext:
    prompt: str
    samples_included: bool
    dialect: str
    envelope_prompt: str
    # Evidence for the one masker. Not a prompt and not a wire field.
    name_mask: dict[str, list[str]] | None = None
    # FEAT-VALUE-MATCH-01. Empty unless DMS_VALUE_MATCH is the digit 1.
    value_match_stamp: str = ""
    value_match_readings: tuple[tuple[str, str, str, str], ...] = ()
    value_match_columns: tuple[str, ...] = ()
    value_match_granted: tuple[tuple[str, tuple[str, ...]], ...] = ()


# Popped off the compute catalog before Insights sees it. Not a wire field.
SCHEMA_CONTEXT_ENVELOPE_KEY = "_schema_context_envelope"
# Popped before Insights. Copied onto the envelope as ``index_stamp``.
SCHEMA_INDEX_STAMP_KEY = "_schema_index_stamp"
# Popped before Insights. Copied onto the envelope as ``index_skipped`` when the
# stored index is partial (SILENT-CAPS-01).
SCHEMA_INDEX_SKIPPED_KEY = "_schema_index_skipped"


def _ident(name: str) -> bool:
    if not name or len(name) > 128:
        return False
    first = name[0]
    if not (first.isalpha() or first == "_"):
        return False
    return all(ch.isalnum() or ch == "_" for ch in name[1:])


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


def _fold(text: str) -> str:
    chars: list[str] = []
    for ch in text:
        chars.append(ch.lower() if ch.isalnum() else " ")
    return " ".join("".join(chars).split())


def _trigrams(text: str) -> dict[str, int]:
    folded = _fold(text)
    if not folded:
        return {}
    padded = f"  {folded} "
    if len(padded) < 3:
        return {padded: 1}
    out: dict[str, int] = {}
    for i in range(len(padded) - 2):
        gram = padded[i : i + 3]
        out[gram] = out.get(gram, 0) + 1
    return out


def _cosine(left: Mapping[str, int], right: Mapping[str, int]) -> float:
    if not left or not right:
        return 0.0
    dot = 0
    for key, count in left.items():
        other = right.get(key)
        if other:
            dot += count * other
    if dot <= 0:
        return 0.0
    norm_l = sum(count * count for count in left.values()) ** 0.5
    norm_r = sum(count * count for count in right.values()) ** 0.5
    if norm_l == 0 or norm_r == 0:
        return 0.0
    return dot / (norm_l * norm_r)


def _dialect(value: Any) -> str:
    """Connector dialect, copied through. Blank when the connector did not name one."""
    return _text(value)


def _name_list(value: Any) -> list[str]:
    if isinstance(value, str):
        raw = [value]
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        raw = list(value)
    else:
        return []
    out: list[str] = []
    for item in raw:
        text = _text(item)
        if text:
            out.append(text)
    return out


def _relationship_items(raw: Any) -> list[dict[str, str]]:
    """One relationship shape: name, from, from_column, to, to_column."""
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        left = _text(item.get("from"))
        right = _text(item.get("to"))
        if not left or not right:
            continue
        from_cols = _name_list(item.get("from_column"))
        to_cols = _name_list(item.get("to_column"))
        if len(from_cols) == 1 and len(to_cols) > 1:
            from_cols = from_cols * len(to_cols)
        width = min(len(from_cols), len(to_cols))
        label = _text(item.get("name")) or f"{left}_{right}"
        for idx in range(width):
            out.append(
                {
                    "name": label,
                    "from": left,
                    "from_column": from_cols[idx],
                    "to": right,
                    "to_column": to_cols[idx],
                }
            )
    return out


def _measure_items(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        name = _text(item.get("name"))
        grain = _text(item.get("grain"))
        expression = _text(item.get("expression"))
        if not name or not grain or not expression:
            continue
        aliases = tuple(dict.fromkeys(_name_list(item.get("aliases"))))
        out.append(
            {
                "name": name,
                "grain": grain,
                "expression": expression,
                "description": _text(item.get("description")),
                "aliases": aliases,
            }
        )
    return out


def ontology_payload(ontology: Ontology | Mapping[str, Any] | None) -> dict[str, Any]:
    """Curated object or model mapping, both as measures + relationships.

    ``None`` and an empty mapping are an empty ontology. No synonyms are
    invented here. Aliases are copied only when the payload already has them.
    """
    if ontology is None:
        return {"measures": [], "relationships": []}
    if isinstance(ontology, Ontology):
        return _payload_from_ontology(ontology)
    if isinstance(ontology, Mapping):
        return {
            "measures": _measure_items(ontology.get("measures")),
            "relationships": _relationship_items(ontology.get("relationships")),
        }
    return {"measures": [], "relationships": []}


def _physical_name(relation: str) -> str | None:
    raw = (relation or "").strip()
    if _ident(raw):
        return raw
    tables = [t for t in relation_tables(raw) if _ident(t)]
    if len(tables) == 1:
        return tables[0]
    return None


def _payload_from_ontology(onto: Ontology) -> dict[str, Any]:
    plain: dict[str, str] = {}
    for obj in onto.objects.values():
        table = _physical_name(obj.relation)
        if table:
            plain[obj.name] = table
    relationships: list[dict[str, str]] = []
    for link in onto.links.values():
        left = plain.get(link.from_object)
        right = plain.get(link.to_object)
        if not left or not right:
            continue
        for src, dst in zip(link.from_columns, link.to_columns, strict=False):
            if not _ident(src) or not _ident(dst):
                continue
            relationships.append(
                {
                    "name": link.name,
                    "from": left,
                    "from_column": src,
                    "to": right,
                    "to_column": dst,
                }
            )
    measures: list[dict[str, Any]] = []
    for measure in onto.measures.values():
        if not measure.name or not measure.grain or not measure.expression:
            continue
        measures.append(
            {
                "name": measure.name,
                "grain": measure.grain,
                "expression": " ".join(measure.expression.split()),
                "description": _text(measure.description),
                "aliases": (),
            }
        )
    return {"measures": measures, "relationships": relationships}


def _dataset_items(schema: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = schema.get("datasets")
    if raw is None:
        raw = schema.get("tables")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    return [item for item in raw if isinstance(item, Mapping)]


def _granted(name: str, grantable: set[str] | None, *, dialect: str) -> str | None:
    """None when ``name`` is granted. Same keys as ``serve_gap``.

    ``grantable is None`` means this caller is not filtering. Any other
    miss is ``relation_gap``.
    """
    if grantable is None:
        return None
    return relation_gap(name, grantable=set(grantable), dialect=dialect)


def _column_items(dataset: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = dataset.get("columns")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    return [item for item in raw if isinstance(item, Mapping)]


def _type_family(data_type: str) -> str:
    """numeric, date, boolean, or text. An empty type is text."""
    raw = _text(data_type).lower()
    head = raw.split("(", 1)[0].strip().split()
    token = head[0] if head else ""
    if token in _BOOL_TYPES:
        return "boolean"
    if token in _DATE_TYPES:
        return "date"
    if token in _NUM_TYPES or token.startswith("uint"):
        return "numeric"
    return "text"


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _ontology_tags(ontology: Ontology | Mapping[str, Any] | None) -> set[tuple[str, str]]:
    """Columns the ontology payload marks non_personal, with source and field.

    A ``non_personal`` entry on a column dict is ignored. Evidence is a
    non-empty ``source`` and a non-empty ``field``, plus the table and column.
    """
    raw: Any = None
    if isinstance(ontology, Mapping):
        raw = ontology.get("non_personal")
    elif ontology is not None:
        raw = getattr(ontology, "non_personal", None)
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return set()
    found: set[tuple[str, str]] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        table = _text(item.get("table"))
        column = _text(item.get("column"))
        source = item.get("source")
        field = item.get("field")
        if not table or not column:
            continue
        if not isinstance(source, str) or not source.strip():
            continue
        if not isinstance(field, str) or not field.strip():
            continue
        found.add((table, column))
    return found


def _string_list(column: Mapping[str, Any], key: str) -> list[str]:
    return _name_list(column.get(key))


def _index_values(column: Mapping[str, Any], family: str) -> list[str]:
    if family != "text":
        return []
    listed = _string_list(column, "values")
    if not listed:
        listed = _string_list(column, "samples")
    return listed


def _sample_values(column: Mapping[str, Any], family: str, tagged: bool) -> list[str]:
    if family == "text" and not tagged:
        return []
    listed = _string_list(column, "samples")
    if not listed:
        listed = _string_list(column, "values")
    return listed[:_SAMPLE_LIMIT]


def _is_capped(column: Mapping[str, Any], family: str) -> bool:
    """True for a text column whose distinct values ran past ``INDEX_COLUMN_CAP``.

    The index holds none of its values: a prefix check against part of the
    column cannot tell ``NORTH`` from ``NORTH EAST``. No values, no hint.
    """
    return family == "text" and column.get("capped") is True


def _distinct_count(column: Mapping[str, Any], values: Sequence[str]) -> int | str | None:
    if column.get("capped") is True:
        return f">={INDEX_COLUMN_CAP}"
    given = _count(column.get("distinct"))
    if given is not None:
        return given
    if not values:
        return None
    return len(dict.fromkeys(values))


def _normalize(text: str) -> str:
    """Fold case, whitespace, and punctuation. Alphanumerics stay, in order."""
    chars: list[str] = []
    for ch in text:
        if ch.isalnum():
            chars.append(ch.lower())
        elif ch.isspace():
            chars.append(" ")
    return " ".join("".join(chars).split())


def _question_spans(question: str) -> list[tuple[int, str, str, int]]:
    """Word n-grams as ``(width, folded, original slice, word index)``.

    The original slice is the question's own characters, punctuation
    included. Folding is only for the lookup.
    """
    text = question or ""
    parts: list[tuple[str, int, int]] = []
    i = 0
    n = len(text)
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        start = i
        while i < n and not text[i].isspace():
            i += 1
        folded = _normalize(text[start:i])
        if folded:
            parts.append((folded, start, i))
    out: list[tuple[int, str, str, int]] = []
    width_max = min(_SPAN_WIDTH, len(parts))
    for width in range(1, width_max + 1):
        for start_i in range(len(parts) - width + 1):
            chunk = parts[start_i : start_i + width]
            folded = " ".join(item[0] for item in chunk)
            original = text[chunk[0][1] : chunk[-1][2]]
            if folded:
                out.append((width, folded, original, start_i))
    return out


def _hint_blocked(folded: str, others: Sequence[str]) -> bool:
    """True when ``folded`` is a strict prefix or substring of another value."""
    return any(folded != other and folded in other for other in others)


def _column_positively_cleared(table: str, column: str, *, tagged: bool) -> bool:
    """True only when the column itself has been cleared, not merely unflagged.

    An ontology ``non_personal`` tag with source and field is one clear.
    The other is the mask's metric-skip name, its own non-personal pattern.
    ``classify_column`` returns None for both that name and an unknown
    column, so None is not a clear. A
    birth, contact, or name pattern is never a clear. Doubt sends nothing.
    """
    if tagged:
        return True
    col = str(column or "").strip()
    if not col:
        return False
    try:
        if _DOB_COL.search(col):
            return False
        if _METRIC_SKIP.search(col) is None:
            return False
        if (
            _EMAIL_COL.search(col)
            or _NRIC_COL.search(col)
            or _PHONE_COL.search(col)
            or _ACCOUNT_COL.search(col)
            or _ADDRESS_COL.search(col)
            or _NAME_COL.search(col)
        ):
            return False
        if _PERSON_TABLE.search(str(table or "")) and re.fullmatch(
            "name", col, re.I
        ):
            return False
        return True
    except Exception:  # noqa: BLE001 -- doubt: the column is not cleared
        return False


def _mask_would_flag(value: str, *, variants: bool) -> bool:
    """True when the mask would not leave ``value`` raw.

    Second layer, after :func:`_column_positively_cleared`. A repeated
    copy catches a Title-Case word the detector needs two words to see.
    The cell is not re-titled and separators are not folded into spaces:
    that drop is what removed a cleared metric code. ``variants`` is
    kept so a tagged phrase and an untagged code share this probe; the
    column gate is what closes an unknown column. An exception is doubt.
    """
    del variants
    text = " ".join(str(value).split())
    if not text or is_mask_token(text):
        return False
    try:
        if classify_column("note", [text]) is not None:
            return True
        return classify_column("note", [f"{text} {text}"]) is not None
    except Exception:  # noqa: BLE001 -- doubt: send no hint
        return True


def _cleared_value_blocked(value: str) -> bool:
    """Hint probe. A multi-word cleared value is not dropped for Title-Case.

    Storage still uses :func:`_mask_would_flag`, so a Title-Case name does
    not enter the index. The column classifier already cleared this column.
    A single Title-Case token still uses that probe.
    """
    text = " ".join(str(value).split())
    if " " in text:
        try:
            return classify_column("category", [text]) is not None
        except Exception:  # noqa: BLE001 -- doubt: send no hint
            return True
    return _mask_would_flag(text, variants=True)


def _hint_column_blocked(
    table: str,
    column: str,
    values: Sequence[str],
    description: str,
    *,
    tagged: bool,
) -> bool:
    """True when this column must not contribute a filter hint."""
    if not _column_positively_cleared(table, column, tagged=tagged):
        return True
    try:
        if classify_column(column, list(values), table=table) is not None:
            return True
        if description and classify_column(description, (), table=table) is not None:
            return True
    except Exception:  # noqa: BLE001 -- doubt: send no hint
        return True
    # A non_personal tag does not re-title a multi-word phrase.
    return any(_cleared_value_blocked(value) for value in values)


def _hint_value_cleared(
    table: str,
    column: str,
    emitted: str,
    stored: str,
    *,
    variants: bool,
) -> bool:
    """True when the stored cell clears the mask, including casing variants.

    The emitted span is the question's own slice of that cell. It is checked
    as typed so a lowercase rendering of an all-caps code is not turned into
    a repeated Title-Case pair.
    """
    del variants
    if _cleared_value_blocked(stored) or _cleared_value_blocked(emitted):
        return False
    key = f"{table}.{column}"
    try:
        masked = fail_closed_mask_payload(
            text=emitted,
            rows=[{key: stored}],
            values=[emitted],
        )
    except Exception:  # noqa: BLE001 -- doubt: send no hint
        return False
    if not isinstance(masked, dict) or masked.get("text") != emitted:
        return False
    if is_mask_token(emitted):
        return False
    rows = masked.get("rows")
    if (
        not isinstance(rows, list)
        or len(rows) != 1
        or not isinstance(rows[0], dict)
        or rows[0].get(key) != stored
        or is_mask_token(str(rows[0].get(key)))
    ):
        return False
    vals = masked.get("values")
    return isinstance(vals, list) and len(vals) == 1 and vals[0] == emitted


def _question_words(question: str) -> list[str]:
    return (question or "").split()


def _word_fold(word: str) -> str:
    return "".join(ch.lower() for ch in word if ch.isalnum())


def _pure_letters(word: str) -> str:
    """Letters when the token is a name-shaped word. A digit or hyphen is not."""
    letters: list[str] = []
    for ch in word:
        if ch.isalpha():
            letters.append(ch)
        elif ch.isdigit() or ch in "-_'’":
            return ""
    return "".join(letters)


def _letter_case(word: str) -> str:
    letters = _pure_letters(word)
    if not letters:
        return ""
    if letters.isupper():
        return "upper"
    if letters.islower():
        return "lower"
    return "mixed"


def _phrase_key(value: str) -> tuple[str, ...]:
    return tuple(part for part in (_word_fold(raw) for raw in str(value).split()) if part)


def _starts_phrase(words: Sequence[str], index: int, phrases: set[tuple[str, ...]]) -> bool:
    got: list[str] = []
    last = min(len(words), index + 4)
    for pos in range(index, last):
        fold = _word_fold(words[pos])
        if not fold:
            break
        got.append(fold)
        if tuple(got) in phrases:
            return True
    return False


def _short_same(word: str, case: str) -> bool:
    letters = _pure_letters(word)
    return bool(letters) and len(letters) <= 3 and _letter_case(word) == case


def _extend_right_short(
    words: Sequence[str],
    end: int,
    case: str,
    granted: set[str],
    schema: set[str],
    phrases: set[tuple[str, ...]],
) -> int:
    """Trailing short tokens of a multi-word name. A separator before a value stops."""
    pos = end
    while pos < len(words):
        word = words[pos]
        if not _short_same(word, case):
            break
        fold = _word_fold(word)
        if fold in granted or fold in schema:
            break
        if _starts_phrase(words, pos + 1, phrases):
            break
        if pos + 1 < len(words) and not _short_same(words[pos + 1], case):
            break
        pos += 1
    return pos


def _extend_left_short(
    words: Sequence[str],
    start: int,
    case: str,
    granted: set[str],
    schema: set[str],
) -> int:
    pos = start
    while pos > 0 and _short_same(words[pos - 1], case):
        fold = _word_fold(words[pos - 1])
        if fold in granted or fold in schema:
            break
        pos -= 1
    return pos


def _span_is_fragment(
    words: Sequence[str],
    start: int,
    width: int,
    granted: set[str],
    schema: set[str],
    phrases: set[tuple[str, ...]],
) -> bool:
    """True when the match is a piece of a multi-word span whose other words match nothing.

    A cleared value hints only when it covers the whole span. A short token
    inside a longer multi-word span does not. A leading frame word is not
    that span, and a short separator before another stored value is not either.
    """
    if width < 1 or start < 0 or start + width > len(words):
        return False
    # A full stored value from a cleared non-person column is not a name
    # fragment. ``parts`` inside ``spare parts`` still hints when ``PARTS``
    # is that value. Neighboring words do not take it away.
    matched = tuple(_word_fold(words[start + i]) for i in range(width))
    if matched in phrases:
        return False
    case = _letter_case(words[start])
    if not case:
        return False
    end = start + width
    right = _extend_right_short(words, end, case, granted, schema, phrases)
    if right > end:
        return True
    left = _extend_left_short(words, start, case, granted, schema)
    # Only a run of short tokens is a multi-part name (``ali bin abu``).
    # A short separator in front of a longer value is not.
    if right - left >= 3 and left < start and all(
        0 < len(_pure_letters(words[pos])) <= 3 for pos in range(left, right)
    ):
        return True
    if width != 1 or not case:
        return False
    match_len = len(_pure_letters(words[start]))
    pos = start
    # A longer same-case neighbor is part of the span. The first word of the
    # question is the frame, not that neighbor. A short word in front of that
    # neighbor (``how many east``) is a frame too when the value ends the ask.
    while pos > 1:
        word = words[pos - 1]
        letters = _pure_letters(word)
        if len(letters) < 4 or len(letters) < match_len or _letter_case(word) != case:
            break
        if start + width == len(words) and pos >= 2:
            before = _pure_letters(words[pos - 2])
            if 0 < len(before) <= 3:
                break
        fold = _word_fold(word)
        if fold in granted or fold in schema:
            break
        pos -= 1
    if pos < start:
        return True
    # Mixed case: a short upper token after a longer lower token that is
    # not itself a stored value. When that lower token is the second word,
    # a 1-3 letter first word is a frame (the metric question stays a hint).
    # Any later position is a name span, including a short separator in front.
    if start >= 2 and case == "upper" and match_len <= 4:
        left_word = words[start - 1]
        left_letters = _pure_letters(left_word)
        before = _pure_letters(words[start - 2])
        frame = start == 2 and 0 < len(before) <= 3
        if (
            len(left_letters) >= 4
            and len(left_letters) >= match_len
            and _letter_case(left_word) == "lower"
            and not frame
            and _word_fold(left_word) not in granted
            and _word_fold(left_word) not in schema
        ):
            return True
    return False


def _hint_values(
    spans: Sequence[tuple[int, str, str, int]],
    values: Sequence[str],
    *,
    tagged: bool,
    table: str,
    column: str,
    description: str = "",
    words: Sequence[str] = (),
    granted: set[str] | None = None,
    schema: set[str] | None = None,
    phrases: set[tuple[str, ...]] | None = None,
) -> list[tuple[str, bool, str]]:
    """Prompt text for each hint. Untagged text is the question's own slice.

    Untagged: exact fold only, longest span only, and nothing when that
    span sits inside another granted value. Tagged: capped fuzzy, stored
    text. A model span is not an input. An uncleared column sends nothing
    before the value probe runs. A value the mask would flag is not a hint.
    """
    # Column clearance is the control. A stubbed value probe cannot open it.
    if not _column_positively_cleared(table, column, tagged=tagged):
        return []
    if _hint_column_blocked(table, column, values, description, tagged=tagged):
        return []
    groups: dict[str, list[str]] = {}
    for raw in values:
        folded = _normalize(raw)
        if folded:
            groups.setdefault(folded, []).append(raw)
    token_granted = granted or set()
    token_schema = schema or set()
    token_phrases = phrases or set()
    if not tagged:
        matches: list[tuple[int, str, str, int, int]] = []
        for idx, (width, folded, original, word_at) in enumerate(spans):
            stored = groups.get(folded) or []
            if len(stored) != 1:
                continue
            matches.append((width, folded, original, idx, word_at))
        if not matches:
            return []
        longest = max(item[0] for item in matches)
        chosen: list[tuple[str, bool, str]] = []
        seen: set[str] = set()
        folds = list(groups)
        for width, folded, original, idx, word_at in matches:
            if width != longest or folded in seen:
                continue
            if _hint_blocked(folded, folds):
                continue
            if words and _span_is_fragment(
                words, word_at, width, token_granted, token_schema, token_phrases
            ):
                continue
            held = groups.get(folded) or []
            if len(held) != 1 or not _hint_value_cleared(
                table, column, original, held[0], variants=not tagged
            ):
                continue
            seen.add(folded)
            chosen.append((original, False, f"s{idx}"))
        return chosen
    chosen = []
    seen = set()
    for idx, (width, span, _original, word_at) in enumerate(spans):
        if words and _span_is_fragment(
            words, word_at, width, token_granted, token_schema, token_phrases
        ):
            continue
        fuzzy_matches: list[tuple[str, bool]] = []
        for folded, originals in groups.items():
            exact = folded == span
            partial = (
                not exact
                and len(span) >= _PARTIAL_MIN_CHARS
                and (_word_hit(folded, span) or _word_hit(span, folded))
            )
            if not exact and not partial:
                continue
            for value in originals:
                fuzzy_matches.append((value, not exact))
        fuzzy_matches.sort(key=lambda item: (_normalize(item[0]), item[0]))
        for value, fuzzy in fuzzy_matches[:HINT_CANDIDATE_CAP]:
            if value in seen:
                continue
            if not _hint_value_cleared(table, column, value, value, variants=not tagged):
                continue
            seen.add(value)
            chosen.append((value, fuzzy, f"s{idx}"))
    return chosen


def _envelope_hint(index: int) -> str:
    """Token for hint ``index`` (1-based). Built from the list, not the masker."""
    return f"DMSHINT_{index:02d}"


def _limit_index(
    rows: Sequence[tuple[str, tuple[str, ...]]],
) -> tuple[dict[str, tuple[str, ...]], bool]:
    """Drop a column that would exceed the per-column or total cap.

    A partial column is not kept. Hinting from the first N values would
    miss a longer name and allow a short span.
    """
    kept: dict[str, tuple[str, ...]] = {}
    total = 0
    capped = False
    for key, values in rows:
        unique = tuple(dict.fromkeys(value for value in values if value))
        if not unique:
            continue
        if len(unique) > INDEX_COLUMN_CAP or total + len(unique) > INDEX_TOTAL_CAP:
            capped = True
            continue
        kept[key] = unique
        total += len(unique)
    return kept, capped


def _value_token_pairs(values: Sequence[str]) -> list[tuple[str, str]]:
    """Longest values first. One token per folded value, from the value list."""
    raws: list[str] = []
    seen: set[str] = set()
    for raw in values:
        text = " ".join(str(raw).split())
        if not text or text in seen:
            continue
        seen.add(text)
        raws.append(text)
    raws.sort(key=lambda item: (-len(item), item.lower()))
    by_fold: dict[str, str] = {}
    pairs: list[tuple[str, str]] = []
    number = 0
    for raw in raws:
        fold = _normalize(raw)
        if not fold:
            continue
        token = by_fold.get(fold)
        if token is None:
            number += 1
            token = f"DMSVAL_{number:02d}"
            by_fold[fold] = token
        pairs.append((raw, token))
    return pairs


def _mask_alternative(raw: str) -> str:
    """One regex alternative for ``raw``, anchored as a whole token.

    A boundary is added only on a side where the value itself starts or ends
    with a word character. A value that begins or ends with punctuation
    (``#VOID``, ``C++``) brings its own edge, so a ``\\w`` guard there would
    refuse a match the value already delimits. Inner whitespace matches any
    run, as the value was folded to single spaces on the way in.
    """
    body = r"\s+".join(re.escape(part) for part in raw.split())
    head = r"(?<!\w)" if re.match(r"\w", raw) else ""
    tail = r"(?!\w)" if re.search(r"\w\Z", raw) else ""
    return f"{head}{body}{tail}"


_Mask = tuple[re.Pattern[str], dict[str, str]] | None


def _compile_mask(pairs: Sequence[tuple[str, str]]) -> _Mask:
    """Build the whole-token matcher for ``pairs`` once per schema build.

    Longest alternative is tried first. A value is a token when no word
    character touches it, so ``N`` inside ``Net`` is never a hit. A value
    with fewer than ``_MASK_MIN_ALNUM`` letters or digits is skipped: it is
    an ordinary flag or code (``Y``, ``KL``, ``10``) that carries nothing
    to hide and whose token would only cut the description's own words.
    Compiling once matters: one schema build masks every table, column and
    measure description against the same index, and rebuilding the pattern
    per description made a full-cap index about five times slower.
    """
    usable = [
        (raw, token)
        for raw, token in pairs
        if sum(ch.isalnum() for ch in raw) >= _MASK_MIN_ALNUM
    ]
    if not usable:
        return None
    pattern = "|".join(_mask_alternative(raw) for raw, _token in usable)
    lookup = {" ".join(raw.split()).lower(): token for raw, token in usable}
    return re.compile(pattern, re.IGNORECASE), lookup


def _apply_mask(text: str, mask: _Mask) -> str:
    if not text or mask is None:
        return text
    compiled, lookup = mask

    def _sub(match: re.Match[str]) -> str:
        found = " ".join(match.group(0).split())
        return lookup.get(found.lower(), match.group(0))

    return compiled.sub(_sub, text)


def _mask_known(text: str, pairs: Sequence[tuple[str, str]]) -> str:
    """Replace index values in ``text``, whole tokens only (see _compile_mask)."""
    if not text or not pairs:
        return text
    return _apply_mask(text, _compile_mask(pairs))


def _word_hit(haystack: str, needle: str) -> bool:
    """True when ``needle`` is a whole word or phrase inside ``haystack``."""
    if not needle or not haystack:
        return False
    return (
        re.search(rf"(?<![0-9a-z]){re.escape(needle)}(?![0-9a-z])", haystack) is not None
    )


def _model_question(
    question: str,
    evidence: Mapping[str, Sequence[str]],
) -> tuple[str, bool]:
    """Masker output for the question. ``failed`` means no samples and no hints.

    The hinter reads this text. ``_insights_body`` calls the same masker with
    the same evidence. A masker failure is a blank question here: the ask
    still runs, with no samples.
    """
    try:
        masked = fail_closed_mask_payload(
            text=question or "",
            name_values=list(evidence.get("name_values") or ()),
            exempt_values=list(evidence.get("exempt_values") or ()),
            schema_terms=list(evidence.get("schema_terms") or ()),
        )
    except Exception:  # noqa: BLE001 -- doubt: no value hint, no samples
        return "", True
    if not isinstance(masked, dict):
        return "", True
    text = masked.get("text")
    if not isinstance(text, str) or text == "DMSMASK_unknown_00":
        return "", True
    if text and is_mask_token(text) and text.startswith("DMSMASK_unknown"):
        return "", True
    return text, False


def _fk_if_present(col: ColumnFact, chosen_ids: set[tuple[str, str]]) -> ColumnFact:
    target = col.foreign_key
    if "." not in target:
        return col
    table, _, name = target.partition(".")
    if (table, name) in chosen_ids:
        return col
    return replace(col, foreign_key="")


def _mask_slots(slots: list[tuple[str, str]]) -> list[str] | None:
    """Mask each ``(field, raw)`` string. ``None`` means the mask failed."""
    if not slots:
        return []
    rows = [{field: raw} for field, raw in slots]
    try:
        masked = fail_closed_mask_payload(text="", rows=rows, values=[], sources=[])
    except Exception:  # noqa: BLE001 -- fail closed: no samples, no hints, no descriptions
        return None
    if not isinstance(masked, dict):
        return None
    got = masked.get("rows")
    if not isinstance(got, list) or len(got) != len(slots):
        return None
    out: list[str] = []
    for (field, _raw), row in zip(slots, got, strict=True):
        if not isinstance(row, dict) or field not in row or row[field] is None:
            return None
        out.append(str(row[field]))
    return out


def _cleared(raw: str, got: str) -> bool:
    return got == raw and not is_mask_token(got)


def _join_facts(items: Sequence[Mapping[str, str]]) -> list[JoinFact]:
    out: list[JoinFact] = []
    seen: set[tuple[str, str, str, str]] = set()
    for item in items:
        if item["from"] == item["to"]:
            continue
        key = (item["from"], item["from_column"], item["to"], item["to_column"])
        if key in seen:
            continue
        seen.add(key)
        out.append(
            JoinFact(
                left_table=item["from"],
                left_col=item["from_column"],
                right_table=item["to"],
                right_col=item["to_column"],
                label=item["name"],
                reason=(
                    f"path:{item['from']}.{item['from_column']}"
                    f">{item['to']}.{item['to_column']}"
                ),
            )
        )
    return out


def _format_column(col: ColumnFact) -> str:
    bits = [col.name, col.data_type or "unknown"]
    if col.primary_key:
        bits.append("primary_key")
    if col.foreign_key:
        bits.append(f"foreign_key={col.foreign_key}")
    if col.description:
        bits.append(f"description={col.description}")
    if col.samples:
        bits.append("samples=" + ", ".join(v[:_SAMPLE_CHARS] for v in col.samples))
    elif col.distinct is not None:
        bits.append(f"distinct={col.distinct}")
    if col.reason:
        bits.append(f"reason={col.reason}")
    if col.source_name and unicode_ident_enabled():
        tail = " ".join(bits[2:])
        line = (
            f"- column: {col.name}  source_name: {col.source_name}  "
            f"type: {col.data_type or 'unknown'}"
        )
        return f"{line} {tail}" if tail else line
    return "- " + " ".join(bits)


def _format_measure(measure: MeasureFact) -> str:
    alias = f" aliases={','.join(measure.aliases)}" if measure.aliases else ""
    desc = f" -- {measure.description}" if measure.description else ""
    return (
        f"- {measure.name} grain={measure.grain} "
        f"expression={measure.expression}{alias}{desc}"
    )


def _format_join(link: JoinFact) -> str:
    return (
        f"- {link.left_table}.{link.left_col} = "
        f"{link.right_table}.{link.right_col} ({link.label}) "
        f"reason={link.reason or 'path:' + link.left_table + '.' + link.left_col}"
    )


def _format_hint(hint: HintFact) -> str:
    op = "~" if hint.fuzzy else "="
    return f"- {hint.table}.{hint.column} {op} {hint.value}"


def _render(
    dialect: str,
    columns: Sequence[ColumnFact],
    joins: Sequence[JoinFact],
    hints: Sequence[HintFact],
    measures: Sequence[MeasureFact],
    table_notes: Mapping[str, str] | None = None,
) -> str:
    lines: list[str] = []
    if dialect:
        lines.append(f"DIALECT: {dialect}")
    lines.append("SCHEMA")
    notes = table_notes or {}
    by_table: dict[str, list[ColumnFact]] = {}
    for col in columns:
        by_table.setdefault(col.table, []).append(col)
    for table in sorted(by_table):
        best = max((col.score for col in by_table[table]), default=0.0)
        head = f"- {table} reason=score:{best:.2f}"
        note = notes.get(table, "")
        if note:
            head = f"{head} description={note}"
        lines.append(head)
        for col in sorted(by_table[table], key=lambda item: item.name):
            lines.append(_format_column(col))
    if joins:
        lines.append("JOINS")
        for link in joins:
            lines.append(_format_join(link))
    if hints:
        lines.append("FILTER HINTS")
        for hint in hints:
            lines.append(_format_hint(hint))
    if measures:
        lines.append("MEASURES")
        for measure in measures:
            lines.append(_format_measure(measure))
    return "\n".join(lines)


def _joins_for(columns: Sequence[ColumnFact], joins: Sequence[JoinFact]) -> list[JoinFact]:
    chosen = {(col.table, col.name) for col in columns}
    return [
        link
        for link in joins
        if link.left_table != link.right_table
        and (link.left_table, link.left_col) in chosen
        and (link.right_table, link.right_col) in chosen
    ]


def _fits(
    dialect: str,
    columns: Sequence[ColumnFact],
    joins: Sequence[JoinFact],
    hints: Sequence[HintFact],
    measures: Sequence[MeasureFact],
    max_tokens: int,
) -> bool:
    rendered = _render(dialect, columns, _joins_for(columns, joins), hints, measures)
    return estimate_tokens(rendered) <= max_tokens


def _related(
    col: ColumnFact,
    columns: Sequence[ColumnFact],
    joins: Sequence[JoinFact],
) -> list[ColumnFact]:
    """Key columns on this dataset and one hop along a declared relationship."""
    wanted: set[tuple[str, str]] = set()
    for other in columns:
        if other.table == col.table and (other.primary_key or other.foreign_key):
            wanted.add((other.table, other.name))
    for link in joins:
        if link.left_table == col.table:
            wanted.add((link.left_table, link.left_col))
            wanted.add((link.right_table, link.right_col))
        elif link.right_table == col.table:
            wanted.add((link.right_table, link.right_col))
            wanted.add((link.left_table, link.left_col))
    return [other for other in columns if (other.table, other.name) in wanted]


def _select(
    dialect: str,
    columns: Sequence[ColumnFact],
    joins: Sequence[JoinFact],
    hints: Sequence[HintFact],
    measures: Sequence[MeasureFact],
    max_tokens: int,
) -> tuple[list[ColumnFact], list[JoinFact], list[HintFact], list[MeasureFact]]:
    """``_select_once``, except measures never leave ``SCHEMA`` without a table.

    Measures are reserved first. Ten demo measures fill the 480-token budget,
    and once the index is ready a column line carries ``distinct=``, so no
    granted column fit and the prompt went out as measures under an empty
    ``SCHEMA`` (Cortex: ``schema_context_empty``). When that happens, measures
    give their room back, lowest score first, until a column fits. Only
    columns already passed in are candidates: the grant filter is upstream.
    """
    picked = _select_once(dialect, columns, joins, hints, measures, max_tokens)
    if picked[0] or not columns or not measures:
        return picked
    ranked = sorted(measures, key=lambda item: (-item.score, item.name))
    for keep in range(len(ranked) - 1, -1, -1):
        trial = _select_once(dialect, columns, joins, hints, ranked[:keep], max_tokens)
        if trial[0]:
            return trial
    return picked


def _select_once(
    dialect: str,
    columns: Sequence[ColumnFact],
    joins: Sequence[JoinFact],
    hints: Sequence[HintFact],
    measures: Sequence[MeasureFact],
    max_tokens: int,
) -> tuple[list[ColumnFact], list[JoinFact], list[HintFact], list[MeasureFact]]:
    """Hints and the columns they cite take budget before measures.

    With no hints, measures are still reserved before unrelated columns.

    ponytail: greedy pack, O(n^2) over columns. Ceiling: a few hundred
    columns. Upgrade: a fixed token budget per dataset with a vector index.
    """
    by_key = {(col.table, col.name): col for col in columns}
    kept_hints: list[HintFact] = []
    cited: list[ColumnFact] = []
    cited_ids: set[tuple[str, str]] = set()
    for hint in hints:
        key = (hint.table, hint.column)
        col = by_key.get(key)
        trial_hints = [*kept_hints, hint]
        if col is not None and key not in cited_ids:
            trial_cited = [*cited, col]
        else:
            trial_cited = list(cited)
        if not _fits(
            dialect,
            trial_cited,
            _joins_for(trial_cited, joins),
            trial_hints,
            [],
            max_tokens,
        ):
            continue
        kept_hints = trial_hints
        cited = trial_cited
        if col is not None and key not in cited_ids:
            cited_ids.add(key)
    reserved: list[MeasureFact] = []
    for measure in sorted(measures, key=lambda item: (-item.score, item.name)):
        trial_measures = [*reserved, measure]
        if _fits(
            dialect,
            cited,
            _joins_for(cited, joins),
            kept_hints,
            trial_measures,
            max_tokens,
        ):
            reserved = trial_measures
    ordered = sorted(
        (col for col in columns if (col.table, col.name) not in cited_ids),
        key=lambda item: (-item.score, item.table, item.name),
    )
    room = _SHORTLIST - len(cited)
    if room < 1:
        ordered = []
    elif len(ordered) > room:
        ordered = ordered[:room]
    pending: deque[ColumnFact] = deque(ordered)
    queued = {(col.table, col.name) for col in ordered}
    chosen: list[ColumnFact] = list(cited)
    chosen_ids: set[tuple[str, str]] = set(cited_ids)
    while pending:
        col = pending.popleft()
        key = (col.table, col.name)
        queued.discard(key)
        if key in chosen_ids:
            continue
        trial = [*chosen, col]
        trial_joins = _joins_for(trial, joins)
        if not _fits(dialect, trial, trial_joins, kept_hints, reserved, max_tokens):
            continue
        chosen = trial
        chosen_ids.add(key)
        for extra in _related(col, columns, joins):
            extra_key = (extra.table, extra.name)
            if extra_key in chosen_ids or extra_key in queued:
                continue
            if len(chosen_ids) + len(queued) >= _SHORTLIST:
                continue
            queued.add(extra_key)
            pending.appendleft(extra)
    return chosen, _joins_for(chosen, joins), kept_hints, reserved


def _measure_facts(
    payload: Mapping[str, Any],
    question_vec: Mapping[str, int],
    descriptions: Mapping[str, str],
) -> list[MeasureFact]:
    out: list[MeasureFact] = []
    for item in payload.get("measures") or []:
        grain = str(item["grain"])
        name = str(item["name"])
        description = descriptions.get(name, "")
        document = " ".join(
            (
                name,
                grain,
                description,
                str(item["expression"]),
                " ".join(item.get("aliases") or ()),
            )
        )
        out.append(
            MeasureFact(
                name=name,
                grain=grain,
                expression=str(item["expression"]),
                description=description,
                aliases=tuple(item.get("aliases") or ()),
                score=_cosine(question_vec, _trigrams(document)),
            )
        )
    return out


def _grain_ok(grain: str, object_tables: Mapping[str, str], datasets: set[str]) -> bool:
    if not datasets:
        return True
    if grain in datasets:
        return True
    table = object_tables.get(grain)
    return bool(table and table in datasets)


def _declared_columns(datasets: Sequence[Mapping[str, Any]]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for dataset in datasets:
        table = _text(dataset.get("name"))
        out[table] = {_text(col.get("name")) for col in _column_items(dataset)}
        out[table].discard("")
    return out


def _term_folds(terms: Sequence[str]) -> set[str]:
    out: set[str] = set()
    for term in terms:
        out.update(_phrase_key(term))
    return out


def _granted_folds(
    values: Sequence[str],
) -> tuple[set[str], set[tuple[str, ...]]]:
    tokens: set[str] = set()
    phrases: set[tuple[str, ...]] = set()
    for value in values:
        phrase = _phrase_key(value)
        if not phrase:
            continue
        phrases.add(phrase)
        if len(phrase) == 1:
            tokens.add(phrase[0])
    return tokens, phrases


def _label_terms(
    ontology: Ontology | Mapping[str, Any] | None,
    onto: Mapping[str, Any],
) -> list[str]:
    terms: list[str] = []
    if isinstance(ontology, Ontology):
        terms.extend(ontology.objects)
        terms.extend(ontology.measures)
    elif isinstance(ontology, Mapping):
        for key in ("objects", "measures"):
            block = ontology.get(key)
            if isinstance(block, Mapping):
                terms.extend(str(name) for name in block)
    for item in onto.get("measures") or []:
        if isinstance(item, Mapping) and item.get("name"):
            terms.append(str(item["name"]))
            for alias in item.get("aliases") or ():
                terms.append(str(alias))
    return terms


def _column_is_person(table: str, column: str) -> bool:
    """True only when the column classifier says the column holds names.

    Metadata only. A cell's shape is not a vote. None or an error is
    unsure: the value stays typed and is not a hint.
    """
    try:
        return classify_column(column, (), table=table) == "name"
    except Exception:  # noqa: BLE001 -- unsure: do not mask, do not hint
        return False


def _note_unsure_column(table: str, column: str) -> None:
    """One record for an unsure column, once per schema build.

    ``DMS_CLOOP_B`` on files a ticket through ``build_abstain``. That
    path still applies the flag check, so off writes no ticket. Off
    writes one ``column_class_unsure`` line instead. Both carry the
    table, the column, and the classifier state. The column key is the
    ticket group only. It is not stored as question text. No cell, no
    SQL, and no ask question is passed in.
    """
    key = f"{table}.{column}"
    from cortex_client.compute import cloop_b_enabled

    if cloop_b_enabled():
        try:
            from dms_executor.abstain import build_abstain

            build_abstain(
                reason="column_class_unsure",
                question=key,
                sql=None,
                retries=0,
                stage="schema_build",
                ask_id=key,
                demote={},
            )
        except Exception:  # noqa: BLE001 -- a ticket miss must not sink the build
            _LOG.warning("column_class_unsure ticket was not written")
        return
    _COLUMN_CLASS_LOG.warning(
        "column_class_unsure %s",
        json.dumps(
            {"column": column, "state": "unsure", "table": table},
            sort_keys=True,
        ),
    )


def _name_evidence(
    prepared: Sequence[Mapping[str, Any]],
    index: Mapping[str, Sequence[str]],
    ontology: Ontology | Mapping[str, Any] | None,
    onto: Mapping[str, Any],
) -> dict[str, list[str]]:
    """Person columns are masked. Cleared columns may hint. Unsure does neither."""
    roles: dict[str, str] = {}
    terms: list[str] = []
    seen_tables: set[str] = set()
    seen_unsure: set[str] = set()
    for item in prepared:
        table = str(item["table"])
        name = str(item["name"])
        if table not in seen_tables:
            seen_tables.add(table)
            terms.append(table)
        terms.append(name)
        key = f"{table}.{name}"
        if item.get("cleared"):
            roles[key] = "exempt"
        elif _column_is_person(table, name):
            roles[key] = "person"
        else:
            roles[key] = "unsure"
            if key not in seen_unsure:
                seen_unsure.add(key)
                _note_unsure_column(table, name)
    terms.extend(_label_terms(ontology, onto))
    names: list[str] = []
    exempt: list[str] = []
    for key, values in index.items():
        role = roles.get(key, "unsure")
        if role == "unsure":
            continue
        target = names if role == "person" else exempt
        target.extend(str(value) for value in values)
    return {
        "name_values": names,
        "exempt_values": exempt,
        "schema_terms": terms,
    }


def _fallback_prompt(dialect: str) -> str:
    if dialect:
        return f"DIALECT: {dialect}\nSCHEMA"
    return "SCHEMA"


def _bare_column(col: ColumnFact) -> ColumnFact:
    """Name, type, and keys. Descriptions and samples are gone."""
    return replace(col, description="", samples=(), distinct=None, reason="")


def _key_columns(columns: Sequence[ColumnFact]) -> list[ColumnFact]:
    """Key columns of the top tables. A table with no key keeps its best column."""
    by_table: dict[str, list[ColumnFact]] = {}
    for col in columns:
        by_table.setdefault(col.table, []).append(col)
    ranked = sorted(
        by_table,
        key=lambda name: (-max(item.score for item in by_table[name]), name),
    )
    out: list[ColumnFact] = []
    for name in ranked[:_FLOOR_TABLES]:
        cols = by_table[name]
        keys = [item for item in cols if item.primary_key or item.foreign_key]
        if not keys:
            keys = [max(cols, key=lambda item: (item.score, item.name))]
        out.extend(_bare_column(item) for item in keys)
    return out


def _pack_prompt(
    dialect: str,
    chosen: Sequence[ColumnFact],
    facts: Sequence[ColumnFact],
    joins: Sequence[JoinFact],
    hints: Sequence[HintFact],
    measures: Sequence[MeasureFact],
    table_notes: Mapping[str, str],
    max_tokens: int,
) -> tuple[
    str,
    list[ColumnFact],
    list[JoinFact],
    list[HintFact],
    list[MeasureFact],
    dict[str, str],
]:
    """Full schema, then names only, then key columns.

    A budget smaller than the key-column floor still sends those columns.
    A catalog with no column still sends its measures when they fit.
    The header-only SCHEMA is only when there is nothing left to send.
    """
    columns = list(chosen) if chosen else _key_columns(facts)

    def _emit(
        cols: Sequence[ColumnFact],
        use_notes: Mapping[str, str],
        use_hints: Sequence[HintFact],
        use_measures: Sequence[MeasureFact],
    ) -> tuple[str, list[JoinFact]]:
        kept = _joins_for(cols, joins)
        text = _render(dialect, cols, kept, use_hints, use_measures, use_notes)
        return text, kept

    if columns:
        prompt, kept_joins = _emit(columns, table_notes, hints, measures)
        if estimate_tokens(prompt) <= max_tokens:
            return prompt, columns, kept_joins, list(hints), list(measures), dict(table_notes)
        prompt, kept_joins = _emit(columns, {}, hints, measures)
        if estimate_tokens(prompt) <= max_tokens:
            return prompt, columns, kept_joins, list(hints), list(measures), {}
        bare = [_bare_column(col) for col in columns]
        prompt, kept_joins = _emit(bare, {}, [], [])
        if estimate_tokens(prompt) <= max_tokens:
            return prompt, bare, kept_joins, [], [], {}
        keys = _key_columns(bare or list(facts))
        if keys:
            prompt, kept_joins = _emit(keys, {}, [], [])
            return prompt, keys, kept_joins, [], [], {}
    if measures or hints:
        prompt, kept_joins = _emit([], {}, hints, measures)
        if estimate_tokens(prompt) <= max_tokens:
            return prompt, [], kept_joins, list(hints), list(measures), {}
    return _fallback_prompt(dialect), [], [], [], [], {}


def _has_row_filter(value: Any) -> bool:
    """True when a row filter is set on a table or a column. An absent key is not one."""
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict)):
        return len(value) > 0
    return True


def _attach_value_match(
    prompt: str,
    envelope: str,
    *,
    asked: str,
    prepared: Sequence[Mapping[str, Any]],
    index: Mapping[str, Sequence[str]],
    embedder: Any,
) -> tuple[
    str,
    str,
    str,
    tuple[tuple[str, str, str, str], ...],
    tuple[str, ...],
    tuple[tuple[str, tuple[str, ...]], ...],
]:
    """Append the candidate block when ``DMS_VALUE_MATCH`` is on. Off returns the same strings."""
    from dms_executor.value_match import (
        ColumnInput,
        match_prompt,
        publish_match,
        value_match_enabled,
    )

    none_readings: tuple[tuple[str, str, str, str], ...] = ()
    blank: tuple[tuple[str, tuple[str, ...]], ...] = ()
    if not value_match_enabled():
        publish_match(None, ())
        return prompt, envelope, "", none_readings, (), blank
    try:
        columns = [
            ColumnInput(
                table=str(item["table"]),
                column=str(item["name"]),
                values=tuple(index.get(f"{item['table']}.{item['name']}", ())),
                tagged=bool(item.get("tagged")),
                description=str(item.get("description") or ""),
                masked=bool(item.get("masked")),
                row_filtered=bool(item.get("row_filtered")),
            )
            for item in prepared
        ]
        result = match_prompt(columns, asked, embedder=embedder)
    except Exception:  # noqa: BLE001 -- doubt: no candidates, the ask continues
        publish_match(None, ())
        return prompt, envelope, "", none_readings, (), blank
    granted = tuple(sorted((key, tuple(vals)) for key, vals in result.granted.items()))
    publish_match(result.granted, result.readings)
    if not result.block:
        return prompt, envelope, result.stamp, result.readings, result.columns, granted
    return (
        f"{prompt}\n{result.block}",
        f"{envelope}\n{result.block}",
        result.stamp,
        result.readings,
        result.columns,
        granted,
    )


def build_schema_context(
    question: str,
    schema: Mapping[str, Any],
    *,
    ontology: Ontology | Mapping[str, Any] | None = None,
    grantable: set[str] | None = None,
    space_id: str | None = None,
    max_tokens: int | None = None,
    entity_spans: Any = None,
    embedder: Any = None,
) -> SchemaContext:
    """Rank the connector description and render a prompt inside the budget.

    ``max_tokens`` omitted starts at ``MAX_PROMPT_TOKENS``. When that render
    has no table, or the table descriptions push it over, the budget becomes
    :func:`schema_token_budget` (OpenVault context, otherwise the size that
    keeps descriptions) and the ranker runs again. A caller that passes
    ``max_tokens`` is honored. Either way a catalog that has tables is not
    sent as a header-only SCHEMA: descriptions drop, then key columns stay.

    ``entity_spans`` is not read. Hints come from the value index only, so a
    stub that returns a span cannot create one.
    """
    del entity_spans
    caller_set = max_tokens is not None
    if max_tokens is None:
        max_tokens = MAX_PROMPT_TOKENS
    described = schema if isinstance(schema, Mapping) else {}
    dialect = _dialect(described.get("dialect"))
    question_vec = _trigrams(question or "")
    datasets = [
        item
        for item in _dataset_items(described)
        if _text(item.get("name")) and _granted(
            _text(item.get("name")), grantable, dialect=dialect
        ) is None
    ]
    names = {_text(item.get("name")) for item in datasets}
    declared = _declared_columns(datasets)
    onto = ontology_payload(ontology)
    object_tables: dict[str, str] = {}
    if isinstance(ontology, Ontology):
        for obj in ontology.objects.values():
            table = _physical_name(obj.relation)
            if table:
                object_tables[obj.name] = table
    rel_items = [
        item
        for item in _relationship_items(described.get("relationships"))
        if item["from"] in names and item["to"] in names
        and item["from_column"] in declared.get(item["from"], set())
        and item["to_column"] in declared.get(item["to"], set())
    ]
    for item in onto["relationships"]:
        if (
            item["from"] in names
            and item["to"] in names
            and item["from_column"] in declared.get(item["from"], set())
            and item["to_column"] in declared.get(item["to"], set())
        ):
            rel_items.append(item)
    joins = _join_facts(rel_items)
    fk_of: dict[tuple[str, str], str] = {}
    for link in joins:
        fk_of.setdefault((link.left_table, link.left_col), f"{link.right_table}.{link.right_col}")

    tags = _ontology_tags(ontology)
    loaded_values: list[str] = []
    index_rows: list[tuple[str, tuple[str, ...]]] = []
    prepared: list[dict[str, Any]] = []
    for dataset in datasets:
        table = _text(dataset.get("name"))
        table_desc = _text(dataset.get("description"))
        for column in _column_items(dataset):
            name = _text(column.get("name"))
            if not name:
                continue
            family = _type_family(_text(column.get("type")))
            tagged = (table, name) in tags
            capped = _is_capped(column, family)
            values = [] if capped else _index_values(column, family)
            if values:
                loaded_values.extend(values)
                index_rows.append((f"{table}.{name}", tuple(values)))
            samples = [] if capped else _sample_values(column, family, tagged)
            cleared = _column_positively_cleared(table, name, tagged=tagged)
            prepared.append(
                {
                    "table": table,
                    "name": name,
                    "type": _text(column.get("type")),
                    "primary_key": bool(column.get("primary_key")),
                    "description": _text(column.get("description")),
                    "samples": samples,
                    "distinct": _distinct_count(
                        column, [] if capped else (values or samples)
                    ),
                    "table_desc": table_desc,
                    "tagged": tagged,
                    "cleared": cleared,
                    "masked": column.get("masked") is True,
                    "row_filtered": _has_row_filter(dataset.get("row_filter"))
                    or _has_row_filter(column.get("row_filter")),
                    "source_name": (
                        _text(column.get("source_name")) if unicode_ident_enabled() else ""
                    ),
                }
            )
    index, capped = _limit_index(index_rows)
    if capped:
        _LOG.warning("schema_index_cap")
    evidence = _name_evidence(prepared, index, ontology, onto)
    model_text, mask_failed = _model_question(question or "", evidence)
    words = _question_words(model_text)
    spans = [] if mask_failed else _question_spans(model_text)
    granted_tokens, granted_phrases = _granted_folds(evidence["exempt_values"])
    schema_folds = _term_folds(evidence["schema_terms"])
    known = _value_token_pairs(loaded_values)
    mask = _compile_mask(known)
    slots: list[tuple[str, str]] = []
    slot_meta: list[tuple[str, str]] = []
    seen_tables: set[str] = set()
    for item in prepared:
        table = str(item["table"])
        name = str(item["name"])
        key = f"{table}.{name}"
        table_desc = _apply_mask(str(item["table_desc"]), mask)
        if table_desc and table not in seen_tables:
            seen_tables.add(table)
            slots.append((f"{table}.__table__", table_desc))
            slot_meta.append(("table", table))
        description = _apply_mask(str(item["description"]), mask)
        hints = [] if mask_failed else _hint_values(
            spans,
            index.get(key, ()),
            tagged=bool(item["tagged"]),
            table=table,
            column=name,
            description=str(item["description"]),
            words=words,
            granted=granted_tokens,
            schema=schema_folds,
            phrases=granted_phrases,
        )
        item["hints"] = hints
        if description:
            slots.append((key, description))
            slot_meta.append(("column", key))
        for sample in item["samples"]:
            slots.append((key, str(sample)))
            slot_meta.append(("sample", key))
        for value, fuzzy, span_id in hints:
            slots.append((key, value))
            slot_meta.append(("hint", f"{key}|{int(fuzzy)}|{span_id}|{value}"))
    measure_items = [
        item
        for item in (onto.get("measures") or [])
        if _grain_ok(str(item["grain"]), object_tables, names)
    ]
    for item in measure_items:
        description = _apply_mask(_text(item.get("description")), mask)
        if description:
            slots.append((str(item["name"]), description))
            slot_meta.append(("measure", str(item["name"])))

    masked = None if mask_failed else _mask_slots(slots)
    table_desc_out: dict[str, str] = {}
    column_desc_out: dict[str, str] = {}
    sample_groups: dict[str, list[tuple[str, str]]] = {}
    hint_rows: list[tuple[str, str, bool, str, str]] = []
    measure_desc_out: dict[str, str] = {}
    if masked is not None:
        for (kind, ref), got, (_field, raw) in zip(slot_meta, masked, slots, strict=True):
            if kind == "table" and got.strip():
                table_desc_out[ref] = " ".join(got.split())
            elif kind == "column" and got.strip():
                column_desc_out[ref] = " ".join(got.split())
            elif kind == "sample":
                sample_groups.setdefault(ref, []).append((raw, got))
            elif kind == "hint":
                col_key, flag, span_id, value = ref.split("|", 3)
                hint_rows.append((col_key, value, flag == "1", span_id, got))
            elif kind == "measure" and got.strip():
                measure_desc_out[ref] = " ".join(got.split())
    sample_out: dict[str, tuple[str, ...]] = {}
    for ref, pairs in sample_groups.items():
        if any(not _cleared(raw, got) for raw, got in pairs):
            continue
        sample_out[ref] = tuple(got for _raw, got in pairs)
    hint_out: list[HintFact] = []
    for ref, value, fuzzy, span_id, got in hint_rows:
        if not _cleared(value, got):
            continue
        hint_table, hint_column = ref.rsplit(".", 1)
        hint_out.append(HintFact(hint_table, hint_column, value, fuzzy, span_id))

    _remember_index(space_id, index)
    span_of = {
        f"{hint.table}.{hint.column}": hint.span_id
        for hint in hint_out
        if hint.span_id
    }
    facts: list[ColumnFact] = []
    for item in prepared:
        table = str(item["table"])
        name = str(item["name"])
        key = f"{table}.{name}"
        description = column_desc_out.get(key, "") if masked is not None else ""
        kept_samples = sample_out.get(key, ()) if masked is not None else ()
        document_parts = [table, name, str(item["type"]), description, " ".join(kept_samples)]
        if item.get("source_name"):
            document_parts.append(str(item["source_name"]))
        document = " ".join(document_parts)
        score = _cosine(question_vec, _trigrams(document))
        reason = f"score:{score:.2f}"
        if span_of.get(key):
            reason = f"{reason},span:{span_of[key]}"
        facts.append(
            ColumnFact(
                table=table,
                name=name,
                data_type=str(item["type"]),
                primary_key=bool(item["primary_key"]),
                foreign_key=fk_of.get((table, name), ""),
                description=description,
                samples=kept_samples,
                distinct=(
                    item["distinct"] if isinstance(item["distinct"], (int, str)) else None
                ),
                score=score,
                reason=reason,
                source_name=str(item.get("source_name") or ""),
            )
        )
    if masked is None:
        hint_out = []
        measure_desc_out = {}
        table_desc_out = {}
    measures = _measure_facts(
        {"measures": measure_items},
        question_vec,
        measure_desc_out,
    )
    chosen, kept_joins, kept_hints, kept_measures = _select(
        dialect, facts, joins, hint_out, measures, max_tokens
    )
    if not caller_set:
        described_prompt = _render(
            dialect, chosen, kept_joins, kept_hints, kept_measures, table_desc_out
        )
        wider = schema_token_budget()
        if wider > max_tokens and (
            not chosen or estimate_tokens(described_prompt) > max_tokens
        ):
            max_tokens = wider
            chosen, kept_joins, kept_hints, kept_measures = _select(
                dialect, facts, joins, hint_out, measures, max_tokens
            )
    chosen_ids = {(col.table, col.name) for col in chosen}
    chosen = [_fk_if_present(col, chosen_ids) for col in chosen]
    prompt, chosen, kept_joins, kept_hints, kept_measures, sent_notes = _pack_prompt(
        dialect,
        chosen,
        facts,
        joins,
        kept_hints,
        kept_measures,
        table_desc_out,
        max_tokens,
    )
    if kept_hints:
        token_hints = [
            HintFact(hint.table, hint.column, _envelope_hint(i), hint.fuzzy, hint.span_id)
            for i, hint in enumerate(kept_hints, start=1)
        ]
        envelope_prompt = _render(
            dialect,
            chosen,
            kept_joins,
            token_hints,
            kept_measures,
            sent_notes,
        )
    else:
        envelope_prompt = prompt
    if grantable is not None and sqlglot_dialect(dialect or "") is None:
        prompt = f"sql_dialect_unknown\n{prompt}"
        envelope_prompt = f"sql_dialect_unknown\n{envelope_prompt}"
    prompt, envelope_prompt, vm_stamp, vm_readings, vm_columns, vm_granted = (
        _attach_value_match(
            prompt,
            envelope_prompt,
            asked="" if mask_failed else model_text,
            prepared=prepared,
            index=index,
            embedder=embedder,
        )
    )
    return SchemaContext(
        prompt=prompt,
        samples_included=any(col.samples for col in chosen),
        dialect=dialect,
        envelope_prompt=envelope_prompt,
        name_mask=evidence,
        value_match_stamp=vm_stamp,
        value_match_readings=vm_readings,
        value_match_columns=vm_columns,
        value_match_granted=vm_granted,
    )


def _constraint_names(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [part for part in _name_list(value.strip("[]{}").split(",")) if _ident(part)]
    if isinstance(value, Sequence):
        return [part for part in _name_list(value) if _ident(part)]
    return []


def _serving_file(serving: Path, space_id: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in space_id)[:96]
    return Path(str(Path(serving)) + ".schema_index") / f"{safe or 'default'}.json"


def _load_record(serving: Path, space_id: str) -> dict[str, Any] | None:
    path = _serving_file(serving, space_id)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    return raw if isinstance(raw, dict) else None


def _disk_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Status and catalog shape only. Cell values never reach the file."""

    def _strip(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                key: ([] if key in {"values", "samples"} else _strip(val))
                for key, val in node.items()
            }
        if isinstance(node, list):
            return [_strip(item) for item in node]
        return node

    return _strip(dict(payload))


def _save_record(serving: Path, space_id: str, payload: Mapping[str, Any]) -> None:
    path = _serving_file(serving, space_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    # The prompt log stays off disk. This file is status and catalog shape.
    with tmp.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(_disk_payload(payload), sort_keys=True))
    tmp.replace(path)


def _open_serving(serving: Path) -> Any:
    """Serving lease for the catalog read: read-only, shared with live asks.

    Not the ingest lease. That lease waits for every serving cursor to come
    back, so an ask or an index build in flight made the catalog read time
    out and return no table at all.
    """
    from dms_executor.demo_warehouse import connect_serving

    return connect_serving(Path(serving))


def _open_index_read(serving: Path) -> Any:
    """Serving lease for the index build: read-only, shared with live asks.

    Not the ingest lease. The build scans whole columns, and an exclusive
    lease held over those scans made every serving read wait behind it.
    Not a raw ``duckdb.connect`` either: the lake registry would not see it,
    and DuckDB refuses an ingest's read-write open beside it instead of
    letting the ingest wait. Closed between columns, so an ingest waits at
    most ``INDEX_LEASE_HOLD_S`` plus one column.
    """
    from dms_executor.demo_warehouse import connect_serving

    return connect_serving(Path(serving))


@contextlib.contextmanager
def _scan_budget(con: Any, deadline: float) -> Iterator[None]:
    """Interrupt the statement in this block once it outlives its budget.

    The budget is ``INDEX_SCAN_BUDGET_S`` from entry, or ``deadline`` if that
    is sooner. Past it, ``con`` is interrupted every ``_SCAN_CUT_POLL_S``
    until the block exits, so a statement that only starts after the budget
    is spent is cut too. The interrupted statement raises inside the block,
    the readers below catch it, and the column indexes nothing. The watcher
    is joined on exit, so no interrupt lands on a later statement.
    """
    left = max(0.0, min(deadline, time.monotonic() + INDEX_SCAN_BUDGET_S) - time.monotonic())
    done = threading.Event()

    def _watch() -> None:
        if done.wait(left):
            return
        while not done.is_set():
            try:
                con.interrupt()
            except Exception:  # noqa: BLE001 -- best effort; the lease still closes
                return
            done.wait(_SCAN_CUT_POLL_S)

    watcher = threading.Thread(target=_watch, name="schema-index-cut", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        done.set()
        watcher.join()


def _fingerprint(
    columns: Sequence[tuple[str, str, str]], sizes: Mapping[str, int]
) -> str:
    lines = [
        f"{table}\t{column}\t{data_type}\t{int(sizes.get(table, 0))}"
        for table, column, data_type in columns
    ]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:20]


def _quote_relation(name: str) -> str:
    """Quote ``schema.table`` as two identifiers. A bare name stays one.

    ``_ident`` is unchanged. A dotted grant is two identifiers, not one
    identifier that contains a dot, so ``"bronze.orders"`` is never the
    table name.
    """
    parts = name.split(".")
    if len(parts) == 2 and _ident(parts[0]) and _ident(parts[1]):
        return f"{_quote(parts[0])}.{_quote(parts[1])}"
    return _quote(name)


def _bounded_read(
    con: Any, table: str, column: str, limit: int, *, distinct: bool = False
) -> list[str]:
    """At most ``limit`` rows, one string per row read.

    ``distinct=False`` is the first rows in storage order, whitespace folded:
    a sample, nothing more. ``distinct=True`` is the smallest ``limit``
    distinct values exactly as stored, the only read that may stand for a
    column's value set. It is not folded here, so the caller can see two raw
    values that folding would make one (``NORTH`` and ``NORTH ``). A blank
    cell comes back and is not dropped, so ``len`` is the row count the
    engine returned and ``len > cap`` is a sound "wider than the cap" test.
    """
    if limit < 1:
        return []
    cell = f"CAST({_quote(column)} AS VARCHAR)"
    head = "SELECT DISTINCT" if distinct else "SELECT"
    tail = " ORDER BY 1" if distinct else ""
    try:
        rows = con.execute(
            f"{head} {cell} FROM {_quote_relation(table)} "
            f"WHERE {_quote(column)} IS NOT NULL{tail} LIMIT {int(limit)}"
        ).fetchall()
    except Exception:  # noqa: BLE001
        return []
    cells = [str(row[0]) for row in rows if row and row[0] is not None]
    if distinct:
        return cells
    return [" ".join(cell.split()) for cell in cells]


def _count_distinct(con: Any, table: str, column: str) -> int | None:
    """Approximate distinct non-null values in ``column``.

    One row comes back however wide the column is. ``_index_column`` uses it
    only to skip a full hash aggregate. A column that might still fit the
    cap is confirmed by an exact distinct read of at most
    ``INDEX_COLUMN_CAP + 1`` values. None means the count could not be
    taken; the caller then indexes nothing for that column.
    """
    try:
        row = con.execute(
            f"SELECT approx_count_distinct(CAST({_quote(column)} AS VARCHAR)) "
            f"FROM {_quote_relation(table)} WHERE {_quote(column)} IS NOT NULL"
        ).fetchone()
    except Exception:  # noqa: BLE001
        return None
    if not row or row[0] is None:
        return None
    return int(row[0])


def _index_column(
    con: Any, table: str, col: dict[str, Any], rows_left: int, deadline: float
) -> int:
    """Read one column into ``col`` for the index. Returns the row budget left.

    Every statement runs under ``_scan_budget``. A cut statement reads as no
    count or no rows, and the column then indexes nothing.
    """
    name = str(col["name"])
    if _type_family(str(col.get("type") or "")) != "text":
        with _scan_budget(con, deadline):
            got = _bounded_read(con, table, name, min(SAMPLE_ROWS, rows_left))
        col["samples"] = _stored_values(got, table=table, column=name)[:_SAMPLE_LIMIT]
        return rows_left - len(got)
    # A text column's index is its complete raw value set or nothing (rule
    # 12): a prefix check against part of a column cannot tell NORTH from
    # NORTH EAST.
    col["values"] = []
    with _scan_budget(con, deadline):
        total = _count_distinct(con, table, name)
    rows_left -= 1
    if total is None:
        return rows_left
    # Clearly past the cap. The bounded read below is the exact decision
    # for a count this close to the cap, where the approximation can sit
    # on either side of INDEX_COLUMN_CAP.
    if total > _APPROX_CLEAR:
        col["capped"] = True
        col["distinct"] = f">={INDEX_COLUMN_CAP}"
        return rows_left
    if total > rows_left and total > INDEX_COLUMN_CAP:
        col["capped"] = True
        col["distinct"] = f">={INDEX_COLUMN_CAP}"
        return rows_left
    if total > rows_left:
        return rows_left  # the row budget cannot hold the whole set
    with _scan_budget(con, deadline):
        raw = _bounded_read(con, table, name, INDEX_COLUMN_CAP + 1, distinct=True)
    if len(raw) > INDEX_COLUMN_CAP:
        col["capped"] = True
        col["distinct"] = f">={INDEX_COLUMN_CAP}"
        return rows_left
    if len(raw) > rows_left:
        return rows_left
    # A successful read shorter than the cap is the whole set: the limit
    # was one past the cap. An interrupted read comes back empty.
    if not raw and total > 0:
        return rows_left
    rows_left -= len(raw)
    folded = [" ".join(value.split()) for value in raw]
    if len(set(folded)) != len(raw):
        # Two stored values are one after whitespace folding ('NORTH' and
        # 'NORTH '). A hint on the folded value filters one of them and
        # misses the other, so the column sends no hint at all.
        return rows_left
    stored = _stored_values(folded, table=table, column=name)
    raw_kept = sum(1 for value in stored if not is_mask_token(value))
    if raw_kept < sum(1 for value in folded if value):
        # The PII pass dropped or tokenised a value, so the stored set is no
        # longer the column. No hint at all.
        return rows_left
    col["values"] = stored
    return rows_left


def _stored_values(values: Sequence[str], *, table: str, column: str) -> list[str]:
    """Keep a cell in memory only when the mask clears it. Tokens stay; raw names do not."""
    listed = [value for value in values if value]
    if not listed:
        return []
    try:
        if classify_column(column, listed, table=table) is not None:
            return []
    except Exception:  # noqa: BLE001 -- doubt: store nothing from this column
        return []
    masked = _mask_slots([(f"v{i}", value) for i, value in enumerate(listed)])
    if masked is None:
        return []
    out: list[str] = []
    for raw, got in zip(listed, masked, strict=True):
        text = " ".join(got.split())
        if not text:
            continue
        if is_mask_token(text):
            out.append(text)
            continue
        if _cleared(raw, got) and not _mask_would_flag(raw, variants=True):
            out.append(text)
    return out


_MAIN_SCHEMA = "main"
# Writer lineage on a non-main table. Not a column the file declared.
_LINEAGE_COLUMNS = frozenset({"_src", "_ingest_id"})


def _ascii_key(name: str) -> str:
    return "".join(ch.lower() if "A" <= ch <= "Z" else ch for ch in name)


def _grant_labels(grantable: set[str] | None) -> dict[str, dict[str, str]] | None:
    """Schema key to table key to the name the grant uses.

    None means this caller is not filtering: read ``main`` only, bare names,
    the same fingerprint as before. A bare identifier is ``main``. A grant
    ``schema.table`` names that schema. No schema list is written here.
    """
    if grantable is None:
        return None
    out: dict[str, dict[str, str]] = {}
    for raw in sorted(str(item).strip() for item in grantable):
        if not raw:
            continue
        if _ident(raw):
            schema, table, label = _MAIN_SCHEMA, raw, raw
        else:
            parts = raw.split(".")
            if len(parts) != 2 or not (_ident(parts[0]) and _ident(parts[1])):
                continue
            schema, table = parts
            label = table if _ascii_key(schema) == _MAIN_SCHEMA else raw
        out.setdefault(_ascii_key(schema), {}).setdefault(_ascii_key(table), label)
    return out


def _catalog_label(
    schema: str, table: str, labels: dict[str, dict[str, str]] | None
) -> str | None:
    """Bare stored name for ``main``. The grant text for every other schema.

    A row is judged only against the grants of its own schema, so
    ``bronze.orders`` does not list ``main.orders``.
    """
    schema_key = _ascii_key(schema)
    table_key = _ascii_key(table)
    if labels is None:
        if schema_key != _MAIN_SCHEMA:
            return None
        return table
    bucket = labels.get(schema_key)
    if not bucket or table_key not in bucket:
        return None
    if schema_key == _MAIN_SCHEMA:
        return table
    return bucket[table_key]


def join_key_facts(
    serving: Path | None,
    grantable: set[str] | None,
    sql: str,
    dialect: str | None = None,
) -> list[dict[str, str]]:
    """Column pairs for one granted join. Catalog types and keys, plus the SQL.

    A foreign key the engine reports is listed first. An equality in the
    SQL ON or USING clause is listed too, unless it is the same pair, and
    it carries the catalog type and primary or foreign key when one is
    reported. A shared primary-key name is used only when neither of those
    exists. Question text is not read.
    """
    import sqlglot
    from sqlglot import exp

    from dms_executor.demo_warehouse import SERVING_DIALECT

    _fp, body = read_catalog(serving, grantable, dialect)
    columns: dict[tuple[str, str], dict[str, Any]] = {}
    labels: set[str] = set()
    for dataset in body.get("datasets") or []:
        if not isinstance(dataset, dict):
            continue
        table_name = str(dataset.get("name") or "")
        if not table_name:
            continue
        labels.add(table_name)
        for column in dataset.get("columns") or []:
            if not isinstance(column, dict):
                continue
            name = str(column.get("name") or "")
            if name:
                columns[(table_name, name.casefold())] = column
    if not labels:
        return []
    read = dialect or SERVING_DIALECT
    try:
        trees = [tree for tree in sqlglot.parse(sql or "", read=read) if tree is not None]
    except Exception:  # noqa: BLE001 - an unparsed statement has no key to show
        return []
    if len(trees) != 1:
        return []
    root = trees[0]
    alias: dict[str, str] = {}
    order: list[str] = []
    for source in root.find_all(exp.Table):
        name = str(source.name or "")
        if not name:
            continue
        db = source.args.get("db")
        schema = str(getattr(db, "name", "") or "") if db is not None else ""
        label = name if not schema or schema.casefold() == _MAIN_SCHEMA else f"{schema}.{name}"
        if label not in labels:
            continue
        if label not in order:
            order.append(label)
        alias[name.casefold()] = label
        alias[label.casefold()] = label
        if source.alias:
            alias[str(source.alias).casefold()] = label
    sql_pairs: list[tuple[str, str, str, str]] = []
    # Walk joins in source order. USING pairs the new table with the previous one.
    previous: str | None = order[0] if order else None
    for join in root.find_all(exp.Join):
        joined = join.this if isinstance(join.this, exp.Table) else None
        right = None
        if joined is not None:
            right = alias.get(str(joined.name or "").casefold())
            if right is None and joined.alias:
                right = alias.get(str(joined.alias).casefold())
        if right is None and joined is not None:
            db = joined.args.get("db")
            schema = str(getattr(db, "name", "") or "") if db is not None else ""
            raw = str(joined.name or "")
            if not schema or schema.casefold() == _MAIN_SCHEMA:
                candidate = raw
            else:
                candidate = f"{schema}.{raw}"
            right = candidate if candidate in labels else None
        using = join.args.get("using")
        if previous and right and previous != right and isinstance(using, list):
            for ident in using:
                column = str(getattr(ident, "name", "") or "")
                if column:
                    sql_pairs.append((previous, column, right, column))
        on = join.args.get("on")
        if on is not None:
            for eq in on.find_all(exp.EQ):
                left_col = eq.this
                right_col = eq.expression
                if not isinstance(left_col, exp.Column) or not isinstance(right_col, exp.Column):
                    continue
                left_label = alias.get(str(left_col.table or "").casefold())
                right_label = alias.get(str(right_col.table or "").casefold())
                left_name = str(left_col.name or "")
                right_name = str(right_col.name or "")
                if (
                    left_label
                    and right_label
                    and left_name
                    and right_name
                    and left_label != right_label
                ):
                    sql_pairs.append((left_label, left_name, right_label, right_name))
        if right:
            previous = right
    fk_pairs = _catalog_foreign_keys(serving, grantable, set(order))
    tagged: list[tuple[str, tuple[str, str, str, str]]] = [
        ("foreign_key", pair) for pair in fk_pairs
    ]
    tagged.extend(("sql", pair) for pair in sql_pairs)
    if not tagged and len(order) >= 2:
        left, right = order[0], order[1]
        shared = [
            name
            for (table, name), column in columns.items()
            if table == left and bool(column.get("primary_key")) and (right, name) in columns
        ]
        shared += [
            name
            for (table, name), column in columns.items()
            if table == right
            and bool(column.get("primary_key"))
            and (left, name) in columns
            and name not in shared
        ]
        tagged = [("primary_key", (left, name, right, name)) for name in shared]
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for reported, (left_table, left_column, right_table, right_column) in tagged:
        mark = (
            left_table.casefold(),
            left_column.casefold(),
            right_table.casefold(),
            right_column.casefold(),
        )
        flipped = (mark[2], mark[3], mark[0], mark[1])
        if mark in seen or flipped in seen:
            continue
        seen.add(mark)
        out.append(
            {
                "left_table": left_table,
                "left_column": left_column,
                "left_type": _column_type(columns, left_table, left_column),
                "left_key": _column_key(columns, left_table, left_column, fk_pairs),
                "right_table": right_table,
                "right_column": right_column,
                "right_type": _column_type(columns, right_table, right_column),
                "right_key": _column_key(columns, right_table, right_column, fk_pairs),
                "reported": reported,
            }
        )
    return out


def _column_type(
    columns: dict[tuple[str, str], dict[str, Any]], table: str, name: str
) -> str:
    column = columns.get((table, name.casefold()))
    if not column:
        return ""
    return str(column.get("type") or "")


def _column_key(
    columns: dict[tuple[str, str], dict[str, Any]],
    table: str,
    name: str,
    fk_pairs: list[tuple[str, str, str, str]],
) -> str:
    column = columns.get((table, name.casefold()))
    if column and column.get("primary_key"):
        return "primary_key"
    folded = name.casefold()
    for left_table, left_column, right_table, right_column in fk_pairs:
        if (
            left_table == table and left_column.casefold() == folded
        ) or (
            right_table == table and right_column.casefold() == folded
        ):
            return "foreign_key"
    return ""


def _catalog_foreign_keys(
    serving: Path | None,
    grantable: set[str] | None,
    tables: set[str],
) -> list[tuple[str, str, str, str]]:
    """Engine-reported foreign keys whose two tables are both in ``tables``."""
    if serving is None or not Path(serving).is_file() or not tables:
        return []
    labels = _grant_labels(grantable)
    try:
        con = _open_serving(Path(serving))
    except Exception:  # noqa: BLE001 - no catalog key is not a serve
        return []
    try:
        rows = con.execute(
            "SELECT schema_name, table_name, constraint_column_names, "
            "referenced_table, referenced_column_names "
            "FROM duckdb_constraints() WHERE constraint_type = 'FOREIGN KEY'"
        ).fetchall()
    except Exception:  # noqa: BLE001
        return []
    finally:
        con.close()
    found: list[tuple[str, str, str, str]] = []
    for schema_name, table_name, columns, referenced, referenced_columns in rows:
        child = _catalog_label(str(schema_name), str(table_name), labels)
        parent_name = str(referenced or "")
        parent = None
        if labels is None:
            parent = parent_name if parent_name in tables else None
        else:
            for schema_key, bucket in labels.items():
                label = bucket.get(_ascii_key(parent_name))
                if label and (schema_key == _ascii_key(str(schema_name)) or parent is None):
                    parent = label
                    if schema_key == _ascii_key(str(schema_name)):
                        break
        if child is None or parent is None or child not in tables or parent not in tables:
            continue
        child_cols = _constraint_names(columns)
        parent_cols = _constraint_names(referenced_columns)
        for left, right in zip(child_cols, parent_cols, strict=False):
            found.append((child, left, parent, right))
    return found


def read_catalog(
    serving: Path | None,
    grantable: set[str] | None,
    dialect: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Names, types, keys, and row-count estimates. No table-body reads."""
    named = _dialect(dialect)
    body: dict[str, Any] = {"datasets": [], "relationships": []}
    if named:
        body["dialect"] = named
    if serving is None or not Path(serving).is_file():
        return "", body
    labels = _grant_labels(grantable)
    schemas = [_MAIN_SCHEMA] if labels is None else sorted(labels)
    if not schemas:
        return "", body
    try:
        con = _open_serving(Path(serving))
    except Exception:  # noqa: BLE001
        return "", body
    try:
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
                if label is None:
                    continue
                sizes[label] = int(estimate or 0)
        except Exception:  # noqa: BLE001
            sizes = {}
        keys: dict[str, set[str]] = {}
        try:
            constraints = con.execute(
                "SELECT schema_name, table_name, constraint_type, constraint_column_names "
                "FROM duckdb_constraints() "
                f"WHERE schema_name IN ({marks})",
                schemas,
            ).fetchall()
        except Exception:  # noqa: BLE001
            constraints = []
        for schema_name, table_name, kind, cols in constraints:
            if _text(kind).upper() != "PRIMARY KEY":
                continue
            label = _catalog_label(str(schema_name), str(table_name), labels)
            if label is None:
                continue
            keys.setdefault(label, set()).update(_constraint_names(cols))
        grouped: dict[str, list[dict[str, Any]]] = {}
        fp_rows: list[tuple[str, str, str]] = []
        source_index = column_source_maps(con) if unicode_ident_enabled() else {}
        for schema_name, table_name, column_name, data_type in rows:
            schema = str(schema_name)
            table = str(table_name)
            column_name_text = str(column_name)
            if not _ident(schema) or not _ident(table) or not _ident(column_name_text):
                continue
            if _ascii_key(schema) != _MAIN_SCHEMA and column_name_text in _LINEAGE_COLUMNS:
                continue
            label = _catalog_label(schema, table, labels)
            if label is None:
                continue
            data = str(data_type or "")
            fp_rows.append((label, column_name_text, data))
            entry: dict[str, Any] = {
                "name": column_name_text,
                "type": data,
                "description": "",
                "primary_key": column_name_text in keys.get(label, set()),
                "distinct": None,
                "values": [],
                "samples": [],
            }
            src = (source_index.get(table) or {}).get(column_name_text)
            if src:
                entry["source_name"] = src
            grouped.setdefault(label, []).append(entry)
        body["datasets"] = [
            {"name": table, "description": "", "columns": cols}
            for table, cols in sorted(grouped.items())
        ]
        if not fp_rows:
            return "", body
        return _fingerprint(fp_rows, sizes), body
    except Exception:  # noqa: BLE001
        return "", body
    finally:
        con.close()


def schema_from_serving(
    serving: Path | None,
    grantable: set[str] | None,
    *,
    dialect: str | None = None,
) -> dict[str, Any]:
    """Catalog description only. Value samples are not read here."""
    _fp, body = read_catalog(serving, grantable, dialect)
    return body


def schema_from_landed(path: Path, qualified: str) -> dict[str, Any]:
    """Schema dict for one landed table, including ``source_name`` when the flag is on."""
    from dms_executor.demo_warehouse import SERVING_DIALECT, connect_serving

    schema, _, table = qualified.partition(".")
    if not table:
        schema, table = "bronze", qualified
    body: dict[str, Any] = {
        "dialect": SERVING_DIALECT,
        "datasets": [{"name": table, "description": "", "columns": []}],
    }
    if not Path(path).is_file():
        return body

    try:
        con = connect_serving(Path(path))
    except Exception:  # noqa: BLE001
        return body
    try:
        rows = con.execute(
            """
            SELECT column_name, data_type FROM information_schema.columns
            WHERE table_schema = ? AND table_name = ?
            ORDER BY ordinal_position
            """,
            [schema, table],
        ).fetchall()
        sources = (column_source_maps(con).get(table) or {}) if unicode_ident_enabled() else {}
    except Exception:  # noqa: BLE001
        return body
    finally:
        con.close()
    columns: list[dict[str, Any]] = []
    for column_name, data_type in rows:
        name = str(column_name)
        if name in {"_src", "_ingest_id"}:
            continue
        item: dict[str, Any] = {"name": name, "type": str(data_type or "")}
        src = sources.get(name)
        if src:
            item["source_name"] = src
        columns.append(item)
    body["datasets"][0]["columns"] = columns
    return body


def build_space_index(
    serving: Path | None,
    space_id: str | None,
    grantable: set[str] | None = None,
    dialect: str | None = None,
) -> str:
    """Build one Space index off the ask path. Returns a stamp, or ``""``.

    Column reads run on a serving (read-only) lease, so live asks read beside
    the build instead of queueing behind it. Each statement is cut at
    ``INDEX_SCAN_BUDGET_S`` and the lease is handed back between columns
    once held ``INDEX_LEASE_HOLD_S``, so an ingest is not held for the build.
    """
    if not space_id or serving is None or not Path(serving).is_file():
        return "index_failed:ValueError"
    fingerprint, plain = read_catalog(serving, grantable, dialect)
    if not fingerprint:
        _forget_index(space_id)
        _save_record(
            Path(serving),
            space_id,
            {
                "status": "failed",
                "fingerprint": "",
                "error": "OSError",
                "schema": plain,
            },
        )
        return "index_failed:OSError"
    _save_record(
        Path(serving),
        space_id,
        {
            "status": "building",
            "fingerprint": fingerprint,
            "error": "",
            "schema": {},
        },
    )
    rows_left = INDEX_ROW_BUDGET
    deadline = time.monotonic() + INDEX_BUILD_BUDGET_S
    work = [
        (str(dataset["name"]), col)
        for dataset in plain["datasets"]
        for col in dataset["columns"]
    ]
    con: Any = None
    release_at = 0.0
    reached = 0
    try:
        try:
            for table, col in work:
                if _STOP.is_set() or time.monotonic() >= deadline or rows_left < 1:
                    break
                reached += 1
                if con is not None and time.monotonic() >= release_at:
                    # Hand the lease back so a waiting ingest goes in now.
                    con.close()
                    con = None
                if con is None:
                    con = _open_index_read(Path(serving))
                    release_at = time.monotonic() + INDEX_LEASE_HOLD_S
                rows_left = _index_column(con, table, col, rows_left, deadline)
        finally:
            if con is not None:
                con.close()
    except Exception as exc:  # noqa: BLE001
        name = type(exc).__name__
        _forget_index(space_id)
        _save_record(
            Path(serving),
            space_id,
            {
                "status": "failed",
                "fingerprint": fingerprint,
                "error": name,
                "schema": {},
            },
        )
        _LOG.warning("schema_index_failed %s", name)
        return f"index_failed:{name}"
    if _STOP.is_set():
        return ""
    values: dict[str, tuple[str, ...]] = {}
    samples: dict[str, tuple[str, ...]] = {}
    capped_keys: set[str] = set()
    for dataset in plain["datasets"]:
        table = str(dataset["name"])
        for col in dataset["columns"]:
            key = f"{table}.{col['name']}"
            if col.get("capped") is True:
                capped_keys.add(key)
            if col.get("values"):
                values[key] = tuple(col["values"])
            if col.get("samples"):
                samples[key] = tuple(col["samples"])
    # SILENT-CAPS-01: the time or row budget can stop the build before every
    # column is read. "ready" then still holds, but it is not complete, and
    # the ask says which columns were never read.
    coverage: dict[str, Any] = {}
    if reached < len(work):
        unread = work[reached:]
        coverage = {
            "read": reached,
            "total": len(work),
            "skipped": len(unread),
            "first_skipped": [
                f"{table}.{col['name']}" for table, col in unread[:INDEX_SKIPPED_SHOWN]
            ],
        }
    _save_record(
        Path(serving),
        space_id,
        {
            "status": "ready",
            "fingerprint": fingerprint,
            "error": "",
            "schema": plain,
            "coverage": coverage,
        },
    )
    _remember_built(
        space_id,
        fingerprint,
        values,
        samples,
        capped_keys,
        granted=grantable is not None,
        coverage=coverage,
    )
    return _coverage_stamp(coverage) if coverage else ""


_BUILD_LOCK = threading.Lock()
_BUILDING: set[str] = set()


def stop_index_builds(timeout: float = 5.0) -> None:
    """Stop background index builds and wait until their DuckDB calls finish."""
    _STOP.set()
    with _WORKER_LOCK:
        workers = list(_WORKERS)
    for worker in workers:
        if worker.ident is None and not worker.is_alive():
            continue
        worker.join(timeout)
    with _WORKER_LOCK:
        alive = [worker for worker in _WORKERS if worker.is_alive()]
        if not alive:
            _WORKERS.clear()
            _STOP.clear()


def schedule_index_build(
    serving: Path,
    space_id: str,
    grantable: set[str] | None,
    dialect: str | None,
    fingerprint: str,
) -> None:
    """Start a background build. Returns immediately. Not a daemon thread."""
    if _STOP.is_set():
        return
    key = f"{space_id}\n{fingerprint}"
    with _BUILD_LOCK:
        if key in _BUILDING:
            return
        _BUILDING.add(key)
    _save_record(
        Path(serving),
        space_id,
        {
            "status": "building",
            "fingerprint": fingerprint,
            "error": "",
            "schema": {},
        },
    )

    def _job() -> None:
        try:
            if not _STOP.is_set():
                build_space_index(serving, space_id, grantable, dialect)
        finally:
            with _BUILD_LOCK:
                _BUILDING.discard(key)

    worker = threading.Thread(target=_job, name="schema-index", daemon=False)
    with _WORKER_LOCK:
        _WORKERS.append(worker)
    worker.start()


atexit.register(stop_index_builds)


def note_serving_source(
    serving: Path | None,
    space_id: str | None,
    grantable: set[str] | None = None,
) -> None:
    """Schedule an index build when a source connects or its catalog changes."""
    if not schema_context_enabled():
        return
    if not space_id or serving is None or not Path(serving).is_file():
        return
    try:
        fingerprint, _plain = read_catalog(serving, grantable, None)
        if not fingerprint:
            return
        rec = _load_record(Path(serving), space_id)
        if (
            rec
            and rec.get("status") == "ready"
            and rec.get("fingerprint") == fingerprint
            and _space_fingerprint(space_id) == fingerprint
        ):
            return
        schedule_index_build(Path(serving), space_id, grantable, None, fingerprint)
    except Exception:  # noqa: BLE001
        return


def _overlay_index(
    schema: Mapping[str, Any],
    values: Mapping[str, Sequence[str]],
    samples: Mapping[str, Sequence[str]],
    capped: Collection[str] = (),
) -> dict[str, Any]:
    """Catalog shape plus the in-memory cells. The file's cells are not read."""
    out = dict(schema)
    datasets: list[dict[str, Any]] = []
    for dataset in schema.get("datasets") or []:
        if not isinstance(dataset, dict):
            continue
        table = _text(dataset.get("name"))
        columns: list[dict[str, Any]] = []
        for col in dataset.get("columns") or []:
            if not isinstance(col, dict):
                continue
            copied = dict(col)
            key = f"{table}.{_text(copied.get('name'))}"
            if _type_family(_text(copied.get("type"))) == "text":
                if key in capped:
                    copied["capped"] = True
                    copied["values"] = []
                elif key in values:
                    copied["values"] = list(values[key])
            elif key in samples:
                copied["samples"] = list(samples[key])
            columns.append(copied)
        item = dict(dataset)
        item["columns"] = columns
        datasets.append(item)
    out["datasets"] = datasets
    return out


def lookup_schema(
    serving: Path | None,
    grantable: set[str] | None,
    dialect: str | None,
    space_id: str | None,
) -> tuple[dict[str, Any], str]:
    """Ask path. Catalog read plus a stored-index lookup. Never samples values."""
    fingerprint, plain = read_catalog(serving, grantable, dialect)
    if serving is None or not Path(serving).is_file() or not space_id:
        return plain, "index_pending"
    if not fingerprint:
        return plain, "index_failed:OSError"
    if _space_fingerprint(space_id) == fingerprint:
        schema = _overlay_index(
            plain,
            cached_value_index(space_id),
            _space_samples(space_id),
            _space_capped(space_id),
        )
        if dialect and not _text(schema.get("dialect")):
            schema["dialect"] = _dialect(dialect)
        coverage = index_coverage(space_id)
        return schema, _coverage_stamp(coverage) if coverage else ""
    rec = _load_record(Path(serving), space_id)
    status = str((rec or {}).get("status") or "")
    same = (rec or {}).get("fingerprint") == fingerprint
    if status == "failed" and same:
        err = str((rec or {}).get("error") or "Error")
        return plain, f"index_failed:{err}"
    schedule_index_build(Path(serving), space_id, grantable, dialect, fingerprint)
    return plain, "index_pending"


def prepare_generate_context(
    ctx: dict[str, Any],
    *,
    question: str,
    schema: Mapping[str, Any] | None = None,
    serving: Path | None = None,
    grantable: set[str] | None = None,
    ontology: Ontology | Mapping[str, Any] | None = None,
    dialect: str | None = None,
    space_id: str | None = None,
    max_tokens: int | None = None,
    embedder: Any = None,
) -> dict[str, Any]:
    """Attach the prompt when the flag is on. Do nothing when it is off.

    A caller-supplied ``schema`` is rendered as given. A serving file is a
    lookup: the stored index when it is ready, otherwise catalog names and
    types plus ``index_pending`` or ``index_failed:<class>``. The ask does
    not build the index and does not wait for it.
    """
    if not schema_context_enabled():
        return ctx
    stamp = ""
    try:
        described = schema
        if described is None:
            described, stamp = lookup_schema(serving, grantable, dialect, space_id)
        elif dialect and isinstance(described, Mapping) and not _text(described.get("dialect")):
            described = dict(described)
            described["dialect"] = dialect
        built = build_schema_context(
            question,
            described if isinstance(described, Mapping) else {},
            ontology=ontology,
            grantable=grantable,
            space_id=space_id,
            max_tokens=max_tokens,
            embedder=embedder,
        )
    except Exception:  # noqa: BLE001 -- schema context must not sink the ask
        return ctx
    if schema_context_is_empty(built.prompt):
        # No granted table made it in. A header-only prompt is a Cortex
        # abstain (schema_context_empty) with no model call. Send none.
        return ctx
    out = dict(ctx)
    out[SCHEMA_CONTEXT_FIELD] = built.prompt
    out[SCHEMA_CONTEXT_ENVELOPE_KEY] = built.envelope_prompt
    if built.name_mask is not None:
        out[NAME_MASK_KEY] = built.name_mask
    if built.value_match_stamp:
        stamp = (
            f"{stamp},{built.value_match_stamp}" if stamp else built.value_match_stamp
        )
    if stamp:
        out[SCHEMA_INDEX_STAMP_KEY] = stamp
    if stamp.startswith("index_partial:") and space_id:
        coverage = index_coverage(space_id)
        if coverage:
            out[SCHEMA_INDEX_SKIPPED_KEY] = coverage
    return out
