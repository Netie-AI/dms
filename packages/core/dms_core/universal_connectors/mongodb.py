"""MongoDB metadata connector. pymongo is imported only inside the driver transport."""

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

KIND = "mongodb"
DEFAULT_SAMPLE_LIMIT = 25


def _load_pymongo() -> Any:
    try:
        import pymongo  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ConnectorError("driver_missing:pymongo") from exc
    return pymongo


class MongoDbDriverTransport:
    def __init__(self, connection: Mapping[str, Any]) -> None:
        from dms_core.universal_connectors.base import require_ref, resolve_ref

        self._connection = dict(connection)
        self._client: Any = None
        self._db: Any = None
        self._resolve = resolve_ref
        self._require = require_ref

    def _db_or_raise(self) -> Any:
        if self._db is not None:
            return self._db
        pymongo = _load_pymongo()
        uri = self._require(self._connection, "uri")
        db_name = self._resolve(self._connection, "database") or str(
            self._connection.get("database") or ""
        )
        if not db_name:
            raise ConnectorError("connection_ref_missing:database")
        self._client = pymongo.MongoClient(uri, serverSelectionTimeoutMS=5000)
        self._db = self._client[db_name]
        return self._db

    def call(self, operation: str, **kwargs: Any) -> TransportResult:
        try:
            db = self._db_or_raise()
            if operation == "list_collections":
                names = db.list_collection_names()
                return TransportResult(ok=True, payload={"collections": list(names)})
            name = str(kwargs.get("name") or kwargs.get("collection") or "")
            coll = db[name]
            if operation == "list_indexes":
                indexes = list(coll.list_indexes())
                return TransportResult(ok=True, payload={"indexes": indexes})
            if operation == "sample_documents":
                limit = int(kwargs.get("limit") or DEFAULT_SAMPLE_LIMIT)
                docs = list(coll.aggregate([{"$sample": {"size": limit}}]))
                if not docs:
                    docs = list(coll.find().limit(limit))
                return TransportResult(ok=True, payload={"documents": _jsonable(docs)})
            if operation == "estimated_count":
                count = int(coll.estimated_document_count())
                return TransportResult(ok=True, payload={"count": count})
            return TransportResult(ok=False, error="unsupported_operation")
        except ConnectorError:
            raise
        except Exception as exc:
            return TransportResult(ok=False, error=type(exc).__name__)


class MongoDbConnector:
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
        bus = transport or MongoDbDriverTransport(connection)
        catalog = empty_catalog(KIND, connection)
        catalog.source = source_info(KIND, connection)
        prov = ExtractionProvenance()
        raw: list[Any] = []

        listed = bus.call("list_collections")
        note_call(prov, "list_collections", listed)
        if not listed.ok:
            catalog.extraction = prov
            catalog.warnings.append("list_collections_failed")
            catalog.raw_metadata_sha256 = sha256_payload(raw)
            return catalog
        raw.append(listed.payload)
        names = _collection_names(listed.payload)

        entities: list[Entity] = []
        relationships: list[Relationship] = []

        for name in names:
            entity = Entity(name=name, native_kind="collection")
            indexed = bus.call("list_indexes", name=name)
            note_call(prov, "list_indexes", indexed, target=name)
            if indexed.ok:
                raw.append({"collection": name, "indexes": indexed.payload})
                entity.indexes, pk = _indexes_from(indexed.payload)
                entity.key = EntityKey(primary=pk)
            else:
                catalog.warnings.append(f"indexes_failed:{name}")
            counted = bus.call("estimated_count", name=name)
            note_call(prov, "estimated_count", counted, target=name)
            if counted.ok and isinstance(counted.payload, Mapping):
                count = counted.payload.get("count")
                if isinstance(count, int):
                    entity.estimated_count = count
            docs: list[dict[str, Any]] = []
            if sample:
                sampled = bus.call("sample_documents", name=name, limit=sample_limit)
                note_call(prov, "sample_documents", sampled, target=name)
                if sampled.ok:
                    raw.append({"collection": name, "sample": sampled.payload})
                    docs = _documents(sampled.payload)
                    nested_entities, nested_rels, fields = _discover(name, docs)
                    entity.fields = fields
                    for f in entity.fields:
                        if f.name in set(entity.key.primary):
                            f.is_key = True
                            f.nullable = False
                    top = [f.name for f in fields if "." not in f.name]
                    entity.sample_profile = SampleProfile(
                        sample_size=len(docs),
                        field_stats=field_stats_from(docs, top),
                        masked_examples=[mask_record(row) for row in docs[:5]],
                    )
                    entities.extend(nested_entities)
                    relationships.extend(nested_rels)
                else:
                    catalog.warnings.append(f"sample_failed:{name}")
            entities.append(entity)

        catalog.entities = entities
        catalog.relationships = relationships
        catalog.extraction = prov
        catalog.raw_metadata_sha256 = sha256_payload(raw)
        if prov.partial:
            catalog.warnings.append("partial")
        return catalog


def _collection_names(payload: Any) -> list[str]:
    if isinstance(payload, Mapping):
        names = payload.get("collections") or payload.get("names")
        if isinstance(names, list):
            return [str(n) for n in names]
    if isinstance(payload, list):
        return [str(n) for n in payload]
    return []


def _indexes_from(payload: Any) -> tuple[list[IndexSpec], list[str]]:
    rows = payload.get("indexes") if isinstance(payload, Mapping) else payload
    if not isinstance(rows, list):
        return [], ["_id"]
    indexes: list[IndexSpec] = []
    primary: list[str] = ["_id"]
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        keys = row.get("key") or {}
        fields = list(keys.keys()) if isinstance(keys, Mapping) else []
        name = str(row.get("name") or "")
        unique = bool(row.get("unique"))
        indexes.append(
            IndexSpec(
                name=name,
                fields=[str(f) for f in fields],
                unique=unique,
                kind="index",
            )
        )
        if name == "_id_":
            primary = [str(f) for f in fields] or ["_id"]
    return indexes, primary


def _documents(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, Mapping):
        docs = payload.get("documents") or payload.get("docs") or []
        if isinstance(docs, list):
            return [dict(d) for d in docs if isinstance(d, Mapping)]
    if isinstance(payload, list):
        return [dict(d) for d in payload if isinstance(d, Mapping)]
    return []


def _discover(
    collection: str, docs: list[dict[str, Any]]
) -> tuple[list[Entity], list[Relationship], list[FieldSpec]]:
    fields: dict[str, FieldSpec] = {}
    nested_entities: dict[str, Entity] = {}
    rels: list[Relationship] = []

    def walk(prefix: str, parent: str, value: Any) -> None:
        if not isinstance(value, dict):
            return
        for key, inner in value.items():
            name = f"{prefix}.{key}" if prefix else str(key)
            if name not in fields:
                fields[name] = FieldSpec(
                    name=name,
                    native_type=json_type(inner),
                    nullable=True,
                    description="sampled_field",
                )
            if isinstance(inner, dict):
                child = f"{collection}.{name}"
                if child not in nested_entities:
                    nested_entities[child] = Entity(
                        name=child,
                        native_kind="nested",
                        fields=[],
                    )
                    rels.append(
                        Relationship(
                            from_entity=parent,
                            from_fields=[name],
                            to_entity=child,
                            to_fields=[],
                            kind="nested",
                            evidence="nested_document",
                        )
                    )
                walk(name, child, inner)
            elif isinstance(inner, list) and inner and isinstance(inner[0], dict):
                child = f"{collection}.{name}[]"
                if child not in nested_entities:
                    nested_entities[child] = Entity(name=child, native_kind="nested", fields=[])
                    rels.append(
                        Relationship(
                            from_entity=parent,
                            from_fields=[name],
                            to_entity=child,
                            to_fields=[],
                            kind="nested",
                            evidence="nested_array",
                        )
                    )
                walk(name, child, inner[0])

    for doc in docs:
        walk("", collection, doc)

    for ent in nested_entities.values():
        prefix = ent.name[len(collection) + 1 :].rstrip("[]")
        ent.fields = [f for f in fields.values() if f.name.startswith(prefix + ".")]

    return list(nested_entities.values()), rels, list(fields.values())


def _jsonable(docs: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for doc in docs:
        if not isinstance(doc, Mapping):
            continue
        row: dict[str, Any] = {}
        for key, value in doc.items():
            if type(value).__name__ in {"ObjectId", "datetime"}:
                row[str(key)] = str(value)
            else:
                row[str(key)] = value
        out.append(row)
    return out
