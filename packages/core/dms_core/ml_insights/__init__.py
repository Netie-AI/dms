"""Dataset-agnostic analytical / forecast / anomaly harness. Flag default off."""

from dms_core.ml_insights.backtest import backtest_series
from dms_core.ml_insights.bundle import assemble_bundle, dumps_bundle, validate_bundle
from dms_core.ml_insights.drivers import attribute_and_detect, detect_anomalies, variance_bridge
from dms_core.ml_insights.flag import FLAG, is_ml_insights_enabled
from dms_core.ml_insights.framer import frame_task, profile_table
from dms_core.ml_insights.models import (
    SCHEMA_VERSION,
    AnomalyRecord,
    BacktestResult,
    DriverContribution,
    FigureCheckResult,
    VerifiedInsightBundle,
)
from dms_core.ml_insights.verifier import verify_narrative

__all__ = [
    "FLAG",
    "SCHEMA_VERSION",
    "AnomalyRecord",
    "BacktestResult",
    "DriverContribution",
    "FigureCheckResult",
    "VerifiedInsightBundle",
    "assemble_bundle",
    "attribute_and_detect",
    "backtest_series",
    "detect_anomalies",
    "dumps_bundle",
    "frame_task",
    "is_ml_insights_enabled",
    "profile_table",
    "validate_bundle",
    "variance_bridge",
    "verify_narrative",
]
