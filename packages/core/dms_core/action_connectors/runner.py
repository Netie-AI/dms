"""Propose, human-confirm, sandbox/live dispatch, and audit append."""

from __future__ import annotations

import json
import secrets
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from dms_core.action_connectors.audit import (
    AuditStore,
    mint_audit_id,
    open_audit_store,
    payload_decision_digest,
    scrub,
    secret_ref_check,
    today_approved_total,
    utc_now,
)
from dms_core.action_connectors.drafter import CompleteFn, DraftError, draft_payload
from dms_core.action_connectors.flag import live_dispatch_enabled
from dms_core.action_connectors.loader import get_connector, load_manifests
from dms_core.action_connectors.policy import (
    DECISION_BLOCKED,
    DECISION_MANAGER,
    PolicyEvaluator,
    PolicyRequest,
    StandalonePolicyEvaluator,
    is_manager_role,
)
from dms_core.action_connectors.schema import (
    ConnectorManifest,
    SchemaError,
    compute_total_amount,
    reference_id_of,
    validate_instance,
)

TRACE_STEPS = (
    "DMS Evidence Check",
    "Policy & Spend Gate",
    "Human Confirmation / Secret Signing",
    "Audit Receipt Logged",
)


class ConnectorError(ValueError):
    """A propose/confirm call that cannot proceed."""


@dataclass
class Proposal:
    proposal_id: str
    connector_id: str
    payload: dict[str, Any]
    decision: str
    policy_decision_reason: str
    policy_trace: list[dict[str, str]]
    amount: float | None
    reference_id: str
    actor: str
    actor_role: str
    request: str
    evidence_present: bool
    digest: str
    audit_record_id: str
    created_at: str
    confirmed: bool = False


@dataclass
class Runtime:
    store: AuditStore
    evaluator: PolicyEvaluator
    complete: CompleteFn | None = None
    http_post: Any | None = None
    secret_loader: Callable[[str], str] | None = None
    proposals: dict[str, Proposal] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)


_RUNTIME: Runtime | None = None
_RUNTIME_LOCK = threading.Lock()


def get_runtime() -> Runtime:
    global _RUNTIME
    with _RUNTIME_LOCK:
        if _RUNTIME is None:
            _RUNTIME = Runtime(store=open_audit_store(), evaluator=StandalonePolicyEvaluator())
        return _RUNTIME


def reset_runtime(runtime: Runtime | None = None) -> None:
    global _RUNTIME
    with _RUNTIME_LOCK:
        _RUNTIME = runtime


def list_connectors() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for item in load_manifests():
        out.append(
            {
                "connector_id": item.connector_id,
                "display_name": item.display_name,
                "description": item.description,
            }
        )
    return out


def propose(
    *,
    connector_id: str,
    request: str,
    evidence_rows: Sequence[Mapping[str, Any]] | None = None,
    payload: Mapping[str, Any] | None = None,
    actor: str,
    actor_role: str,
    runtime: Runtime | None = None,
) -> dict[str, Any]:
    rt = runtime or get_runtime()
    manifest = get_connector(connector_id)
    if manifest is None:
        raise ConnectorError("connector_not_found")
    rows = [dict(row) for row in (evidence_rows or []) if isinstance(row, Mapping)]
    if payload is not None:
        drafted = dict(payload)
        try:
            validate_instance(drafted, manifest.input_schema)
        except SchemaError as exc:
            raise ConnectorError(f"payload_schema:{exc}") from exc
    else:
        try:
            drafted = draft_payload(
                request=request,
                evidence_rows=rows,
                manifest=manifest,
                complete=rt.complete,
            )
        except DraftError as exc:
            raise ConnectorError(str(exc) or "draft_failed") from exc
    amount = compute_total_amount(drafted)
    ref = reference_id_of(drafted) or f"REF-{secrets.token_hex(6)}"
    now = utc_now()
    audit_rows = rt.store.list(limit=10_000)
    decision = rt.evaluator.evaluate(
        PolicyRequest(
            manifest=manifest,
            payload=drafted,
            amount=amount,
            actor_role=actor_role,
            reference_id=ref,
            now=now,
            recent=audit_rows,
            today_approved_total=today_approved_total(
                audit_rows, now=now, connector_id=manifest.connector_id
            ),
        )
    )
    digest = payload_decision_digest(drafted, decision.decision)
    audit_id = mint_audit_id(digest)
    proposal_id = "PRP-" + secrets.token_hex(8)
    evidence_ok = bool(rows)
    governed = _governed_trace(
        evidence_ok=evidence_ok,
        evidence_detail=(
            f"{len(rows)} supplied evidence row(s); caller-provided, not independently verified"
            if evidence_ok
            else "No evidence rows were supplied"
        ),
        policy_status="blocked" if decision.decision == DECISION_BLOCKED else "passed",
        policy_detail=decision.policy_decision_reason,
        confirm_status="pending",
        confirm_detail="Waiting for an explicit human confirmation.",
        audit_status="logged",
        audit_detail=audit_id,
        secret=secret_ref_check(manifest.governance),
    )
    record = {
        "audit_record_id": audit_id,
        "proposal_id": proposal_id,
        "reference_id": ref,
        "digest": digest,
        "actor": actor,
        "actor_role": actor_role,
        "timestamp": _iso(now),
        "connector_id": manifest.connector_id,
        "decision": decision.decision,
        "event": "proposed",
        "amount": amount,
        "payload": scrub(drafted),
        "policy_decision_reason": decision.policy_decision_reason,
        **secret_ref_check(manifest.governance),
    }
    stored = rt.store.append(record)
    proposal = Proposal(
        proposal_id=proposal_id,
        connector_id=manifest.connector_id,
        payload=drafted,
        decision=decision.decision,
        policy_decision_reason=decision.policy_decision_reason,
        policy_trace=list(decision.trace),
        amount=amount,
        reference_id=ref,
        actor=actor,
        actor_role=actor_role,
        request=request,
        evidence_present=evidence_ok,
        digest=digest,
        audit_record_id=audit_id,
        created_at=_iso(now),
    )
    with rt.lock:
        rt.proposals[proposal_id] = proposal
    return {
        "proposal_id": proposal_id,
        "connector_id": manifest.connector_id,
        "payload": drafted,
        "amount": amount,
        "decision": decision.decision,
        "policy_decision_reason": decision.policy_decision_reason,
        "policy_trace": decision.trace,
        "governed_trace": governed,
        "reference_id": ref,
        "digest": digest,
        "audit_record_id": stored["audit_record_id"],
        "secret_ref_checked": stored.get("secret_ref_checked", True),
        "secret_ref_present": stored.get("secret_ref_present", False),
        "live_dispatch": False,
    }


def confirm(
    *,
    proposal_id: str,
    confirmed: bool,
    manager_approved: bool = False,
    live_dispatch: bool = False,
    payload: Mapping[str, Any] | None = None,
    actor: str,
    actor_role: str,
    runtime: Runtime | None = None,
    secret_loader: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    rt = runtime or get_runtime()
    with rt.lock:
        proposal = rt.proposals.get(proposal_id)
    if proposal is None:
        raise ConnectorError("proposal_not_found")
    if not confirmed:
        raise ConnectorError("human_confirmation_required")
    if proposal.confirmed:
        raise ConnectorError("proposal_already_confirmed")
    if proposal.decision == DECISION_BLOCKED:
        raise ConnectorError("blocked_by_policy")
    manifest = get_connector(proposal.connector_id)
    if manifest is None:
        raise ConnectorError("connector_not_found")
    if proposal.decision == DECISION_MANAGER:
        _require_distinct_manager(
            manifest,
            proposer=proposal.actor,
            actor=actor,
            actor_role=actor_role,
            manager_approved=manager_approved,
        )
    working = dict(payload) if payload is not None else dict(proposal.payload)
    try:
        validate_instance(working, manifest.input_schema)
    except SchemaError as exc:
        raise ConnectorError(f"payload_schema:{exc}") from exc
    amount = compute_total_amount(working)
    ref = reference_id_of(working) or proposal.reference_id
    now = utc_now()
    audit_rows = rt.store.list(limit=10_000)
    decision = rt.evaluator.evaluate(
        PolicyRequest(
            manifest=manifest,
            payload=working,
            amount=amount,
            actor_role=actor_role,
            reference_id=ref,
            now=now,
            recent=_without_proposal(audit_rows, proposal.proposal_id),
            today_approved_total=today_approved_total(
                audit_rows, now=now, connector_id=manifest.connector_id
            ),
        )
    )
    if decision.decision == DECISION_BLOCKED:
        _append_event(
            rt,
            proposal,
            manifest,
            working,
            decision.decision,
            decision.policy_decision_reason,
            amount,
            ref,
            actor,
            actor_role,
            now,
            event="blocked",
        )
        raise ConnectorError("blocked_by_policy")
    if decision.decision == DECISION_MANAGER:
        _require_distinct_manager(
            manifest,
            proposer=proposal.actor,
            actor=actor,
            actor_role=actor_role,
            manager_approved=manager_approved,
        )
    want_live = bool(live_dispatch) and live_dispatch_enabled()
    dispatch = _dispatch(
        manifest,
        working,
        live=want_live,
        http_post=rt.http_post,
        secret_loader=secret_loader if secret_loader is not None else rt.secret_loader,
    )
    digest = payload_decision_digest(working, decision.decision)
    audit_id = mint_audit_id(digest + proposal.proposal_id)
    secret = secret_ref_check(manifest.governance)
    governed = _governed_trace(
        evidence_ok=proposal.evidence_present,
        evidence_detail=(
            "Caller-supplied evidence rows were accepted at propose."
            if proposal.evidence_present
            else "No evidence rows were supplied at propose."
        ),
        policy_status="passed",
        policy_detail=decision.policy_decision_reason,
        confirm_status="passed",
        confirm_detail=(
            "Human confirmation recorded"
            + ("; manager approval recorded" if manager_approved else "")
            + ("; secret_ref present" if secret["secret_ref_present"] else "; secret_ref absent")
        ),
        audit_status="logged",
        audit_detail=audit_id,
        secret=secret,
    )
    record = {
        "audit_record_id": audit_id,
        "proposal_id": proposal.proposal_id,
        "reference_id": ref,
        "digest": digest,
        "actor": actor,
        "actor_role": actor_role,
        "timestamp": _iso(now),
        "connector_id": manifest.connector_id,
        "decision": decision.decision,
        "event": "dispatched" if dispatch.get("attempted") else "confirmed",
        "amount": amount,
        "payload": scrub(working),
        "policy_decision_reason": decision.policy_decision_reason,
        "dispatch": dispatch,
        **secret,
    }
    stored = rt.store.append(record)
    with rt.lock:
        proposal.confirmed = True
        proposal.payload = working
        proposal.digest = digest
        proposal.audit_record_id = audit_id
        proposal.decision = decision.decision
        proposal.policy_decision_reason = decision.policy_decision_reason
        proposal.amount = amount
    return {
        "proposal_id": proposal.proposal_id,
        "connector_id": manifest.connector_id,
        "payload": working,
        "amount": amount,
        "decision": decision.decision,
        "policy_decision_reason": decision.policy_decision_reason,
        "governed_trace": governed,
        "reference_id": ref,
        "digest": digest,
        "audit_record_id": stored["audit_record_id"],
        "dispatch": dispatch,
        "secret_ref_checked": True,
        "secret_ref_present": secret["secret_ref_present"],
        "live_dispatch": dispatch.get("mode") == "live",
    }


def list_audit(*, limit: int = 100, runtime: Runtime | None = None) -> list[dict[str, Any]]:
    rt = runtime or get_runtime()
    return rt.store.list(limit=limit)


def _append_event(
    rt: Runtime,
    proposal: Proposal,
    manifest: ConnectorManifest,
    payload: Mapping[str, Any],
    decision: str,
    reason: str,
    amount: float | None,
    ref: str,
    actor: str,
    actor_role: str,
    now: datetime,
    *,
    event: str,
) -> None:
    digest = payload_decision_digest(payload, decision)
    rt.store.append(
        {
            "audit_record_id": mint_audit_id(digest + event),
            "proposal_id": proposal.proposal_id,
            "reference_id": ref,
            "digest": digest,
            "actor": actor,
            "actor_role": actor_role,
            "timestamp": _iso(now),
            "connector_id": manifest.connector_id,
            "decision": decision,
            "event": event,
            "amount": amount,
            "payload": scrub(payload),
            "policy_decision_reason": reason,
            **secret_ref_check(manifest.governance),
        }
    )


def _without_proposal(
    rows: list[dict[str, Any]], proposal_id: str
) -> list[dict[str, Any]]:
    return [row for row in rows if str(row.get("proposal_id") or "") != proposal_id]


def _require_distinct_manager(
    manifest: ConnectorManifest,
    *,
    proposer: str,
    actor: str,
    actor_role: str,
    manager_approved: bool,
) -> None:
    if not manager_approved:
        raise ConnectorError("manager_approval_required")
    if not is_manager_role(actor_role, manifest.governance):
        raise ConnectorError("manager_role_required")
    if (actor or "").strip() == (proposer or "").strip():
        raise ConnectorError("manager_must_be_distinct_actor")


def live_url_allowed(url: str) -> bool:
    """Live POST targets: HTTPS (non-link-local) or HTTP loopback only."""
    parts = urlsplit(url)
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    if not host:
        return False
    if host in {"169.254.169.254", "metadata.google.internal", "metadata"}:
        return False
    if host.startswith("169.254."):
        return False
    if scheme == "https":
        return True
    if scheme == "http":
        return host in {"127.0.0.1", "localhost", "::1"}
    return False


def _iso(now: datetime) -> str:
    stamp = now if now.tzinfo else now.replace(tzinfo=UTC)
    return stamp.astimezone(UTC).isoformat()


def _governed_trace(
    *,
    evidence_ok: bool,
    evidence_detail: str,
    policy_status: str,
    policy_detail: str,
    confirm_status: str,
    confirm_detail: str,
    audit_status: str,
    audit_detail: str,
    secret: Mapping[str, Any],
) -> list[dict[str, str]]:
    return [
        {
            "step": "1",
            "name": TRACE_STEPS[0],
            "status": "passed" if evidence_ok else "empty",
            "detail": evidence_detail,
        },
        {
            "step": "2",
            "name": TRACE_STEPS[1],
            "status": policy_status,
            "detail": policy_detail,
        },
        {
            "step": "3",
            "name": TRACE_STEPS[2],
            "status": confirm_status,
            "detail": confirm_detail,
        },
        {
            "step": "4",
            "name": TRACE_STEPS[3],
            "status": audit_status,
            "detail": f"{audit_detail}; secret_ref_checked={secret.get('secret_ref_checked')}",
        },
    ]


def _dispatch(
    manifest: ConnectorManifest,
    payload: Mapping[str, Any],
    *,
    live: bool,
    http_post: Any | None,
    secret_loader: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    endpoints = manifest.delivery_endpoints
    if live:
        url = endpoints.get("live") or ""
        if not url:
            return {"mode": "live", "attempted": False, "reason": "live_endpoint_missing"}
        if not live_url_allowed(url):
            raise ConnectorError("live_url_not_allowed")
        ref = _secret_ref(manifest.governance)
        if not ref:
            raise ConnectorError("live_secret_ref_required")
        token = _load_live_token(ref, secret_loader)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": "Bearer " + token,
        }
        status = _post(url, payload, http_post, headers=headers)
        return {
            "mode": "live",
            "attempted": True,
            "host": _host(url),
            "http_status": status,
            "authorized": True,
        }
    sandbox = endpoints.get("sandbox") or ""
    if sandbox:
        return {
            "mode": "sandbox",
            "attempted": False,
            "host": _host(sandbox),
            "reason": "dry_run",
        }
    return {"mode": "dry_run", "attempted": False, "reason": "dry_run"}


def _secret_ref(gov: Mapping[str, Any]) -> str:
    for key in ("openvault_secret_ref", "secret_ref"):
        raw = gov.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""


def _load_live_token(ref: str, loader: Callable[[str], str] | None) -> str:
    if loader is None:
        raise ConnectorError("live_vault_required")
    try:
        token = loader(ref)
    except Exception as exc:
        raise ConnectorError("live_vault_required") from exc
    text = str(token or "").strip()
    if not text:
        raise ConnectorError("live_vault_required")
    return text


def _host(url: str) -> str:
    return urlsplit(url).hostname or ""


def _post(
    url: str,
    payload: Mapping[str, Any],
    http_post: Any | None,
    *,
    headers: Mapping[str, str] | None = None,
) -> int | None:
    hdrs = dict(headers or {})
    if "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"
    if "Accept" not in hdrs:
        hdrs["Accept"] = "application/json"
    if http_post is not None:
        try:
            return int(http_post(url, dict(payload), hdrs))
        except TypeError:
            return int(http_post(url, dict(payload)))
    data = json.dumps(dict(payload), default=str).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers=dict(hdrs),
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return int(getattr(resp, "status", 200) or 200)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except (urllib.error.URLError, TimeoutError, OSError):
        return None
