"""JSON-serialisable UniversalSourceCatalog (schema_version v1).

Connectors map native metadata into this shape without interpreting
business meaning. Dataclasses so the module stays import-light.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

SCHEMA_VERSION = "universal_source_catalog.v1"
CONNECTOR_VERSION = "0.1.0"

SourceKind = Literal["dynamodb", "mongodb", "salesforce", "mssql", "openapi"]
NativeKind = Literal["table", "collection", "object", "sobject", "resource", "nested"]
RelationshipKind = Literal[
    "declared_fk",
    "reference_field",
    "nested",
    "lookup",
    "inferred_candidate",
]

SOURCE_KINDS: tuple[str, ...] = ("dynamodb", "mongodb", "salesforce", "mssql", "openapi")


@dataclass
class FieldSpec:
    name: str
    native_type: str = ""
    nullable: bool = True
    is_key: bool = False
    description: str = ""


@dataclass
class EntityKey:
    primary: list[str] = field(default_factory=list)
    partition: list[str] = field(default_factory=list)
    sort: list[str] = field(default_factory=list)


@dataclass
class IndexSpec:
    name: str
    fields: list[str] = field(default_factory=list)
    unique: bool = False
    kind: str = ""


@dataclass
class FieldStat:
    count: int = 0
    distinct_estimate: int | None = None
    null_rate: float | None = None
    native_type: str = ""


@dataclass
class SampleProfile:
    sample_size: int = 0
    field_stats: dict[str, FieldStat] = field(default_factory=dict)
    masked_examples: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Entity:
    name: str
    native_kind: str
    fields: list[FieldSpec] = field(default_factory=list)
    key: EntityKey = field(default_factory=EntityKey)
    estimated_count: int | None = None
    indexes: list[IndexSpec] = field(default_factory=list)
    sample_profile: SampleProfile = field(default_factory=SampleProfile)


@dataclass
class Relationship:
    from_entity: str
    from_fields: list[str]
    to_entity: str
    to_fields: list[str]
    kind: str
    evidence: str = ""


@dataclass
class TransportCall:
    operation: str
    ok: bool
    error: str = ""
    target: str = ""


@dataclass
class ExtractionProvenance:
    calls: list[TransportCall] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    partial: bool = False


@dataclass
class SourceInfo:
    kind: str
    name: str
    read_only: bool = True
    captured_at: str = ""
    connector_version: str = CONNECTOR_VERSION


@dataclass
class UniversalSourceCatalog:
    source: SourceInfo
    entities: list[Entity] = field(default_factory=list)
    relationships: list[Relationship] = field(default_factory=list)
    raw_metadata_sha256: str = ""
    warnings: list[str] = field(default_factory=list)
    extraction: ExtractionProvenance = field(default_factory=ExtractionProvenance)
    schema_version: str = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return _plain(asdict(self))


def _plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def catalog_index(catalog: UniversalSourceCatalog) -> dict[str, set[str]]:
    """entity name -> field names. Structural lookup for the mapper check."""
    out: dict[str, set[str]] = {}
    for ent in catalog.entities:
        out[ent.name] = {f.name for f in ent.fields}
    return out
