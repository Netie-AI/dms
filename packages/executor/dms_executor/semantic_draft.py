"""DMS-SEMANTIC-DRAFT-01: richer proposed ontology on connect or landing.

``DMS_SEMANTIC_DRAFT`` defaults off. Only the digit 1 turns it on. Off,
:func:`after_connect` returns ``None`` and :func:`draft_semantic_layer` is
not called from a landing.

On, a connect or a Space landing drafts a steward-review layer: table and
column descriptions, synonyms, unverified join candidates, starter measures
and starter instructions. The model may draft text through the existing
OpenVault ``ontology`` role; DMS checks every item. When no model is
reachable, a structural draft from names, types, keys and inclusion still
runs so a steward does not start blank. Those items carry provenance
``structural``.

Nothing here is served or approved. Survivors are stored ``proposed`` through
the same ``store_proposal`` path as ``onto_propose``. Approval stays on the
existing steward routes. Sample values of a PII-classified column never
enter a description, synonym, example or note.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from dms_executor.onto_propose import (
    DRAFT_MAX_TOKENS,
    DraftLink,
    DraftMeasure,
    DraftObject,
    OntologyDraft,
    _alias_items,
    _bare_stem,
    _check_link,
    _check_measure,
    _check_object,
    _granted_and_cut,
    _schema,
)

FLAG = "DMS_SEMANTIC_DRAFT"
SOURCE = "semantic-draft"
SCHEMA_NAME = "SemanticDraft"
PROMPT_VERSION = "semantic-draft-01/v1"
MAX_NOTES = 12
_SPLIT = re.compile(r"[_\-\s]+|(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_AMOUNT_TOKENS = frozenset(
    {"amount", "amt", "price", "cost", "revenue", "total", "qty", "quantity", "fee", "spend"}
)
_DATE_NAME_TOKENS = frozenset({"date", "time", "timestamp", "datetime"})
_DATE_TYPES = frozenset({"date", "time", "timestamp", "datetime", "timestamptz", "timetz"})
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
        "hugeint",
        "ubigint",
        "uinteger",
        "uhugeint",
        "utinyint",
        "usmallint",
    }
)
SYSTEM_PROMPT = (
    "You draft a business-context layer for a steward to review. You get each "
    "table's name, columns with types, row count, and null and distinct counts. "
    "Return one JSON object.\n"
    "objects: one per table. table is the exact name; key lists columns that "
    "identify a row; label is a short business name; description says what one "
    "row is; synonyms are other names for the table; columns lists each column "
    "with name, a one-sentence description, and synonyms; instructions are "
    "short notes on grain, date columns, amount columns and units.\n"
    "links: a child column that points at another table's key. Give from_table, "
    "from_column, to_table, to_column and a short label.\n"
    "measures: name is snake_case; table is the one table; expression is one "
    "SQL aggregate over that table's columns only (SUM, COUNT, AVG, MIN, MAX, "
    "COUNT(DISTINCT ...)); description says what it means and its unit if known.\n"
    "Use only the tables and columns given. Do not invent a column. Do not "
    "quote cell values. If you are not sure, leave the item out. Do not name "
    "a model or a provider."
)


class DraftColumn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str
    description: str = ""
    synonyms: list[str] = Field(default_factory=list)

    @field_validator("synonyms", mode="before")
    @classmethod
    def _syn_list(cls, value: object) -> list[object]:
        if isinstance(value, list):
            return [item for item in value if isinstance(item, str)]
        return []


class RichObject(DraftObject):
    synonyms: list[str] = Field(default_factory=list)
    columns: list[DraftColumn] = Field(default_factory=list)
    instructions: list[str] = Field(default_factory=list)

    @field_validator("synonyms", "instructions", mode="before")
    @classmethod
    def _str_list(cls, value: object) -> list[object]:
        if isinstance(value, list):
            return [item for item in value if isinstance(item, str)]
        return []


class SemanticDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")
    objects: list[RichObject] = Field(default_factory=list)
    links: list[DraftLink] = Field(default_factory=list)
    measures: list[DraftMeasure] = Field(default_factory=list)


def enabled() -> bool:
    """True only for the exact digit 1. Unset, ``true``, ``yes`` and `` 1`` are off."""
    return os.environ.get(FLAG) == "1"


def after_connect(source_id: str, tables: Sequence[str]) -> dict[str, Any] | None:
    """Queue a proposed-only draft for the Space that owns ``source_id``. Flag off: None."""
    if not enabled():
        return None
    from dms_core.control_plane.connect_grants import source_for

    from dms_executor.auto_onto import after_landing
    from dms_executor.demo_warehouse import warehouse_path

    src = source_for(source_id)
    if src is None:
        return None
    names = [str(t).strip() for t in tables if str(t).strip()] or list(src.exposed)

    def listed() -> list[str]:
        return list(names)

    return after_landing(
        space_id=src.space_id,
        warehouse=warehouse_path(),
        tables=listed,
        trigger="connect",
        actor="system:semantic-draft",
    )


def draft_semantic_layer(
    warehouse: Path | str,
    tables: Sequence[str],
    *,
    space_id: str | None,
    actor: str,
    tenant_id: str = "",
    client: Any = None,
    trigger: str = "connect",
) -> dict[str, Any]:
    """Draft, check and store one proposed version. Never served."""
    granted, _cut = _granted_and_cut(tables)
    if not granted:
        return _refused("no_granted_tables")
    path = Path(warehouse)
    forbidden: list[str] = []
    con: Any = None
    schema: dict[str, dict[str, str]] = {}
    if path.is_file():
        from dms_executor.demo_warehouse import connect_serving

        con = connect_serving(path)
        try:
            schema = _schema(con, granted)
            forbidden = _pii_values(con, schema)
        except Exception:
            schema = {}
            forbidden = []
    try:
        model_draft, model_reason = _ask_model(_context(con, schema, granted), client)
        structural = _structural(con, schema, granted)
        merged = _merge(structural, model_draft)
        provenance = _provenance_kind(model_draft, model_reason)
        items, dropped = _materialize(con, schema, merged, forbidden, provenance)
    finally:
        if con is not None:
            con.close()
    if not items:
        out = _refused("nothing_survived_checks")
        out["dropped"] = dropped
        out["reason"] = model_reason or out.get("reason") or "nothing_survived_checks"
        return out
    from dms_core.control_plane.onto_data import store_proposal

    notes = [
        text
        for item in items
        if item["kind"] == "object"
        for text in (item["payload"].get("instructions") or [])
        if isinstance(text, str)
    ]
    body = {
        "status": "proposed",
        "served": False,
        "source": SOURCE,
        "vendor_sha": PROMPT_VERSION,
        "provenance": {
            "model_stamp": {"role": "ontology", "schema": SCHEMA_NAME},
            "prompt": PROMPT_VERSION,
            "drafted": provenance,
            "model_reason": model_reason,
            "custody": "schema+counts",
            "tables": sorted(schema) or list(granted),
            "dropped": dropped,
            "trigger": trigger,
            "notes": notes[:MAX_NOTES],
        },
        "import_items": items,
    }
    stored = store_proposal(body, created_by=actor, space_id=space_id, tenant_id=tenant_id)
    stored["dropped"] = dropped
    stored["notes"] = notes[:MAX_NOTES]
    stored["drafted"] = provenance
    stored["columns"] = sum(
        len(item["payload"].get("attributes") or [])
        for item in stored.get("items") or []
        if item.get("kind") == "object"
    )
    return stored


def _refused(reason: str) -> dict[str, Any]:
    return {
        "status": "refused",
        "served": False,
        "version_id": None,
        "items": [],
        "reason": reason,
        "notes": [],
        "drafted": "structural",
        "columns": 0,
    }


def _provenance_kind(draft: SemanticDraft | None, reason: str) -> str:
    if draft is None:
        return "structural"
    if reason:
        return "mixed"
    return "model"


def _context(
    con: Any, schema: Mapping[str, Mapping[str, str]], granted: Sequence[str]
) -> dict[str, Any]:
    """Names, types and counts. No cell values (PII or otherwise)."""
    tables: list[dict[str, Any]] = []
    for table in granted:
        cols = schema.get(table) or {}
        rows = 0
        columns: list[dict[str, Any]] = []
        if con is not None and cols:
            try:
                from dms_executor.onto_propose import _ident, _relation

                rel = _relation(table)
                rows = int(con.execute(f"SELECT COUNT(*) FROM {rel}").fetchone()[0])
                for col, ctype in cols.items():
                    q = _ident(col)
                    nulls, distinct = con.execute(
                        f"SELECT COUNT(*) - COUNT({q}), COUNT(DISTINCT {q}) FROM {rel}"
                    ).fetchone()
                    columns.append(
                        {
                            "name": col,
                            "type": ctype,
                            "nulls": int(nulls),
                            "distinct": int(distinct),
                            "pii": _pii(table, col),
                        }
                    )
            except Exception:
                columns = [
                    {"name": col, "type": ctype, "pii": _pii(table, col)}
                    for col, ctype in cols.items()
                ]
        elif cols:
            columns = [
                {"name": col, "type": ctype, "pii": _pii(table, col)} for col, ctype in cols.items()
            ]
        tables.append({"table": table, "rows": rows, "columns": columns})
    return {"tables": tables}


def _ask_model(context: Mapping[str, Any], client: Any) -> tuple[SemanticDraft | None, str]:
    import json

    from ao_vendor.llm.messages import HumanMessage, SystemMessage
    from ao_vendor.llm.ov_client import AoLlmError, get_llm_client
    from dms_core.ov_chat import output_budget

    llm = client or get_llm_client()
    messages = [
        SystemMessage(SYSTEM_PROMPT),
        HumanMessage(json.dumps(context, sort_keys=True, default=str)),
    ]
    try:
        with output_budget(DRAFT_MAX_TOKENS):
            return llm.complete_structured(messages, SemanticDraft), ""
    except AoLlmError as exc:
        return None, str(exc.code or "model_unavailable")
    except ValueError:
        return None, "output_invalid"
    except Exception as exc:  # noqa: BLE001 - fallback is structural
        return None, type(exc).__name__


def _structural(
    con: Any, schema: Mapping[str, Mapping[str, str]], granted: Sequence[str]
) -> SemanticDraft:
    objects: list[RichObject] = []
    for table in granted:
        cols = dict(schema.get(table) or {})
        key = _pick_key(con, table, cols)
        label = _title(_words(table))
        instructions = _instructions(table, cols, key)
        columns = [
            DraftColumn(
                name=col,
                description=_column_description(table, col, ctype),
                synonyms=_synonyms(col),
            )
            for col, ctype in cols.items()
        ]
        objects.append(
            RichObject(
                table=table,
                key=key,
                label=label,
                description=_table_description(table),
                synonyms=_synonyms(table),
                columns=columns,
                instructions=instructions,
            )
        )
    links = _structural_links(con, list(schema))
    measures = _structural_measures(schema, objects)
    return SemanticDraft(objects=objects, links=links, measures=measures)


def _merge(structural: SemanticDraft, model: SemanticDraft | None) -> SemanticDraft:
    if model is None:
        return structural
    by_table = {obj.table: obj for obj in structural.objects}
    objects: list[RichObject] = []
    seen: set[str] = set()
    for obj in model.objects:
        base = by_table.get(obj.table)
        if base is None:
            objects.append(obj)
            seen.add(obj.table)
            continue
        objects.append(_merge_object(base, obj))
        seen.add(obj.table)
    for table, base in by_table.items():
        if table not in seen:
            objects.append(base)
    links = list(model.links) or list(structural.links)
    if model.links:
        have = {(lk.from_table, lk.from_column, lk.to_table, lk.to_column) for lk in model.links}
        for lk in structural.links:
            key = (lk.from_table, lk.from_column, lk.to_table, lk.to_column)
            if key not in have:
                links.append(lk)
    measures = list(model.measures) or list(structural.measures)
    if model.measures:
        have_m = {m.name for m in model.measures}
        for measure in structural.measures:
            if measure.name not in have_m:
                measures.append(measure)
    return SemanticDraft(objects=objects, links=links, measures=measures)


def _merge_object(base: RichObject, model: RichObject) -> RichObject:
    cols = {c.name: c for c in base.columns}
    for col in model.columns:
        if col.name in cols:
            cur = cols[col.name]
            cols[col.name] = DraftColumn(
                name=col.name,
                description=(col.description.strip() or cur.description),
                synonyms=_uniq([*cur.synonyms, *col.synonyms]),
            )
        else:
            cols[col.name] = col
    return RichObject(
        table=base.table,
        key=list(model.key) or list(base.key),
        label=model.label.strip() or base.label,
        description=model.description.strip() or base.description,
        synonyms=_uniq([*base.synonyms, *model.synonyms]),
        columns=list(cols.values()),
        instructions=_uniq([*base.instructions, *model.instructions]),
    )


def _materialize(
    con: Any,
    schema: Mapping[str, Mapping[str, str]],
    draft: SemanticDraft,
    forbidden: Sequence[str],
    provenance: str,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    items: list[dict[str, Any]] = []
    dropped: list[dict[str, str]] = []
    objects: dict[str, list[str]] = {}
    for obj in draft.objects:
        payload: dict[str, Any]
        if con is not None and schema.get(obj.table) and obj.key:
            reason, payload = _check_object(con, schema, obj)
            if reason:
                # Still store a steward-visible object from names; no key to serve.
                payload = _unchecked_object(obj, schema)
                dropped.append({"kind": "object", "item": obj.table, "reason": reason})
        else:
            payload = _unchecked_object(obj, schema)
        payload["attributes"] = _attributes(obj, schema.get(obj.table) or {}, forbidden)
        payload["synonyms"] = _clean_text_list(obj.synonyms, forbidden)
        payload["instructions"] = _clean_text_list(obj.instructions, forbidden)
        payload["description"] = _clean_text(str(payload.get("description") or ""), forbidden)
        payload["drafted"] = provenance
        if obj.table not in objects:
            objects[obj.table] = list(payload.get("key") or [])
            items.append({"kind": "object", "payload": payload})
    names: set[str] = set()
    for link in draft.links:
        label = f"{link.from_table}.{link.from_column}->{link.to_table}.{link.to_column}"
        payload_l: dict[str, Any] = {}
        reason = ""
        if con is not None and schema:
            reason, payload_l = _check_link(con, schema, objects, link)
        if reason or not payload_l:
            payload_l = {
                "name": f"draft:{label}",
                "from_object": link.from_table,
                "from_columns": [link.from_column],
                "to_object": link.to_table,
                "to_columns": [link.to_column],
                "one_to_one": False,
                "label": _clean_text(link.label.strip(), forbidden),
                "status": "unverified",
                "drafted": provenance,
            }
            if reason:
                dropped.append({"kind": "link", "item": label, "reason": reason})
        else:
            payload_l["status"] = "unverified"
            payload_l["drafted"] = provenance
            payload_l["label"] = _clean_text(str(payload_l.get("label") or ""), forbidden)
        if payload_l["name"] in names:
            continue
        names.add(payload_l["name"])
        items.append({"kind": "link", "payload": payload_l})
    measures: set[str] = set()
    for measure in draft.measures:
        if con is None or not schema:
            dropped.append({"kind": "measure", "item": measure.name, "reason": "unmeasured"})
            continue
        reason, payload_m = _check_measure(con, schema, objects, measure)
        if reason:
            dropped.append({"kind": "measure", "item": measure.name, "reason": reason})
            continue
        if measure.name in measures:
            dropped.append({"kind": "measure", "item": measure.name, "reason": "duplicate"})
            continue
        payload_m["description"] = _clean_text(str(payload_m.get("description") or ""), forbidden)
        payload_m["drafted"] = provenance
        measures.add(measure.name)
        items.append({"kind": "measure", "payload": payload_m})
    alias_draft = OntologyDraft(
        objects=[DraftObject.model_validate(o.model_dump()) for o in draft.objects]
    )
    aliases, ambiguous = _alias_items(alias_draft, objects)
    extra: dict[str, list[str]] = {
        obj.table: _clean_text_list(obj.synonyms, forbidden) for obj in draft.objects
    }
    have = {str((item.get("payload") or {}).get("name") or "") for item in aliases}
    for table, names_for in extra.items():
        if table not in objects:
            continue
        for name in names_for:
            token = name.strip().casefold()
            if not token or token in have or token == table.lower() or "." in token:
                continue
            aliases.append({"kind": "grain", "payload": {"name": token, "object": table}})
            have.add(token)
    items.extend(aliases)
    dropped.extend(ambiguous)
    return items, dropped


def _unchecked_object(obj: RichObject, schema: Mapping[str, Mapping[str, str]]) -> dict[str, Any]:
    label = obj.label.strip()
    text = obj.description.strip() or _table_description(obj.table)
    description = f"{label}: {text}" if label and text else (label or text)
    key = [str(c) for c in obj.key if str(c).strip()]
    cols = schema.get(obj.table) or {}
    if key and any(c not in cols for c in key) and cols:
        key = []
    return {
        "name": obj.table,
        "relation": obj.table,
        "key": key,
        "label": label,
        "description": description,
        "attributes": [],
        "evidence": {"unmeasured": True},
    }


def _attributes(
    obj: RichObject, cols: Mapping[str, str], forbidden: Sequence[str]
) -> list[dict[str, Any]]:
    by_name = {c.name: c for c in obj.columns}
    out: list[dict[str, Any]] = []
    names = list(cols) or [c.name for c in obj.columns]
    for name in names:
        ctype = cols.get(name, "")
        drafted = by_name.get(name)
        pii = _pii(obj.table, name)
        description = _column_description(obj.table, name, ctype)
        synonyms = _synonyms(name)
        if drafted is not None:
            if drafted.description.strip() and not pii:
                description = drafted.description.strip()
            synonyms = _uniq([*synonyms, *drafted.synonyms])
        if pii:
            description = _column_description(obj.table, name, ctype)
            synonyms = _synonyms(name)
        out.append(
            {
                "name": name,
                "source_column": name,
                "type": ctype,
                "description": _clean_text(description, forbidden),
                "synonyms": _clean_text_list(synonyms, forbidden),
                "pii": pii,
            }
        )
    return out


def _structural_links(con: Any, tables: list[str]) -> list[DraftLink]:
    if con is None or len(tables) < 2:
        return []
    from dms_executor.link_inclusion import inclusion_candidates

    try:
        found = inclusion_candidates(con, tables)
    except Exception:  # noqa: BLE001 - no candidates is still a draft
        return []
    out: list[DraftLink] = []
    seen: set[tuple[str, str, str, str]] = set()
    for hit in found:
        key = (
            str(hit.get("child") or ""),
            str(hit.get("column") or ""),
            str(hit.get("parent") or ""),
            str(hit.get("parent_column") or ""),
        )
        if not all(key) or key in seen:
            continue
        seen.add(key)
        out.append(
            DraftLink(
                from_table=key[0],
                from_column=key[1],
                to_table=key[2],
                to_column=key[3],
                label=f"{_words(key[1])} to {_words(key[2])}",
            )
        )
    return out


def _structural_measures(
    schema: Mapping[str, Mapping[str, str]], objects: Sequence[RichObject]
) -> list[DraftMeasure]:
    out: list[DraftMeasure] = []
    for obj in objects:
        stem = _bare_stem(obj.table)
        name = re.sub(r"[^a-z0-9_]", "", f"{stem}_count")
        if name and name[0].isalpha():
            out.append(
                DraftMeasure(
                    name=name[:64],
                    table=obj.table,
                    expression="COUNT(*)",
                    description=f"number of {_words(obj.table)} rows",
                )
            )
        cols = schema.get(obj.table) or {}
        for col, ctype in cols.items():
            if _pii(obj.table, col) or not _is_amount(col, ctype):
                continue
            mname = re.sub(r"[^a-z0-9_]", "", f"{col}_total".lower())
            if not mname or not mname[0].isalpha():
                continue
            out.append(
                DraftMeasure(
                    name=mname[:64],
                    table=obj.table,
                    expression=f"SUM({col})",
                    description=f"sum of {_words(col)}",
                    unit="amount",
                )
            )
    return out


def _pick_key(con: Any, table: str, cols: Mapping[str, str]) -> list[str]:
    if not cols:
        return []
    stem = _bare_stem(table)
    preferred = [c for c in ("id", f"{stem}_id") if c in cols]
    preferred.extend(c for c in cols if c.endswith("_id") and c not in preferred)
    preferred.extend(c for c in cols if c not in preferred)
    if con is None:
        return [preferred[0]] if preferred else []
    from dms_executor.onto_propose import _ident, _relation

    rel = _relation(table)
    try:
        rows = int(con.execute(f"SELECT COUNT(*) FROM {rel}").fetchone()[0])
    except Exception:
        return [preferred[0]] if preferred else []
    for col in preferred:
        q = _ident(col)
        try:
            kept, distinct = con.execute(
                f"SELECT COUNT({q}), COUNT(DISTINCT {q}) FROM {rel}"
            ).fetchone()
        except Exception:
            continue
        if int(kept) == rows and int(distinct) == rows and rows > 0:
            return [col]
    return []


def _instructions(table: str, cols: Mapping[str, str], key: Sequence[str]) -> list[str]:
    notes: list[str] = []
    if key:
        notes.append(f"Grain is {', '.join(key)}.")
    for col, ctype in cols.items():
        if _is_date(col, ctype):
            notes.append(f"Date column: {col} ({ctype}).")
        if _is_amount(col, ctype) and not _pii(table, col):
            notes.append(f"Amount column: {col} ({ctype}).")
    return notes[:MAX_NOTES]


def _table_description(table: str) -> str:
    label = _words(table) or "row"
    if label.endswith("ies") and len(label) > 4:
        one = label[:-3] + "y"
    elif label.endswith("s") and not label.endswith("ss") and len(label) > 3:
        one = label[:-1]
    else:
        one = label
    return f"One row is one {one}."


def _column_description(table: str, column: str, ctype: str) -> str:
    _ = table
    words = _words(column) or column
    return f"{words} ({ctype})." if ctype else f"{words}."


def _words(name: str) -> str:
    stem = _bare_stem(name)
    parts = [p for p in _SPLIT.split(stem) if p]
    return " ".join(p.lower() for p in parts)


def _title(words: str) -> str:
    return " ".join(part[:1].upper() + part[1:] for part in words.split()) if words else ""


def _synonyms(name: str) -> list[str]:
    stem = _bare_stem(name)
    words = _words(name)
    out = [stem, words, words.replace(" ", "_")]
    if stem.endswith("ies") and len(stem) > 4:
        out.append(stem[:-3] + "y")
    elif stem.endswith("s") and not stem.endswith("ss") and len(stem) > 3:
        out.append(stem[:-1])
    return _uniq(p for p in out if p and p != name.lower())


def _type_token(ctype: str) -> str:
    raw = str(ctype or "").lower()
    head = raw.split("(", 1)[0].strip().split()
    return head[0] if head else ""


def _is_date(column: str, ctype: str) -> bool:
    token = _type_token(ctype)
    if token in _DATE_TYPES:
        return True
    parts = set(_words(column).split())
    return bool(parts & _DATE_NAME_TOKENS) or column.lower().endswith("_at")


def _is_amount(column: str, ctype: str) -> bool:
    token = _type_token(ctype)
    if token not in _NUM_TYPES and not token.startswith("uint"):
        return False
    parts = set(_words(column).split())
    return bool(parts & _AMOUNT_TOKENS)


def _pii(table: str, column: str, values: Sequence[object] = ()) -> bool:
    from dms_core.pii import column_is_pii

    return column_is_pii(column, values, table=table)


def _pii_values(con: Any, schema: Mapping[str, Mapping[str, str]]) -> list[str]:
    """Raw values of PII columns, used only to strip them from drafted text."""
    from dms_executor.onto_propose import SAMPLE_ROWS, _ident, _relation

    out: list[str] = []
    for table, cols in schema.items():
        rel = _relation(table)
        for col in cols:
            q = _ident(col)
            try:
                raw = [
                    row[0]
                    for row in con.execute(
                        f"SELECT DISTINCT {q} FROM {rel} WHERE {q} IS NOT NULL LIMIT {SAMPLE_ROWS}"
                    ).fetchall()
                ]
            except Exception:
                continue
            if not _pii(table, col, raw):
                continue
            for value in raw:
                text = str(value).strip()
                if text:
                    out.append(text)
    return out


def _clean_text(text: str, forbidden: Sequence[str]) -> str:
    out = " ".join(text.split())
    for value in forbidden:
        if value and value in out:
            out = out.replace(value, "")
    return " ".join(out.split())


def _clean_text_list(values: Sequence[str], forbidden: Sequence[str]) -> list[str]:
    return _uniq(_clean_text(v, forbidden) for v in values if _clean_text(v, forbidden))


def _uniq(values: Any) -> list[str]:
    seen: list[str] = []
    for raw in values:
        text = str(raw).strip()
        if text and text not in seen:
            seen.append(text)
    return seen
