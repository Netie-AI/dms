"""Generic REST / OpenAPI catalog connector. YAML via PyYAML only if installed."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from dms_core.universal_connectors.base import (
    ConnectorError,
    StdlibHttpTransport,
    Transport,
    TransportResult,
    empty_catalog,
    note_call,
    sha256_payload,
    source_info,
)
from dms_core.universal_connectors.models import (
    Entity,
    EntityKey,
    ExtractionProvenance,
    FieldSpec,
    Relationship,
    UniversalSourceCatalog,
)

KIND = "openapi"


def _load_yaml() -> Any | None:
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        return None
    return yaml


class OpenApiConnector:
    kind = KIND

    def extract(
        self,
        connection: Mapping[str, Any],
        options: Mapping[str, Any] | None = None,
        transport: Transport | None = None,
    ) -> UniversalSourceCatalog:
        opts = dict(options or {})
        catalog = empty_catalog(KIND, connection)
        catalog.source = source_info(KIND, connection)
        prov = ExtractionProvenance()
        bus = transport
        spec, raw_blob = _load_spec(connection, opts, bus, prov, catalog)
        if spec is None:
            catalog.extraction = prov
            catalog.raw_metadata_sha256 = sha256_payload(raw_blob)
            return catalog

        entities, relationships = _from_spec(spec)
        catalog.entities = entities
        catalog.relationships = relationships
        catalog.extraction = prov
        catalog.raw_metadata_sha256 = sha256_payload(spec)
        if prov.partial:
            catalog.warnings.append("partial")
        return catalog


def _load_spec(
    connection: Mapping[str, Any],
    options: Mapping[str, Any],
    transport: Transport | None,
    prov: ExtractionProvenance,
    catalog: UniversalSourceCatalog,
) -> tuple[dict[str, Any] | None, Any]:
    inline = options.get("spec") or connection.get("spec")
    if isinstance(inline, Mapping):
        note_call(
            prov,
            "inline_spec",
            TransportResult(ok=True, payload={"keys": list(inline.keys())}),
        )
        return dict(inline), inline
    if isinstance(inline, str) and inline.strip():
        parsed, warning = _parse_document(inline)
        if warning:
            catalog.warnings.append(warning)
        ok = parsed is not None
        note_call(
            prov,
            "inline_spec_text",
            TransportResult(ok=ok, payload=None, error=warning if not ok else ""),
        )
        return parsed, inline

    if transport is not None:
        fetched = transport.call("get_spec")
        note_call(prov, "get_spec", fetched)
        if not fetched.ok:
            catalog.warnings.append("spec_fetch_failed")
            return None, None
        payload = fetched.payload
        if isinstance(payload, Mapping):
            return dict(payload), payload
        if isinstance(payload, str):
            parsed, warning = _parse_document(payload)
            if warning:
                catalog.warnings.append(warning)
            return parsed, payload
        catalog.warnings.append("spec_unreadable")
        return None, payload

    url = str(connection.get("spec_url") or options.get("spec_url") or "")
    if url:
        http = StdlibHttpTransport()
        fetched = http.call("http_get", url=url)
        note_call(prov, "http_get", fetched, target="spec_url")
        if not fetched.ok:
            catalog.warnings.append("spec_fetch_failed")
            return None, None
        payload = fetched.payload
        if isinstance(payload, Mapping):
            return dict(payload), payload
        if isinstance(payload, str):
            parsed, warning = _parse_document(payload)
            if warning:
                catalog.warnings.append(warning)
            return parsed, payload
        return None, payload

    raise ConnectorError("connection_ref_missing:spec")


def _parse_document(text: str) -> tuple[dict[str, Any] | None, str]:
    raw = text.strip()
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data, ""
        return None, "spec_not_object"
    except json.JSONDecodeError:
        pass
    yaml = _load_yaml()
    if yaml is None:
        return None, "yaml_unavailable"
    try:
        data = yaml.safe_load(raw)
    except Exception:
        return None, "spec_unreadable"
    if isinstance(data, dict):
        return data, ""
    return None, "spec_not_object"


def _from_spec(spec: Mapping[str, Any]) -> tuple[list[Entity], list[Relationship]]:
    schemas = _schemas(spec)
    entities: list[Entity] = []
    relationships: list[Relationship] = []
    for name, schema in schemas.items():
        fields, rels = _fields_of(name, schema, schemas)
        key_fields = [f.name for f in fields if f.is_key]
        entities.append(
            Entity(
                name=name,
                native_kind="resource",
                fields=fields,
                key=EntityKey(primary=key_fields),
            )
        )
        relationships.extend(rels)
    relationships.extend(_path_resources(spec, {e.name for e in entities}))
    return entities, relationships


def _schemas(spec: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    components = spec.get("components") if isinstance(spec.get("components"), Mapping) else {}
    from_components = components.get("schemas") if isinstance(components, Mapping) else None
    definitions = spec.get("definitions")
    blob = from_components if isinstance(from_components, Mapping) else definitions
    if not isinstance(blob, Mapping):
        return {}
    return {str(k): v for k, v in blob.items() if isinstance(v, Mapping)}


def _fields_of(
    entity: str, schema: Mapping[str, Any], schemas: Mapping[str, Mapping[str, Any]]
) -> tuple[list[FieldSpec], list[Relationship]]:
    props = schema.get("properties")
    if not isinstance(props, Mapping):
        props = {}
    required = {str(x) for x in (schema.get("required") or []) if isinstance(x, str)}
    fields: list[FieldSpec] = []
    rels: list[Relationship] = []
    for name, spec in props.items():
        if not isinstance(spec, Mapping):
            spec = {}
        ref = _ref_name(spec)
        nullable = name not in required and not bool(spec.get("required"))
        native = str(spec.get("type") or spec.get("format") or ("ref" if ref else "object"))
        desc = str(spec.get("description") or "")
        is_key = name in {"id", "Id", "_id"} or str(spec.get("x-primary-key") or "") == "true"
        fields.append(
            FieldSpec(
                name=str(name),
                native_type=native if not ref else f"ref:{ref}",
                nullable=nullable and not is_key,
                is_key=is_key,
                description=desc,
            )
        )
        if ref:
            rels.append(
                Relationship(
                    from_entity=entity,
                    from_fields=[str(name)],
                    to_entity=ref,
                    to_fields=[],
                    kind="reference_field",
                    evidence="$ref",
                )
            )
        items = spec.get("items")
        if isinstance(items, Mapping):
            item_ref = _ref_name(items)
            if item_ref:
                rels.append(
                    Relationship(
                        from_entity=entity,
                        from_fields=[str(name)],
                        to_entity=item_ref,
                        to_fields=[],
                        kind="reference_field",
                        evidence="items.$ref",
                    )
                )
    return fields, rels


def _ref_name(spec: Mapping[str, Any]) -> str:
    ref = spec.get("$ref")
    if not isinstance(ref, str) or not ref:
        return ""
    return ref.rstrip("/").rsplit("/", 1)[-1]


def _path_resources(spec: Mapping[str, Any], known: set[str]) -> list[Relationship]:
    paths = spec.get("paths")
    if not isinstance(paths, Mapping):
        return []
    rels: list[Relationship] = []
    for path, item in paths.items():
        if not isinstance(item, Mapping):
            continue
        for method, op in item.items():
            if not isinstance(op, Mapping):
                continue
            if str(method).lower() not in {"get", "head", "options"}:
                continue
            ref = _response_ref(op)
            if ref and ref in known:
                rels.append(
                    Relationship(
                        from_entity=str(path),
                        from_fields=[],
                        to_entity=ref,
                        to_fields=[],
                        kind="reference_field",
                        evidence=f"path:{method}",
                    )
                )
    return rels


def _response_ref(op: Mapping[str, Any]) -> str:
    responses = op.get("responses")
    if not isinstance(responses, Mapping):
        return ""
    for code in ("200", "201"):
        body = responses.get(code)
        if not isinstance(body, Mapping):
            continue
        content = body.get("content")
        if isinstance(content, Mapping):
            for media in content.values():
                if isinstance(media, Mapping):
                    schema = media.get("schema")
                    if isinstance(schema, Mapping):
                        name = _ref_name(schema)
                        if name:
                            return name
                        items = schema.get("items")
                        if isinstance(items, Mapping):
                            name = _ref_name(items)
                            if name:
                                return name
        schema = body.get("schema")
        if isinstance(schema, Mapping):
            return _ref_name(schema)
    return ""
