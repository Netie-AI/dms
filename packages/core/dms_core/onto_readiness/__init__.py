"""Ontology readiness at scale. Gated by ``DMS_ONTO_READINESS`` (default off)."""

from dms_core.onto_readiness.flag import FLAG, is_onto_readiness_enabled
from dms_core.onto_readiness.interchange import export_snapshot, import_snapshot
from dms_core.onto_readiness.metric_contract import MetricContractRegistry, validate_metric_contract
from dms_core.onto_readiness.models import (
    AuthorityEntry,
    MetricContract,
    PillarScore,
    ReadinessActionPlan,
    ReadinessReport,
    SpaceSnapshot,
    SqlVerificationDiagnostic,
)
from dms_core.onto_readiness.ontorank import rank_entries
from dms_core.onto_readiness.planner import plan_actions
from dms_core.onto_readiness.scorer import assess_space
from dms_core.onto_readiness.sql_verifier import verify_sql

__all__ = [
    "FLAG",
    "AuthorityEntry",
    "MetricContract",
    "MetricContractRegistry",
    "PillarScore",
    "ReadinessActionPlan",
    "ReadinessReport",
    "SpaceSnapshot",
    "SqlVerificationDiagnostic",
    "assess_space",
    "export_snapshot",
    "import_snapshot",
    "is_onto_readiness_enabled",
    "plan_actions",
    "rank_entries",
    "validate_metric_contract",
    "verify_sql",
]
