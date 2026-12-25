"""ONTO-PROPOSE-02 (dms#282): the model drafts a Space's ontology; DMS checks it.

``DMS_ONTO_PROPOSE_AI`` defaults off. Only the digit 1 turns it on. Off,
:func:`propose_space_ontology` returns status ``off``, opens nothing, calls no
model and writes nothing.

On, one OpenVault call (role ``ontology``, no model or provider named) gets the
Space's granted tables as context and returns a draft: objects with a key and a
readable label, links between them, and measures. DMS supplies context, checks
and governance; the model does the proposing. Every drafted item is measured
against the lake before it is stored:

- an object key must be present, non-null and unique;
- a link's parent columns must be a unique key and the child's non-null values
  must be contained in it (coverage at least ``LINK_COVERAGE_MIN``);
- a measure must be one aggregate over its own table's columns, parse, and
  execute to one finite number.

A drafted item that fails is dropped with a named reason. Nothing gets a
default value. What survives is stored as ``proposed`` items with their
evidence in the payload, through the same ``store_proposal`` path the AO
compile uses. Nothing is served until a steward approves it
(``POST /v1/ontology/data/items/{id}/approve`` or the version route).

``DMS_ONTO_MODEL_ALIASES`` defaults off. Only the exact digit 1 turns it on
(``true``, ``yes``, ``on`` and `` 1`` stay off). Off, a grain alias is the
label, the table stem with a ``main_`` or ``public_`` landing prefix removed,
and an English singular. On, that singular is not invented: the draft lists
``aliases`` and only the landing-prefix strip stays. A name two objects would
claim is still dropped.

Custody (dms#282 / dms#272): the context is table names, column names and
types, row counts, null counts and distinct counts. Sample values are sent only
when ``DMS_ONTO_PROPOSE_SAMPLES`` is also the digit 1, and then only through
``ao_compile.model_samples`` (the PII-01 masker: a personal-data column sends
``DMSMASK_<kind>_<nn>`` tokens, never a raw value). Min and max are not sent.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import sqlglot
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlglot import exp

from dms_executor.demo_warehouse import SERVING_DIALECT

FLAG = "DMS_ONTO_PROPOSE_AI"
SAMPLES_FLAG = "DMS_ONTO_PROPOSE_SAMPLES"
#: Measured link candidates (#731 ``inclusion_candidates``) go in the context.
HINTS_FLAG = "DMS_ONTO_PROPOSE_HINTS"
#: Grain aliases from the draft. Exact digit 1. ``true``, ``yes``, ``on``, `` 1`` are off.
ALIAS_FLAG = "DMS_ONTO_MODEL_ALIASES"
#: dms#541: on, a draft is sent only by a client a person confirmed (``fde_onboard``).
CONFIRM_FLAG = "DMS_FDE_ONBOARD"
SOURCE = "onto-propose-ai"
SCHEMA_NAME = "OntologyDraft"
PROMPT_VERSION = "onto-propose-02/v1"
PROMPT_VERSION_HINTS = "onto-propose-02/v2-hints"
PROMPT_VERSION_ALIASES = "onto-propose-02/v3-aliases"
PROMPT_VERSION_HINTS_ALIASES = "onto-propose-02/v3-hints-aliases"
MAX_HINTS = 60
#: Output tokens asked for each draft call. Without it OpenVault holds 1024 and
#: a draft of a few tables stops at finish_reason=length. A reply that is still
#: cut off is drafted in parts (:func:`_draft_in_parts`).
DRAFT_MAX_TOKENS = 8192
#: Share of a child's distinct non-null values that must exist in the parent key.
LINK_COVERAGE_MIN = 0.95
MAX_TABLES = 40
MAX_COLUMNS = 60
#: SILENT-CAPS-01: how many cut column names ``capped`` lists per table. The count is whole.
CAPPED_SHOWN = 10
SAMPLE_ROWS = 5

_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

SYSTEM_PROMPT = (
    "You draft a data ontology for a business user's tables. You get each table's "
    "name, its columns with types, row count, null and distinct counts, and "
    "sometimes masked sample values. Return one JSON object with three lists.\n"
    "objects: one per table that has a column (or columns) identifying a row. "
    "table is the exact table name; key lists those columns; label is a short "
    "business name; description says in one sentence what one row is.\n"
    "links: a child column that points at another table's key. Give from_table, "
    "from_column, to_table, to_column and a short label. Only propose a link the "
    "names, types and counts support.\n"
    "measures: numbers a business user would ask for. name is snake_case; table "
    "is the one table it is computed over; expression is one SQL aggregate over "
    "that table's columns only (SUM, COUNT, AVG, MIN, MAX, COUNT(DISTINCT ...)); "
    "description says what it means and its unit if known. When each row "
    "carries its own unit or currency in a column, give unit_column as "
    "table.column.\n"
    "Use only the tables and columns given. Do not invent a column. If you are "
    "not sure, leave the item out. Do not name a model or a provider."
)

#: Appended when the context is one part of a split draft (``other_tables`` set).
PART_PROMPT = (
    "\nThis is one part of a larger set of tables. Draft objects and measures only "
    "for the tables under tables. other_tables lists the rest by name and columns "
    "so a link from one of your tables may point at one of them; draft no object "
    "or measure for other_tables."
)

#: Appended to SYSTEM_PROMPT only when ``link_candidates`` is in the context.
HINTS_PROMPT = (
    "\nlink_candidates: pairs DMS measured on the data. A child column's distinct "
    "values (total) were found in another table's unique column (matched of them). "
    "tier uncertain means both columns are row ids and may overlap by accident. "
    "These are evidence, not answers: propose a link only when the names and "
    "meaning agree as well as the counts. A pair not listed can still be a link."
)

#: Appended only when ``DMS_ONTO_MODEL_ALIASES`` is the exact digit 1.
ALIASES_PROMPT = (
    "\naliases: on each object, other names a person would use for that table, "
    "in the language of the table name. One token each, written the way that "
    "person writes it. When the language has a singular and a plural, give both. "
    "When you are not sure of a form, copy the table name and leave the other "
    "form out."
)


class DraftObject(BaseModel):
    model_config = ConfigDict(extra="ignore")
    table: str
    key: list[str] = Field(default_factory=list)
    label: str = ""
    description: str = ""


class DraftLink(BaseModel):
    model_config = ConfigDict(extra="ignore")
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    label: str = ""


class DraftMeasure(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str
    table: str
    expression: str
    description: str = ""
    unit: str = ""
    #: ``table.column`` holding each row's own unit or currency, if one does.
    unit_column: str = ""


class OntologyDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")
    objects: list[DraftObject] = Field(default_factory=list)
    links: list[DraftLink] = Field(default_factory=list)
    measures: list[DraftMeasure] = Field(default_factory=list)


class DraftObjectWithAliases(DraftObject):
    """Same object, plus the names the draft itself proposes.

    Used only when ``DMS_ONTO_MODEL_ALIASES`` is on, so the flag-off schema
    stays the v1 ``OntologyDraft``. A missing or unusable ``aliases`` value
    is an empty list: the rest of the draft is still checked.
    """

    aliases: list[str] = Field(default_factory=list)

    @field_validator("aliases", mode="before")
    @classmethod
    def _alias_list(cls, value: object) -> list[object]:
        if isinstance(value, list):
            return [item for item in value if isinstance(item, str)]
        return []


class OntologyDraftWithAliases(OntologyDraft):
    objects: list[DraftObjectWithAliases] = Field(default_factory=list)  # type: ignore[assignment]


def enabled() -> bool:
    return os.environ.get(FLAG, "").strip() == "1"


def model_aliases_enabled() -> bool:
    """True only for the exact digit 1. Unset, ``true``, ``yes``, ``on`` and `` 1`` are off."""
    return os.environ.get(ALIAS_FLAG) == "1"


def hints_enabled() -> bool:
    return os.environ.get(HINTS_FLAG, "").strip() == "1"


def samples_enabled() -> bool:
    return os.environ.get(SAMPLES_FLAG, "").strip() == "1"


def confirm_required() -> bool:
    return os.environ.get(CONFIRM_FLAG, "").strip() == "1"


def propose_space_ontology(
    warehouse: Path | str,
    tables: Sequence[str],
    *,
    space_id: str | None,
    actor: str,
    tenant_id: str = "",
    client: Any = None,
) -> dict[str, Any]:
    """Draft, check and store one proposed version. Never served.

    Returns ``status`` ``off`` (flag off), ``refused`` (no usable tables, or the
    model call failed, with a named ``reason``), or ``proposed`` with
    ``version_id``, the stored ``items`` and the ``dropped`` drafts.
    """
    if not enabled():
        return {"status": "off", "served": False, "version_id": None, "items": []}
    return draft_space_ontology(
        warehouse, tables, space_id=space_id, actor=actor, tenant_id=tenant_id, client=client
    )


def draft_space_ontology(
    warehouse: Path | str,
    tables: Sequence[str],
    *,
    space_id: str | None,
    actor: str,
    tenant_id: str = "",
    client: Any = None,
    trigger: str = "steward",
) -> dict[str, Any]:
    """The draft, check and store step without the route flag.

    :func:`propose_space_ontology` (steward route) and ``auto_onto`` (on
    ingest, ``DMS_AUTO_ONTO``) each check their own flag, then call this.
    ``trigger`` is recorded in the version provenance. Stores ``proposed``
    only; nothing here approves.
    """
    if client is None and confirm_required():
        return _refused("pack_not_confirmed")
    granted, cut_tables = _granted_and_cut(tables)
    path = Path(warehouse)
    if not granted:
        return _refused("no_granted_tables")
    if not path.is_file():
        return _refused("warehouse_missing")
    from dms_executor.demo_warehouse import connect_serving

    con = connect_serving(path)
    try:
        cut_columns: list[dict[str, Any]] = []
        schema = _schema(con, granted, cut=cut_columns)
        capped = _capped(cut_tables, cut_columns)
        if not schema:
            return _with_capped(_refused("no_readable_tables"), capped)
        context = _context(con, schema)
        draft, reason, parts = _draft_in_parts(context, client)
        if draft is None:
            out = _refused(reason or "model_unavailable")
            out["parts"] = parts
            return _with_capped(out, capped)
        items, dropped = _check(con, schema, draft)
        if items:
            items.extend(_pii_items(con, schema))
        dropped.extend(
            {"kind": "table", "item": table, "reason": f"draft_{part['reason']}"}
            for part in parts
            # a split part's tables are named by its halves
            if part["reason"] and part["reason"] != "split"
            for table in part["tables"]
        )
    finally:
        con.close()
    if not items:
        out = _refused("nothing_survived_checks")
        out["dropped"] = dropped
        return _with_capped(out, capped)
    from dms_core.control_plane.onto_data import store_proposal

    prompt_version = _prompt_version(context)
    body = {
        "status": "proposed",
        "served": False,
        "source": SOURCE,
        "vendor_sha": prompt_version,
        "provenance": {
            "model_stamp": {"role": "ontology", "schema": SCHEMA_NAME},
            "prompt": prompt_version,
            "link_hints": len(context.get("link_candidates") or []),
            "model_calls": len(parts),
            "custody": "schema+counts+masked_samples" if samples_enabled() else "schema+counts",
            "tables": sorted(schema),
            "dropped": dropped,
            "trigger": trigger,
        },
        "import_items": items,
    }
    if capped:
        provenance = body["provenance"]
        if isinstance(provenance, dict):
            provenance["capped"] = capped
    stored = store_proposal(body, created_by=actor, space_id=space_id, tenant_id=tenant_id)
    stored["dropped"] = dropped
    return _with_capped(stored, capped)


def _refused(reason: str) -> dict[str, Any]:
    return {
        "status": "refused",
        "served": False,
        "version_id": None,
        "items": [],
        "reason": reason,
    }


def _granted_and_cut(tables: Sequence[str]) -> tuple[list[str], list[str]]:
    """The first ``MAX_TABLES`` distinct names, and the names past the cap."""
    out: list[str] = []
    for raw in tables:
        name = str(raw or "").strip()
        if name and name not in out:
            out.append(name)
    return out[:MAX_TABLES], out[MAX_TABLES:]


def _capped(cut_tables: Sequence[str], cut_columns: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """SILENT-CAPS-01: what the caps kept out of the draft context, by name.

    Empty when nothing was cut. Catalog names only, never cell values.
    """
    out: dict[str, Any] = {}
    if cut_tables:
        out["tables"] = {"cap": MAX_TABLES, "count": len(cut_tables), "names": list(cut_tables)}
    if cut_columns:
        out["columns"] = {"cap": MAX_COLUMNS, "by_table": [dict(c) for c in cut_columns]}
    return out


def _with_capped(out: dict[str, Any], capped: Mapping[str, Any]) -> dict[str, Any]:
    if capped:
        out["capped"] = dict(capped)
    return out


def _relation(name: str) -> str:
    parts = [p for p in name.split(".") if p]
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts)


def _ident(column: str) -> str:
    return '"' + column.replace('"', '""') + '"'


def _schema(
    con: Any, tables: Sequence[str], *, cut: list[dict[str, Any]] | None = None
) -> dict[str, dict[str, str]]:
    """``{table: {column: type}}`` for every table this connection can read.

    A table past ``MAX_COLUMNS`` keeps its first columns. When ``cut`` is given,
    each such table is appended to it with the count and the first cut names.
    """
    out: dict[str, dict[str, str]] = {}
    for table in tables:
        try:
            described = con.execute(f"DESCRIBE SELECT * FROM {_relation(table)}").fetchall()
        except Exception:
            continue
        cols = {str(row[0]): str(row[1]) for row in described}
        cols = {c: t for c, t in cols.items() if not c.startswith("_dms_")}
        if cols:
            listed = list(cols.items())
            out[table] = dict(listed[:MAX_COLUMNS])
            rest = [name for name, _type in listed[MAX_COLUMNS:]]
            if rest and cut is not None:
                cut.append({"table": table, "count": len(rest), "first": rest[:CAPPED_SHOWN]})
    return out


def _context(con: Any, schema: Mapping[str, Mapping[str, str]]) -> dict[str, Any]:
    """Names, types and counts; masked samples only behind ``SAMPLES_FLAG``."""
    send_samples = samples_enabled()
    tables: list[dict[str, Any]] = []
    for table, cols in schema.items():
        rel = _relation(table)
        rows = int(con.execute(f"SELECT COUNT(*) FROM {rel}").fetchone()[0])
        columns: list[dict[str, Any]] = []
        for col, ctype in cols.items():
            q = _ident(col)
            nulls, distinct = con.execute(
                f"SELECT COUNT(*) - COUNT({q}), COUNT(DISTINCT {q}) FROM {rel}"
            ).fetchone()
            info: dict[str, Any] = {
                "name": col,
                "type": ctype,
                "nulls": int(nulls),
                "distinct": int(distinct),
            }
            if send_samples:
                info["samples"] = _masked_samples(con, table, col)
            columns.append(info)
        tables.append({"table": table, "rows": rows, "columns": columns})
    out: dict[str, Any] = {"tables": tables}
    if hints_enabled():
        out["link_candidates"] = _link_hints(con, list(schema))
    return out


def _link_hints(con: Any, tables: list[str]) -> list[dict[str, Any]]:
    """Measured inclusion candidates, as counts. No value leaves DMS.

    A table or column a hint names is one the context already lists. The
    model still proposes each link; :func:`_check_link` re-measures it.
    """
    from dms_executor.link_inclusion import inclusion_candidates

    try:
        found = inclusion_candidates(con, tables)
    except Exception:  # noqa: BLE001 - no hints is the v1 prompt, not a failure
        return []
    keep = ("child", "column", "parent", "parent_column", "key_type", "matched", "total", "tier")
    found.sort(key=lambda c: (c["tier"] != "strong", -c["matched"] / max(c["total"], 1)))
    return [{k: c[k] for k in keep} for c in found[:MAX_HINTS]]


def _masked_samples(con: Any, table: str, column: str) -> list[str]:
    from dms_executor.ao_compile import model_samples

    q = _ident(column)
    try:
        raw = [
            row[0]
            for row in con.execute(
                f"SELECT DISTINCT {q} FROM {_relation(table)} WHERE {q} IS NOT NULL "
                f"LIMIT {SAMPLE_ROWS}"
            ).fetchall()
        ]
    except Exception:
        return []
    values, _masked = model_samples(table, column, raw)
    return [str(v)[:40] for v in values]


def _draft_in_parts(
    context: Mapping[str, Any], client: Any
) -> tuple[OntologyDraft | None, str, list[dict[str, Any]]]:
    """Draft every table; on an unreadable reply, halve the tables and retry.

    The ``ontology`` hop's output cap is OpenVault's to set. A reply cut off
    at that cap does not parse (``output_invalid``), so a large Space drafted
    in one call returned nothing (A2, FDE hr: 6 tables, cut off at 1604
    characters). Halving until a part fits makes the draft independent of
    the cap. Each part still sees the other tables by name and columns, so a
    link across parts is proposed, and :func:`_check` measures every link
    against the merged objects. ``parts`` records each call: its tables and
    the reason it failed (empty when it drafted).
    """
    tables = [t["table"] for t in context.get("tables") or []]
    draft, reason = _ask_model(context, client)
    if draft is not None:
        return draft, "", [{"tables": tables, "reason": ""}]
    parts: list[dict[str, Any]] = [{"tables": tables, "reason": reason or "model_unavailable"}]
    if reason != "output_invalid" or len(tables) < 2:
        return None, reason, parts
    parts[0]["reason"] = "split"
    mid = len(tables) // 2
    merged = OntologyDraft()
    for half in (tables[:mid], tables[mid:]):
        sub, _why, sub_parts = _draft_in_parts(_part_context(context, set(half)), client)
        parts.extend(sub_parts)
        if sub is not None:
            merged.objects.extend(sub.objects)
            merged.links.extend(sub.links)
            merged.measures.extend(sub.measures)
    if not (merged.objects or merged.links or merged.measures):
        return None, "output_invalid", parts
    return merged, "", parts


def _part_context(context: Mapping[str, Any], keep: set[str]) -> dict[str, Any]:
    """The tables in ``keep`` in full; every other table by name and columns."""
    full = [t for t in context.get("tables") or [] if t["table"] in keep]
    others = [
        {"table": t["table"], "columns": [c["name"] for c in t.get("columns") or []]}
        for t in context.get("tables") or []
        if t["table"] not in keep
    ]
    others.extend(context.get("other_tables") or [])
    out: dict[str, Any] = {"tables": full, "other_tables": others}
    if "link_candidates" in context:
        out["link_candidates"] = [h for h in context["link_candidates"] if h.get("child") in keep]
    return out


def _prompt_version(context: Mapping[str, Any]) -> str:
    hints = "link_candidates" in context
    aliases = model_aliases_enabled()
    if hints and aliases:
        return PROMPT_VERSION_HINTS_ALIASES
    if aliases:
        return PROMPT_VERSION_ALIASES
    if hints:
        return PROMPT_VERSION_HINTS
    return PROMPT_VERSION


def _draft_model() -> type[OntologyDraft]:
    """Flag off keeps the v1 schema. Flag on asks the draft for ``aliases``."""
    if model_aliases_enabled():
        return OntologyDraftWithAliases
    return OntologyDraft


def _ask_model(context: Mapping[str, Any], client: Any) -> tuple[OntologyDraft | None, str]:
    import json

    from ao_vendor.llm.messages import HumanMessage, SystemMessage
    from ao_vendor.llm.ov_client import AoLlmError, get_llm_client
    from dms_core.ov_chat import output_budget

    llm = client or get_llm_client()
    system = (
        SYSTEM_PROMPT
        + (ALIASES_PROMPT if model_aliases_enabled() else "")
        + (HINTS_PROMPT if "link_candidates" in context else "")
        + (PART_PROMPT if "other_tables" in context else "")
    )
    messages = [
        SystemMessage(system),
        HumanMessage(json.dumps(context, sort_keys=True, default=str)),
    ]
    try:
        with output_budget(DRAFT_MAX_TOKENS):
            return llm.complete_structured(messages, _draft_model()), ""
    except AoLlmError as exc:
        return None, str(exc.code or "model_unavailable")
    except ValueError:
        return None, "output_invalid"
    except Exception as exc:  # noqa: BLE001 - a failed draft stores nothing
        return None, type(exc).__name__


#: Rows read per column to classify it. Values never leave this function.
PII_SAMPLE = 20


def _pii_items(con: Any, schema: Mapping[str, Mapping[str, str]]) -> list[dict[str, Any]]:
    """A ``pii`` draft per column the classifier calls personal. No model, no values kept."""
    from dms_core.pii import classify_column

    from dms_executor.space_ontology import PROVENANCE_COLUMNS

    items: list[dict[str, Any]] = []
    for table, columns in schema.items():
        bare = table.rsplit(".", 1)[-1]
        for column in columns:
            if column in PROVENANCE_COLUMNS:
                continue  # DMS wrote it: a random id can read as a phone number
            sample = con.execute(
                f"SELECT CAST({_ident(column)} AS VARCHAR) FROM {_relation(table)} "
                f"WHERE {_ident(column)} IS NOT NULL LIMIT {PII_SAMPLE}"
            ).fetchall()
            kind = classify_column(column, [str(r[0]) for r in sample], table=bare)
            if kind:
                payload = {"name": f"{table}.{column}", "table": table, "column": column}
                items.append({"kind": "pii", "payload": {**payload, "pii_kind": kind}})
    return items


def _check(
    con: Any, schema: Mapping[str, Mapping[str, str]], draft: OntologyDraft
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    items: list[dict[str, Any]] = []
    dropped: list[dict[str, str]] = []
    objects: dict[str, list[str]] = {}
    for obj in draft.objects:
        reason, payload = _check_object(con, schema, obj)
        if reason:
            dropped.append({"kind": "object", "item": obj.table, "reason": reason})
            continue
        if obj.table in objects:
            dropped.append({"kind": "object", "item": obj.table, "reason": "duplicate"})
            continue
        objects[obj.table] = list(obj.key)
        items.append({"kind": "object", "payload": payload})
    names: set[str] = set()
    for link in draft.links:
        label = f"{link.from_table}.{link.from_column}->{link.to_table}.{link.to_column}"
        reason, payload = _check_link(con, schema, objects, link)
        if not reason and payload["name"] in names:
            reason = "duplicate"
        if reason:
            dropped.append({"kind": "link", "item": label, "reason": reason})
            continue
        names.add(payload["name"])
        items.append({"kind": "link", "payload": payload})
    measures: set[str] = set()
    for measure in draft.measures:
        reason, payload = _check_measure(con, schema, objects, measure)
        if not reason and measure.name in measures:
            reason = "duplicate"
        if reason:
            dropped.append({"kind": "measure", "item": measure.name, "reason": reason})
            continue
        measures.add(measure.name)
        items.append({"kind": "measure", "payload": payload})
    aliases, ambiguous = _alias_items(draft, objects)
    items.extend(aliases)
    dropped.extend(ambiguous)
    return items, dropped


#: The SQL-source landing prefixes (``bronze.main_<t>`` SQLite, ``bronze.public_<t>``
#: Postgres). A question names ``products``, not ``main_products``.
_LANDING_PREFIXES = ("main_", "public_")
_ALIAS_CHARS = re.compile(r"[^a-z0-9]+")


def _bare_stem(table: str) -> str:
    """Table name with a ``main_`` or ``public_`` landing prefix removed."""
    stem = table.rsplit(".", 1)[-1].lower()
    for prefix in _LANDING_PREFIXES:
        if stem.startswith(prefix) and len(stem) > len(prefix):
            return stem[len(prefix) :]
    return stem


def _clean_alias(raw: object) -> str:
    """One token the draft wrote. No letters are dropped or rewritten."""
    if not isinstance(raw, str):
        return ""
    name = raw.strip().casefold()
    if not name or len(name) > 64 or any(ch.isspace() for ch in name) or "." in name:
        return ""
    return name


def _alias_names(table: str, label: str, extra: Sequence[str] = ()) -> list[str]:
    """Names a question uses for ``table``.

    The landing-prefix strip is structural and always applied. The English
    singular (``ies`` to ``y``, drop a final ``s``) runs only while
    ``DMS_ONTO_MODEL_ALIASES`` is off. On, ``extra`` is the draft's aliases
    and nothing here invents another spelling.
    """
    stem = _bare_stem(table)
    label_name = _ALIAS_CHARS.sub("_", label.lower()).strip("_")
    if model_aliases_enabled():
        out = [label_name, stem]
        out.extend(_clean_alias(name) for name in extra)
    else:
        out = [label_name, stem]
        if stem.endswith("ies") and len(stem) > 4:
            out.append(stem[:-3] + "y")
        elif stem.endswith("s") and not stem.endswith("ss") and len(stem) > 3:
            out.append(stem[:-1])
    seen: list[str] = []
    for name in out:
        if name and name not in seen and name != table.lower():
            seen.append(name)
    return seen


def _alias_items(
    draft: OntologyDraft, objects: Mapping[str, list[str]]
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """``grain`` items mapping the names a question uses onto each kept object.

    F-TBD-79 (A2, rt11): objects are stored under the landed table name
    (``bronze.main_products``), so a plan that grouped by ``product`` was
    ``unknown_object``. The steward confirms these with the draft. A name two
    objects would claim is dropped and named, never resolved to either.
    """
    claims: dict[str, set[str]] = {}
    labels = {obj.table: obj.label for obj in draft.objects}
    extras: dict[str, list[str]] = {}
    if model_aliases_enabled():
        for obj in draft.objects:
            extras[obj.table] = list(getattr(obj, "aliases", ()) or ())
    for table in objects:
        for name in _alias_names(table, labels.get(table, ""), extras.get(table, ())):
            claims.setdefault(name, set()).add(table)
    items: list[dict[str, Any]] = []
    dropped: list[dict[str, str]] = []
    for name in sorted(claims):
        owners = claims[name]
        if name in objects:
            continue
        if len(owners) > 1:
            dropped.append({"kind": "grain", "item": name, "reason": "ambiguous_alias"})
            continue
        items.append({"kind": "grain", "payload": {"name": name, "object": next(iter(owners))}})
    return items, dropped


def _check_object(
    con: Any, schema: Mapping[str, Mapping[str, str]], obj: DraftObject
) -> tuple[str, dict[str, Any]]:
    cols = schema.get(obj.table)
    if cols is None:
        return "table_not_granted", {}
    key = [str(c) for c in obj.key if str(c).strip()]
    if not key:
        return "no_key", {}
    if any(c not in cols for c in key):
        return "key_column_unknown", {}
    rel = _relation(obj.table)
    tup = ", ".join(_ident(c) for c in key)
    nonnull = " AND ".join(f"{_ident(c)} IS NOT NULL" for c in key)
    rows, kept, distinct = con.execute(
        f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {nonnull}), "
        f"(SELECT COUNT(*) FROM (SELECT DISTINCT {tup} FROM {rel} WHERE {nonnull})) "
        f"FROM {rel}"
    ).fetchone()
    rows, kept, distinct = int(rows), int(kept), int(distinct)
    if kept != rows:
        return "key_has_nulls", {}
    if distinct != rows:
        return "key_not_unique", {}
    label = obj.label.strip()
    text = obj.description.strip()
    description = f"{label}: {text}" if label and text else (label or text)
    return "", {
        "name": obj.table,
        "relation": obj.table,
        "key": key,
        "label": label,
        "description": description,
        "attributes": [],
        "evidence": {"rows": rows, "distinct_keys": distinct, "null_keys": 0},
    }


def _check_link(
    con: Any,
    schema: Mapping[str, Mapping[str, str]],
    objects: Mapping[str, list[str]],
    link: DraftLink,
) -> tuple[str, dict[str, Any]]:
    child, parent = link.from_table, link.to_table
    if child not in schema or parent not in schema:
        return "table_not_granted", {}
    if link.from_column not in schema[child] or link.to_column not in schema[parent]:
        return "column_unknown", {}
    if child not in objects or parent not in objects:
        return "endpoint_not_an_object", {}
    if objects[parent] != [link.to_column]:
        return "target_is_not_the_parent_key", {}
    c_rel, p_rel = _relation(child), _relation(parent)
    cq, pq = _ident(link.from_column), _ident(link.to_column)
    try:
        distinct, matched, max_fanout = con.execute(
            f"WITH c AS (SELECT {cq} AS v, COUNT(*) AS n FROM {c_rel} "
            f"WHERE {cq} IS NOT NULL GROUP BY 1) "
            f"SELECT COUNT(*), COUNT(*) FILTER (WHERE v IN (SELECT {pq} FROM {p_rel})), "
            f"COALESCE(MAX(n), 0) FROM c"
        ).fetchone()
    except Exception:
        return "type_mismatch", {}
    distinct, matched, max_fanout = int(distinct), int(matched), int(max_fanout)
    if distinct == 0:
        return "child_column_empty", {}
    coverage = matched / distinct
    if coverage < LINK_COVERAGE_MIN:
        return "coverage_below_floor", {}
    return "", {
        "name": f"ai:{child}.{link.from_column}->{parent}.{link.to_column}",
        "from_object": child,
        "from_columns": [link.from_column],
        "to_object": parent,
        "to_columns": [link.to_column],
        # A fact about the key, not about today's rows: a reference that has not
        # repeated yet is still many to one.
        "one_to_one": max_fanout <= 1 and objects[child] == [link.from_column],
        "label": link.label.strip(),
        "evidence": {
            "child_distinct": distinct,
            "matched_parent_keys": matched,
            "coverage": round(coverage, 4),
            "max_fanout": max_fanout,
        },
    }


_AGGS = (exp.Sum, exp.Count, exp.Avg, exp.Min, exp.Max)
#: Every function in a drafted measure must be one of these. Anything else
#: (an unknown or host function such as ``getenv``) is refused before it runs.
_SAFE_FUNCS = (
    *_AGGS,
    exp.Case,
    exp.If,
    exp.Coalesce,
    exp.Cast,
    exp.TryCast,
    exp.Nullif,
    exp.Round,
    exp.Abs,
)


def _check_measure(
    con: Any,
    schema: Mapping[str, Mapping[str, str]],
    objects: Mapping[str, list[str]],
    measure: DraftMeasure,
) -> tuple[str, dict[str, Any]]:
    name = measure.name.strip()
    if not _NAME.match(name):
        return "name_invalid", {}
    if measure.table not in schema:
        return "table_not_granted", {}
    if measure.table not in objects:
        return "grain_not_an_object", {}
    raw = measure.expression
    # A comment or a second statement can carry text the parsed tree never shows
    # (``COUNT(*) -- */ FROM other ...``). Refuse the text before parsing it.
    if any(mark in raw for mark in ("--", "/*", "*/", ";")):
        return "expression_has_comment_or_statement", {}
    try:
        tree = sqlglot.parse_one(raw, read=SERVING_DIALECT)
    except Exception:
        return "expression_unparsed", {}
    if tree is None or not isinstance(tree, exp.Expression):
        return "expression_unparsed", {}
    if any(node.comments for node in tree.walk()):
        return "expression_has_comment_or_statement", {}
    if tree.find(
        exp.Select, exp.Subquery, exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Window
    ):
        return "expression_not_a_column_aggregate", {}
    if not isinstance(tree, _AGGS) and not tree.find(*_AGGS):
        return "expression_not_an_aggregate", {}
    if any(not isinstance(fn, _SAFE_FUNCS) for fn in tree.find_all(exp.Func)):
        return "function_not_allowed", {}
    known = {c.casefold() for c in schema[measure.table]}
    for col in tree.find_all(exp.Column):
        if col.table or col.name.casefold() not in known:
            return "column_unknown", {}
    expression = tree.sql(dialect=SERVING_DIALECT, comments=False)
    try:
        got = con.execute(f"SELECT {expression} AS v FROM {_relation(measure.table)}").fetchall()
    except Exception:
        return "expression_failed", {}
    if len(got) != 1 or not _finite(got[0][0]):
        return "expression_not_one_number", {}
    table, _, column = measure.unit_column.strip().rpartition(".")
    table = table or measure.table
    stored = {c.casefold(): c for c in schema.get(table, {})}.get(column.casefold())
    per_row = {"unit_column": f"{table}.{stored}"} if stored else {}
    return "", {
        **per_row,
        "name": name,
        "grain": measure.table,
        "expression": expression,
        "description": measure.description.strip(),
        "unit": measure.unit.strip(),
        "additive": isinstance(tree, (exp.Sum, exp.Count)) and tree.find(exp.Distinct) is None,
        "evidence": {"executes": True},
    }


def _finite(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return value is None
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False
