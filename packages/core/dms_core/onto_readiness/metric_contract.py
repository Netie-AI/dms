"""ODCS-inspired metric and concept contract registry.

In-memory plus a JSON file helper. Validation is structural (formula, grain,
allowed dimensions, owner, verification SQL, SLO) and dataset-agnostic.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from dms_core.onto_readiness.models import MetricContract


class ContractIssue(dict[str, str]):
    """``field`` / ``code`` / ``message`` triple for a validation miss."""


def validate_metric_contract(contract: MetricContract) -> list[ContractIssue]:
    """Return issues. Empty means the contract is structurally complete enough to store."""
    issues: list[ContractIssue] = []
    if not contract.name.strip():
        issues.append(ContractIssue(field="name", code="missing", message="name is required"))
    if not contract.formula.strip():
        issues.append(ContractIssue(field="formula", code="missing", message="formula is required"))
    if not contract.grain:
        issues.append(ContractIssue(field="grain", code="missing", message="grain is required"))
    if contract.verification_sql is not None:
        sql = contract.verification_sql.strip()
        if sql and not sql.lower().lstrip().startswith(("select", "with")):
            issues.append(
                ContractIssue(
                    field="verification_sql",
                    code="not_select",
                    message="verification_sql must be a SELECT or WITH",
                )
            )
    if contract.slo is not None and contract.slo.completeness is not None:
        if not 0.0 <= contract.slo.completeness <= 1.0:
            issues.append(
                ContractIssue(
                    field="slo.completeness",
                    code="range",
                    message="completeness must be 0..1",
                )
            )
    return issues


class MetricContractRegistry:
    """Name-keyed in-memory store with JSON persistence."""

    def __init__(self) -> None:
        self._items: dict[str, MetricContract] = {}

    def put(self, contract: MetricContract) -> list[ContractIssue]:
        issues = validate_metric_contract(contract)
        if issues:
            return issues
        self._items[contract.name.strip().lower()] = contract
        return []

    def get(self, name: str) -> MetricContract | None:
        return self._items.get(name.strip().lower())

    def all_contracts(self) -> list[MetricContract]:
        return list(self._items.values())

    def save_json(self, path: str | Path) -> None:
        payload = [item.model_dump(mode="json") for item in self._items.values()]
        Path(path).write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")

    def load_json(self, path: str | Path) -> list[ContractIssue]:
        raw: Any = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return [
                ContractIssue(field="root", code="not_list", message="JSON root must be a list")
            ]
        issues: list[ContractIssue] = []
        for index, item in enumerate(raw):
            try:
                contract = MetricContract.model_validate(item)
            except ValidationError as exc:
                issues.append(
                    ContractIssue(
                        field=f"[{index}]",
                        code="invalid",
                        message=exc.errors()[0]["msg"],
                    )
                )
                continue
            issues.extend(self.put(contract))
        return issues
