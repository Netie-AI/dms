"""Governance and policy gate for generic action connectors.

Default evaluator is standalone (no Cortex import). ``CortexPolicyAdapter`` is
the documented HTTP swap once Cortex is unfrozen.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from dms_core.action_connectors.schema import (
    AUTO_APPROVE_STEM,
    DAILY_CAP_STEM,
    MANAGER_STEM,
    ConnectorManifest,
    as_number,
    duplicate_window_hours,
    first_stem_number,
)

DECISION_AUTO = "auto_approved"
DECISION_MANAGER = "awaiting_manager_approval"
DECISION_BLOCKED = "blocked_by_policy"
DEFAULT_MANAGER_ROLES = frozenset({"admin", "manager"})


class PolicyAdapterUnwired(RuntimeError):
    """Cortex policy HTTP adapter is documented but not wired (engine frozen)."""


@dataclass(frozen=True)
class PolicyRequest:
    manifest: ConnectorManifest
    payload: Mapping[str, Any]
    amount: float | None
    actor_role: str
    reference_id: str | None
    now: datetime
    recent: Sequence[Mapping[str, Any]] = ()
    today_approved_total: float = 0.0


@dataclass(frozen=True)
class PolicyDecision:
    decision: str
    policy_decision_reason: str
    trace: list[dict[str, str]] = field(default_factory=list)
    amount: float | None = None


class PolicyEvaluator(Protocol):
    """Pluggable policy gate. One method, one decision object."""

    def evaluate(self, request: PolicyRequest) -> PolicyDecision:
        """Return auto_approved, awaiting_manager_approval, or blocked_by_policy."""


class StandalonePolicyEvaluator:
    """DMS-local evaluator. Works without Cortex. Numeric stems are generic."""

    def evaluate(self, request: PolicyRequest) -> PolicyDecision:
        gov = request.manifest.governance
        trace: list[dict[str, str]] = []
        role = (request.actor_role or "").strip().lower()
        allowed = _allowed_roles(gov)
        if allowed and role not in allowed:
            return _blocked(
                "This role is not in the connector's allowed_roles.",
                trace,
                request.amount,
                step="role",
                detail=f"role={role or 'missing'} not in allowed_roles",
            )
        trace.append({"step": "role", "status": "passed", "detail": f"role={role or 'any'}"})

        guard = _numeric_guard_block(gov, request.payload)
        if guard is not None:
            return _blocked(guard[0], trace, request.amount, step="threshold", detail=guard[1])
        trace.append({"step": "threshold", "status": "passed", "detail": "numeric guards clear"})

        hours = duplicate_window_hours(gov)
        if hours is not None and hours > 0 and request.reference_id:
            if _duplicate_open(request.recent, request.reference_id, request.now, hours):
                return _blocked(
                    f"An open action with this reference exists in the last {hours:g} hours.",
                    trace,
                    request.amount,
                    step="duplicate",
                    detail=f"reference_id={request.reference_id} window_hours={hours:g}",
                )
        trace.append({"step": "duplicate", "status": "passed", "detail": "no open duplicate"})

        cap = first_stem_number(gov, DAILY_CAP_STEM)
        auto_max = first_stem_number(gov, AUTO_APPROVE_STEM)
        manager_above = first_stem_number(gov, MANAGER_STEM)
        spend_policy = cap is not None or auto_max is not None or manager_above is not None
        if spend_policy and request.amount is None:
            return _blocked(
                "Spend amount could not be determined from the payload.",
                trace,
                request.amount,
                step="daily_cap",
                detail="no amount, quantity, or unit_cost fields",
            )
        amount = request.amount if request.amount is not None else 0.0
        if cap is not None and (request.today_approved_total + amount) > cap:
            return _blocked(
                "This action would exceed today's spend cap.",
                trace,
                request.amount,
                step="daily_cap",
                detail=(
                    f"today={request.today_approved_total:g} plus {amount:g} exceeds cap {cap:g}"
                ),
            )
        trace.append({"step": "daily_cap", "status": "passed", "detail": "under daily cap"})

        threshold = manager_above if manager_above is not None else auto_max
        if threshold is not None and request.amount is not None and request.amount > threshold:
            reason = (
                f"Amount {request.amount:g} is above the manager-approval threshold {threshold:g}."
            )
            trace.append({"step": "approval", "status": "manager", "detail": reason})
            return PolicyDecision(
                decision=DECISION_MANAGER,
                policy_decision_reason=reason,
                trace=trace,
                amount=request.amount,
            )
        reason = "Amount is within the auto-approve limit." if threshold is not None else (
            "No spend threshold is configured; auto-approve after human confirmation."
        )
        trace.append({"step": "approval", "status": "auto", "detail": reason})
        return PolicyDecision(
            decision=DECISION_AUTO,
            policy_decision_reason=reason,
            trace=trace,
            amount=request.amount,
        )


class CortexPolicyAdapter:
    """HTTP contract for Cortex F5 once the engine is unfrozen.

    Swap: construct with a ``cortex_client.CortexClient`` and POST the same
    :class:`PolicyRequest` fields Cortex's task catalog will accept. Never
    import CortexOS. Until that pack exists, :meth:`evaluate` refuses so a
    silent pass cannot replace the standalone evaluator.

    Plug-in: ``evaluator: PolicyEvaluator = CortexPolicyAdapter(client)``.
    """

    def __init__(self, client: Any | None = None) -> None:
        self.client = client

    def evaluate(self, request: PolicyRequest) -> PolicyDecision:
        raise PolicyAdapterUnwired("cortex_policy_adapter_unwired")


def _allowed_roles(gov: Mapping[str, Any]) -> set[str]:
    raw = gov.get("allowed_roles")
    if not isinstance(raw, list):
        return set()
    return {str(item).strip().lower() for item in raw if str(item).strip()}


def manager_roles(gov: Mapping[str, Any]) -> set[str]:
    """Roles that may four-eyes a manager-approval proposal. Steward is not one."""
    raw = gov.get("manager_roles")
    if isinstance(raw, list) and raw:
        found = {str(item).strip().lower() for item in raw if str(item).strip()}
        if found:
            return found
    return set(DEFAULT_MANAGER_ROLES)


def is_manager_role(role: str, gov: Mapping[str, Any]) -> bool:
    return (role or "").strip().lower() in manager_roles(gov)


def _blocked(
    reason: str,
    trace: list[dict[str, str]],
    amount: float | None,
    *,
    step: str,
    detail: str,
) -> PolicyDecision:
    trace.append({"step": step, "status": "blocked", "detail": detail})
    return PolicyDecision(
        decision=DECISION_BLOCKED,
        policy_decision_reason=reason,
        trace=trace,
        amount=amount,
    )


def _duplicate_open(
    recent: Sequence[Mapping[str, Any]],
    reference_id: str,
    now: datetime,
    hours: float,
) -> bool:
    window_s = hours * 3600.0
    now_aware = now if now.tzinfo else now.replace(tzinfo=UTC)
    for row in recent:
        if str(row.get("reference_id") or "") != reference_id:
            continue
        if str(row.get("decision") or "") == DECISION_BLOCKED:
            continue
        event = str(row.get("event") or "")
        if event not in {"proposed", "confirmed", "dispatched"}:
            continue
        stamp = _parse_ts(row.get("timestamp"))
        if stamp is None:
            continue
        if (now_aware - stamp).total_seconds() <= window_s:
            return True
    return False


def _parse_ts(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value:
        return None
    text = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _numeric_guard_block(
    gov: Mapping[str, Any], payload: Mapping[str, Any]
) -> tuple[str, str] | None:
    """Generic ``max_<field>`` / ``<field>_max`` / ``min_`` guards vs payload."""
    reserved = {
        AUTO_APPROVE_STEM,
        MANAGER_STEM,
        DAILY_CAP_STEM,
        "block_if_duplicate_open_po_hours",
        "block_if_duplicate_hours",
        "audit_required",
        "policy_engine",
        "secret_vault",
        "openvault_secret_ref",
        "allowed_roles",
        "manager_roles",
    }
    for key, raw in gov.items():
        if key in reserved or any(key.startswith(stem + "_") for stem in (
            AUTO_APPROVE_STEM,
            MANAGER_STEM,
            DAILY_CAP_STEM,
        )):
            continue
        limit = as_number(raw)
        if limit is None:
            continue
        field_name = _guard_field(key)
        if field_name is None:
            continue
        actual = as_number(payload.get(field_name))
        if actual is None:
            continue
        if key.startswith("max_") or key.endswith("_max") or key.startswith("guard_max_"):
            if actual > limit:
                return (
                    f"Field {field_name} is above its configured maximum.",
                    f"{field_name}={actual:g} max={limit:g}",
                )
        if key.startswith("min_") or key.endswith("_min") or key.startswith("guard_min_"):
            if actual < limit:
                return (
                    f"Field {field_name} is below its configured minimum.",
                    f"{field_name}={actual:g} min={limit:g}",
                )
    return None


def _guard_field(key: str) -> str | None:
    for prefix in ("guard_max_", "guard_min_", "max_", "min_"):
        if key.startswith(prefix):
            return key[len(prefix) :]
    for suffix in ("_max", "_min"):
        if key.endswith(suffix) and len(key) > len(suffix):
            return key[: -len(suffix)]
    return None
