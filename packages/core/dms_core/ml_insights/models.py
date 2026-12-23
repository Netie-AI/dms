"""Pydantic v2 contracts for the ML insights engine."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = "netie.insight_bundle.v1"
TaskType = Literal[
    "forecast",
    "anomaly",
    "driver_attribution",
    "classification_risk",
    "segmentation",
]
ColumnKind = Literal["numeric", "temporal", "categorical", "text", "boolean", "unknown"]
ChartKind = Literal["line", "bar", "table", "scatter"]


def canonical_sha256(payload: Any) -> str:
    """SHA-256 of canonical JSON. Key order is sorted; bytes are UTF-8."""
    text = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ColumnProfile(StrictModel):
    name: str
    inferred_kind: ColumnKind
    n: int
    n_missing: int = 0
    n_unique: int = 0
    variance: float | None = None
    min_value: float | None = None
    max_value: float | None = None
    sample_values: list[str] = Field(default_factory=list)


class SchemaSummary(StrictModel):
    columns: list[str]
    dtypes: dict[str, str] = Field(default_factory=dict)
    row_count: int = 0
    profiles: list[ColumnProfile] = Field(default_factory=list)


class ProviderProvenance(StrictModel):
    """Which hop actually answered. Never silent about a fallback."""

    provider: str
    route: str
    primary: bool = True
    attempted: list[str] = Field(default_factory=list)


class FrameResult(StrictModel):
    abstained: bool = False
    reason: str | None = None
    task_type: TaskType | None = None
    target_column: str | None = None
    time_index: str | None = None
    frequency: str | None = None
    grouping_keys: list[str] = Field(default_factory=list)
    exclude_columns: list[str] = Field(default_factory=list)
    horizon: int | None = None
    schema_summary: SchemaSummary | None = None
    provider: ProviderProvenance | None = None


class IntervalPoint(StrictModel):
    p10: float
    p50: float
    p90: float

    @model_validator(mode="after")
    def ordered(self) -> IntervalPoint:
        if self.p10 <= self.p50 <= self.p90:
            return self
        lo, mid, hi = sorted((self.p10, self.p50, self.p90))
        return self.model_copy(update={"p10": lo, "p50": mid, "p90": hi})


class ModelScore(StrictModel):
    name: str
    mape: float | None = None
    rmse: float | None = None
    mae: float | None = None
    smape: float | None = None
    n_holdout: int = 0
    selected: bool = False


class BacktestResult(StrictModel):
    abstained: bool = False
    reason: str | None = None
    selected_model: str | None = None
    scores: list[ModelScore] = Field(default_factory=list)
    intervals: list[IntervalPoint] = Field(default_factory=list)
    point_forecast: list[float] = Field(default_factory=list)
    holdout_residuals: list[float] = Field(default_factory=list)
    data_sha256: str = ""
    sql_sha256: str = ""
    horizon: int = 0


class DriverContribution(StrictModel):
    group_key: str
    contribution: float
    mix_effect: float | None = None
    rate_effect: float | None = None
    share: float = 0.0


class AnomalyRecord(StrictModel):
    key: str
    value: float
    score: float
    method: str
    is_anomaly: bool


class DriverResult(StrictModel):
    abstained: bool = False
    reason: str | None = None
    total_delta: float = 0.0
    contributions: list[DriverContribution] = Field(default_factory=list)
    anomalies: list[AnomalyRecord] = Field(default_factory=list)


class FigureCheckResult(StrictModel):
    raw: str
    value: float
    verified: bool
    source: str | None = None
    delta: float | None = None


class VerifierResult(StrictModel):
    abstained: bool = False
    reason: str | None = None
    verified_narrative: str
    checks: list[FigureCheckResult] = Field(default_factory=list)
    unverified_count: int = 0


class ChartIntent(StrictModel):
    """Neutral chart hint. Kind plus column names only. No slide template."""

    kind: ChartKind
    x: str | None = None
    y: str | None = None
    series: str | None = None


class VerifiedFinding(StrictModel):
    text: str
    checks: list[FigureCheckResult] = Field(default_factory=list)


class VerifiedInsightBundle(StrictModel):
    schema_version: Literal["netie.insight_bundle.v1"] = "netie.insight_bundle.v1"
    abstained: bool = False
    reason: str | None = None
    findings: list[VerifiedFinding] = Field(default_factory=list)
    sql: str = ""
    row_hash: str = ""
    data_sha256: str = ""
    sql_sha256: str = ""
    frame: FrameResult | None = None
    backtest: BacktestResult | None = None
    drivers: list[DriverContribution] = Field(default_factory=list)
    anomalies: list[AnomalyRecord] = Field(default_factory=list)
    chart_intents: list[ChartIntent] = Field(default_factory=list)
    provider: ProviderProvenance | None = None
    verifier: VerifierResult | None = None
