"""Pipeline webhooks and proof (FEAT-PIPELINE-STEP-01).

``DMS_PIPELINE_HOOKS`` defaults to off. While it is not the digit 1, ``app.py``
does not mount this router, so every path here is a 404.

Registration stores an OpenVault reference. The HMAC key is resolved at
delivery and is not written to the row, the log, or the response. Payloads
carry ids and outcomes. ``include_values`` is the Space owner's opt-in for
the envelope ``values`` list.

Delivery runs on a small worker pool after the ask has its envelope, so a
slow receiver never holds an ask. The bench and the semantic import are
main's own routes (``space_bench``, ``semantic_import``); the SDK calls them.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_futures
from typing import Annotated, Any
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from cortex_client import compliance_gate
from dms_core.control_plane.webhook_sign import (
    HEADER,
    WebhookSecretError,
    build_payload,
    canonical_json,
    event_for_envelope,
    outcome_for_envelope,
    ref_key_id,
    signature_header,
)
from dms_core.control_plane.webhook_store import (
    InMemoryWebhookStore,
    WebhookStore,
    WebhookSubscription,
)
from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from dms_api.connect_auth import require_connect_caller
from dms_api.deps import CortexDep, SpaceStoreDep
from dms_api.gatekeeping import enforce

logger = logging.getLogger(__name__)

FLAG = "DMS_PIPELINE_HOOKS"
router = APIRouter(prefix="/v1/pipeline", tags=["pipeline"])

_EVENTS = frozenset({"answer.served", "clarify.needed"})
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="dms-webhook")
_pending: set[Future[None]] = set()
_pending_lock = threading.Lock()


def enabled() -> bool:
    """``DMS_PIPELINE_HOOKS=1`` exactly. Unset and ``0`` are off."""
    return os.environ.get(FLAG, "0").strip() == "1"


class RegisterIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    space_id: str = Field(min_length=1, max_length=128)
    url: str = Field(min_length=12, max_length=500)
    secret_ref: str = Field(min_length=1, max_length=128)
    events: list[str] = Field(min_length=1, max_length=2)
    include_values: bool = False


def _https_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").strip(".").lower()
    if not host or host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return True
    # A receiver is another service, not this host or the cloud metadata range.
    return not (addr.is_loopback or addr.is_link_local or addr.is_unspecified)


def _events(names: list[str]) -> tuple[str, ...]:
    if any(name not in _EVENTS for name in names):
        raise HTTPException(status_code=400, detail="webhook_event")
    # Keep the caller's order, drop duplicates.
    seen: list[str] = []
    for name in names:
        if name not in seen:
            seen.append(name)
    return tuple(seen)


def _store(app: Any) -> WebhookStore:
    current = getattr(app.state, "webhook_store", None)
    if current is None:
        current = InMemoryWebhookStore()
        app.state.webhook_store = current
    return current


def _known_space(store: Any, space_id: str) -> None:
    if store.get(space_id) is None:
        raise HTTPException(status_code=404, detail="space_not_found")


def _resolver(app: Any):
    custom = getattr(app.state, "webhook_resolver", None)
    if custom is not None:
        return custom
    return _openvault_resolver


def _poster(app: Any):
    custom = getattr(app.state, "webhook_poster", None)
    if custom is not None:
        return custom
    return _post_once


def _openvault_resolver(secret_ref: str) -> bytes:
    """Resolve one OpenVault reference. Failures raise a code and log nothing else."""
    key_id = ref_key_id(secret_ref)
    if key_id is None:
        raise WebhookSecretError()
    from dms_core.ov_service_token import read_service_token

    from dms_api.settings import get_settings

    settings = get_settings()
    # HARNESS-BUDGET-01 (F-TBD-73): the env token, else the file deployments set.
    token = read_service_token()
    headers = {"X-OpenVault-Reveal": "intentional"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        res = httpx.get(
            f"{settings.openvault_url.rstrip('/')}/api/keys/{key_id}/secret",
            headers=headers,
            timeout=5.0,
        )
    except httpx.HTTPError:
        raise WebhookSecretError() from None
    if res.status_code >= 400:
        raise WebhookSecretError()
    try:
        body = res.json()
    except ValueError:
        raise WebhookSecretError() from None
    secret = body.get("secret") if isinstance(body, dict) else None
    if not isinstance(secret, str) or secret == "":
        raise WebhookSecretError()
    return secret.encode("utf-8")


def _post_once(url: str, body: bytes, headers: dict[str, str]) -> None:
    """One POST. No retry: a second delivery would double-notify the receiver."""
    httpx.post(url, content=body, headers=headers, timeout=5.0)


def dispatch(
    app: Any,
    *,
    event: str,
    space_id: str,
    outcome: str,
    route: str | None,
    audit_id: str | None = None,
    run_id: str | None = None,
    values: list[Any] | None = None,
) -> None:
    """Record the proof, then queue a signed POST to each matching subscription.

    The caller does not wait for delivery. A resolver or poster failure is
    logged as a static code. It does not change the caller's envelope.
    """
    book = _store(app)
    book.note_proof(
        space_id=space_id,
        event=event,
        outcome=outcome,
        route=route,
        audit_id=audit_id,
        run_id=run_id,
    )
    resolve = _resolver(app)
    post = _poster(app)
    for sub in book.list_for_space(space_id):
        if event not in sub.events:
            continue
        payload = build_payload(
            event=event,
            space_id=space_id,
            outcome=outcome,
            route=route,
            audit_id=audit_id,
            run_id=run_id,
            include_values=sub.include_values,
            values=values if sub.include_values else None,
        )
        future = _POOL.submit(_deliver, resolve, post, sub, canonical_json(payload))
        with _pending_lock:
            _pending.add(future)
        future.add_done_callback(_forget)


def _forget(future: Future[None]) -> None:
    with _pending_lock:
        _pending.discard(future)


def _deliver(resolve: Any, post: Any, sub: WebhookSubscription, raw: bytes) -> None:
    """Resolve the key, sign, POST once. Failures log a static code only."""
    try:
        secret = resolve(sub.secret_ref)
        header = signature_header(secret, raw)
    except WebhookSecretError:
        logger.warning("webhook_secret_unresolved")
        return
    except Exception:
        logger.warning("webhook_secret_unresolved")
        return
    headers = {HEADER: header, "Content-Type": "application/json"}
    try:
        post(sub.url, raw, headers)
    except Exception:
        logger.warning("webhook_delivery_failed")


def wait_deliveries(timeout: float = 5.0) -> bool:
    """Join queued deliveries. Tests and shutdown use this. True when none is left."""
    with _pending_lock:
        pending = set(_pending)
    if not pending:
        return True
    _done, not_done = wait_futures(pending, timeout=timeout)
    return not not_done


def notify_envelope(app: Any, env: dict[str, Any], *, space_id: str | None) -> None:
    """Side effect after an ask. Does not mutate ``env``."""
    if not enabled() or not space_id:
        return
    event = event_for_envelope(env)
    if event is None:
        return
    audit = env.get("audit_id")
    route = env.get("served_route") or env.get("route")
    values = env.get("values") if isinstance(env.get("values"), list) else None
    dispatch(
        app,
        event=event,
        space_id=space_id,
        outcome=outcome_for_envelope(env),
        route=str(route) if isinstance(route, str) else None,
        audit_id=str(audit) if isinstance(audit, str) else None,
        values=values,
    )


@router.post("/webhooks", status_code=201)
def register_webhook(
    body: RegisterIn,
    request: Request,
    spaces: SpaceStoreDep,
    cortex: CortexDep,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    # STUDIO-CONNECT-AUTH-01: delivery later POSTs to the caller's URL.
    require_connect_caller(authorization)
    _known_space(spaces, body.space_id)
    if not _https_url(body.url):
        raise HTTPException(status_code=400, detail="webhook_url")
    if ref_key_id(body.secret_ref) is None:
        raise HTTPException(status_code=400, detail="bad_secret_ref")
    events = _events(body.events)
    decision = compliance_gate(
        action="pipeline.webhook.register",
        metadata={"task_id": "pipeline.webhook.register", "space_id": body.space_id},
        client=cortex,
    )
    enforce(decision)
    sub = WebhookSubscription(
        id=str(uuid4()),
        space_id=body.space_id,
        url=body.url,
        secret_ref=body.secret_ref,
        events=events,
        include_values=body.include_values,
    )
    _store(request.app).add(sub)
    return sub.public()


@router.get("/webhooks")
def list_webhooks(
    request: Request,
    spaces: SpaceStoreDep,
    cortex: CortexDep,
    space_id: str = Query(min_length=1, max_length=128),
) -> dict[str, Any]:
    _known_space(spaces, space_id)
    decision = compliance_gate(
        action="pipeline.webhook.read",
        metadata={"task_id": "pipeline.webhook.read", "space_id": space_id},
        client=cortex,
    )
    enforce(decision, mutation=False)
    rows = _store(request.app).list_for_space(space_id)
    return {"space_id": space_id, "subscriptions": [row.public() for row in rows]}


@router.get("/proof")
def fetch_proof(
    request: Request,
    spaces: SpaceStoreDep,
    cortex: CortexDep,
    space_id: str = Query(min_length=1, max_length=128),
) -> dict[str, Any]:
    """Last pipeline proof for the Space: ids and outcome, never row values."""
    _known_space(spaces, space_id)
    decision = compliance_gate(
        action="pipeline.proof.read",
        metadata={"task_id": "pipeline.proof.read", "space_id": space_id},
        client=cortex,
    )
    enforce(decision, mutation=False)
    found = _store(request.app).latest_proof(space_id)
    if found is None:
        return {
            "space_id": space_id,
            "event": None,
            "outcome": "error",
            "route": "pipeline.proof",
            "code": "proof_not_found",
            "audit_id": None,
            "run_id": None,
        }
    return found
