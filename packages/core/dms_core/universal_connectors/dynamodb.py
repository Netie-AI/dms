"""DynamoDB metadata connector. boto3 is imported only inside the driver transport."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from dms_core.universal_connectors.base import (
    ConnectorError,
    Transport,
    TransportResult,
    empty_catalog,
    field_stats_from,
    json_type,
    mask_record,
    note_call,
    sha256_payload,
    source_info,
)
from dms_core.universal_connectors.models import (
    Entity,
    EntityKey,
    ExtractionProvenance,
    FieldSpec,
    IndexSpec,
    Relationship,
    SampleProfile,
    UniversalSourceCatalog,
)

KIND = "dynamodb"
DEFAULT_SAMPLE_LIMIT = 25


def _load_boto3() -> Any:
    try:
        import boto3  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ConnectorError("driver_missing:boto3") from exc
    return boto3


class DynamoDbDriverTransport:
    """ListTables / DescribeTable / Scan. Read-only. boto3 loaded on first call."""

    def __init__(self, connection: Mapping[str, Any]) -> None:
        from dms_core.universal_connectors.base import resolve_ref

        self._connection = dict(connection)
        self._client: Any = None
        self._resolve = resolve_ref

    def _client_or_raise(self) -> Any:
        if self._client is not None:
            return self._client
        boto3 = _load_boto3()
        region = self._resolve(self._connection, "region") or self._resolve(
            self._connection, "region_env"
        )
        kwargs: dict[str, Any] = {}
        if region:
            kwargs["region_name"] = region
        endpoint = self._resolve(self._connection, "endpoint_url")
        if endpoint:
            kwargs["endpoint_url"] = endpoint
        key = self._resolve(self._connection, "access_key_id")
        secret = self._resolve(self._connection, "secret_access_key")
        if key and secret:
            kwargs["aws_access_key_id"] = key
            kwargs["aws_secret_access_key"] = secret
        self._client = boto3.client("dynamodb", **kwargs)
        return self._client

    def call(self, operation: str, **kwargs: Any) -> TransportResult:
        try:
            client = self._client_or_raise()
            if operation == "list_tables":
                names: list[str] = []
                token = None
                while True:
                    args: dict[str, Any] = {}
                    if token:
                        args["ExclusiveStartTableName"] = token
                    resp = client.list_tables(**args)
                    names.extend(resp.get("TableNames") or [])
                    token = resp.get("LastEvaluatedTableName")
                    if not token:
                        break
                return TransportResult(ok=True, payload={"TableNames": names})
            if operation == "describe_table":
                name = str(kwargs.get("name") or kwargs.get("table") or "")
                resp = client.describe_table(TableName=name)
                return TransportResult(ok=True, payload=resp)
            if operation == "scan_sample":
                name = str(kwargs.get("name") or kwargs.get("table") or "")
                limit = int(kwargs.get("limit") or DEFAULT_SAMPLE_LIMIT)
                resp = client.scan(TableName=name, Limit=limit)
                return TransportResult(ok=True, payload=resp)
            return TransportResult(ok=False, error="unsupported_operation")
        except ConnectorError:
            raise
        except Exception as exc:
            return TransportResult(ok=False, error=type(exc).__name__)


class DynamoDbConnector:
    kind = KIND

    def extract(
        self,
        connection: Mapping[str, Any],
        options: Mapping[str, Any] | None = None,
        transport: Transport | None = None,
    ) -> UniversalSourceCatalog:
        opts = dict(options or {})
        sample = bool(opts.get("sample", True))
        sample_limit = int(opts.get("sample_limit") or DEFAULT_SAMPLE_LIMIT)
        bus = transport or DynamoDbDriverTransport(connection)
        catalog = empty_catalog(KIND, connection)
        catalog.source = source_info(KIND, connection)
        prov = ExtractionProvenance()
        raw: list[Any] = []

        listed = bus.call("list_tables")
        note_call(prov, "list_tables", listed)
        if not listed.ok:
            catalog.extraction = prov
            catalog.warnings.append("list_tables_failed")
            catalog.raw_metadata_sha256 = sha256_payload(raw)
            return catalog
        raw.append(listed.payload)
        names = _table_names(listed.payload)

        entities: list[Entity] = []
        relationships: list[Relationship] = []
        key_fields: dict[str, list[str]] = {}

        for name in names:
            described = bus.call("describe_table", name=name)
            note_call(prov, "describe_table", described, target=name)
            if not described.ok:
                catalog.warnings.append(f"describe_failed:{name}")
                continue
            raw.append(described.payload)
            entity, keys = _entity_from_describe(name, described.payload)
            key_fields[name] = keys
            items: list[dict[str, Any]] = []
            if sample:
                scanned = bus.call("scan_sample", name=name, limit=sample_limit)
                note_call(prov, "scan_sample", scanned, target=name)
                if scanned.ok:
                    raw.append({"table": name, "sample": scanned.payload})
                    items = _scan_items(scanned.payload)
                    _merge_sample_fields(entity, items)
                    entity.sample_profile = _profile(items, [f.name for f in entity.fields])
                else:
                    catalog.warnings.append(f"sample_failed:{name}")
            entities.append(entity)

        relationships.extend(_inferred_from_keys(entities, key_fields))
        catalog.entities = entities
        catalog.relationships = relationships
        catalog.extraction = prov
        catalog.raw_metadata_sha256 = sha256_payload(raw)
        if prov.partial:
            catalog.warnings.append("partial")
        return catalog


def _table_names(payload: Any) -> list[str]:
    if isinstance(payload, Mapping):
        names = payload.get("TableNames")
        if isinstance(names, list):
            return [str(n) for n in names]
        table = payload.get("table")
        if isinstance(table, str):
            return [table]
    if isinstance(payload, list):
        return [str(n) for n in payload]
    return []


def _entity_from_describe(name: str, payload: Any) -> tuple[Entity, list[str]]:
    table = payload.get("Table") if isinstance(payload, Mapping) else None
    if not isinstance(table, Mapping):
        table = payload if isinstance(payload, Mapping) else {}
    attr_types = {
        str(a.get("AttributeName")): str(a.get("AttributeType") or "")
        for a in (table.get("AttributeDefinitions") or [])
        if isinstance(a, Mapping)
    }
    key_schema = table.get("KeySchema") or []
    partition: list[str] = []
    sort: list[str] = []
    for item in key_schema:
        if not isinstance(item, Mapping):
            continue
        attr = str(item.get("AttributeName") or "")
        role = str(item.get("KeyType") or "").upper()
        if role == "HASH":
            partition.append(attr)
        elif role == "RANGE":
            sort.append(attr)
    keys = partition + sort
    fields = [
        FieldSpec(
            name=attr,
            native_type=_ddb_type(typ),
            nullable=attr not in keys,
            is_key=attr in keys,
            description="attribute_definition",
        )
        for attr, typ in attr_types.items()
    ]
    indexes = _indexes(table)
    count = table.get("ItemCount")
    estimated = int(count) if isinstance(count, int) else None
    entity = Entity(
        name=name,
        native_kind="table",
        fields=fields,
        key=EntityKey(primary=list(keys), partition=partition, sort=sort),
        estimated_count=estimated,
        indexes=indexes,
    )
    return entity, keys


def _indexes(table: Mapping[str, Any]) -> list[IndexSpec]:
    out: list[IndexSpec] = []
    for spec, kind in (
        (table.get("GlobalSecondaryIndexes") or [], "gsi"),
        (table.get("LocalSecondaryIndexes") or [], "lsi"),
    ):
        for idx in spec:
            if not isinstance(idx, Mapping):
                continue
            fields = [
                str(k.get("AttributeName") or "")
                for k in (idx.get("KeySchema") or [])
                if isinstance(k, Mapping)
            ]
            out.append(
                IndexSpec(
                    name=str(idx.get("IndexName") or ""),
                    fields=[f for f in fields if f],
                    unique=False,
                    kind=kind,
                )
            )
    return out


def _ddb_type(code: str) -> str:
    return {"S": "string", "N": "number", "B": "binary"}.get(code, code or "unknown")


def _scan_items(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, Mapping):
        return []
    items = payload.get("Items") or payload.get("items") or []
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, Mapping):
            out.append(_unwrap_ddb(item))
    return out


def _unwrap_ddb(item: Mapping[str, Any]) -> dict[str, Any]:
    """Unwrap {\"S\": \"x\"} attribute values when present; pass through plain maps."""
    out: dict[str, Any] = {}
    for key, value in item.items():
        if isinstance(value, Mapping) and len(value) == 1:
            tag, inner = next(iter(value.items()))
            if tag in {"S", "N", "B", "BOOL", "NULL", "M", "L", "SS", "NS", "BS"}:
                out[str(key)] = _from_av(tag, inner)
                continue
        out[str(key)] = value
    return out


def _from_av(tag: str, inner: Any) -> Any:
    if tag == "S":
        return str(inner)
    if tag == "N":
        try:
            return int(inner) if str(inner).isdigit() else float(inner)
        except (TypeError, ValueError):
            return inner
    if tag == "BOOL":
        return bool(inner)
    if tag == "NULL":
        return None
    if tag == "M" and isinstance(inner, Mapping):
        return _unwrap_ddb(inner)
    if tag == "L" and isinstance(inner, list):
        return [
            _from_av(next(iter(v.keys())), next(iter(v.values())))
            if isinstance(v, Mapping) and v
            else v
            for v in inner
        ]
    return inner


def _merge_sample_fields(entity: Entity, items: list[dict[str, Any]]) -> None:
    known = {f.name: f for f in entity.fields}
    for item in items:
        for key, value in item.items():
            if key in known:
                continue
            known[key] = FieldSpec(
                name=str(key),
                native_type=json_type(value),
                nullable=True,
                is_key=False,
                description="sampled_attribute",
            )
    entity.fields = list(known.values())


def _profile(items: list[dict[str, Any]], names: list[str]) -> SampleProfile:
    return SampleProfile(
        sample_size=len(items),
        field_stats=field_stats_from(items, names),
        masked_examples=[mask_record(row) for row in items[:5]],
    )


def _inferred_from_keys(
    entities: list[Entity], key_fields: Mapping[str, list[str]]
) -> list[Relationship]:
    """Structural name equality only: a field that matches another entity's key."""
    rels: list[Relationship] = []
    by_key: dict[str, list[str]] = {}
    for ent_name, keys in key_fields.items():
        for key in keys:
            by_key.setdefault(key, []).append(ent_name)
    for ent in entities:
        field_names = {f.name for f in ent.fields}
        for key, owners in by_key.items():
            if key not in field_names:
                continue
            for owner in owners:
                if owner == ent.name:
                    continue
                rels.append(
                    Relationship(
                        from_entity=ent.name,
                        from_fields=[key],
                        to_entity=owner,
                        to_fields=[key],
                        kind="inferred_candidate",
                        evidence="field_name_equals_key",
                    )
                )
    return rels
