"""Dataset-agnostic snapshot and report types for ontology readiness.

Shapes are structural: tables, columns, joins, contracts, authority. Nothing
here names a warehouse, industry, or demo dataset.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class AuthorityLevel(StrEnum):
    certified = "certified"
    steward_approved = "steward_approved"
    verified_query = "verified_query"
    auto_learned = "auto_learned"
    inferred = "inferred"


AUTHORITY_RANK: dict[AuthorityLevel, int] = {
    AuthorityLevel.certified: 5,
    AuthorityLevel.steward_approved: 4,
    AuthorityLevel.verified_query: 3,
    AuthorityLevel.auto_learned: 2,
    AuthorityLevel.inferred: 1,
}


class PillarId(StrEnum):
    schema_coverage = "schema_coverage"
    semantic_descriptions = "semantic_descriptions"
    identity_grain = "identity_grain"
    join_graph = "join_graph"
    metric_contracts = "metric_contracts"
    authority_glossary = "authority_glossary"
    verification_evidence = "verification_evidence"


PILLAR_IDS: tuple[PillarId, ...] = tuple(PillarId)


class MaturityBand(StrEnum):
    nascent = "nascent"
    emerging = "emerging"
    defined = "defined"
    managed = "managed"
    optimized = "optimized"


class Cardinality(StrEnum):
    one_one = "one_one"
    one_many = "one_many"
    many_one = "many_one"
    many_many = "many_many"
    unknown = "unknown"


class InterchangeFormat(StrEnum):
    jsonld = "jsonld"
    turtle = "turtle"
    odcs_json = "odcs_json"
    odcs_yaml = "odcs_yaml"


class Severity(StrEnum):
    info = "info"
    warning = "warning"
    error = "error"


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ColumnSnapshot(_Frozen):
    name: str = Field(min_length=1, max_length=256)
    data_type: str | None = None
    description: str | None = None
    business_name: str | None = None
    nullable: bool | None = None
    sample_values: list[str] = Field(default_factory=list, max_length=32)


class TableSnapshot(_Frozen):
    name: str = Field(min_length=1, max_length=256)
    columns: list[ColumnSnapshot] = Field(default_factory=list, max_length=4096)
    description: str | None = None
    grain: list[str] = Field(default_factory=list, max_length=64)
    primary_key: list[str] = Field(default_factory=list, max_length=32)
    row_count: int | None = None
    source_kind: str | None = None


class Relationship(_Frozen):
    from_table: str = Field(min_length=1, max_length=256)
    from_columns: list[str] = Field(default_factory=list, max_length=16)
    to_table: str = Field(min_length=1, max_length=256)
    to_columns: list[str] = Field(default_factory=list, max_length=16)
    cardinality: Cardinality = Cardinality.unknown
    verified: bool = False
    authority: AuthorityLevel = AuthorityLevel.inferred


class SloMeta(_Frozen):
    freshness: str | None = None
    completeness: float | None = Field(default=None, ge=0.0, le=1.0)
    accuracy_notes: str | None = None


class MetricContract(_Frozen):
    name: str = Field(min_length=1, max_length=256)
    formula: str = Field(min_length=1, max_length=8000)
    grain: list[str] = Field(default_factory=list, max_length=64)
    allowed_dimensions: list[str] = Field(default_factory=list, max_length=256)
    owner: str | None = None
    verification_sql: str | None = None
    slo: SloMeta | None = None
    authority: AuthorityLevel = AuthorityLevel.inferred
    description: str | None = None
    unit: str | None = None


class BusinessConcept(_Frozen):
    term: str = Field(min_length=1, max_length=256)
    definition: str = Field(default="", max_length=8000)
    aliases: list[str] = Field(default_factory=list, max_length=64)
    authority: AuthorityLevel = AuthorityLevel.inferred
    owner: str | None = None
    related_tables: list[str] = Field(default_factory=list, max_length=64)
    formula: str | None = None


class VerifiedQuery(_Frozen):
    id: str = Field(min_length=1, max_length=128)
    sql: str = Field(min_length=1, max_length=20000)
    authority: AuthorityLevel = AuthorityLevel.verified_query


class SpaceSnapshot(_Frozen):
    space_id: str = Field(min_length=1, max_length=200)
    tables: list[TableSnapshot] = Field(default_factory=list, max_length=4096)
    relationships: list[Relationship] = Field(default_factory=list, max_length=8192)
    concepts: list[BusinessConcept] = Field(default_factory=list, max_length=4096)
    metrics: list[MetricContract] = Field(default_factory=list, max_length=4096)
    verified_queries: list[VerifiedQuery] = Field(default_factory=list, max_length=2048)


class PillarScore(_Frozen):
    pillar: PillarId
    score: float = Field(ge=0.0, le=100.0)
    available: bool = True
    weight: float = Field(default=1.0, ge=0.0)
    signals: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


class ReadinessReport(_Frozen):
    space_id: str
    score: float = Field(ge=0.0, le=100.0)
    maturity_band: MaturityBand
    pillars: list[PillarScore]
    missing_signals: list[str] = Field(default_factory=list)
    generated_at: datetime
    degraded: bool = False


class AuthorityEntry(_Frozen):
    term: str = Field(min_length=1, max_length=256)
    definition: str = Field(default="", max_length=8000)
    authority: AuthorityLevel
    source: str | None = None
    formula: str | None = None
    owner: str | None = None


class ConflictDiagnostic(_Frozen):
    term: str
    reason: str
    authorities: list[AuthorityLevel] = Field(default_factory=list)
    formulas: list[str] = Field(default_factory=list)
    definitions: list[str] = Field(default_factory=list)


class RankReport(_Frozen):
    winners: list[AuthorityEntry]
    ranked: list[AuthorityEntry]
    conflicts: list[ConflictDiagnostic] = Field(default_factory=list)


class SqlVerificationDiagnostic(_Frozen):
    code: str
    severity: Severity
    message: str
    sql_node: str | None = None
    tables: list[str] = Field(default_factory=list)
    metric: str | None = None


class SqlVerificationResult(_Frozen):
    ok: bool
    diagnostics: list[SqlVerificationDiagnostic] = Field(default_factory=list)
    tables: list[str] = Field(default_factory=list)
    join_pairs: list[list[str]] = Field(default_factory=list)


class ActionStep(_Frozen):
    id: str
    priority: int
    pillar: str
    action: str
    why: str
    depends_on: list[str] = Field(default_factory=list)


class ReadinessActionPlan(_Frozen):
    space_id: str
    score: float
    steps: list[ActionStep]
    provider: str
    model: str | None = None
    route: str
    fallback_used: bool = False
    attempts: list[str] = Field(default_factory=list)
    provenance: dict[str, Any] = Field(default_factory=dict)


def maturity_band_for(score: float) -> MaturityBand:
    if score >= 80:
        return MaturityBand.optimized
    if score >= 60:
        return MaturityBand.managed
    if score >= 40:
        return MaturityBand.defined
    if score >= 20:
        return MaturityBand.emerging
    return MaturityBand.nascent


LiteralFormat = Literal["jsonld", "turtle", "odcs_json", "odcs_yaml"]
