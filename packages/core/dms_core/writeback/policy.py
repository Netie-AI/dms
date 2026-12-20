"""Deterministic blast-radius gate. Limits only; no domain meaning."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from dms_core.writeback.models import (
    DiffPreview,
    Operation,
    OperationKind,
    canonical_dumps,
    sha256_hex,
)


@dataclass(frozen=True)
class BlastPolicy:
    max_rows: int = 1000
    max_spend: float | None = None
    spend_field: str | None = None
    allowed_targets: frozenset[str] = frozenset()
    allowed_operations: frozenset[str] = frozenset()
    deny_delete: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed_operations": sorted(self.allowed_operations),
            "allowed_targets": sorted(self.allowed_targets),
            "deny_delete": self.deny_delete,
            "max_rows": self.max_rows,
            "max_spend": self.max_spend,
            "spend_field": self.spend_field,
        }


def check(
    target_name: str,
    operations: Sequence[Operation],
    preview: DiffPreview,
    policy: BlastPolicy,
) -> dict[str, Any]:
    reasons: list[str] = []
    kinds = [str(op.kind) for op in operations]
    if policy.allowed_targets and target_name not in policy.allowed_targets:
        reasons.append("policy_target_denied")
    if policy.allowed_operations:
        for kind in kinds:
            if kind not in policy.allowed_operations:
                reasons.append("policy_operation_denied")
                break
    if policy.deny_delete and any(op.kind is OperationKind.DELETE for op in operations):
        reasons.append("policy_delete_denied")
    if preview.affected_count > policy.max_rows:
        reasons.append("policy_max_rows")
    spend = _spend(preview, policy.spend_field)
    if policy.max_spend is not None and spend is not None and spend > policy.max_spend:
        reasons.append("policy_max_spend")
    if policy.max_spend is not None and policy.spend_field and spend is None:
        reasons.append("policy_spend_unreadable")
    result = {
        "affected_count": preview.affected_count,
        "allowed": not reasons,
        "operations": kinds,
        "reasons": reasons,
        "spend": spend,
        "target": target_name,
    }
    result["result_sha256"] = sha256_hex(canonical_dumps(result))
    return result


def _spend(preview: DiffPreview, field_name: str | None) -> float | None:
    if not field_name:
        return None
    total = 0.0
    seen = False
    for diff in preview.diffs:
        row = diff.after if diff.after is not None else diff.before
        if row is None or field_name not in row:
            continue
        value = row[field_name]
        try:
            total += float(value)
        except (TypeError, ValueError):
            return None
        seen = True
    return total if seen else 0.0
