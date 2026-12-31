"""A SQL-source Space's own ontology: derived, verified, stored, used (ONTO-DERIVE-01).

dms#277 CONNECT-ASK-01 change 1. Before this, nothing derived or stored an
ontology for a SQL-source Space: ``verify_source_links`` measured the declared
links once, put the result in the ingest receipt and dropped it, and the ask
path for that Space ran with no ontology at all.

What this module does, and nothing more:

* **derive** from the source catalog the ingest already read: one object per
  landed table that declares a primary key, one link per declared foreign key
  whose both ends landed (no guessed joins), attributes with their landed
  types. Measures are never derived (a sum over a numeric column is not a
  metric; NEEDS_FOUNDER). Reuses ``from_manifest`` and ``Ontology.verify``.
* **verify** against the landed bronze rows and **store** the body plus the
  violations as a new snapshot of the Space's versioned ontology
  (``dms_core.control_plane.onto_store``).
* **load** the Space's stored ontology for the ask path, never another Space's
  and never the demo ontology.
* **catalog** the verified part for Cortex (``ontology.source == "space"``):
  objects with keys, links that verified, no measures unless declared.
* **refuse** generated SQL that joins two relations on anything but a
  verified link (``unverified_join``), by sqlglot scope analysis, fail closed.

The object names are the landed bronze relations (``bronze.public_schools``),
the same names the Space grants, the manifest signs and Cortex receives. The
source names (``public.schools``) ride along as ``source_table`` for display.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from dms_core.control_plane.onto_store import (
    OntologySnapshot,
    OntologyStore,
    OntologyVersion,
    SchemaColumn,
    SchemaForeignKey,
    SchemaTable,
    SourceIdentity,
    schema_fingerprint,
)
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from dms_executor.bronze import has_non_ascii, ident_safe, unicode_ident_enabled
from dms_executor.demo_warehouse import SERVING_DIALECT, connect_file, connect_serving
from dms_executor.ontology import Ontology, Violation, from_manifest

#: Provenance columns every bronze row carries; not attributes of the object.
PROVENANCE_COLUMNS = frozenset({"_src", "_ingest_id", "_source_file", "_lineage"})
#: One wire identifier part (Cortex ``caller_ontology.IDENT``, used with fullmatch).
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DIALECT = SERVING_DIALECT

REASON_UNVERIFIED_JOIN = "unverified_join"
REASON_COLUMN_ALIAS_LIST = f"{REASON_UNVERIFIED_JOIN}:column_alias_list"
REASON_NO_DECLARED_MEASURE = "no_declared_measure"
REASON_STORE_UNAVAILABLE = "ontology_store_unavailable"


class OntologyStorePort(Protocol):
    """What ``OntologyStore`` and ``PostgresOntologyStore`` both answer."""

    def reconnect(
        self,
        *,
        space_id: UUID,
        identity: SourceIdentity,
        fingerprint: str,
        created_by: UUID | None = None,
        tenant_id: UUID | None = None,
    ) -> OntologyVersion: ...

    def active_for_space(self, space_id: UUID) -> list[OntologyVersion]: ...

    def list_versions(self, space_id: UUID, identity: SourceIdentity) -> list[OntologyVersion]: ...

    def record_snapshot(
        self,
        version_id: UUID,
        *,
        body: Mapping[str, Any],
        violations: Sequence[Mapping[str, str]],
        verified: bool,
        actor: UUID | None = None,
    ) -> OntologySnapshot: ...

    def latest_snapshot(self, version_id: UUID) -> OntologySnapshot | None: ...


_STORE_LOCK = threading.Lock()
_STORE: OntologyStorePort = OntologyStore()


def ontology_store() -> OntologyStorePort:
    """The process store. In-memory unless the app bound the Postgres one."""
    with _STORE_LOCK:
        return _STORE


def set_ontology_store(store: OntologyStorePort) -> OntologyStorePort:
    """Swap the process store; returns the previous one (tests restore it)."""
    global _STORE
    with _STORE_LOCK:
        prev, _STORE = _STORE, store
    return prev


def space_uuid(space_id: str | None) -> UUID | None:
    """The Space id as a UUID, or None (the demo aliases are not SQL-source Spaces)."""
    if not space_id:
        return None
    try:
        return UUID(str(space_id))
    except ValueError:
        return None


# --------------------------------------------------------------------------
# derive
# --------------------------------------------------------------------------


def bronze_catalog(entry: Mapping[str, Any]) -> dict[str, Any]:
    """The source catalog renamed onto the landed bronze relations.

    ``manifest_entry`` keys tables by their source name (``public.schools``)
    with the bronze relation in ``path``. The Space reads, grants and signs the
    bronze name, so the ontology is keyed by it. A declared key or link whose
    table did not land is kept aside, named, never silently dropped.
    """
    to_bronze: dict[str, str] = {}
    tables: list[dict[str, Any]] = []
    for t in entry.get("tables") or []:
        source = f"{t['schema']}.{t['table']}"
        bronze = str(t["path"])
        schema, _, name = bronze.partition(".")
        to_bronze[source] = bronze
        tables.append(
            {
                "schema": schema,
                "table": name,
                "path": bronze,
                "truncated": bool(t.get("truncated")),
                "source_table": source,
            }
        )
    pks = {
        to_bronze[src]: list(cols)
        for src, cols in (entry.get("primary_keys") or {}).items()
        if src in to_bronze
    }
    fks: list[dict[str, Any]] = []
    unlanded: list[dict[str, str]] = []
    for fk in entry.get("foreign_keys") or []:
        child, parent = str(fk["from_table"]), str(fk["to_table"])
        if child in to_bronze and parent in to_bronze:
            fks.append(
                {
                    "name": str(fk["name"]),
                    "from_table": to_bronze[child],
                    "from_column": str(fk["from_column"]),
                    "to_table": to_bronze[parent],
                    "to_column": str(fk["to_column"]),
                }
            )
        else:
            unlanded.append({"name": str(fk["name"]), "from_table": child, "to_table": parent})
    return {
        "source": str(entry.get("source") or ""),
        "tables": tables,
        "primary_keys": pks,
        "foreign_keys": fks,
        "unlanded_links": _dedupe(unlanded),
    }


def _dedupe(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[tuple[tuple[str, str], ...]] = set()
    out: list[dict[str, str]] = []
    for row in rows:
        key = tuple(sorted(row.items()))
        if key not in seen:
            seen.add(key)
            out.append(row)
    return out


def ontology_from_catalog(catalog: Mapping[str, Any]) -> Ontology:
    """Objects from keyed tables, links from declared FKs only. Nothing verified yet."""
    return from_manifest(dict(catalog), relation_for=lambda schema, table: f"{schema}.{table}")


def _attributes(con: Any, relation: str) -> list[dict[str, str]]:
    rows = con.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall()
    return [
        {"name": str(r[0]), "type": str(r[1])} for r in rows if str(r[0]) not in PROVENANCE_COLUMNS
    ]


def derive_and_verify(
    catalog: Mapping[str, Any], *, warehouse: Path
) -> tuple[dict[str, Any], list[Violation]]:
    """Build the ontology from ``catalog`` and measure it against bronze.

    Returns the storable body and the violations. Never raises on a bad
    source: an unreadable relation is a ``relation_readable`` violation from
    ``verify()`` itself, which leaves that subject unusable.
    """
    con = connect_file(Path(warehouse))
    try:
        from dms_executor import link_evidence

        if link_evidence.enabled():
            # ONTO-EVIDENCE-01. Flag off, the declared catalog is used as is.
            catalog = link_evidence.enrich(catalog, con)
        onto = ontology_from_catalog(catalog)
        violations = onto.verify(con)
        attributes: dict[str, list[dict[str, str]]] = {}
        for name, obj in onto.objects.items():
            try:
                attributes[name] = _attributes(con, obj.relation)
            except Exception:  # noqa: BLE001 - verify() already named it
                attributes[name] = []
    finally:
        con.close()
    return describe_body(catalog, onto, attributes), violations


def _link_body(link: Any, orphan: Any, basis: str | None = None) -> dict[str, Any]:
    """One stored link. Orphan keys are added only when a disclosure was measured."""
    row: dict[str, Any] = {
        "from": link.from_object,
        "from_columns": list(link.from_columns),
        "to": link.to_object,
        "to_columns": list(link.to_columns),
        "one_to_one": link.one_to_one,
        "cardinality": link.cardinality,
        "max_fanout": link.max_fanout,
    }
    if basis:
        row["basis"] = basis
    if isinstance(orphan, dict):
        row["orphan_rows"] = int(orphan.get("orphan_rows") or 0)
        row["orphan_status"] = "verified_with_orphans"
        row["exclude_line"] = str(orphan.get("line") or "")
    return row


def describe_body(
    catalog: Mapping[str, Any],
    onto: Ontology,
    attributes: Mapping[str, list[dict[str, str]]],
) -> dict[str, Any]:
    source_of = {str(t["path"]): str(t.get("source_table") or "") for t in catalog["tables"]}
    basis_of: dict[str, str] = {}
    for fk in catalog.get("foreign_keys") or []:
        if isinstance(fk, Mapping) and fk.get("basis") and fk.get("name"):
            basis_of[str(fk["name"])] = str(fk["basis"])
            basis_of[f"{fk['name']}@{fk.get('from_table', '')}"] = str(fk["basis"])
    keyed = set(onto.objects)
    body: dict[str, Any] = {
        "catalog": dict(catalog),
        "objects": {
            name: {
                "relation": obj.relation,
                "source_table": source_of.get(name, ""),
                "key": list(obj.key),
                "attributes": list(attributes.get(name, [])),
            }
            for name, obj in sorted(onto.objects.items())
        },
        "links": {
            name: _link_body(
                link,
                (onto.__dict__.get("_orphan_links") or {}).get(name),
                basis=basis_of.get(name),
            )
            for name, link in sorted(onto.links.items())
        },
        # Never derived. Declared measures arrive through a steward (NEEDS_FOUNDER).
        "measures": {},
        # Landed tables that are not objects. Flag off, a table with no primary
        # key is here. Flag on, a key-less child of a declared foreign key is
        # an object with an empty key instead, and its links are measured.
        "unkeyed_tables": sorted(
            str(t["path"]) for t in catalog["tables"] if t["path"] not in keyed
        ),
        "unlanded_links": list(catalog.get("unlanded_links") or []),
    }
    if catalog.get("proposed_links"):
        body["proposed_links"] = list(catalog["proposed_links"])
    for extra in ("steward_questions", "column_facts"):
        if catalog.get(extra):
            body[extra] = catalog[extra]
    return body


def catalog_fingerprint(body: Mapping[str, Any]) -> str:
    tables = [
        SchemaTable(
            name=name,
            columns=tuple(SchemaColumn(a["name"], a["type"]) for a in spec.get("attributes") or []),
            primary_key=tuple(spec.get("key") or ()),
        )
        for name, spec in (body.get("objects") or {}).items()
    ]
    fks = [
        SchemaForeignKey(
            name=name,
            from_table=spec["from"],
            from_columns=tuple(spec["from_columns"]),
            to_table=spec["to"],
            to_columns=tuple(spec["to_columns"]),
        )
        for name, spec in (body.get("links") or {}).items()
    ]
    return schema_fingerprint(tables, fks)


def source_identity(
    kind: str, host: str, database: str, catalog: Mapping[str, Any]
) -> SourceIdentity:
    """Kind + host + database + the source schemas that landed. No credentials."""
    schemas = sorted(
        {str(t.get("source_table") or "").partition(".")[0] for t in catalog.get("tables") or []}
        - {""}
    )
    return SourceIdentity(kind=kind, host=host, database=database, schema=",".join(schemas) or "-")


def _violation_rows(violations: Sequence[Violation]) -> list[dict[str, str]]:
    return [{"check": v.check, "subject": v.subject, "detail": v.detail} for v in violations]


def _link_propose_on() -> bool:
    import os

    return os.environ.get("DMS_ONTO_LINK_PROPOSE", "0").strip() == "1"


def derive_and_store(
    catalog: Mapping[str, Any],
    *,
    space_id: str,
    identity: SourceIdentity,
    warehouse: Path,
    store: OntologyStorePort | None = None,
    actor: UUID | None = None,
) -> dict[str, Any]:
    """Derive, verify, store one snapshot. Returns the customer-facing receipt."""
    sid = space_uuid(space_id)
    if sid is None:
        return {
            "derived": False,
            "reason": "space_id is not a Space this store can version (not a UUID)",
        }
    from dms_executor.join_flags import (
        bind_orphan_space,
        fk_orphan_disclose_enabled,
        reset_orphan_space,
    )

    token = bind_orphan_space(space_id) if fk_orphan_disclose_enabled() else None
    try:
        body, violations = derive_and_verify(catalog, warehouse=warehouse)
    finally:
        if token is not None:
            reset_orphan_space(token)
    if _link_propose_on():
        # Flag on only. Off, body stays the declared catalog derive_and_verify built.
        try:
            from dms_executor.link_propose import propose_links

            proposed, err = propose_links(
                catalog,
                warehouse=warehouse,
                space_id=str(sid),
                actor=actor,
            )
        except Exception as exc:  # noqa: BLE001 - derive still stores the declared ontology
            proposed, err = [], type(exc).__name__
        if proposed:
            body["proposed_links"] = proposed
        if err:
            body["link_propose_error"] = err
    target = store or ontology_store()
    version = target.reconnect(
        space_id=sid,
        identity=identity,
        fingerprint=catalog_fingerprint(body),
        created_by=actor,
    )
    snap = target.record_snapshot(
        version.id,
        body=body,
        violations=_violation_rows(violations),
        verified=not violations,
        actor=actor,
    )
    return {"derived": True, **ontology_view(version, snap)}


_UPLOAD_GENERIC_KEYS = frozenset({"id", "pk", "rowid", "key"})
_UPLOAD_IRREGULAR = {"people": "person", "children": "child"}
_UPLOAD_SHEET_SUFFIX = re.compile(r"_(?:sheet|tab|data|page|table)\d*$", re.IGNORECASE)


def _upload_alnum(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _upload_singular(word: str) -> str:
    n = _upload_alnum(word)
    if n in _UPLOAD_IRREGULAR:
        return _UPLOAD_IRREGULAR[n]
    if len(n) > 3 and n.endswith("ies"):
        return n[:-3] + "y"
    if len(n) > 1 and n.endswith("s") and not n.endswith("ss"):
        return n[:-1]
    return n


def _upload_key_stem(col: str) -> str | None:
    n = _upload_alnum(col)
    if n in _UPLOAD_GENERIC_KEYS:
        return None
    if n in {"sku", "skus"}:
        return "sku"
    for suf in ("ids", "id", "keys", "key", "codes", "code", "skus", "sku", "num", "nbr", "no"):
        if n.endswith(suf) and len(n) > len(suf):
            return n[: -len(suf)]
    return None


def _is_key_like_column(col: str) -> bool:
    n = _upload_alnum(col)
    if n in _UPLOAD_GENERIC_KEYS or n in {"sku", "code"}:
        return True
    return _upload_key_stem(col) is not None


def _upload_entity_stems(table_path: str) -> tuple[set[str], set[str]]:
    """Return ``(primary_stems, tail_stems)`` for an uploaded bronze table."""
    bare = table_path.split(".")[-1]
    cleaned = _UPLOAD_SHEET_SUFFIX.sub("", bare)
    primary = {_upload_alnum(cleaned), _upload_singular(cleaned)} - {""}
    tokens = [t for t in re.split(r"[^A-Za-z0-9]+", cleaned) if t]
    tail: set[str] = set()
    if len(tokens) >= 2:
        last = tokens[-1]
        tail = {_upload_alnum(last), _upload_singular(last)} - {""}
    return primary, tail


def derive_upload_catalog(
    space_id: str, *, warehouse: Path | None = None
) -> dict[str, Any] | None:
    """Build a draft upload catalog from column names, key uniqueness, and value overlap."""
    from dms_core.pii import classify_column

    from dms_executor.bronze import list_bronze_tables
    from dms_executor.demo_warehouse import warehouse_path
    from dms_executor.duckdb_scalar import scalar_int
    from dms_executor.link_inclusion import COVERAGE_MIN, key_family, quote_ident, relation_sql

    db = Path(warehouse or warehouse_path())
    if not db.is_file():
        return None
    rows = list_bronze_tables(path=db, space_id=space_id)
    upload_rows = [
        r
        for r in rows
        if str(r.get("source_kind") or "file") in {"file", "file_group"}
    ]
    if not upload_rows:
        return None
    present = {str(r["table"]) for r in upload_rows}
    chosen = [
        r
        for r in upload_rows
        if not (r.get("group_table") and str(r["group_table"]) in present)
    ]
    if not chosen:
        chosen = upload_rows

    con = connect_serving(db)
    try:
        tables_meta: list[dict[str, Any]] = []
        prof: dict[str, dict[str, Any]] = {}
        primary_keys: dict[str, list[str]] = {}

        for entry in chosen:
            path = str(entry["table"])
            schema, _, name = path.partition(".")
            if not name:
                schema, name = "bronze", path
                path = f"bronze.{name}"
            rel = relation_sql(path)
            try:
                total_rows = scalar_int(con.execute(f"SELECT COUNT(*) FROM {rel}").fetchone())
                described = con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()
            except Exception:  # noqa: BLE001
                continue

            tables_meta.append(
                {
                    "schema": schema,
                    "table": name,
                    "path": path,
                    "truncated": bool(entry.get("truncated")),
                    "source_table": str(entry.get("source") or path),
                }
            )
            col_stats: dict[str, dict[str, Any]] = {}
            for col_row in described:
                cname, ctype = str(col_row[0]), str(col_row[1])
                if cname in PROVENANCE_COLUMNS or cname.startswith("_"):
                    continue
                fam = key_family(ctype)
                if fam is None:
                    continue
                sample_vals = [
                    str(v[0])[:40]
                    for v in con.execute(
                        f"SELECT DISTINCT {quote_ident(cname)} FROM {rel} "
                        f"WHERE {quote_ident(cname)} IS NOT NULL LIMIT 5"
                    ).fetchall()
                ]
                pii_kind = classify_column(cname, sample_vals, table=path)
                if pii_kind and not _is_key_like_column(cname):
                    continue
                nd_row = con.execute(
                    f"SELECT COUNT(*) - COUNT({quote_ident(cname)}), "
                    f"COUNT(DISTINCT {quote_ident(cname)}) FROM {rel}"
                ).fetchone()
                nulls, distinct = (int(nd_row[0]), int(nd_row[1])) if nd_row else (0, 0)
                col_stats[cname] = {
                    "type": ctype,
                    "family": fam,
                    "nulls": int(nulls),
                    "distinct": int(distinct),
                }
            prof[path] = {"rows": total_rows, "columns": col_stats}

            primary_stems, tail_stems = _upload_entity_stems(path)
            all_stems = primary_stems | tail_stems
            unique_cols = [
                cname
                for cname, st in col_stats.items()
                if total_rows > 0
                and st["nulls"] == 0
                and st["distinct"] == total_rows
                and _is_key_like_column(cname)
            ]
            if unique_cols:
                unique_cols.sort(
                    key=lambda c: (
                        0
                        if (_upload_key_stem(c) in primary_stems)
                        else (1 if (_upload_key_stem(c) in all_stems) else 2),
                        0 if _upload_key_stem(c) is not None else 1,
                    )
                )
                primary_keys[path] = [unique_cols[0]]
            else:
                key_candidates = [
                    cname
                    for cname, st in col_stats.items()
                    if total_rows > 0 and st["nulls"] == 0 and _is_key_like_column(cname)
                ][:4]
                comp_found: list[str] = []
                for i in range(len(key_candidates)):
                    for j in range(i + 1, len(key_candidates)):
                        c1, c2 = key_candidates[i], key_candidates[j]
                        d_pair = scalar_int(
                            con.execute(
                                f"SELECT COUNT(DISTINCT ({quote_ident(c1)}, {quote_ident(c2)})) "
                                f"FROM {rel}"
                            ).fetchone()
                        )
                        if d_pair == total_rows:
                            comp_found = [c1, c2]
                            break
                    if comp_found:
                        break
                primary_keys[path] = comp_found

        if not tables_meta:
            return None

        # Unique tail-stem ownership so e.g. order_id resolves to sales_orders
        # while order_lines resolves to line.
        stem_owners: dict[str, list[str]] = {}
        for path in prof:
            p_stems, t_stems = _upload_entity_stems(path)
            for s in p_stems | t_stems:
                stem_owners.setdefault(s, []).append(path)

        foreign_keys: list[dict[str, Any]] = []
        proposed_links: list[dict[str, Any]] = []
        for child, cinfo in sorted(prof.items()):
            child_pk = primary_keys.get(child, [])
            for ccol, cst in cinfo["columns"].items():
                distinct_c = cst["distinct"]
                if distinct_c < 1 or child_pk == [ccol]:
                    continue
                c_stem = _upload_key_stem(ccol)
                candidates_for_col: list[tuple[tuple[int, float], dict[str, Any], bool]] = []
                for parent, pinfo in sorted(prof.items()):
                    if parent == child:
                        continue
                    parent_pk = primary_keys.get(parent, [])
                    if len(parent_pk) != 1:
                        continue
                    pcol = parent_pk[0]
                    pst = pinfo["columns"].get(pcol)
                    if pst is None or pst["family"] != cst["family"]:
                        continue
                    if (
                        _upload_alnum(ccol) in _UPLOAD_GENERIC_KEYS
                        and _upload_alnum(pcol) in _UPLOAD_GENERIC_KEYS
                    ):
                        continue
                    p_stems, t_stems = _upload_entity_stems(parent)
                    same_name = ccol.lower() == pcol.lower() and _is_key_like_column(ccol)
                    stem_hit = bool(
                        c_stem
                        and (
                            c_stem in p_stems
                            or (c_stem in t_stems and len(set(stem_owners.get(c_stem, ()))) == 1)
                        )
                    )
                    if not same_name and not stem_hit and not _is_key_like_column(ccol):
                        continue
                    parent_rows = pinfo["rows"]
                    if parent_rows <= 0:
                        continue
                    if not same_name and not stem_hit:
                        if distinct_c < 2 or distinct_c > parent_rows:
                            continue
                        if cst["family"] == "int" and distinct_c < COVERAGE_MIN * parent_rows:
                            continue

                    rel_c = relation_sql(child)
                    rel_p = relation_sql(parent)
                    qc, qp = quote_ident(ccol), quote_ident(pcol)
                    matched = scalar_int(
                        con.execute(
                            f"SELECT COUNT(*) FROM (SELECT DISTINCT {qc} AS v "
                            f"FROM {rel_c} WHERE {qc} IS NOT NULL) c "
                            f"WHERE c.v IN (SELECT {qp} FROM {rel_p} WHERE {qp} IS NOT NULL)"
                        ).fetchone()
                    )
                    if matched <= 0:
                        continue
                    missing = scalar_int(
                        con.execute(
                            f"SELECT COUNT(*) FROM {rel_c} c WHERE c.{qc} IS NOT NULL "
                            f"AND NOT EXISTS (SELECT 1 FROM {rel_p} p WHERE p.{qp} = c.{qc})"
                        ).fetchone()
                    )
                    named = same_name or stem_hit
                    if missing > 0 and not named:
                        continue
                    kind_label = (
                        "name+unique+inclusion"
                        if (named and missing == 0)
                        else (
                            "name+unique+overlap"
                            if named
                            else "uniqueness+inclusion"
                        )
                    )
                    basis = f"{kind_label}({matched}/{distinct_c})"
                    link_name = ident_safe(
                        f"{child.split('.')[-1]}_{ccol}_to_{parent.split('.')[-1]}"[:48]
                    )
                    coverage = round(distinct_c / max(parent_rows, 1), 4)
                    present_rows = cinfo["rows"] - cst["nulls"]
                    fanout = round(present_rows / max(distinct_c, 1), 3)
                    score = (1 if named else 0, coverage)
                    candidates_for_col.append(
                        (
                            score,
                            {
                                "name": link_name,
                                "from_table": child,
                                "from_column": ccol,
                                "to_table": parent,
                                "to_column": pcol,
                                "basis": basis,
                                "coverage": coverage,
                                "fanout": fanout,
                                "orphan_rows": missing,
                            },
                            missing == 0,
                        )
                    )
                if not candidates_for_col:
                    continue
                has_named = any(sc[0] == 1 for sc, _, _ in candidates_for_col)
                filtered = [
                    item
                    for item in candidates_for_col
                    if (not has_named or item[0][0] == 1)
                ]
                best_score = max(sc for sc, _, _ in filtered)
                for sc, spec, intact in filtered:
                    if sc != best_score:
                        continue
                    if intact:
                        foreign_keys.append(
                            {
                                "name": spec["name"],
                                "from_table": spec["from_table"],
                                "from_column": spec["from_column"],
                                "to_table": spec["to_table"],
                                "to_column": spec["to_column"],
                                "basis": spec["basis"],
                            }
                        )
                    else:
                        proposed_links.append(
                            {
                                "name": spec["name"],
                                "from": spec["from_table"],
                                "from_columns": [spec["from_column"]],
                                "to": spec["to_table"],
                                "to_columns": [spec["to_column"]],
                                "cardinality": "many_to_one",
                                "max_fanout": spec["fanout"],
                                "status": "unverified",
                                "coverage": spec["coverage"],
                                "fanout": spec["fanout"],
                                "basis": spec["basis"],
                                "violations": [
                                    {
                                        "check": "fk_intact",
                                        "subject": spec["name"],
                                        "detail": (
                                            f"{spec['orphan_rows']} child rows miss parent key"
                                        ),
                                    }
                                ],
                            }
                        )
    finally:
        con.close()

    out: dict[str, Any] = {
        "source": f"upload://{space_id}",
        "tables": tables_meta,
        "primary_keys": primary_keys,
        "foreign_keys": foreign_keys,
        "unlanded_links": [],
    }
    if proposed_links:
        out["proposed_links"] = proposed_links
    return out


# --------------------------------------------------------------------------
# show
# --------------------------------------------------------------------------


def ontology_view(version: OntologyVersion, snap: OntologySnapshot) -> dict[str, Any]:
    """Objects and links with verified/unverified status and the violation that failed.

    A subject is ``verified`` only when the latest measurement found nothing
    against it AND (for a link) a cardinality was measured. ``status`` of a
    proposed version says plainly that it is not what answers yet.
    """
    failed: dict[str, list[dict[str, str]]] = {}
    for v in snap.violations:
        failed.setdefault(v["subject"], []).append(v)
    body = snap.body
    objects = []
    for name, spec in sorted((body.get("objects") or {}).items()):
        bad = failed.get(name, [])
        objects.append(
            {
                "name": name,
                "source_table": spec.get("source_table") or "",
                "key": list(spec.get("key") or []),
                "attributes": list(spec.get("attributes") or []),
                "status": "unverified" if bad else "verified",
                "violations": bad,
            }
        )
    for name in body.get("unkeyed_tables") or []:
        objects.append(
            {
                "name": name,
                "source_table": "",
                "key": [],
                "attributes": [],
                "status": "unverified",
                "violations": [
                    {
                        "check": "no_primary_key",
                        "subject": name,
                        "detail": "the source declares no primary key, so no row "
                        "identity and no join through this table can be verified",
                    }
                ],
            }
        )
    links = []
    for name, spec in sorted((body.get("links") or {}).items()):
        bad = failed.get(name, [])
        endpoint_bad = [v for o in (spec["from"], spec["to"]) for v in failed.get(o, [])]
        measured = spec.get("cardinality") in {"many_to_one", "many_to_many"}
        ok = not bad and not endpoint_bad and measured
        status = "verified" if ok else "unverified"
        if ok and spec.get("orphan_status") == "verified_with_orphans":
            status = "verified_with_orphans"
        shown = {
            "name": name,
            "from": spec["from"],
            "from_columns": list(spec["from_columns"]),
            "to": spec["to"],
            "to_columns": list(spec["to_columns"]),
            "cardinality": spec.get("cardinality"),
            "max_fanout": spec.get("max_fanout"),
            "status": status,
            "violations": bad or endpoint_bad,
        }
        if status == "verified_with_orphans":
            shown["orphan_rows"] = spec.get("orphan_rows")
            shown["exclude_line"] = spec.get("exclude_line")
        if spec.get("basis"):
            shown["basis"] = spec["basis"]
        links.append(shown)
    for spec in body.get("proposed_links") or []:
        if not isinstance(spec, dict):
            continue
        prop = {
            "name": spec.get("name") or "",
            "from": spec.get("from") or "",
            "from_columns": list(spec.get("from_columns") or []),
            "to": spec.get("to") or "",
            "to_columns": list(spec.get("to_columns") or []),
            "cardinality": spec.get("cardinality"),
            "max_fanout": spec.get("max_fanout"),
            "status": "unverified",
            "coverage": spec.get("coverage"),
            "fanout": spec.get("fanout"),
            "item_id": spec.get("item_id"),
            "violations": list(spec.get("violations") or []),
        }
        if spec.get("basis"):
            prop["basis"] = spec["basis"]
        links.append(prop)
    for fk in body.get("unlanded_links") or []:
        links.append(
            {
                "name": fk["name"],
                "from": fk["from_table"],
                "from_columns": [],
                "to": fk["to_table"],
                "to_columns": [],
                "cardinality": "unverified",
                "max_fanout": 0,
                "status": "unverified",
                "violations": [
                    {
                        "check": "not_landed",
                        "subject": fk["name"],
                        "detail": "an end of this declared foreign key was not "
                        "ingested into the Space, so it cannot be measured",
                    }
                ],
            }
        )
    extra = {k: body[k] for k in ("steward_questions", "column_facts") if body.get(k)}
    return {
        **extra,
        "version_id": str(version.id),
        "version_status": version.status,
        "answers_asks": version.status == "active",
        "source": {
            "kind": version.identity.kind,
            "host": version.identity.host,
            "database": version.identity.database,
            "schema": version.identity.schema,
        },
        "measured_at": snap.measured_at.isoformat(),
        "verified": snap.verified,
        "objects": objects,
        "links": links,
        "measures": [],
        "measures_note": "no measures are derived; a question needing one abstains "
        "no_declared_measure until a steward declares it",
    }


def space_ontology_views(
    space_id: str, store: OntologyStorePort | None = None
) -> list[dict[str, Any]]:
    """Every source's active and proposed ontology for one Space, latest measurement each."""
    sid = space_uuid(space_id)
    if sid is None:
        return []
    target = store or ontology_store()
    out: list[dict[str, Any]] = []
    seen: set[UUID] = set()
    for active in target.active_for_space(sid):
        for version in target.list_versions(sid, active.identity):
            if version.id in seen or version.status == "superseded":
                continue
            seen.add(version.id)
            snap = target.latest_snapshot(version.id)
            if snap is not None:
                out.append(ontology_view(version, snap))
    return out


# --------------------------------------------------------------------------
# load for the ask path
# --------------------------------------------------------------------------


def stored_catalogs(space_id: str, store: OntologyStorePort | None = None) -> list[dict[str, Any]]:
    """The catalog of every active version's latest snapshot for this Space."""
    sid = space_uuid(space_id)
    if sid is None:
        return []
    target = store or ontology_store()
    out: list[dict[str, Any]] = []
    for version in target.active_for_space(sid):
        snap = target.latest_snapshot(version.id)
        if snap is not None and isinstance(snap.body.get("catalog"), dict):
            out.append(snap.body["catalog"])
    return out


def stored_catalogs_by_source(
    space_id: str, store: OntologyStorePort | None = None
) -> list[tuple[SourceIdentity, dict[str, Any]]]:
    """``(identity, catalog)`` per active version, for a re-derive without credentials."""
    sid = space_uuid(space_id)
    if sid is None:
        return []
    target = store or ontology_store()
    out: list[tuple[SourceIdentity, dict[str, Any]]] = []
    for version in target.active_for_space(sid):
        snap = target.latest_snapshot(version.id)
        if snap is not None and isinstance(snap.body.get("catalog"), dict):
            out.append((version.identity, snap.body["catalog"]))
    return out


def merge_catalogs(catalogs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    merged: dict[str, Any] = {
        "source": "",
        "tables": [],
        "primary_keys": {},
        "foreign_keys": [],
        "unlanded_links": [],
    }
    for cat in catalogs:
        merged["tables"].extend(cat.get("tables") or [])
        merged["primary_keys"].update(cat.get("primary_keys") or {})
        merged["foreign_keys"].extend(cat.get("foreign_keys") or [])
        merged["unlanded_links"].extend(cat.get("unlanded_links") or [])
    return merged


def load_space_ontology(
    space_id: str | None, store: OntologyStorePort | None = None
) -> Ontology | None:
    """The Space's stored ontology, unverified until the ask path re-measures it.

    Rebuilt from the stored catalog and left ``verified=False`` on purpose:
    ``maybe_generative_ask`` then runs ``verify()`` against the bronze rows as
    they are now, so a link that broke after the last derive is refused today,
    not trusted from yesterday's snapshot. None when the Space has none.
    Raises when the store cannot be read; the caller names that abstain.
    """
    if space_uuid(space_id) is None:
        return None
    catalogs = stored_catalogs(str(space_id), store)
    if not catalogs:
        return None
    onto = ontology_from_catalog(merge_catalogs(catalogs))
    if not onto.objects:
        return None
    from dms_executor.link_propose import apply_approved_links

    apply_approved_links(onto, str(space_id))
    return onto


# --------------------------------------------------------------------------
# the catalog Cortex receives
# --------------------------------------------------------------------------


#: Cortex ``caller_ontology`` limits (MAX_ONTOLOGY_BYTES, MAX_LINKS), with headroom.
WIRE_MAX_BYTES = 60 * 1024
WIRE_MAX_LINKS = 256


def budget_space_block(space: Mapping[str, Any], *, used: int) -> dict[str, Any]:
    """Objects, then links, while the whole body stays inside Cortex's limits.

    The DMS join rule still reads the full ontology; only what Cortex is told
    shrinks, and ``space_truncated`` says so.
    """
    out: dict[str, Any] = {
        "objects": {},
        "links": {},
        "measures": dict(space.get("measures") or {}),
        "verified": bool(space.get("verified")),
    }
    size = used + len(json.dumps(out)) + 64
    cut = False
    for key, limit in (("objects", None), ("links", WIRE_MAX_LINKS)):
        for name, spec in (space.get(key) or {}).items():
            cost = len(json.dumps({name: spec})) + 2
            if size + cost > WIRE_MAX_BYTES or (limit is not None and len(out[key]) >= limit):
                cut = True
                continue
            out[key][name] = spec
            size += cost
    if cut:
        out["space_truncated"] = True
    return out


#: SILENT-CAPS-01: how many cut names ``space_block_cut`` lists per kind.
SPACE_CUT_SHOWN = 10


def space_block_cut(space: Mapping[str, Any], sent: Mapping[str, Any]) -> dict[str, Any]:
    """SILENT-CAPS-01: the objects and links ``budget_space_block`` kept from Cortex.

    ``{}`` when nothing was cut. Otherwise ``objects`` and/or ``links``, each
    ``{count, first}`` with up to ``SPACE_CUT_SHOWN`` names. Names only. Cortex
    is still sent only the ``space_truncated`` flag; this is for the envelope.
    """
    out: dict[str, Any] = {}
    for key in ("objects", "links"):
        kept = sent.get(key) or {}
        missing = [str(name) for name in (space.get(key) or {}) if name not in kept]
        if missing:
            out[key] = {"count": len(missing), "first": missing[:SPACE_CUT_SHOWN]}
    return out


def _wire_id(name: str) -> str | None:
    """A link id Cortex will accept (one identifier part), or None."""
    if unicode_ident_enabled() and has_non_ascii(name):
        landed = ident_safe(name)
        return landed if _IDENT.fullmatch(landed) else None
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if cleaned and cleaned[0].isdigit():
        cleaned = "_" + cleaned
    return cleaned if _IDENT.fullmatch(cleaned or "") else None


def _table_ok(name: str) -> bool:
    parts = name.split(".")
    return 1 <= len(parts) <= 2 and all(_IDENT.fullmatch(p) for p in parts)


def usable_links(onto: Ontology, violations: Sequence[Violation]) -> dict[str, Any]:
    """Links a join may use: measured many-to-one, no violation on it or its ends."""
    failed = {v.subject for v in violations}
    return {
        name: link
        for name, link in onto.links.items()
        if link.cardinality == "many_to_one"
        and name not in failed
        and link.from_object not in failed
        and link.to_object not in failed
    }


def space_catalog(
    onto: Ontology, violations: Sequence[Violation], allowed: set[str]
) -> dict[str, Any]:
    """``objects`` (keys), verified ``links``, declared ``measures`` for Cortex.

    Only objects this turn may read (``allowed``) and only links whose both
    ends are among them: a grant narrows the ontology as it narrows the tables.
    A failed object is not sent as an object; a failed link is not sent.
    """
    failed = {v.subject for v in violations}
    granted = {t.lower() for t in allowed}
    objects = {
        name: {"key": list(obj.key)}
        for name, obj in onto.objects.items()
        if name.lower() in granted
        and name not in failed
        and _table_ok(name)
        and all(_IDENT.fullmatch(k) for k in obj.key)
    }
    links: dict[str, Any] = {}
    for name, link in usable_links(onto, violations).items():
        wire = _wire_id(name)
        if wire is None or link.from_object not in objects or link.to_object not in objects:
            continue
        base, n = wire, 2
        while wire in links:  # fk-a / fk_a / fk.a must not overwrite one another
            wire, n = f"{base}_{n}", n + 1
        links[wire] = {
            "from": link.from_object,
            "to": link.to_object,
            "cardinality": link.cardinality,
        }
    measures = {
        name: {"grain": m.grain, "description": m.description}
        for name, m in onto.measures.items()
        if m.grain in objects and _IDENT.fullmatch(name)
    }
    return {
        "objects": objects,
        "links": links,
        "measures": measures,
        "verified": bool(onto.objects) and not violations,
    }


# --------------------------------------------------------------------------
# refuse a join that is not a verified link
# --------------------------------------------------------------------------


def _source_label(src: Any) -> str | None:
    if isinstance(src, exp.Table):
        parts = [p for p in (src.db, src.name) if p]
        return ".".join(parts).lower()
    return None


def relation_columns(
    onto: Ontology, warehouse: Path | None, extra: Sequence[str] = ()
) -> dict[str, set[str]]:
    """Lower-cased columns of every object's relation (and ``extra``), read now.

    Raises when the lake cannot be opened; the caller names that abstain.
    """
    out: dict[str, set[str]] = {}
    if warehouse is None or not Path(warehouse).is_file():
        return out
    relations = {obj.name.lower(): obj.relation for obj in onto.objects.values()}
    for name in extra:
        relations.setdefault(str(name).lower(), str(name))
    # Read-only serving cursor: a write lease fails while an ask holds a read.
    con = connect_serving(Path(warehouse))
    try:
        for label, relation in relations.items():
            try:
                rows = con.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall()
            except Exception:  # noqa: BLE001 - unresolvable columns fail closed later
                continue
            out[label] = {str(r[0]).lower() for r in rows}
    finally:
        con.close()
    return out


class _Refuse(Exception):
    """One join-rule refusal; ``str()`` is the tail after ``unverified_join:``."""


#: A node is one source of one scope: (id(scope), lower-cased alias). A second
#: copy of a relation under another alias is another node (self-join fan-out).
_Node = tuple[int, str]


def _sources(scope: Scope) -> dict[str, Any]:
    """Scope sources by lower-cased alias (DuckDB binds aliases case-insensitively)."""
    return {str(k).lower(): v for k, v in scope.sources.items()}


def _chain(scope: Scope) -> list[Scope]:
    out: list[Scope] = []
    cur: Scope | None = scope
    while cur is not None:
        out.append(cur)
        cur = cur.parent
    return out


def _local(node: exp.Expression, scope: Scope) -> bool:
    """Whether ``node`` belongs to this scope's own query, not a nested one."""
    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.Query):
            return parent is scope.expression
        parent = parent.parent
    return False


def _star_table(inner: Scope) -> str | None:
    """The one real relation a ``SELECT *`` derived source exposes, else None."""
    select = inner.expression
    if not isinstance(select, exp.Select):
        return None
    if not any(isinstance(p, exp.Star) for p in select.expressions):
        return None
    srcs = list(inner.sources.values())
    if len(srcs) != 1:
        return None
    return _source_label(srcs[0])


def _may_have(src: Any, name: str, columns_of: Mapping[str, set[str]]) -> bool | None:
    """True/False when known, None when this source's columns cannot be known."""
    label = _source_label(src)
    if label is not None:
        cols = columns_of.get(label)
        return None if cols is None else name in cols
    if isinstance(src, Scope):
        select = src.expression
        if isinstance(select, exp.Union):
            unioned = _same_shape_union_tables(select, columns_of)
            return None if unioned is None else (name in unioned[1])
        if not isinstance(select, exp.Select):
            return None
        names = {str(p.alias_or_name).lower() for p in select.expressions}
        if name in names:
            return True
        star = _star_table(src)
        if any(isinstance(p, exp.Star) for p in select.expressions):
            if star is None or star not in columns_of:
                return None
            return name in columns_of[star]
        return False
    return None


def _owner(col: exp.Column, scope: Scope, columns_of: Mapping[str, set[str]]) -> tuple[Scope, str]:
    """The (scope, alias) a column reads. Raises ``_Refuse`` when not provable."""
    name = col.name.lower()
    qualifier = str(col.table or "").lower()
    for sc in _chain(scope):
        srcs = _sources(sc)
        if qualifier:
            if qualifier in srcs:
                return sc, qualifier
            continue
        known = [a for a, src in srcs.items() if _may_have(src, name, columns_of) is True]
        unknown = [a for a, src in srcs.items() if _may_have(src, name, columns_of) is None]
        if len(known) == 1 and not unknown:
            return sc, known[0]
        if known or unknown:
            if len(srcs) == 1:
                return sc, next(iter(srcs))
            raise _Refuse("column_unresolved")
    raise _Refuse("column_unresolved")


def _real(
    sc: Scope, alias: str, name: str, columns_of: Mapping[str, set[str]], depth: int = 0
) -> tuple[str, str]:
    """(real relation, column) behind ``alias.name``, through derived tables/CTEs."""
    if depth > 8:
        raise _Refuse("column_unresolved")
    src = _sources(sc)[alias]
    label = _source_label(src)
    if label is not None:
        if name not in columns_of.get(label, set()):
            raise _Refuse("column_unresolved")
        return label, name
    if isinstance(src, Scope) and isinstance(src.expression, exp.Union):
        unioned = _same_shape_union_tables(src.expression, columns_of)
        if unioned is not None and name in unioned[1]:
            return unioned[0], name
    if isinstance(src, Scope) and isinstance(src.expression, exp.Select):
        for proj in src.expression.expressions:
            if isinstance(proj, exp.Star):
                continue
            if str(proj.alias_or_name).lower() != name:
                continue
            inner = proj.this if isinstance(proj, exp.Alias) else proj
            if not isinstance(inner, exp.Column):
                raise _Refuse("column_unresolved")
            osc, oalias = _owner(inner, src, columns_of)
            return _real(osc, oalias, inner.name.lower(), columns_of, depth + 1)
        star = _star_table(src)
        if star is not None and name in columns_of.get(star, set()):
            return star, name
    raise _Refuse("column_unresolved")


def _conjuncts(node: exp.Expression | None) -> list[exp.Expression]:
    if node is None:
        return []
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.And):
        return _conjuncts(node.this) + _conjuncts(node.expression)
    return [node]


def _top_queries(node: exp.Expression) -> list[exp.Expression]:
    """Subqueries directly inside ``node`` (not nested in another subquery)."""
    out: list[exp.Expression] = []
    for q in node.find_all(exp.Query):
        parent = q.parent
        nested = False
        while parent is not None and parent is not node:
            if isinstance(parent, exp.Query):
                nested = True
                break
            parent = parent.parent
        if not nested:
            out.append(q)
    return out


def _inner_select(q: exp.Expression) -> exp.Select | None:
    while isinstance(q, exp.Subquery):
        q = q.this
    return q if isinstance(q, exp.Select) else None


_SET_OPS = (exp.Union, exp.Except, exp.Intersect)
_COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)


def _unwrap(proj: exp.Expression) -> exp.Expression:
    return proj.this if isinstance(proj, exp.Alias) else proj


def _under_predicate(node: exp.Expression, stop: exp.Expression) -> bool:
    parent = node.parent
    while parent is not None and parent is not stop:
        if isinstance(parent, exp.Predicate):
            return True
        parent = parent.parent
    return False


def _arg_names(node: exp.Expression) -> set[str]:
    """Present sqlglot arg keys. 27 uses ``from``/``with``; 30 uses ``from_``/``with_``."""
    names = {k for k, v in node.args.items() if v}
    if "from_" in names:
        names.discard("from_")
        names.add("from")
    if "with_" in names:
        names.discard("with_")
        names.add("with")
    return names


def _from_items(select: exp.Select) -> list[exp.Expression] | None:
    """What this SELECT's FROM and JOIN clauses name, or None if a JOIN is opaque.

    A comma FROM is a JOIN in the AST. Scope sources are not this list: a scope
    also lists every CTE visible to it, used or not.
    """
    items: list[exp.Expression] = []
    frm = select.args.get("from") or select.args.get("from_")
    if isinstance(frm, exp.From):
        if frm.this is not None:
            items.append(frm.this)
        items.extend(frm.expressions)
    for join in select.args.get("joins") or []:
        if not isinstance(join, exp.Join) or join.this is None:
            return None
        items.append(join.this)
    return items


def _base_or_cte(item: exp.Expression, ctes: set[str]) -> str | None:
    """``cte:<name>`` or ``base`` when ``item`` is one table, else None.

    A parenthesized table (``FROM (orders)``) is that table. A qualified name
    is a base table: a CTE reference is unqualified.
    """
    table = item
    if isinstance(item, exp.Subquery) and isinstance(item.this, exp.Table):
        table = item.this
    if not isinstance(table, exp.Table) or not isinstance(table.this, exp.Identifier):
        return None
    name = table.name.lower()
    if not table.db and not table.catalog and name in ctes:
        return f"cte:{name}"
    return "base"


def _one_row_constant(item: exp.Expression) -> bool:
    """A parenthesized SELECT with no row source. One row. Not a table read."""
    node: exp.Expression = item
    while isinstance(node, exp.Subquery):
        inner = node.this
        if not isinstance(inner, exp.Expression):
            return False
        node = inner
    if not isinstance(node, exp.Select):
        return False
    if node.args.get("from") or node.args.get("from_") or node.args.get("joins"):
        return False
    if node.find(*_SET_OPS) or node.find(exp.Values) or node.find(exp.Unnest):
        return False
    return True


def _table_key(table: exp.Table) -> str:
    return ".".join(part.lower() for part in (table.catalog, table.db, table.name) if part)


def _cte_names(root: exp.Expression) -> set[str]:
    return {
        str(cte.alias_or_name).lower()
        for cte in root.find_all(exp.CTE)
        if cte.alias_or_name
    }


def _cte_bodies(root: exp.Expression) -> dict[str, exp.Expression]:
    """CTE name -> body. A name defined twice is left out: it cannot be followed."""
    seen: dict[str, list[exp.Expression]] = {}
    for cte in root.find_all(exp.CTE):
        name = str(cte.alias_or_name or "").lower()
        if name and isinstance(cte.this, exp.Expression):
            seen.setdefault(name, []).append(cte.this)
    return {name: bodies[0] for name, bodies in seen.items() if len(bodies) == 1}


def _recursive_self(root: exp.Expression) -> bool:
    """True when a CTE body names itself. The RECURSIVE keyword alone does not."""
    for cte in root.find_all(exp.CTE):
        name = str(cte.alias_or_name or "").lower()
        body = cte.this
        if not name or not isinstance(body, exp.Expression):
            continue
        for table in body.find_all(exp.Table):
            if (
                isinstance(table.this, exp.Identifier)
                and not table.db
                and not table.catalog
                and table.name.lower() == name
            ):
                return True
    return False


def _count_outside_subquery(node: exp.Expression) -> bool:
    """True when ``node`` has a COUNT that is not inside a subquery of ``node``."""
    for count in node.find_all(exp.Count):
        parent = count.parent
        inside = False
        while parent is not None and parent is not node:
            if isinstance(parent, exp.Subquery):
                inside = True
                break
            parent = parent.parent
        if not inside:
            return True
    return False


def _is_scalar_query(node: exp.Expression) -> bool:
    """True when ``node`` is or wraps a scalar SELECT (Subquery or bare paren)."""
    if node.find(exp.Subquery) is not None:
        return True
    cur: exp.Expression | None = node
    while isinstance(cur, exp.Paren):
        cur = cur.this
    return isinstance(cur, exp.Select)


def _times_outer_count(root: exp.Expression) -> bool:
    """A scalar subquery multiplied by the outer row count. One wrong figure.

    ``(SELECT SUM(x) FROM c) * COUNT(*)`` is the total times the row count.
    A ratio ``SUM(n) / (SELECT SUM(n) FROM c)`` has no outer COUNT, so it is
    not this shape.
    """
    for mul in root.find_all(exp.Mul):
        left, right = mul.this, mul.expression
        if not isinstance(left, exp.Expression) or not isinstance(right, exp.Expression):
            continue
        if _is_scalar_query(left) and _count_outside_subquery(right):
            return True
        if _is_scalar_query(right) and _count_outside_subquery(left):
            return True
    return False


def _fromless_select(node: exp.Expression) -> exp.Select | None:
    """Outermost FROM-less Select wrapping a WHERE conjunct, else None."""
    cur: exp.Expression | None = node
    while isinstance(cur, (exp.Paren, exp.Subquery, exp.Not, exp.Alias)):
        nxt = cur.this
        if nxt is None:
            return None
        cur = nxt
    if isinstance(cur, exp.Select) and not (cur.args.get("from") or cur.args.get("from_")):
        return cur
    return None


def _in_query(node: exp.Expression) -> exp.Expression | None:
    """The subquery of ``col IN (SELECT ...)``, else None (a value list is not one)."""
    if not isinstance(node, exp.In):
        return None
    q = node.args.get("query")
    if isinstance(q, exp.Expression):
        return q
    exprs = list(node.expressions or [])
    if len(exprs) != 1 or not isinstance(exprs[0], exp.Expression):
        return None
    inner: exp.Expression = exprs[0]
    probe = inner
    while isinstance(probe, (exp.Paren, exp.Subquery)):
        probe = probe.this
    if isinstance(probe, exp.Query):
        return inner
    return None


def _in_projected_column(q: exp.Expression) -> str | None:
    inner: exp.Expression = q
    while isinstance(inner, (exp.Paren, exp.Subquery)):
        inner = inner.this
    if not isinstance(inner, exp.Select) or len(inner.expressions) != 1:
        return None
    proj = inner.expressions[0]
    if isinstance(proj, exp.Alias):
        proj = proj.this
    return proj.name.lower() if isinstance(proj, exp.Column) else None


def _mismatched_in_subquery(root: exp.Expression) -> bool:
    """``col_a IN (SELECT col_b ...)`` with different column names. One wrong figure.

    ``location_id IN (SELECT cctv_camera_id FROM locations)`` compares two ID
    columns that are not the same key and can serve 0 for a true 5. A matching
    key (same column name) is not this shape. ``IN (1, 2)`` is not a subquery.
    """
    for node in root.find_all(exp.In):
        q = _in_query(node)
        if q is None or not isinstance(node.this, exp.Column):
            continue
        proj = _in_projected_column(q)
        if proj is not None and proj != node.this.name.lower():
            return True
    return False


def _one_row_query(item: exp.Expression, ctes: Mapping[str, exp.Expression]) -> bool:
    """ONE-ROW-01 (F-TBD-139): a derived table or CTE that returns at most one row.

    ``LIMIT 1`` or an aggregate with no GROUP BY (``total_guard.one_row_select``).
    Joined to its own base table it repeats no row there: "the top supplier's
    total" is one read of that table, not a join.
    """
    from dms_executor.total_guard import one_row_select

    node: exp.Expression | None = item
    if isinstance(node, exp.Table) and isinstance(node.this, exp.Identifier):
        if node.db or node.catalog:
            return False
        node = ctes.get(str(node.name).lower())
    while isinstance(node, exp.Subquery):
        node = node.this
    return isinstance(node, exp.Select) and one_row_select(node)


def _one_row_selects(root: exp.Expression) -> set[int]:
    """ids of the SELECTs used as one-row FROM items (CTE bodies or derived tables)."""
    bodies = _cte_bodies(root)
    out: set[int] = set()
    for select in root.find_all(exp.Select):
        for item in _from_items(select) or []:
            if not _one_row_query(item, bodies):
                continue
            node: exp.Expression | None = item
            if isinstance(node, exp.Table):
                node = bodies.get(str(node.name).lower())
            while isinstance(node, exp.Subquery):
                node = node.this
            if isinstance(node, exp.Select):
                out.add(id(node))
    return out


def _within(node: exp.Expression, selects: set[int]) -> bool:
    cur: exp.Expression | None = node
    while cur is not None:
        if id(cur) in selects:
            return True
        cur = cur.parent
    return False


def _row_sources(
    select: exp.Select, ctes: Mapping[str, exp.Expression] | None = None
) -> list[exp.Expression] | None:
    """FROM items that can return more than one row. A one-row constant is not one.

    Nor is a one-row query (ONE-ROW-01), when ``ctes`` (name -> body) is given.
    None when a JOIN is opaque.
    """
    items = _from_items(select)
    if items is None:
        return None
    return [
        item
        for item in items
        if not _one_row_constant(item)
        and not (ctes is not None and _one_row_query(item, ctes))
    ]


def _one_base_tables(root: exp.Expression) -> set[str] | None:
    """The one base table, or None when a FROM joins two multi-row sources.

    A CTE named again from a scalar subquery is still this one table. An
    opaque JOIN or an unknown row source (VALUES, UNNEST) is None.
    """
    ctes = _cte_names(root)
    bodies = _cte_bodies(root)
    selects = list(root.find_all(exp.Select))
    if not selects:
        return None
    bases: set[str] = set()
    for select in selects:
        sources = _row_sources(select, bodies)
        if sources is None or len(sources) > 1:
            return None
        if not sources:
            continue
        item = sources[0]
        kind = _base_or_cte(item, ctes)
        if kind == "base":
            table = item.this if isinstance(item, exp.Subquery) else item
            if isinstance(table, exp.Table):
                bases.add(_table_key(table))
            continue
        if isinstance(kind, str) and kind.startswith("cte:"):
            continue
        if isinstance(item, exp.Subquery) and isinstance(item.this, exp.Select):
            continue
        return None
    return bases


def _one_base_read(root: exp.Expression) -> bool:
    """True for one base table read with no join and no set operation.

    A scalar subquery that reads the same CTE, a one-row constant beside the
    table, and ``WITH RECURSIVE`` that never names itself are this shape.
    A CTE joined to itself, a second multi-row FROM item, a self-referential
    CTE, a set operation, a scalar total multiplied by ``COUNT(*)``, or
    ``col_a IN (SELECT col_b ...)`` with different column names is not.
    """
    if (
        root.find(*_SET_OPS)
        or _recursive_self(root)
        or _times_outer_count(root)
        or _mismatched_in_subquery(root)
    ):
        return False
    bases = _one_base_tables(root)
    return bases is not None and len(bases) == 1


def _renames_columns(alias: exp.TableAlias) -> bool:
    """True when ``alias`` renames the columns of a table, a derived table or a CTE.

    ``(VALUES ...) v(n)``, ``UNNEST(...) u(n)`` and ``generate_series(...) g(n)``
    name their own output: no stored name is hidden, unless a query inside
    reads one.
    """
    if not alias.columns:
        return False
    body = alias.parent
    while isinstance(body, (exp.CTE, exp.Lateral, exp.Subquery)):
        body = body.this
    if not isinstance(body, exp.Expression):
        return True
    own_output = isinstance(body, (exp.Values, exp.Unnest, exp.Func)) or (
        isinstance(body, exp.Table) and not isinstance(body.this, exp.Identifier)
    )
    return not own_output or body.find(exp.Query) is not None


def _stored_reads(root: exp.Expression) -> list[exp.Table]:
    """Each place the statement names a stored table. A CTE name is not one.

    The scopes know which ``t`` is the table when a CTE has the same name. The
    tree adds a name a scope does not list.
    """
    ctes = _cte_names(root)
    found = [
        src
        for scope in traverse_scope(root)
        for src in scope.sources.values()
        if isinstance(src, exp.Table)
    ]
    found.extend(
        t for t in root.find_all(exp.Table) if t.db or t.catalog or t.name.lower() not in ctes
    )
    return list({id(t): t for t in found if isinstance(t.this, exp.Identifier)}.values())


def _reads_under(
    item: exp.Expression, ctes: Mapping[str, exp.CTE], reads: Sequence[exp.Table]
) -> list[exp.Table]:
    """The tables of ``reads`` that ``item`` reads, itself or through a CTE it names."""
    stored = {id(t) for t in reads}
    found: list[exp.Table] = []
    todo, seen = [item], {id(item)}
    while todo:
        for table in todo.pop().find_all(exp.Table):
            if id(table) in stored:
                found.append(table)
            named = ctes.get(table.name.lower())
            if named is not None and id(named) not in seen:
                seen.add(id(named))
                todo.append(named)
    return found


def _ways_in(
    root: exp.Expression,
    item: exp.Expression,
    ctes: Mapping[str, exp.CTE],
    reads: Sequence[exp.Table],
) -> tuple[int, bool]:
    """How often the statement reads ``item``, and whether it reads a table without it.

    A CTE is read once for every place that names it, so one read under two names counts twice.
    """
    stored = {id(t) for t in reads}
    done: dict[int, tuple[int, bool]] = {}

    def walk(node: exp.Expression, home: exp.CTE | None) -> tuple[int, bool]:
        if id(node) in done:
            return done[id(node)]
        done[id(node)] = (0, False)  # a CTE that names itself is not walked again
        listed = not isinstance(item, exp.CTE) and item.find_ancestor(exp.CTE) is home
        times, past = int(listed), False
        for table in node.find_all(exp.Table):
            if table.find_ancestor(exp.CTE) is not home:
                continue  # in another CTE: read where that CTE is named
            if any(n is item for n in (table, *_ancestors(table))):
                continue
            past = past or id(table) in stored
            named = ctes.get(table.name.lower())
            if named is item:
                times += 1
            elif named is not None:
                more, also = walk(named, named)
                times, past = times + more, past or also
        done[id(node)] = (times, past)
        return done[id(node)]

    times, past = walk(root, None)
    if isinstance(item, exp.CTE):  # WITH RECURSIVE reads itself
        times += any(ctes.get(t.name.lower()) is item for t in item.find_all(exp.Table))
    return times, past


def _listed_outputs(item: exp.Expression) -> list[exp.Expression] | None:
    """What the query under a column list puts out, in order.

    None when the statement does not write it out: a table, ``SELECT *``, or an
    output that becomes several columns. A set operation takes its first arm's names.
    """
    body: Any = item
    while isinstance(body, (exp.CTE, exp.Lateral, exp.Subquery, *_SET_OPS)):
        if body.args.get("joins") or body.args.get("pivots"):
            return None
        body = body.this
    if not isinstance(body, exp.Select) or body.args.get("pivots"):
        return None
    if any(p.is_star or p.find(exp.Columns, exp.UDTF) for p in body.expressions):
        return None
    return list(body.expressions)


def _arm_names(body: Any) -> list[list[str]]:
    """The output names of every arm of a UNION, in order."""
    while isinstance(body, (exp.CTE, exp.Lateral, exp.Subquery)):
        body = body.this
    if isinstance(body, _SET_OPS):
        return [*_arm_names(body.this), *_arm_names(body.expression)]
    return [[p.alias_or_name.lower() for p in body.selects]]


def _hides_a_column(
    item: exp.Expression,
    names: Sequence[str],
    under: set[str] | None,
    stored: set[str] | None,
    *,
    joined: bool,
    beside: bool,
) -> bool:
    """True when a list can make a name mean another column than the one it says.

    ``under`` is every column name of the tables the listed query reads, ``stored`` of all
    tables in the statement. None when not known. ``joined``: another table is read
    beside the list, so a renamed column may be a join key and none is allowed. ``beside``:
    something is read beside it, if only the same table or the same list again.

    Where the outputs are written out, each position is read: a column keeps its own
    name, and an expression may be named, but not after a column it is not.
    """
    outputs = _listed_outputs(item)
    if outputs is None:
        return joined or stored is None or not stored.isdisjoint(names)
    if len(names) > len(outputs):
        return True
    first, *arms = _arm_names(item)
    if any(arm != first and sorted(arm) == sorted(first) for arm in arms):
        return True  # stacked by position, and the list takes away the names that show it
    values = [_unwrap(p) for p in outputs]
    own = [v.name.lower() if isinstance(v, exp.Column) else "" for v in values]
    said = [str(p.alias).lower() or o for p, o in zip(outputs, own, strict=True)]
    for i, name in enumerate(names):
        if own[i] == name:
            continue
        if said[i] == name and not (own[i] and beside and (under is None or name in under)):
            continue  # AS gives it this name already. The list changes nothing
        if name in said or name in own:
            return True  # the name of another output
        known = stored is None or name in stored
        if own[i]:
            if joined or known:
                return True
        elif beside and known:
            # SUM(amount) may be called amount. COUNT(*) may not be called customer_id.
            reads = {c.name.lower() for c in values[i].find_all(exp.Column)}
            if name not in reads or values[i].find(exp.Count, exp.Query):
                return True
    return False


def _binds_outward(
    root: exp.Expression,
    item: exp.Expression,
    names: Sequence[str],
    reads: Sequence[exp.Table],
    stored: set[str] | None,
) -> bool:
    """True when a subquery uses, without saying whose, a name the list took away.

    ``EXISTS (SELECT 1 FROM top WHERE district_id = s.district_id)`` with ``top(k)``:
    ``top`` has no ``district_id`` any more, so the database reads the outer one and
    every row matches.
    """
    outputs = _listed_outputs(item)
    said = stored
    if outputs is not None:
        said = {p.alias_or_name.lower() for p in outputs[: len(names)]}
    plain = {id(t) for t in reads if t is not item}
    for col in root.find_all(exp.Column):
        if col.table or (said is not None and col.name.lower() not in said - set(names)):
            continue
        select = col.find_ancestor(exp.Select)
        if select is None or any(a is item for a in _ancestors(col)):
            continue
        # A subquery sees the query around it. A CTE does not.
        if not isinstance(select.find_ancestor(exp.Select, exp.CTE), exp.Select):
            continue
        sources = _from_items(select)
        if sources is None or any(id(source) not in plain for source in sources):
            return True
    return False


def _stored_names(
    reads: Sequence[exp.Table], columns_of: Mapping[str, set[str]] | None
) -> set[str] | None:
    """Every column name of the tables in ``reads``, or None when one is not known."""
    out: set[str] = set()
    for table in reads:
        cols = (columns_of or {}).get(_source_label(table) or "")
        if cols is None and table.db.lower() in ("", "main"):
            cols = (columns_of or {}).get(table.name.lower())
        if cols is None:
            return None
        out |= cols
    return out


def column_alias_list_reason(
    statement: str | exp.Expression,
    dialect: str = _DIALECT,
    columns_of: Mapping[str, set[str]] | None = None,
) -> str | None:
    """JOIN-ALIAS-LIST-01: ``unverified_join:column_alias_list``, or None.

    ``FROM t x(a, b)`` renames t's columns by position. Every check of a join
    looks the written name up on the real table, so ``x.a`` reads as t's ``a``
    while the database compares another column.

    - One read of one table: the list stays. Nothing is joined.
    - Another table is read beside the list: refused, unless the query under the
      list writes its columns out and each keeps its own name.
    - Nothing but the same table is read beside it, or a stack of tables is all
      under it: a column may also take a new name, one that no table read here
      has. That needs ``columns_of``.

    Run it on the statement as written. Inlining a CTE and naming the source
    of a table both drop the list. Fail closed: with a list present, a
    statement that cannot be followed is refused. One that does not parse is
    None, because the parse gate names it.
    """
    root: exp.Expression | None
    if isinstance(statement, exp.Expression):
        root = statement
    else:
        from dms_executor.sql_parse import one_statement

        root = one_statement(statement, dialect)
    if root is None:
        return None
    lists = [a for a in root.find_all(exp.TableAlias) if _renames_columns(a)]
    if not lists:
        return None
    try:
        reads = _stored_reads(root)
        stored = _stored_names(reads, columns_of)
        several = len({_table_key(t) for t in reads}) > 1
        ctes: dict[str, exp.CTE] = {}
        for cte in root.find_all(exp.CTE):
            if ctes.setdefault(str(cte.alias_or_name).lower(), cte) is not cte:
                return REASON_COLUMN_ALIAS_LIST  # one name for two queries: not followed
        for alias in lists:
            item = alias.parent
            if isinstance(item, exp.Pivot):
                item = item.parent  # the list of a PIVOT names what the pivoted table becomes
            if item is None:
                return REASON_COLUMN_ALIAS_LIST
            inside = _reads_under(item, ctes, reads)
            used = {c.name.lower() for c in item.find_all(exp.Column)}
            if not inside and (not used if stored is None else used.isdisjoint(stored)):
                # ``p(min_kg) AS (SELECT 500)`` names its own output. A query that uses a
                # stored name but reads no table is LATERAL: the name is the outer row's.
                continue
            times, past = _ways_in(root, item, ctes, reads)
            beside = past or times > 1
            if not beside and not several:
                continue
            names = [str(c.name).lower() for c in alias.columns]
            under = _stored_names(inside, columns_of)
            joined = several and past
            if _hides_a_column(item, names, under, stored, joined=joined, beside=beside):
                return REASON_COLUMN_ALIAS_LIST
            if beside and _binds_outward(root, item, names, reads, stored):
                return REASON_COLUMN_ALIAS_LIST
    except Exception:  # noqa: BLE001 - an analysis we cannot finish proves nothing
        return REASON_COLUMN_ALIAS_LIST
    return None


def catalog_columns(tables: Any) -> dict[str, set[str]]:
    """The column names of a door's own table map, by full and by bare table name.

    A table that shows no column is left out, so its names count as not known.
    """
    out: dict[str, set[str]] = {}
    for key, info in tables.items() if isinstance(tables, Mapping) else ():
        cols = info.get("columns") if isinstance(info, Mapping) else None
        shown = {
            str(c["name"]).lower() for c in cols or [] if isinstance(c, Mapping) and c.get("name")
        }
        full = str(key).replace('"', "").lower()
        for spelled in {full, full.rpartition(".")[2]} if shown else ():
            out.setdefault(spelled, set()).update(shown)
    return out


def lake_alias_list_reason(
    statement: str | exp.Expression,
    warehouse: Path | None,
    grantable: Sequence[str] | set[str],
    dialect: str = _DIALECT,
) -> str | None:
    """``column_alias_list_reason`` with the lake's column names.

    They are read only for a statement that is refused without them. A lake that
    cannot be read keeps the refusal.
    """
    why = column_alias_list_reason(statement, dialect)
    if why is None:
        return None
    try:
        cols = relation_columns(Ontology(), warehouse, sorted(grantable))
    except Exception:  # noqa: BLE001 - names we cannot read prove nothing
        return why
    return column_alias_list_reason(statement, dialect, cols)


def _rowset_reconfirm(root: exp.Expression) -> bool:
    """One base table, no fan-out join, but a set operation changes the rows.

    The old answer can be a different row set (``UNION ALL SELECT 0`` adds a
    0). That is not a join and not a dead abstain: the caller shows the SQL.
    A set operation joined to the table (two multi-row FROM items, or a CTE
    that names itself) is a fan-out and stays on the join gate.
    """
    if not root.find(*_SET_OPS) or _recursive_self(root):
        return False
    bases = _one_base_tables(root)
    return bases is not None and len(bases) == 1


def _same_shape_union_tables(
    node: exp.Expression, columns_of: Mapping[str, set[str]]
) -> tuple[str, set[str]] | None:
    """Return ``(representative_base, output_columns)`` for a same-shape ``UNION ALL``.

    Every branch must be a plain single-table ``SELECT`` over a distinct base
    table, all base tables must share identical non-provenance columns in
    ``columns_of``, and every branch must project either ``*`` or the same
    column list from its base table. Literal-only branches (``SELECT 0``) and
    duplicate reads of the same table (``t UNION ALL t``) return ``None``.
    """
    if not isinstance(node, exp.Union):
        return None
    leaves: list[exp.Select] = []

    def _collect(cur: exp.Expression) -> bool:
        while isinstance(cur, (exp.Paren, exp.Subquery)):
            cur = cur.this
        if isinstance(cur, exp.Union):
            if cur.args.get("distinct"):
                return False
            return _collect(cur.this) and _collect(cur.expression)
        if isinstance(cur, exp.Select):
            leaves.append(cur)
            return True
        return False

    if not _collect(node) or len(leaves) < 2:
        return None

    prov = {c.lower() for c in PROVENANCE_COLUMNS}
    bases: list[str] = []
    base_data_shape: set[str] | None = None
    proj_shape: tuple[str, ...] | None = None
    outputs: set[str] | None = None

    for sel in leaves:
        used = _arg_names(sel)
        if used - {"expressions", "from", "where"}:
            return None
        if sel.find(*_SET_OPS) or sel.find(exp.Window) or sel.find(exp.AggFunc):
            return None
        if any(q is not sel for q in sel.find_all(exp.Select)):
            return None
        items = _from_items(sel)
        if items is None or len(items) != 1:
            return None
        tbl = items[0]
        if not isinstance(tbl, exp.Table) or not isinstance(tbl.this, exp.Identifier):
            return None
        if {k for k, v in tbl.args.items() if v} - _TABLE_ARGS:
            return None
        label = _source_label(tbl)
        if label is None or label not in columns_of:
            return None
        raw_cols = columns_of[label]
        data_cols = raw_cols - prov
        if not data_cols:
            return None
        if base_data_shape is None:
            base_data_shape = data_cols
        elif data_cols != base_data_shape:
            return None
        bases.append(label)

        alias = str(tbl.alias_or_name).lower()
        stars = [p for p in sel.expressions if isinstance(p, exp.Star)]
        if stars:
            star_args = any(v for v in stars[0].args.values())
            if len(stars) != 1 or len(sel.expressions) != 1 or star_args:
                return None
            cur_proj: tuple[str, ...] = ("*",)
            cur_out = set(data_cols)
        else:
            names: list[str] = []
            for p in sel.expressions:
                inner = p.this if isinstance(p, exp.Alias) else p
                if not isinstance(inner, exp.Column):
                    return None
                qual = str(inner.table or "").lower()
                if qual and qual != alias:
                    return None
                cname = inner.name.lower()
                if cname not in raw_cols:
                    return None
                names.append(str(p.alias_or_name).lower())
            if not names or len(set(names)) != len(names):
                return None
            cur_proj = tuple(names)
            cur_out = set(names)
        if proj_shape is None:
            proj_shape = cur_proj
            outputs = cur_out
        elif cur_proj != proj_shape:
            return None

    if len(set(bases)) != len(bases) or outputs is None:
        return None
    return bases[0], outputs


def _same_shape_union_query(
    root: exp.Expression, columns_of: Mapping[str, set[str]]
) -> bool:
    """True when ``root`` is a single query over a same-shape ``UNION ALL``."""
    if _recursive_self(root) or _times_outer_count(root):
        return False
    if isinstance(root, exp.Union):
        return _same_shape_union_tables(root, columns_of) is not None
    if not isinstance(root, exp.Select):
        return False
    bodies = _cte_bodies(root)
    union_ctes: set[str] = set()
    for cname, body in bodies.items():
        if _same_shape_union_tables(body, columns_of) is not None:
            union_ctes.add(cname)
        elif body.find(*_SET_OPS):
            return False

    sources = _row_sources(root, bodies)
    if sources is None or len(sources) != 1:
        return False
    src = sources[0]
    if isinstance(src, exp.Table) and isinstance(src.this, exp.Identifier):
        if src.db or src.catalog or src.name.lower() not in union_ctes:
            return False
    elif isinstance(src, exp.Subquery) and isinstance(src.this, exp.Union):
        if _same_shape_union_tables(src.this, columns_of) is None:
            return False
    else:
        return False

    # Ensure no nested subquery introduces a join or an unverified set op.
    for sub in root.find_all(exp.Select):
        if sub is root:
            continue
        if any(isinstance(anc, exp.Union) for anc in _ancestors(sub)):
            continue
        sub_sources = _row_sources(sub, bodies)
        if sub_sources is None or len(sub_sources) > 1:
            return False
        if sub_sources:
            s0 = sub_sources[0]
            if not (
                isinstance(s0, exp.Table)
                and not s0.db
                and not s0.catalog
                and s0.name.lower() in union_ctes
            ):
                return False
    return True


#: Nodes a per-row extra or a grouped aggregate may hold. No set-returning,
#: window, subquery or unknown function: each can change how many rows exist.
_ROW_NODES = (
    exp.Column,
    exp.Literal,
    exp.Cast,
    exp.TryCast,
    exp.DataType,
    exp.DataTypeParam,
    exp.Identifier,
    exp.Paren,
    exp.Binary,
    exp.Neg,
    exp.Not,
    exp.Case,
    exp.If,
    exp.Boolean,
    exp.Null,
    exp.Alias,
)
_TABLE_ARGS = {"this", "db", "catalog", "alias"}


class _Derived:
    """A derived table rule 16 can read as a base table or as a parent unique on a key.

    ``whole``: ``SELECT *[, per-row extras] FROM t``. Same rows as ``t``.
    ``grouped``: ``SELECT k..., AGG(...) FROM t GROUP BY k...``. One row per ``k``.
    """

    def __init__(self, kind: str, base: str, outputs: set[str], keys: dict[str, str]) -> None:
        self.kind = kind
        self.base = base
        self.outputs = outputs
        self.keys = keys

    @property
    def label(self) -> str:
        if self.kind == "whole":
            return self.base
        return f"{self.base} grouped by {', '.join(sorted(set(self.keys.values())))}"


def _only(node: exp.Expression, allowed: tuple[type, ...]) -> bool:
    return all(isinstance(n, allowed) for n in node.walk())


def _inline_left_join_ctes(root_expr: exp.Expression) -> exp.Select | None:
    """Inline non-recursive CTEs referenced at most once in a ``LEFT JOIN`` query."""
    if not isinstance(root_expr, exp.Select) or _recursive_self(root_expr):
        return None
    with_clause = root_expr.args.get("with") or root_expr.args.get("with_")
    if not isinstance(with_clause, exp.With) or with_clause.args.get("recursive"):
        return None
    copied = root_expr.copy()
    w = copied.args.get("with") or copied.args.get("with_")
    if not isinstance(w, exp.With):
        return None
    cte_defs: dict[str, exp.Expression] = {}
    for cte in w.expressions:
        if not isinstance(cte, exp.CTE) or not cte.alias_or_name:
            return None
        cname = str(cte.alias_or_name).lower()
        if cname in cte_defs or not isinstance(cte.this, exp.Expression):
            return None
        cte_defs[cname] = cte.this.copy()
    if copied.args.get("with") is not None:
        copied.set("with", None)
    if copied.args.get("with_") is not None:
        copied.set("with_", None)
    # Refuse if a CTE is referenced more than once (e.g. CTE self-join).
    counts: dict[str, int] = {}
    for tbl in copied.find_all(exp.Table):
        if not tbl.db and not tbl.catalog and str(tbl.name).lower() in cte_defs:
            counts[str(tbl.name).lower()] = counts.get(str(tbl.name).lower(), 0) + 1
    if any(n > 1 for n in counts.values()):
        return None

    def _sub_cte(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.Table) and not node.db and not node.catalog:
            low = str(node.name).lower()
            if low in cte_defs:
                alias = node.alias or node.name
                return exp.Subquery(
                    this=cte_defs[low].copy(),
                    alias=exp.TableAlias(this=exp.to_identifier(alias)),
                )
        return node

    out = copied.transform(_sub_cte)
    return out if isinstance(out, exp.Select) else None


def _derived_shape(
    src: Scope,
    columns_of: Mapping[str, set[str]],
    *,
    allow_filtered_grouped: bool = False,
    onto: Ontology | None = None,
    violations: Sequence[Violation] = (),
) -> _Derived:
    """The ``_Derived`` this FROM item is, or ``_Refuse``.

    On an inner join, only one base table with no filter or inner join is
    allowed. On a ``LEFT JOIN`` (``allow_filtered_grouped=True``), a ``GROUP BY``
    subquery may filter rows (and join verified tables inside) because ``GROUP BY``
    still guarantees at most one row per grouping key while the outer ``LEFT JOIN``
    preserves every left-hand row.
    """
    select = src.expression
    if isinstance(select, exp.Union):
        unioned = _same_shape_union_tables(select, columns_of)
        if unioned is None:
            raise _Refuse("set_operation")
        return _Derived("whole", unioned[0], unioned[1], {})
    if not isinstance(select, exp.Select):
        raise _Refuse("derived_table_over_join")
    if len(src.sources) != 1:
        if not allow_filtered_grouped or onto is None:
            raise _Refuse("derived_table_over_join")
        used_multi = _arg_names(select)
        if not (used_multi <= {"expressions", "from", "joins", "where", "group"}) or (
            "group" not in used_multi
        ):
            raise _Refuse("derived_table_over_join")
        if unverified_join_reason(
            select.sql(dialect=_DIALECT), onto, violations, columns_of=columns_of
        ) is not None:
            raise _Refuse("derived_table_over_join")
        group = select.args["group"]
        if {k for k, v in group.args.items() if v} != {"expressions"}:
            raise _Refuse("derived_table_over_join")
        if not all(isinstance(g, exp.Column) for g in group.expressions):
            raise _Refuse("derived_table_over_join")
        first_src = next(iter(src.sources.values()))
        first_base = _source_label(first_src) if isinstance(first_src, exp.Table) else None
        if not first_base:
            raise _Refuse("derived_table_over_join")
        g_cols = {g.name.lower() for g in group.expressions}
        outputs_m: set[str] = set()
        keys_m: dict[str, str] = {}
        for p in select.expressions:
            out_n = str(p.alias_or_name).lower()
            inner_p = _unwrap(p)
            if out_n in outputs_m or isinstance(inner_p, exp.Star):
                raise _Refuse("derived_table_over_join")
            outputs_m.add(out_n)
            if isinstance(inner_p, exp.Column) and inner_p.name.lower() in g_cols:
                keys_m[out_n] = inner_p.name.lower()
                continue
            if not _only(
                inner_p, (*_ROW_NODES, exp.AggFunc, exp.Distinct, exp.Star, exp.IgnoreNulls)
            ):
                raise _Refuse("derived_table_over_join")
            for c in inner_p.find_all(exp.Column):
                if not any(isinstance(a, exp.AggFunc) for a in _ancestors(c)):
                    raise _Refuse("derived_table_over_join")
        if set(keys_m.values()) != g_cols:
            raise _Refuse("derived_table_over_join")
        return _Derived("grouped", first_base, outputs_m, keys_m)

    table = next(iter(src.sources.values()))
    if not isinstance(table, exp.Table) or not isinstance(table.this, exp.Identifier):
        raise _Refuse("derived_table_over_join")
    if {k for k, v in table.args.items() if v} - _TABLE_ARGS:
        raise _Refuse("derived_table_over_join")
    base = _source_label(table)
    if base is None or base not in columns_of:
        raise _Refuse("derived_table_over_join")
    base_cols = columns_of[base]
    used = _arg_names(select)
    alias = str(table.alias_or_name).lower()

    def own_column(c: exp.Column) -> str:
        qualifier = str(c.table or "").lower()
        if qualifier and qualifier != alias:
            raise _Refuse("derived_table_over_join")
        name = c.name.lower()
        if name not in base_cols:
            raise _Refuse("derived_table_over_join")
        return name

    if used == {"expressions", "from"}:
        stars = [p for p in select.expressions if isinstance(p, exp.Star)]
        # A bare star only: * REPLACE / EXCLUDE / RENAME rebind a column name.
        if len(stars) != 1 or any(v for v in stars[0].args.values()):
            raise _Refuse("derived_table_over_join")
        outputs = set(base_cols)
        for p in select.expressions:
            if p is stars[0]:
                continue
            name = str(p.alias_or_name).lower()
            if not isinstance(p, exp.Alias) or name in outputs or not _only(p, _ROW_NODES):
                raise _Refuse("derived_table_over_join")
            for c in p.find_all(exp.Column):
                own_column(c)
            outputs.add(name)
        return _Derived("whole", base, outputs, {})
    allowed_grouped = (
        {"expressions", "from", "group", "where"}
        if allow_filtered_grouped
        else {"expressions", "from", "group"}
    )
    if not (used <= allowed_grouped) or "group" not in used:
        raise _Refuse("derived_table_over_join")
    if "where" in used:
        w_expr = select.args["where"]
        if _top_queries(w_expr) or w_expr.find(*_SET_OPS) or w_expr.find(exp.Window):
            raise _Refuse("derived_table_over_join")
        for c in w_expr.find_all(exp.Column):
            own_column(c)
    group = select.args["group"]
    if {k for k, v in group.args.items() if v} != {"expressions"}:
        raise _Refuse("derived_table_over_join")  # ROLLUP, CUBE, GROUPING SETS, ALL
    if not all(isinstance(g, exp.Column) for g in group.expressions):
        raise _Refuse("derived_table_over_join")
    group_cols = {own_column(g) for g in group.expressions}
    outputs = set()
    keys: dict[str, str] = {}
    for p in select.expressions:
        name = str(p.alias_or_name).lower()
        inner = _unwrap(p)
        if name in outputs or isinstance(inner, exp.Star):
            raise _Refuse("derived_table_over_join")
        outputs.add(name)
        if isinstance(inner, exp.Column) and own_column(inner) in group_cols:
            keys[name] = own_column(inner)
            continue
        # DuckDB reads ANY_VALUE(x) as IGNORE NULLS around it.
        if not _only(inner, (*_ROW_NODES, exp.AggFunc, exp.Distinct, exp.Star, exp.IgnoreNulls)):
            raise _Refuse("derived_table_over_join")
        for c in inner.find_all(exp.Column):
            own_column(c)
            if not any(isinstance(a, exp.AggFunc) for a in _ancestors(c)):
                raise _Refuse("derived_table_over_join")
    # Every grouping column is an output: the rows are unique on those outputs.
    if set(keys.values()) != group_cols:
        raise _Refuse("derived_table_over_join")
    return _Derived("grouped", base, outputs, keys)


class _JoinRule:
    """An allowlist, not a blocklist (adversary rounds 1 and 2, ONTO-DERIVE-01).

    One read of one base table has nothing to join and passes. A second
    reference that is not a join passes too: a scalar subquery, a one-row
    constant beside the table, or ``WITH RECURSIVE`` that never names itself.
    A set operation on that one table is not served: the caller shows the SQL
    and asks back. A join does not take the shortcut. A CTE joined to itself,
    a second multi-row FROM item, a CTE that names itself, or a scalar total
    multiplied by ``COUNT(*)`` takes the same checks as any other join. SQL
    reading two or more base tables must be ONE flat SELECT over base tables:

    * no set operation, no CTE, no subquery outside the top-level WHERE
      conjuncts; a derived table in FROM only as one of two shapes over ONE
      base table with no filter, join, DISTINCT, LIMIT or sample inside:
      ``SELECT *[, per-row extras]`` (read as that table), or ``SELECT k...,
      AGG(...) GROUP BY k...`` (one row per ``k``: joined on exactly ``k`` it
      is a parent with no declared link; joined otherwise it needs one);
    * joins are inner, or LEFT onto the parent of a link; nothing else;
    * every top-level ON/WHERE conjunct relating two tables is a plain column
      equality, and the equalities between two tables spell exactly one
      declared link that ``verify()`` measured many-to-one;
    * the links form a child -> parent tree with one grain table: no parent
      joined to two children (chasm), nothing unconnected;
    * no other predicate anywhere (FILTER, CASE, HAVING, QUALIFY, projection)
      relates two tables;
    * an aggregate or unknown function over a parent table's value is a fan
      trap unless it is MIN/MAX or DISTINCT; a parent column inside a per-row
      predicate (``SUM(CASE WHEN d.name = 'North' ...)``) is not;
    * WHERE may hold only these subqueries, each over ONE table with no
      grouping or nesting: ``[NOT] EXISTS`` correlated only by verified-link
      equalities (every ``EXISTS`` anywhere in WHERE, including inside
      CASE / AND / OR / IS / COALESCE / nested FROM-less SELECT, with no
      verified-link tie is ``uncorrelated_subquery``);
      ``col IN (SELECT col ...)`` uncorrelated on a verified link;
      ``col <op> (SELECT AGG(same col) ...)`` uncorrelated.

    Anything else refuses. Some correct SQL refuses too (``SELECT DISTINCT``
    as a dimension, CAST on both join sides, USING); that is the price of
    WRONG=0 until each shape is proven on its own.
    """

    def __init__(
        self,
        onto: Ontology,
        violations: Sequence[Violation],
        columns_of: Mapping[str, set[str]],
        scopes: Sequence[Scope],
        row_functions: tuple[type[exp.Expression], ...] = (),
    ) -> None:
        self.row_functions = row_functions
        self.onto = onto
        self.violations = violations
        self.failed_subjects = {v.subject.lower() for v in violations}
        self.usable = usable_links(onto, violations)
        self.keys = {
            name.lower(): {k.lower() for k in obj.key} for name, obj in onto.objects.items()
        }
        self.columns_of = columns_of
        self.scope_of = {id(s.expression): s for s in scopes}
        self.scopes = scopes
        self.by_pair: dict[frozenset[str], list[tuple[str, Any]]] = {}
        #: The top-level FROM items that are derived tables, by alias.
        self.derived: dict[str, _Derived] = {}
        self.root_id = 0
        for name, link in onto.links.items():
            key = frozenset({link.from_object.lower(), link.to_object.lower()})
            self.by_pair.setdefault(key, []).append((name, link))

    # -- one link ---------------------------------------------------------

    def link_for(self, cols: set[tuple[str, str, str, str]]) -> Any:
        """The verified link every (relA, colA, relB, colB) pair together spells."""
        from dms_executor.ontology import LinkType

        rels = {c[0] for c in cols} | {c[2] for c in cols}
        names = " x ".join(sorted(rels))
        if len(rels) != 2:
            raise _Refuse(f"{names} has no declared link")
        wanted = {frozenset({(a, b), (c, d)}) for (a, b, c, d) in cols}
        candidates = self.by_pair.get(frozenset(rels), [])
        if not candidates:
            if len(cols) == 1:
                ra, ca, rb, cb = next(iter(cols))
                same_non_gen = (
                    ca == cb
                    and _upload_alnum(ca) not in _UPLOAD_GENERIC_KEYS
                    and _is_key_like_column(ca)
                )
                same_stem = (
                    _upload_key_stem(ca) is not None
                    and _upload_key_stem(ca) == _upload_key_stem(cb)
                )
                if (
                    (same_non_gen or same_stem)
                    and ra in self.keys
                    and rb in self.keys
                    and ra not in self.failed_subjects
                    and rb not in self.failed_subjects
                ):
                    if self.keys.get(rb) == {cb} and self.keys.get(ra) != {ca}:
                        return LinkType(
                            "candidate_key", ra, (ca,), rb, (cb,), "many_to_one", 1, False
                        )
                    if self.keys.get(ra) == {ca} and self.keys.get(rb) != {cb}:
                        return LinkType(
                            "candidate_key", rb, (cb,), ra, (ca,), "many_to_one", 1, False
                        )
            raise _Refuse(f"{names} has no declared link")
        for name, link in candidates:
            declared = {
                frozenset(
                    {(link.from_object.lower(), f.lower()), (link.to_object.lower(), t.lower())}
                )
                for f, t in zip(link.from_columns, link.to_columns, strict=True)
            }
            if wanted == declared:
                if name not in self.usable:
                    raise _Refuse(f"link {name} is not verified")
                return link
        raise _Refuse(f"{names} joined on columns no declared link names")

    def col(self, c: exp.Column, scope: Scope) -> tuple[_Node, tuple[str, str]]:
        sc, alias = _owner(c, scope, self.columns_of)
        return (id(sc), alias), _real(sc, alias, c.name.lower(), self.columns_of)

    def shape(self, node: _Node) -> _Derived | None:
        return self.derived.get(node[1]) if node[0] == self.root_id else None

    def node(self, c: exp.Column, scope: Scope) -> _Node:
        """The source a column reads. A derived table's own outputs count as its columns."""
        sc, alias = _owner(c, scope, self.columns_of)
        shape = self.shape((id(sc), alias))
        if shape is None:
            return self.col(c, scope)[0]
        if c.name.lower() not in shape.outputs:
            raise _Refuse("column_unresolved")
        return id(sc), alias

    def label(self, node: _Node, root: Scope) -> str:
        shape = self.shape(node)
        if shape is not None:
            return shape.label
        return _source_label(_sources(root).get(node[1])) or node[1]

    def node_keys(self, node: _Node, root: Scope) -> set[str]:
        shape = self.shape(node)
        if shape is None:
            return self.keys.get(self.label(node, root), {""})
        if shape.kind == "grouped":
            return set(shape.keys)
        return self.keys.get(shape.base, {""})

    def grouped_edge(self, rows: list[tuple[_Node, str, _Node, str]]) -> tuple[_Node, _Node] | None:
        """(parent, child) when one side is a derived table joined on exactly its key.

        ``GROUP BY k`` makes one row per ``k``: equalities on every ``k`` output,
        and nothing else, give each other row at most one match. Anything else
        (part of the key, another column too) is None: the pair must then spell
        a verified link like any two tables, or it refuses.
        """
        na, _a, nb, _b = rows[0]
        for parent, child in ((na, nb), (nb, na)):
            shape = self.shape(parent)
            if shape is None or shape.kind != "grouped":
                continue
            names = {pa if np == parent else pb for np, pa, _nq, pb in rows}
            if names <= set(shape.keys) and {shape.keys[n] for n in names} == set(
                shape.keys.values()
            ):
                return parent, child
        return None

    # -- subqueries allowed in WHERE --------------------------------------

    def _simple_inner(self, q: exp.Expression) -> tuple[exp.Select, Scope]:
        sub = _inner_select(q)
        inner = self.scope_of.get(id(sub)) if sub is not None else None
        if sub is None or inner is None:
            raise _Refuse("subquery_shape")
        if (
            len(inner.sources) != 1
            or not isinstance(next(iter(inner.sources.values())), exp.Table)
            or sub.args.get("joins")
            or sub.args.get("group")
            or sub.args.get("having")
            or sub.args.get("qualify")
            or sub.args.get("with")
            or sub.args.get("with_")
            or _top_queries(sub.args.get("where") or exp.Null())
            or any(_top_queries(p) for p in sub.expressions)
            or sub.find(exp.Window)
        ):
            raise _Refuse("subquery_shape")
        return sub, inner

    def _uncorrelated(self, sub: exp.Select, inner: Scope) -> None:
        for c in sub.find_all(exp.Column):
            sc, _alias = _owner(c, inner, self.columns_of)
            if sc is not inner:
                raise _Refuse("correlated_subquery")

    def where_subquery(self, c: exp.Expression, root: Scope) -> exp.Select:
        exists_nodes = list(c.find_all(exp.Exists))
        if exists_nodes:
            wrapper = _fromless_select(c)
            last: exp.Select | None = None
            for body in exists_nodes:
                inner_sel = _inner_select(body.this)
                if inner_sel is None:
                    raise _Refuse("subquery_shape")
                if not (inner_sel.args.get("from") or inner_sel.args.get("from_")):
                    # EXISTS (SELECT 1) is one constant TRUE: it filters nothing.
                    raise _Refuse("uncorrelated_subquery")
                sub, inner = self._simple_inner(body.this)
                if sub.find(exp.AggFunc):
                    raise _Refuse("subquery_shape")
                inner_node = (id(inner), next(iter(_sources(inner))))
                for proj in sub.expressions:
                    for col in proj.find_all(exp.Column):
                        if self.col(col, inner)[0] != inner_node:
                            raise _Refuse("correlated_subquery")
                where = sub.args.get("where")
                linked = False
                for conj in _conjuncts(where.this if where is not None else None):
                    owners = [self.col(x, inner) for x in conj.find_all(exp.Column)]
                    nodes = {o[0] for o in owners}
                    if nodes <= {inner_node}:
                        continue
                    if (
                        len(nodes) != 2
                        or inner_node not in nodes
                        or not isinstance(conj, exp.EQ)
                        or not isinstance(conj.this, exp.Column)
                        or not isinstance(conj.expression, exp.Column)
                    ):
                        raise _Refuse("correlated_subquery")
                    (_na, ra), (_nb, rb) = self.col(conj.this, inner), self.col(
                        conj.expression, inner
                    )
                    self.link_for({(ra[0], ra[1], rb[0], rb[1])})
                    linked = True
                if not linked:
                    # Not tied to the outer row by a verified link, the EXISTS is one
                    # constant TRUE or FALSE: it filters nothing, and the second table
                    # it reads answers for a relationship no link proves.
                    raise _Refuse("uncorrelated_subquery")
                last = sub
            assert last is not None
            return wrapper if wrapper is not None else last
        in_q = _in_query(c) if isinstance(c, exp.In) else None
        if in_q is not None:
            left = c.this
            sub, inner = self._simple_inner(in_q)
            self._uncorrelated(sub, inner)
            if not isinstance(left, exp.Column) or len(sub.expressions) != 1:
                raise _Refuse("subquery_shape")
            proj = _unwrap(sub.expressions[0])
            if not isinstance(proj, exp.Column):
                raise _Refuse("subquery_shape")
            _n, ra = self.col(left, root)
            _m, rb = self.col(proj, inner)
            self.link_for({(ra[0], ra[1], rb[0], rb[1])})
            return sub
        if isinstance(c, _COMPARISONS):
            subs = [x for x in (c.this, c.expression) if isinstance(x, exp.Subquery)]
            other = c.expression if c.this in subs else c.this
            if len(subs) == 1 and isinstance(other, exp.Column):
                sub, inner = self._simple_inner(subs[0])
                self._uncorrelated(sub, inner)
                agg = _unwrap(sub.expressions[0]) if len(sub.expressions) == 1 else None
                if isinstance(agg, exp.AggFunc) and isinstance(agg.this, exp.Column):
                    _n, ra = self.col(other, root)
                    _m, rb = self.col(agg.this, inner)
                    if ra == rb:
                        return sub  # a threshold over the same column, not a join
        raise _Refuse("subquery_shape")

    # -- the whole statement ----------------------------------------------

    def check(self, root_expr: exp.Expression) -> None:
        # First: a same-shape UNION ALL returns early, and inlining a CTE drops its list.
        if column_alias_list_reason(root_expr, columns_of=self.columns_of) is not None:
            raise _Refuse("column_alias_list")
        tables = [
            src for sc in self.scopes for src in sc.sources.values() if isinstance(src, exp.Table)
        ]
        for t in root_expr.find_all(exp.Table):
            if not isinstance(t.this, exp.Identifier):
                # query('...'), read_csv(...): a table function can hide any join.
                raise _Refuse("table_function")
        # Constant UNNEST/VALUES/GENERATE_SERIES beside a table repeats that
        # table's rows (JOIN-HOLE-01: a joined listing served 6 for a true 3).
        # One-table UNNEST(column) is not that. One-read checks it before
        # returning; the join path checks it after CTE so
        # ``WITH r AS (VALUES ...)`` stays ``cte_over_join``.
        why = row_source_why(root_expr)
        # One physical table is not one read. A CTE self-join names that table
        # once and joins the CTE to itself; it takes these same checks.
        # A scalar reread and a one-row constant are not joins. Nor is a one-row
        # query (ONE-ROW-01): its table is not counted here, and _one_base_read
        # still proves every SELECT has one multi-row source over one base table.
        inside = _one_row_selects(root_expr)
        counted = [t for t in tables if not _within(t, inside)]
        if (
            len(counted) <= 1
            and _one_base_read(root_expr)
            and root_expr.find(exp.Exists) is None
        ):
            if why:
                raise _Refuse(why)
            return
        # UNION ALL SELECT 0 changes the rows and can be wrong. Show the SQL.
        if len(tables) <= 1 and _rowset_reconfirm(root_expr):
            raise _Refuse("rowset_reconfirm")
        if _same_shape_union_query(root_expr, self.columns_of):
            return
        if not isinstance(root_expr, exp.Select):
            raise _Refuse("set_operation")
        if root_expr.find(exp.Except, exp.Intersect):
            raise _Refuse("set_operation")
        for unode in root_expr.find_all(exp.Union):
            if _same_shape_union_tables(unode, self.columns_of) is None:
                raise _Refuse("set_operation")
        if root_expr.find(exp.With):
            has_left = any(
                isinstance(j, exp.Join) and str(j.args.get("side") or "").upper() == "LEFT"
                for j in (root_expr.args.get("joins") or [])
            )
            inlined = _inline_left_join_ctes(root_expr) if has_left else None
            if inlined is None:
                raise _Refuse("cte_over_join")
            re_scopes = traverse_scope(inlined)
            _JoinRule(self.onto, self.violations, self.columns_of, re_scopes).check(inlined)
            return
        if why:
            raise _Refuse(why)
        root = self.scope_of.get(id(root_expr))
        if root is None:
            raise _Refuse("scope")
        own = _sources(root)
        self.root_id = rid = id(root)
        left_joined_init = {
            str(j.this.alias_or_name).lower()
            for j in (root_expr.args.get("joins") or [])
            if isinstance(j, exp.Join)
            and j.this is not None
            and str(j.args.get("side") or "").upper() == "LEFT"
        }
        for alias, src in own.items():
            if not isinstance(src, exp.Table):
                if not isinstance(src, Scope):
                    raise _Refuse("derived_table_over_join")
                self.derived[alias] = _derived_shape(
                    src,
                    self.columns_of,
                    allow_filtered_grouped=(alias in left_joined_init),
                    onto=self.onto,
                    violations=self.violations,
                )
        order = {a: i for i, a in enumerate(own)}
        ordered_aliases = list(own)
        projected_nodes = {
            self.node(col, root)
            for proj in root_expr.expressions
            for col in proj.find_all(exp.Column)
            if _local(col, root)
        }

        left_joined: set[str] = set()
        conj: list[exp.Expression] = []
        for join in root_expr.args.get("joins") or []:
            side = str(join.args.get("side") or "").upper()
            kind = str(join.args.get("kind") or "").upper()
            if join.args.get("method"):
                raise _Refuse("join_kind")
            if side not in ("", "LEFT") or kind not in ("", "INNER", "OUTER"):
                raise _Refuse("join_kind")
            if kind == "OUTER" and side != "LEFT":
                raise _Refuse("join_kind")
            j_alias = str(join.this.alias_or_name).lower()
            if side == "LEFT":
                left_joined.add(j_alias)
            on = _conjuncts(join.args.get("on"))
            for uexpr in join.args.get("using") or []:
                uname = str(uexpr.name if hasattr(uexpr, "name") else uexpr).strip('"')
                j_pos = order.get(j_alias, len(ordered_aliases))
                prev_match = None
                for prev_a in ordered_aliases[:j_pos]:
                    if _may_have(own[prev_a], uname.lower(), self.columns_of) is True:
                        prev_match = prev_a
                        break
                if not prev_match:
                    raise _Refuse("join_kind")
                on.append(
                    exp.EQ(
                        this=exp.Column(
                            this=exp.to_identifier(uname),
                            table=exp.to_identifier(prev_match),
                        ),
                        expression=exp.Column(
                            this=exp.to_identifier(uname),
                            table=exp.to_identifier(j_alias),
                        ),
                    )
                )
            if side == "LEFT":
                kept_on: list[exp.Expression] = []
                for c in on:
                    if (
                        isinstance(c, exp.EQ)
                        and isinstance(c.this, exp.Column)
                        and isinstance(c.expression, exp.Column)
                        and len({self.node(x, root) for x in (c.this, c.expression)}) == 2
                    ):
                        kept_on.append(c)
                        continue
                    c_nodes = {
                        self.node(x, root) for x in c.find_all(exp.Column) if _local(x, root)
                    }
                    # Allow a single-table ON filter on the right side of a LEFT JOIN
                    # when SELECT actually reads or aggregates that joined source;
                    # refuse a dead ON filter under a SELECT COUNT(*) that ignores it.
                    if (
                        not _top_queries(c)
                        and c_nodes == {(rid, j_alias)}
                        and (rid, j_alias) in projected_nodes
                    ):
                        continue
                    raise _Refuse("left_join_filter")
                on = kept_on
            conj.extend(on)
        where = root_expr.args.get("where")
        where_conj = _conjuncts(where.this if where is not None else None)

        allowed_subs: list[exp.Expression] = [
            sc.expression for sc in own.values() if isinstance(sc, Scope)
        ]
        accepted: set[int] = set()
        #: Per joined pair, the equalities as (node, column name as written).
        edges: dict[frozenset[_Node], list[tuple[_Node, str, _Node, str]]] = {}
        for c in conj + where_conj:
            if _top_queries(c):
                if c not in where_conj:
                    raise _Refuse("subquery_shape")
                allowed_subs.append(self.where_subquery(c, root))
                continue
            if len({self.node(x, root) for x in c.find_all(exp.Column)}) < 2:
                continue
            if not (
                isinstance(c, exp.EQ)
                and isinstance(c.this, exp.Column)
                and isinstance(c.expression, exp.Column)
            ):
                raise _Refuse("non_link_predicate")
            na, nb = self.node(c.this, root), self.node(c.expression, root)
            row = (na, c.this.name.lower(), nb, c.expression.name.lower())
            edges.setdefault(frozenset({na, nb}), []).append(row)
            accepted.add(id(c))

        # No subquery anywhere else (SELECT list, FILTER, HAVING, QUALIFY, ORDER BY).
        allowed_ids = {id(s) for s in allowed_subs}
        for q in root_expr.find_all(exp.Select):
            if q is root_expr:
                continue
            if id(q) not in allowed_ids and not any(
                p is not None and id(p) in allowed_ids for p in _ancestors(q)
            ):
                raise _Refuse("subquery_shape")

        # No other predicate relates two tables.
        outputs = {str(p.alias).lower() for p in root_expr.expressions if isinstance(p, exp.Alias)}
        for pred in root_expr.find_all(exp.Predicate):
            if id(pred) in accepted or not _local(pred, root):
                continue
            nodes = {
                self._node_or_alias(x, root, outputs)
                for x in pred.find_all(exp.Column)
                if _local(x, root)
            } - {None}
            if len(nodes) > 1:
                raise _Refuse("non_link_predicate")

        # The links form a child -> parent tree.
        parent_of_child: dict[_Node, set[_Node]] = {}
        undirected: list[frozenset[_Node]] = []
        for pair, rows in edges.items():
            grouped = self.grouped_edge(rows)
            if grouped is not None:
                parent, child = grouped
            else:
                spelled = []
                for na, ca, nb, cb in rows:
                    ra = _real(root, na[1], ca, self.columns_of)
                    rb = _real(root, nb[1], cb, self.columns_of)
                    spelled.append((na, ra, nb, rb))
                for node in {item[0] for item in spelled} | {item[2] for item in spelled}:
                    shape = self.shape(node)
                    if shape is None or shape.kind != "grouped":
                        continue
                    joined_real = set()
                    for na, ra, nb, rb in spelled:
                        if na == node:
                            joined_real.add(ra[1])
                        if nb == node:
                            joined_real.add(rb[1])
                    unique = {k for k in self.keys.get(shape.base, set()) if k}
                    if unique and unique <= joined_real:
                        continue
                    raise _Refuse(
                        "grouped_join_not_on_key "
                        f"({self.label(node, root)} is grouped; "
                        "join on every grouping key)"
                    )
                link = self.link_for({(ra[0], ra[1], rb[0], rb[1]) for _na, ra, _nb, rb in spelled})
                na, ra, nb, rb = spelled[0]
                parent, child = (na, nb) if ra[0] == link.to_object.lower() else (nb, na)
            parent_of_child.setdefault(parent, set()).add(child)
            undirected.append(pair)
            if parent[1] not in left_joined and child[1] in left_joined:
                child_shape = self.shape(child)
                grouped_reconcile = (
                    root_expr.args.get("group") is not None
                    and order.get(parent[1], 0) < order.get(child[1], 0)
                ) or (child_shape is not None and child_shape.kind == "grouped")
                if not grouped_reconcile:
                    raise _Refuse("join_kind")  # ungrouped LEFT JOIN onto child mixes grains
            if child[1] in left_joined and order.get(parent[1], 0) > order.get(child[1], 0):
                raise _Refuse("join_kind")
        mine = {(rid, a) for a in own}
        for parent, children in parent_of_child.items():
            if len(children) > 1:
                raise _Refuse(f"chasm_trap ({self.label(parent, root)} joins two child tables)")
        root_of = {n: n for n in mine}

        def find(n: _Node) -> _Node:
            while root_of[n] != n:
                n = root_of[n]
            return n

        for pair in undirected:
            a, b = sorted(pair)
            root_of[find(a)] = find(b)
        if len({find(n) for n in mine}) != 1:
            named = sorted({self.label(n, root) for n in mine})
            raise _Refuse(f"cross_product ({', '.join(named)} not joined by a verified link)")
        self._fan_trap(root_expr, root, set(parent_of_child))

    def _node_or_alias(self, c: exp.Column, root: Scope, outputs: set[str]) -> _Node | None:
        """A column's table, or None for a bare output alias (``HAVING n > 1``).

        The table column wins: DuckDB binds ``SUM(budget) AS budget`` to the
        column, so an alias sharing its name must not hide it (round 3).
        """
        try:
            return self.node(c, root)
        except _Refuse:
            if not c.table and c.name.lower() in outputs:
                return None
            raise

    def _safe_position(self, col: exp.Column, select: exp.Select, root: Scope, node: _Node) -> bool:
        """Where a repeated parent value cannot change the result."""
        cur: exp.Expression = col
        parent = col.parent
        while parent is not None and parent is not select:
            if isinstance(parent, (exp.Predicate, exp.Group)):
                return True
            # ORDER BY is safe only as the statement's own ordering (the walk
            # reaches the SELECT) or a window's. Inside an aggregate,
            # COUNT(d.name ORDER BY s.name), sqlglot wraps the argument in
            # exp.Order, so treating Order as immediately safe skipped the fan
            # trap and served 4 for a true 2 (JOIN-HOLE-01 verifier).
            if isinstance(parent, (exp.Min, exp.Max)):
                # DuckDB min(x, n) / max(x, n) return a list: not idempotent.
                return not parent.expressions
            if isinstance(parent, exp.Distinct):
                agg = parent.parent
                if not isinstance(agg, exp.AggFunc):
                    return True  # SELECT DISTINCT / DISTINCT ON: listing
                # DISTINCT drops equal VALUES, not repeated parent ROWS: only
                # COUNT(DISTINCT <the parent's whole key>) counts parents.
                cols = parent.expressions
                return (
                    isinstance(agg, exp.Count)
                    and all(isinstance(c, exp.Column) for c in cols)
                    and all(self.node(c, root) == node for c in cols)
                    and {c.name.lower() for c in cols} == self.node_keys(node, root)
                )
            if isinstance(parent, exp.Window):
                return cur is not parent.this
            if isinstance(
                parent,
                (
                    exp.Alias,
                    exp.Paren,
                    exp.Tuple,
                    exp.Order,
                    exp.Ordered,
                    exp.Coalesce,
                    exp.Nullif,
                    exp.Binary,
                    exp.Neg,
                    exp.Cast,
                    exp.TryCast,
                    exp.Case,
                    exp.If,
                    exp.Round,
                    exp.Abs,
                    *self.row_functions,
                ),
            ):
                cur, parent = parent, parent.parent
                continue
            return False
        return parent is select

    def _fan_trap(self, select: exp.Select, root: Scope, parents: set[_Node]) -> None:
        """A parent table's value may only be listed, grouped, compared or de-duplicated.

        Each parent row repeats once per child row after the join. A parent
        column is safe only where repetition cannot change the result: a
        per-row predicate, GROUP BY / ORDER BY / a window partition, MIN/MAX,
        a DISTINCT aggregate, or a bare projection. Anywhere else (COUNT, SUM,
        list(), CAST inside an aggregate, an unknown function) it is a fan trap.
        Position, not function name: a function sqlglot does not type as an
        aggregate (``list``, ``fsum``) cannot slip through.
        """
        if not parents:
            return
        outputs = {str(p.alias).lower() for p in select.expressions if isinstance(p, exp.Alias)}
        if not (
            select.args.get("group")
            or select.args.get("distinct")
            or select.find(exp.AggFunc)
            or select.find(exp.Window)
        ):
            projected = {
                self._node_or_alias(c, root, outputs)
                for p in select.expressions
                for c in p.find_all(exp.Column)
            } - {None}
            if projected and projected <= parents:
                # Only parent columns listed: each parent row repeats once per
                # child row (North x3). Not a list of parents (round 3).
                named = sorted(self.label(n, root) for n in projected if n)
                raise _Refuse(f"parent_rows_repeat ({', '.join(named)})")
        for c in select.find_all(exp.Column):
            if not _local(c, root):
                continue
            node = self._node_or_alias(c, root, outputs)
            if node is None or node not in parents or self._safe_position(c, select, root, node):
                continue
            label = self.label(node, root)
            raise _Refuse(
                f"fan_trap ({label} is the one side of the join; aggregate it "
                "before joining, or count its key with COUNT(DISTINCT key))"
            )


def _unwrap_payload(node: exp.Expression) -> exp.Expression:
    cur: exp.Expression = node
    while isinstance(cur, (exp.Paren, exp.Alias)) and cur.this is not None:
        cur = cur.this
    return cur


def _expands_table_column(node: exp.Expression) -> bool:
    """True for UNNEST/EXPLODE of a column, including LATERAL UNNEST(col)."""
    if isinstance(node, exp.Lateral) and isinstance(node.this, exp.Expression):
        return _expands_table_column(node.this)
    if not isinstance(node, (exp.Unnest, exp.Explode)):
        return False
    parts: list[exp.Expression] = []
    if node.this is not None:
        parts.append(node.this)
    parts.extend(node.expressions or [])
    return bool(parts) and all(isinstance(_unwrap_payload(p), exp.Column) for p in parts)


def row_source_why(root_expr: exp.Expression) -> str | None:
    """Why a statement may add rows no table holds, or None.

    VALUES, UNNEST of a constant, GENERATE_SERIES/RANGE and LATERAL that is
    not UNNEST(column) are rows from no table. A generator that is the whole
    query (``SELECT UNNEST([1, 2])``, ``FROM generate_series(1, 2)``) does not
    multiply another table's rows. Beside a stored table it does:
    ``SELECT s.name, UNNEST([1, 2]) FROM schools s JOIN districts d`` served 6
    for a true 3 (JOIN-HOLE-01 verifier).

    One-table ``UNNEST(column)`` expands a column that table already holds
    (``SELECT name, UNNEST(tags) FROM schools``) and is not this. The same
    UDTF beside two stored tables still is: the join's rows repeat.
    """
    gens = list(root_expr.find_all(exp.UDTF))
    series = list(root_expr.find_all(exp.GenerateSeries))
    if not gens and not series:
        return None
    cte_names = {
        str(cte.alias_or_name).lower()
        for cte in root_expr.find_all(exp.CTE)
        if cte.alias_or_name
    }
    stored = [
        t
        for t in root_expr.find_all(exp.Table)
        if isinstance(t.this, exp.Identifier)
        and (t.db or t.catalog or t.name.lower() not in cte_names)
    ]
    if not stored:
        return None
    if series or len(stored) > 1:
        return "row_generator"
    if all(_expands_table_column(g) for g in gens):
        return None
    return "row_generator"


def _ancestors(node: exp.Expression) -> list[exp.Expression]:
    out: list[exp.Expression] = []
    parent = node.parent
    while parent is not None:
        out.append(parent)
        parent = parent.parent
    return out


def unverified_join_reason(
    sql: str,
    onto: Ontology,
    violations: Sequence[Violation],
    *,
    columns_of: Mapping[str, set[str]],
    root: exp.Expression | None = None,
    row_functions: tuple[type[exp.Expression], ...] = (),
) -> str | None:
    """``unverified_join:<why>`` unless ``sql`` is the allowlisted join shape.

    ``row_functions`` (dms#284, only the ``DMS_ONTO_ASK`` lane passes any) are functions of
    one row the fan-trap walk reads through the way it reads through ``CAST``. Inside an
    aggregate they change nothing: the walk still ends at the aggregate and refuses.

    See ``_JoinRule``. Fail closed: a statement the analysis cannot finish
    proves nothing and refuses. ``root`` is the ask's already-parsed tree.
    """
    if root is not None:
        roots = [root.copy()]
    else:
        from dms_executor.sql_parse import parse_cached

        try:
            roots = [r for r in parse_cached(sql, _DIALECT) if r is not None]
        except Exception:  # noqa: BLE001
            return f"{REASON_UNVERIFIED_JOIN}:parse"
    if len(roots) != 1:
        return f"{REASON_UNVERIFIED_JOIN}:statements"
    root = roots[0]
    from dms_executor.sql_parse import rewrite_duckdb_table_form

    rewrite_duckdb_table_form(root)
    try:
        scopes = traverse_scope(root)
    except Exception:  # noqa: BLE001
        return f"{REASON_UNVERIFIED_JOIN}:scope"
    try:
        _JoinRule(onto, violations, columns_of, scopes, row_functions).check(root)
    except _Refuse as why:
        return f"{REASON_UNVERIFIED_JOIN}:{why}"
    except Exception:  # noqa: BLE001 - an analysis we cannot finish proves nothing
        return f"{REASON_UNVERIFIED_JOIN}:unanalysable"
    return None


def check_sql_against_space(
    sql: str, onto: Ontology, warehouse: Path | None, extra: Sequence[str] = ()
) -> str | None:
    """Verify ``onto`` against the lake now, then the join rule. Fail closed."""
    try:
        # Read-only: a write lease deadlocks the ask that already holds a serving read.
        con = connect_serving(Path(warehouse)) if warehouse is not None else None
        if con is None:
            return f"{REASON_UNVERIFIED_JOIN}:check_unavailable"
        try:
            violations = onto.verify(con)
        finally:
            con.close()
        cols = relation_columns(onto, warehouse, extra)
    except Exception:  # noqa: BLE001
        return f"{REASON_UNVERIFIED_JOIN}:check_unavailable"
    return unverified_join_reason(sql, onto, violations, columns_of=cols)
