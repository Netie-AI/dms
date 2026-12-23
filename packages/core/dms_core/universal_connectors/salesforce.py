"""Salesforce REST describe connector. Read-only: GET describe and optional SOQL COUNT."""

from __future__ import annotations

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

KIND = "salesforce"
DEFAULT_API = "v59.0"


def _http_transport(connection: Mapping[str, Any]) -> StdlibHttpTransport:
    from dms_core.universal_connectors.base import require_ref

    instance = require_ref(connection, "instance_url")
    token = require_ref(connection, "access_token")
    return StdlibHttpTransport(
        base_url=instance.rstrip("/"),
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )


class SalesforceHttpTransport:
    """Maps rest_get / soql onto GET-only HTTP. Refuses DML-shaped SOQL."""

    def __init__(self, http: StdlibHttpTransport, api_version: str = DEFAULT_API) -> None:
        self.http = http
        self.api_version = api_version

    def call(self, operation: str, **kwargs: Any) -> TransportResult:
        if operation == "rest_get":
            path = str(kwargs.get("path") or "")
            return self.http.call("rest_get", path=path)
        if operation == "sobjects":
            return self.http.call(
                "rest_get", path=f"/services/data/{self.api_version}/sobjects"
            )
        if operation == "describe":
            name = str(kwargs.get("name") or kwargs.get("sobject") or "")
            return self.http.call(
                "rest_get",
                path=f"/services/data/{self.api_version}/sobjects/{name}/describe",
            )
        if operation == "soql_count":
            name = str(kwargs.get("name") or "")
            if not _safe_ident(name):
                return TransportResult(ok=False, error="unsafe_ident")
            query = f"SELECT COUNT() FROM {name}"
            from urllib.parse import quote

            return self.http.call(
                "rest_get",
                path=f"/services/data/{self.api_version}/query?q={quote(query)}",
            )
        if operation == "soql":
            query = str(kwargs.get("query") or "")
            if not _read_only_soql(query):
                raise ConnectorError("write_refused")
            return TransportResult(ok=False, error="unsupported_operation")
        return TransportResult(ok=False, error="unsupported_operation")


class SalesforceConnector:
    kind = KIND

    def extract(
        self,
        connection: Mapping[str, Any],
        options: Mapping[str, Any] | None = None,
        transport: Transport | None = None,
    ) -> UniversalSourceCatalog:
        opts = dict(options or {})
        count = bool(opts.get("record_counts"))
        bus = transport or SalesforceHttpTransport(_http_transport(connection))
        catalog = empty_catalog(KIND, connection)
        catalog.source = source_info(KIND, connection)
        prov = ExtractionProvenance()
        raw: list[Any] = []

        listed = bus.call("sobjects")
        note_call(prov, "sobjects", listed)
        if not listed.ok:
            catalog.extraction = prov
            catalog.warnings.append("sobjects_failed")
            catalog.raw_metadata_sha256 = sha256_payload(raw)
            return catalog
        raw.append(listed.payload)
        names = _sobject_names(listed.payload, queryable_only=True)

        entities: list[Entity] = []
        relationships: list[Relationship] = []

        for name in names:
            described = bus.call("describe", name=name)
            note_call(prov, "describe", described, target=name)
            if not described.ok:
                catalog.warnings.append(f"describe_failed:{name}")
                continue
            raw.append({"sobject": name, "describe": described.payload})
            entity, rels = _from_describe(name, described.payload)
            if count:
                counted = bus.call("soql_count", name=name)
                note_call(prov, "soql_count", counted, target=name)
                if counted.ok and isinstance(counted.payload, Mapping):
                    total = counted.payload.get("totalSize")
                    if isinstance(total, int):
                        entity.estimated_count = total
                else:
                    catalog.warnings.append(f"count_failed:{name}")
            entities.append(entity)
            relationships.extend(rels)

        catalog.entities = entities
        catalog.relationships = relationships
        catalog.extraction = prov
        catalog.raw_metadata_sha256 = sha256_payload(raw)
        if prov.partial:
            catalog.warnings.append("partial")
        return catalog


def _sobject_names(payload: Any, *, queryable_only: bool) -> list[str]:
    rows = payload.get("sobjects") if isinstance(payload, Mapping) else payload
    if not isinstance(rows, list):
        return []
    names: list[str] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        name = str(row.get("name") or "")
        if not name:
            continue
        if queryable_only and row.get("queryable") is False:
            continue
        names.append(name)
    return names


def _from_describe(name: str, payload: Any) -> tuple[Entity, list[Relationship]]:
    data = payload if isinstance(payload, Mapping) else {}
    fields_in = data.get("fields") or []
    fields: list[FieldSpec] = []
    keys: list[str] = []
    rels: list[Relationship] = []
    if not isinstance(fields_in, list):
        fields_in = []
    for item in fields_in:
        if not isinstance(item, Mapping):
            continue
        fname = str(item.get("name") or "")
        if not fname:
            continue
        nillable = bool(item.get("nillable", True))
        identity = bool(item.get("idLookup") or item.get("unique") and fname.lower() == "id")
        is_id = fname.lower() == "id" or bool(item.get("type") == "id" and item.get("unique"))
        if is_id:
            keys.append(fname)
        pick = item.get("picklistValues") or []
        desc_parts: list[str] = []
        label = item.get("label")
        if label:
            desc_parts.append(str(label))
        if isinstance(pick, list) and pick:
            values = [
                str(p.get("value"))
                for p in pick
                if isinstance(p, Mapping) and p.get("active", True)
            ]
            if values:
                desc_parts.append("picklist:" + ",".join(values[:32]))
        fields.append(
            FieldSpec(
                name=fname,
                native_type=str(item.get("type") or item.get("soapType") or ""),
                nullable=nillable and not is_id,
                is_key=is_id or identity and fname.lower() == "id",
                description="; ".join(desc_parts),
            )
        )
        refs = item.get("referenceTo") or []
        if isinstance(refs, list):
            for target in refs:
                tname = str(target)
                if not tname:
                    continue
                rels.append(
                    Relationship(
                        from_entity=name,
                        from_fields=[fname],
                        to_entity=tname,
                        to_fields=["Id"],
                        kind="lookup",
                        evidence="referenceTo",
                    )
                )
    entity = Entity(
        name=name,
        native_kind="sobject",
        fields=fields,
        key=EntityKey(primary=keys or (["Id"] if any(f.name == "Id" for f in fields) else [])),
        estimated_count=None,
    )
    return entity, rels


def _safe_ident(name: str) -> bool:
    return bool(name) and all(ch.isalnum() or ch == "_" for ch in name)


def _read_only_soql(query: str) -> bool:
    head = query.strip().split(None, 1)
    if not head:
        return False
    verb = head[0].upper()
    if verb in {"INSERT", "UPDATE", "DELETE", "UPSERT", "MERGE", "UNDELETE"}:
        return False
    return verb == "SELECT"
