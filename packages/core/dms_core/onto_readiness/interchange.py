"""Open-standard interchange: JSON-LD, RDF Turtle, ODCS JSON/YAML.

No graph database. Round-trip preserves concepts, metrics, and relationships.
"""

from __future__ import annotations

import json
import re
from typing import Any

from dms_core.onto_readiness.models import (
    AuthorityLevel,
    BusinessConcept,
    Cardinality,
    InterchangeFormat,
    MetricContract,
    Relationship,
    SloMeta,
    SpaceSnapshot,
)

CONTEXT: dict[str, Any] = {
    "@vocab": "https://netie.ai/ns/onto#",
    "schema": "https://schema.org/",
    "odcs": "https://bitol.io/odcs/v3#",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
    "name": "schema:name",
    "description": "schema:description",
}

NS = "https://netie.ai/ns/onto#"
_SLUG = re.compile(r"[^a-z0-9]+")


def _slug(kind: str, name: str) -> str:
    body = _SLUG.sub("_", name.strip().lower()).strip("_") or "item"
    return f"{kind}_{body}"


def _ttl_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def export_snapshot(snapshot: SpaceSnapshot, fmt: InterchangeFormat | str) -> str:
    fmt = InterchangeFormat(fmt)
    if fmt is InterchangeFormat.jsonld:
        return json.dumps(_as_jsonld(snapshot), indent=2, sort_keys=True)
    if fmt is InterchangeFormat.turtle:
        return _as_turtle(snapshot)
    payload = _as_odcs(snapshot)
    if fmt is InterchangeFormat.odcs_json:
        return json.dumps(payload, indent=2, sort_keys=True)
    return _dump_yaml(payload)


def import_snapshot(payload: str, fmt: InterchangeFormat | str) -> SpaceSnapshot:
    fmt = InterchangeFormat(fmt)
    if fmt is InterchangeFormat.jsonld:
        return _from_jsonld(json.loads(payload))
    if fmt is InterchangeFormat.turtle:
        return _from_turtle(payload)
    if fmt is InterchangeFormat.odcs_json:
        return _from_odcs(json.loads(payload))
    return _from_odcs(_load_yaml(payload))


def _as_jsonld(snapshot: SpaceSnapshot) -> dict[str, Any]:
    graph: list[dict[str, Any]] = [
        {
            "@id": f"{NS}space/{_slug('space', snapshot.space_id)}",
            "@type": "Space",
            "space_id": snapshot.space_id,
        }
    ]
    for concept in snapshot.concepts:
        graph.append(
            {
                "@id": f"{NS}concept/{_slug('concept', concept.term)}",
                "@type": "BusinessConcept",
                "term": concept.term,
                "definition": concept.definition,
                "aliases": list(concept.aliases),
                "authority": concept.authority.value,
                "owner": concept.owner,
                "related_tables": list(concept.related_tables),
                "formula": concept.formula,
            }
        )
    for metric in snapshot.metrics:
        node: dict[str, Any] = {
            "@id": f"{NS}metric/{_slug('metric', metric.name)}",
            "@type": "Metric",
            "name": metric.name,
            "formula": metric.formula,
            "grain": list(metric.grain),
            "allowed_dimensions": list(metric.allowed_dimensions),
            "owner": metric.owner,
            "verification_sql": metric.verification_sql,
            "authority": metric.authority.value,
            "description": metric.description,
            "unit": metric.unit,
        }
        if metric.slo is not None:
            node["slo"] = metric.slo.model_dump(mode="json")
        graph.append(node)
    for index, rel in enumerate(snapshot.relationships):
        graph.append(
            {
                "@id": f"{NS}rel/{index}",
                "@type": "Relationship",
                "from_table": rel.from_table,
                "from_columns": list(rel.from_columns),
                "to_table": rel.to_table,
                "to_columns": list(rel.to_columns),
                "cardinality": rel.cardinality.value,
                "verified": rel.verified,
                "authority": rel.authority.value,
            }
        )
    return {"@context": CONTEXT, "@graph": graph}


def _from_jsonld(doc: dict[str, Any]) -> SpaceSnapshot:
    graph = doc.get("@graph") or []
    space_id = "imported"
    concepts: list[BusinessConcept] = []
    metrics: list[MetricContract] = []
    rels: list[Relationship] = []
    for node in graph:
        types = node.get("@type")
        kind = types if isinstance(types, str) else (types or [None])[0]
        if kind == "Space":
            space_id = str(node.get("space_id") or space_id)
        elif kind == "BusinessConcept":
            concepts.append(
                BusinessConcept(
                    term=str(node["term"]),
                    definition=str(node.get("definition") or ""),
                    aliases=list(node.get("aliases") or []),
                    authority=AuthorityLevel(node.get("authority") or "inferred"),
                    owner=node.get("owner"),
                    related_tables=list(node.get("related_tables") or []),
                    formula=node.get("formula"),
                )
            )
        elif kind == "Metric":
            slo_raw = node.get("slo")
            metrics.append(
                MetricContract(
                    name=str(node["name"]),
                    formula=str(node["formula"]),
                    grain=list(node.get("grain") or []),
                    allowed_dimensions=list(node.get("allowed_dimensions") or []),
                    owner=node.get("owner"),
                    verification_sql=node.get("verification_sql"),
                    slo=SloMeta.model_validate(slo_raw) if slo_raw else None,
                    authority=AuthorityLevel(node.get("authority") or "inferred"),
                    description=node.get("description"),
                    unit=node.get("unit"),
                )
            )
        elif kind == "Relationship":
            rels.append(
                Relationship(
                    from_table=str(node["from_table"]),
                    from_columns=list(node.get("from_columns") or []),
                    to_table=str(node["to_table"]),
                    to_columns=list(node.get("to_columns") or []),
                    cardinality=Cardinality(node.get("cardinality") or "unknown"),
                    verified=bool(node.get("verified")),
                    authority=AuthorityLevel(node.get("authority") or "inferred"),
                )
            )
    return SpaceSnapshot(space_id=space_id, concepts=concepts, metrics=metrics, relationships=rels)


def _lit(pred: str, value: str | None, *, last: bool = False) -> str:
    if value is None:
        return ""
    end = " ." if last else " ;"
    return f'    onto:{pred} "{_ttl_escape(value)}"{end}\n'


def _as_turtle(snapshot: SpaceSnapshot) -> str:
    lines = [
        "@prefix onto: <https://netie.ai/ns/onto#> .",
        "@prefix schema: <https://schema.org/> .",
        "",
        f"onto:{_slug('space', snapshot.space_id)} a onto:Space ;",
        f'    onto:space_id "{_ttl_escape(snapshot.space_id)}" .',
        "",
    ]
    for concept in snapshot.concepts:
        subject = f"onto:{_slug('concept', concept.term)}"
        lines.append(f"{subject} a onto:BusinessConcept ;")
        lines.append(_lit("term", concept.term).rstrip("\n"))
        lines.append(_lit("definition", concept.definition).rstrip("\n"))
        lines.append(_lit("authority", concept.authority.value).rstrip("\n"))
        if concept.owner:
            lines.append(_lit("owner", concept.owner).rstrip("\n"))
        if concept.formula:
            lines.append(_lit("formula", concept.formula).rstrip("\n"))
        for alias in concept.aliases:
            lines.append(_lit("alias", alias).rstrip("\n"))
        for table in concept.related_tables:
            lines.append(_lit("related_table", table).rstrip("\n"))
        if lines[-1].endswith(" ;"):
            lines[-1] = lines[-1][:-2] + " ."
        lines.append("")
    for metric in snapshot.metrics:
        subject = f"onto:{_slug('metric', metric.name)}"
        lines.append(f"{subject} a onto:Metric ;")
        lines.append(_lit("name", metric.name).rstrip("\n"))
        lines.append(_lit("formula", metric.formula).rstrip("\n"))
        lines.append(_lit("authority", metric.authority.value).rstrip("\n"))
        if metric.owner:
            lines.append(_lit("owner", metric.owner).rstrip("\n"))
        if metric.verification_sql:
            lines.append(_lit("verification_sql", metric.verification_sql).rstrip("\n"))
        if metric.description:
            lines.append(_lit("description", metric.description).rstrip("\n"))
        if metric.unit:
            lines.append(_lit("unit", metric.unit).rstrip("\n"))
        for grain in metric.grain:
            lines.append(_lit("grain", grain).rstrip("\n"))
        for dim in metric.allowed_dimensions:
            lines.append(_lit("allowed_dimension", dim).rstrip("\n"))
        if metric.slo is not None:
            if metric.slo.freshness:
                lines.append(_lit("slo_freshness", metric.slo.freshness).rstrip("\n"))
            if metric.slo.completeness is not None:
                lines.append(_lit("slo_completeness", str(metric.slo.completeness)).rstrip("\n"))
            if metric.slo.accuracy_notes:
                lines.append(_lit("slo_accuracy_notes", metric.slo.accuracy_notes).rstrip("\n"))
        if lines[-1].endswith(" ;"):
            lines[-1] = lines[-1][:-2] + " ."
        lines.append("")
    for index, rel in enumerate(snapshot.relationships):
        subject = f"onto:rel_{index}"
        lines.append(f"{subject} a onto:Relationship ;")
        lines.append(_lit("from_table", rel.from_table).rstrip("\n"))
        lines.append(_lit("to_table", rel.to_table).rstrip("\n"))
        lines.append(_lit("cardinality", rel.cardinality.value).rstrip("\n"))
        lines.append(_lit("verified", "true" if rel.verified else "false").rstrip("\n"))
        lines.append(_lit("authority", rel.authority.value).rstrip("\n"))
        for col in rel.from_columns:
            lines.append(_lit("from_column", col).rstrip("\n"))
        for col in rel.to_columns:
            lines.append(_lit("to_column", col).rstrip("\n"))
        if lines[-1].endswith(" ;"):
            lines[-1] = lines[-1][:-2] + " ."
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


_TRIPLE = re.compile(r"^(onto:[A-Za-z0-9_]+)\s+a\s+onto:(\w+)\s*;\s*$")
_PRED = re.compile(r'^\s+onto:([A-Za-z0-9_]+)\s+"((?:\\.|[^"\\])*)"\s*([;.])\s*$')


def _unesc(text: str) -> str:
    return text.replace("\\n", "\n").replace('\\"', '"').replace("\\\\", "\\")


def _from_turtle(text: str) -> SpaceSnapshot:
    space_id = "imported"
    concepts: dict[str, dict[str, Any]] = {}
    metrics: dict[str, dict[str, Any]] = {}
    rels: dict[str, dict[str, Any]] = {}
    current: dict[str, Any] | None = None
    current_kind = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("@") or line.startswith("#"):
            continue
        headed = _TRIPLE.match(raw) if raw.startswith("onto:") else None
        if headed is None and raw.startswith("onto:"):
            headed = re.match(r"^(onto:[A-Za-z0-9_]+)\s+a\s+onto:(\w+)\s*;\s*$", raw)
        if headed:
            subject, kind = headed.group(1), headed.group(2)
            if kind == "Space":
                current = {"_kind": "Space"}
                current_kind = "Space"
            elif kind == "BusinessConcept":
                current = {"aliases": [], "related_tables": []}
                concepts[subject] = current
                current_kind = kind
            elif kind == "Metric":
                current = {"grain": [], "allowed_dimensions": []}
                metrics[subject] = current
                current_kind = kind
            elif kind == "Relationship":
                current = {"from_columns": [], "to_columns": []}
                rels[subject] = current
                current_kind = kind
            else:
                current = None
                current_kind = ""
            continue
        pred = _PRED.match(raw)
        if not pred or current is None:
            continue
        key, value, _end = pred.group(1), _unesc(pred.group(2)), pred.group(3)
        if current_kind == "Space" and key == "space_id":
            space_id = value
        elif key == "alias":
            current.setdefault("aliases", []).append(value)
        elif key == "related_table":
            current.setdefault("related_tables", []).append(value)
        elif key == "grain":
            current.setdefault("grain", []).append(value)
        elif key == "allowed_dimension":
            current.setdefault("allowed_dimensions", []).append(value)
        elif key == "from_column":
            current.setdefault("from_columns", []).append(value)
        elif key == "to_column":
            current.setdefault("to_columns", []).append(value)
        elif key == "slo_freshness":
            current.setdefault("slo", {})["freshness"] = value
        elif key == "slo_completeness":
            current.setdefault("slo", {})["completeness"] = float(value)
        elif key == "slo_accuracy_notes":
            current.setdefault("slo", {})["accuracy_notes"] = value
        elif key == "verified":
            current["verified"] = value == "true"
        else:
            current[key] = value
    concept_models = [
        BusinessConcept(
            term=str(item["term"]),
            definition=str(item.get("definition") or ""),
            aliases=list(item.get("aliases") or []),
            authority=AuthorityLevel(item.get("authority") or "inferred"),
            owner=item.get("owner"),
            related_tables=list(item.get("related_tables") or []),
            formula=item.get("formula"),
        )
        for item in concepts.values()
        if item.get("term")
    ]
    metric_models = [
        MetricContract(
            name=str(item["name"]),
            formula=str(item["formula"]),
            grain=list(item.get("grain") or []),
            allowed_dimensions=list(item.get("allowed_dimensions") or []),
            owner=item.get("owner"),
            verification_sql=item.get("verification_sql"),
            slo=SloMeta.model_validate(item["slo"]) if item.get("slo") else None,
            authority=AuthorityLevel(item.get("authority") or "inferred"),
            description=item.get("description"),
            unit=item.get("unit"),
        )
        for item in metrics.values()
        if item.get("name") and item.get("formula")
    ]
    rel_models = [
        Relationship(
            from_table=str(item["from_table"]),
            from_columns=list(item.get("from_columns") or []),
            to_table=str(item["to_table"]),
            to_columns=list(item.get("to_columns") or []),
            cardinality=Cardinality(item.get("cardinality") or "unknown"),
            verified=bool(item.get("verified")),
            authority=AuthorityLevel(item.get("authority") or "inferred"),
        )
        for item in rels.values()
        if item.get("from_table") and item.get("to_table")
    ]
    return SpaceSnapshot(
        space_id=space_id,
        concepts=concept_models,
        metrics=metric_models,
        relationships=rel_models,
    )


def _as_odcs(snapshot: SpaceSnapshot) -> dict[str, Any]:
    return {
        "apiVersion": "v3.1.0",
        "kind": "DataContract",
        "id": snapshot.space_id,
        "info": {"title": snapshot.space_id, "version": "1.0.0"},
        "terms": [item.model_dump(mode="json") for item in snapshot.concepts],
        "metrics": [item.model_dump(mode="json") for item in snapshot.metrics],
        "relationships": [item.model_dump(mode="json") for item in snapshot.relationships],
    }


def _from_odcs(doc: dict[str, Any]) -> SpaceSnapshot:
    return SpaceSnapshot(
        space_id=str(doc.get("id") or "imported"),
        concepts=[BusinessConcept.model_validate(item) for item in doc.get("terms") or []],
        metrics=[MetricContract.model_validate(item) for item in doc.get("metrics") or []],
        relationships=[
            Relationship.model_validate(item) for item in doc.get("relationships") or []
        ],
    )


def _dump_yaml(payload: dict[str, Any]) -> str:
    try:
        import yaml
    except ImportError:
        return json.dumps(payload, indent=2, sort_keys=True)
    return yaml.safe_dump(payload, sort_keys=True)


def _load_yaml(text: str) -> dict[str, Any]:
    try:
        import yaml
    except ImportError:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("odcs payload must be an object") from None
        return data
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ValueError("odcs payload must be an object")
    return data
