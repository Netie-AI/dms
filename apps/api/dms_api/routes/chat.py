"""Scoped chat ask — product path = live Cortex; demo = fallback only."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, Literal

import anyio
from cortex_client import CortexClient, compliance_gate
from cortex_client.ask_clock import attach_timings, ensure_clock, release_clock, span
from dms_core.ask import AskServiceError, AskServicePort, GroundingRefused
from dms_core.ask_stream import bind_ask, finish_ask, mark_cancelled, note_stage
from dms_core.bi_export import export_envelope_bi
from dms_core.control_plane.spaces import SpaceStorePort
from dms_core.xlsx_export import EnvelopeExportError, export_envelope_xlsx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from dms_api.ask_audit import record_ask, take_executed
from dms_api.deps import AskAuditDep, AskServiceDep, CortexDep, SettingsDep, SpaceStoreDep
from dms_api.gatekeeping import enforce
from dms_api.gov_guard import guard_feature, guard_text
from dms_api.settings import Settings
from dms_api.space_access import note_answer

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/chat", tags=["chat"])


def _note_feedback(
    *,
    question: str,
    space_id: str | None,
    envelope: dict[str, Any] | None,
    error: BaseException | None,
    executed: Any = None,
) -> None:
    """UX-FEEDBACK-01. Flag off returns before any import. The envelope is not written.

    ``executed`` is the trace the audit row just read, so a later Yes is bound to
    the statement that ran (CONFIRM-YES-01).
    """
    if os.environ.get("DMS_FEEDBACK_LOOP", "0").strip() != "1":
        return
    try:
        from dms_api.wiring import note_ask_outcome

        note_ask_outcome(
            question=question,
            space_id=space_id,
            envelope=envelope,
            error=error,
            executed=executed,
        )
    except Exception:
        logger.warning("feedback_note_failed")


_SOFT_GATE = frozenset({"gate_unavailable", "gate_task_unknown"})

#: Cortex names the offending table in the refusal; lift it so the message can
#: tell the customer which file to add rather than which manifest complained.
_MANIFEST_TABLE_RE = re.compile(r"table '([^']+)' is not named by this manifest")


def _missing_table(detail: str | None) -> str | None:
    m = _MANIFEST_TABLE_RE.search(detail or "")
    return m.group(1) if m else None


_POLICY_CODES = frozenset(
    {
        "pool_mismatch",
        "pool_required",
        "pool_saturated",
        "session_unbound",
        "session_expired",
        "session_bind_failed",
        "manifest_signature_invalid",
        "path_not_allowed",
        "statement_not_allowed",
        "manifest_rejected",
        "manifest_unknown_issuer",
        "manifest_expired",
    }
)

#: HTTP status per engine error code.
#:
#: This table exists because the status used to be
#: ``409 if code in {session_unbound, session_expired} else 403`` - so 403 was
#: the *default*, and every code the classifier did not recognise was reported
#: to the caller as "you may not do this".
#:
#: A cold engine's first submit times out, classifies as ``submit_failed``, and
#: therefore arrived as Forbidden (#43). Those two answers demand opposite
#: responses: a permission refusal is permanent and about who you are, a
#: timeout is transient and clears on retry. Telling a user their own upload is
#: forbidden, when the truth is the engine was still warming up, is the same
#: misattribution class as a silent fallback - a degradation wearing a policy
#: decision's clothes (R-0011).
#:
#: 403 now has to be earned by a code that genuinely means refusal.
_STATUS_BY_CODE: dict[str, int] = {
    # Policy - the control working. These are the only 403s.
    "path_not_allowed": 403,
    "statement_not_allowed": 403,
    "sql_not_analyzable": 403,
    "manifest_malformed": 403,
    "manifest_rejected": 403,
    "manifest_unknown_issuer": 403,
    "manifest_signature_invalid": 403,
    "manifest_not_yet_valid": 403,
    "manifest_expired": 403,
    "pool_mismatch": 403,
    "pool_required": 403,
    # Session lifecycle - rebind and retry.
    "session_unbound": 409,
    "session_expired": 409,
    "session_bind_failed": 409,
    # Load.
    "pool_saturated": 429,
    # The engine did not answer in time. Transient and retryable - never 403.
    "pool_queue_timeout": 504,
    "statement_timeout": 504,
    # Caller sent something unusable.
    "sql_required": 400,
}

_TIMEOUT_HINTS = ("timed out", "timeout", "deadline exceeded")


def _looks_like_timeout(*parts: str | None) -> bool:
    blob = " ".join(p for p in parts if p).lower()
    return any(h in blob for h in _TIMEOUT_HINTS)


def _status_for(code: str, detail: str | None) -> int:
    """Map an engine failure onto an honest HTTP status.

    Unknown codes become 502, not 403: an unclassified upstream failure is a
    problem with the engine, not a statement about the caller's rights. If the
    detail names a timeout, 504 - the classifier folds slow submits into the
    generic ``submit_failed`` bucket, so the code alone cannot tell us.
    """
    known = _STATUS_BY_CODE.get(code)
    if known is not None:
        return known
    return 504 if _looks_like_timeout(code, detail) else 502


class AskBody(BaseModel):
    question: str = Field(min_length=1)
    space_id: str | None = None
    session_id: str | None = None
    #: Warehouse tables the user ticked in Studio. Narrows the session manifest,
    #: so the grounding is enforced by Cortex rather than hinted to the model.
    #: Capped because a "scope" listing everything is not a scope, and the list
    #: reaches manifest minting.
    grounded_tables: list[str] | None = Field(default=None, max_length=32)
    #: Ask ladder. None or "product" is the product path (certified-first, then
    #: the Cortex contract ask). "exact" and "generative" are the isolated GEN-02
    #: measurement lanes: refused with 400 ask_path_not_allowed unless the server
    #: sets DMS_HARNESS_ASK_PATHS (GEN-03). A body field, not an x-dms header
    #: (DR-0004), and the switch that allows it is server config, not the request.
    ask_path: Literal["product", "exact", "generative"] | None = None
    #: Steward text for this ask only. Passed to the model when
    #: DMS_SPACE_KNOWLEDGE is on. Qualifier and PII gates keep ``question``.
    context: str | None = Field(default=None, max_length=4000)
    #: DMS_COMPANY_RULES: approved rules the person named for this ask; they are sent
    #: with the question whatever the ranking says. Ignored while the flag is off.
    rule_ids: list[str] | None = Field(default=None, max_length=12)


#: The ask_path values only a measurement origin may run (GEN-03).
_HARNESS_ASK_PATHS = frozenset({"exact", "generative"})


class ConfirmBody(BaseModel):
    """Yes re-asks the suggested question. No declines it."""

    token: str = Field(min_length=1)
    yes: bool | Literal["yes", "no"]


class ClarifyPickBody(BaseModel):
    """Pick one stored reading, or send one free-text question."""

    clarify_id: str = Field(min_length=1)
    reading_id: str | None = None
    text: str | None = None
    #: NL61. A stored choice is bound to the session, the Space, or the SSO
    #: principal. These two are how a pick names that owner when SSO is off.
    session_id: str | None = None
    space_id: str | None = None


class DrillthroughBody(BaseModel):
    token: str = Field(min_length=1)
    #: Flag on: the figure_drill[].figure_ref this page is for. Flag off: ignored.
    figure_ref: str | None = Field(default=None, max_length=200)
    offset: int | None = Field(default=None)
    limit: int | None = Field(default=None)
    #: Never a legal client field. Flag on refuses it (forged filter).
    filter: Any | None = None


class ExportXlsxBody(BaseModel):
    """INSIGHTS-EXPORT-01 — serialize an existing ask envelope. No re-ask."""

    envelope: dict[str, Any]


class GrantAskbackBody(BaseModel):
    """UX-GRANT-DATA-01. Actions on an ``access_needed`` card that carries a token."""

    token: str = Field(min_length=8, max_length=80)
    action: Literal["grant", "define_measure", "pick_measure"]
    allow: bool = False
    #: A listed candidate id from ``access_needed.candidates``. Grant defaults
    #: to the first one. Pick requires one that is already granted.
    candidate: str | None = Field(default=None, max_length=200)
    formula: str | None = Field(default=None, max_length=500)


class ExportBiBody(BaseModel):
    """INSIGHTS-EXPORT-02 — Power BI / Superset from an existing ask envelope."""

    envelope: dict[str, Any]
    target: Literal["powerbi", "superset"] | None = None


def _space_refusal_envelope(
    *,
    space_id: str,
    space_name: str | None,
    missing_table: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    """Render a Space-boundary refusal as an answer, not as an error.

    dms#2 acceptance: a question needing a table this Space has no grant for
    returns ``abstained: true`` with a reason on the envelope. A green badge
    over a refusal is a P0, and so is a raw engine error where an answer goes.
    """
    from dms_api.wiring import build_validated_envelope

    where = f"in {space_name}" if space_name else "in this Space"
    subject = f"{missing_table} data" if missing_table else "data"
    out = build_validated_envelope(
        answer_id=f"ans_refused_{space_id[:8]}",
        text=(
            f"I can't answer that {where}. It needs {subject}, which this Space "
            f"has no access to. Ask in a Space that holds it, or request the grant."
        ),
        badge="ABSTAIN",
        abstained=True,
        assumptions=["refused by the Space boundary"],
        ask_mode="live",
        space_id=space_id,
        session_id=session_id,
    )
    # Space boundary is an ungranted table. It stays a direct abstain.
    out["abstain_reason"] = "ungranted"
    return out


def _release(env: dict[str, Any]) -> dict[str, Any]:
    """Scrub ungranted names from an envelope ``live_ask`` did not build.

    ``live_ask`` scrubs its own envelope as its last step, with the grant
    set its turn resolved. These envelopes have no turn, so nothing is
    granted: every relation a grant check named is dropped. An answer's
    text and SQL are left as built. Opens no connection.
    """
    from dms_api.wiring import scrub_ask_envelope

    return scrub_ask_envelope(env)


def _stamp_demo_fallback(env: dict[str, Any], note: str) -> dict[str, Any]:
    """E6 — demo_fallback_used must set an unmissable banner flag."""
    from dms_api.wiring import build_validated_envelope

    return build_validated_envelope(
        answer_id=str(env.get("answer_id") or "ans_fallback"),
        text=str(env.get("text") or ""),
        badge=str(env.get("badge") or "ABSTAIN"),
        abstained=bool(env.get("abstained")),
        values=list(env.get("values") or []),
        sql_used=env.get("sql_used"),
        assumptions=list(env.get("assumptions") or []) + [note],
        as_of=env.get("as_of"),
        contributing_sources=list(env.get("contributing_sources") or []),
        drillthrough_token=env.get("drillthrough_token"),
        audit_id=env.get("audit_id"),
        ask_mode="demo",
        demo_fallback_used=True,
        demo_fallback_banner=True,
        space_id=env.get("space_id"),
        session_id=env.get("session_id"),
        rows=list(env.get("rows") or []),
        chart=env.get("chart"),
        suggestions=list(env.get("suggestions") or []),
        route=env.get("route"),
    )


def _arm_client_disconnect(request: Request, ctrl: Any) -> asyncio.Task[None] | None:
    """Wait for ``http.disconnect`` on the event loop. The ask thread is not killed.

    ``Request.is_disconnected`` cancels its read immediately, so a client that
    drops while the sync ask is blocked never shows up. This waits on the
    receive channel instead.
    """

    async def _watch() -> None:
        try:
            while not ctrl.stop.is_set() and not ctrl.disconnected.is_set():
                message = await request.receive()
                if message.get("type") == "http.disconnect":
                    ctrl.disconnected.set()
                    return
        except Exception:  # noqa: BLE001 - a dropped watcher must not kill the ask
            return

    async def _start() -> asyncio.Task[None]:
        return asyncio.create_task(_watch())

    try:
        return anyio.from_thread.run(_start)
    except RuntimeError:
        return None


def _stop_client_disconnect(task: asyncio.Task[None] | None) -> None:
    if task is None:
        return

    async def _cancel() -> None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return

    try:
        anyio.from_thread.run(_cancel)
    except RuntimeError:
        return


@router.post("/ask")
def chat_ask(
    body: AskBody,
    settings: SettingsDep,
    store: SpaceStoreDep,
    cortex: CortexDep,
    ask: AskServiceDep,
    audit: AskAuditDep,
    request: Request,
) -> dict[str, Any]:
    # BANK-02: start from a clean trace. A path that never took its executed-SQL
    # trace (it is per thread) must not leave it for this request to record.
    take_executed(ask)
    # GEN-03 (dms#194). The isolated lanes are a measurement harness, not a
    # product surface: on ask_path=generative a keyword-bound plan answered
    # under L2_VALIDATED with wrong numbers. A caller naming one is refused, not
    # quietly served the product lane (DR-0004) - an A/B that silently ran the
    # wrong ladder would score it. First check, so a refused request reaches no
    # compliance gate, Cortex call, submit or ledger append.
    if body.ask_path in _HARNESS_ASK_PATHS and not settings.dms_harness_ask_paths:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "ask_path_not_allowed",
                "message": (
                    f"ask_path '{body.ask_path}' is a measurement lane and this server "
                    "does not run it; omit ask_path for the product answer, or enable "
                    "DMS_HARNESS_ASK_PATHS on a measurement origin."
                ),
            },
        )

    if body.space_id and store.get(body.space_id) is None:
        raise HTTPException(status_code=404, detail="space_not_found")

    from dms_api.persona_actor import resolve_space_caller

    resolved_caller = resolve_space_caller(request, settings, space_id=body.space_id)

    # The clock covers the gate and the answer. A refused lane or an unknown
    # Space never reaches here, so those are not asks.
    clock_token = ensure_clock()
    stream_token = bind_ask(request.headers.get("x-dms-ask-id"))
    try:
        asked_at = datetime.now(UTC)
        with span("tasks_choose"):
            decision = compliance_gate(
                action="chat.ask",
                metadata={
                    "question": body.question,
                    "space_id": body.space_id,
                    "task_id": "chat.ask",
                },
                client=cortex,
            )
        with span("ask_guard"):
            guard_feature(settings, "ask")
            cleaned = guard_text(settings, body.question, source="ask")
            if cleaned != body.question:
                body.question = cleaned
            if body.context:
                cleaned_context = guard_text(settings, body.context, source="ask")
                if cleaned_context != body.context:
                    body.context = cleaned_context

        # BANK-02 (dms#269): one audit row per ask, written once the outcome is known.
        # Asks that never reach the gate (the lane refusal, an unknown Space) are
        # rejected requests, not asks, and are not recorded.
        try:
            with _naming_rules(body.rule_ids):
                env = _answer_ask(
                    body,
                    decision,
                    settings=settings,
                    store=store,
                    cortex=cortex,
                    ask=ask,
                    request=request,
                    caller_actor=resolved_caller,
                )
            with span("reconfirm_build"):
                note_stage("reconfirm_build", "started")
                try:
                    env = _offer_reconfirm(ask, env, body, cortex)
                finally:
                    note_stage("reconfirm_build", "done")
        except Exception as exc:
            record_ask(
                audit,
                settings,
                question=body.question,
                space_id=body.space_id,
                asked_at=asked_at,
                error=exc,
                executed=take_executed(ask),
            )
            _note_feedback(
                question=body.question,
                space_id=body.space_id,
                envelope=None,
                error=exc,
            )
            raise
        if isinstance(env, dict):
            attach_timings(env)
        executed = take_executed(ask)
        record_ask(
            audit,
            settings,
            question=body.question,
            space_id=body.space_id,
            asked_at=asked_at,
            envelope=env,
            executed=executed,
        )
        _pipeline_notify(request, env if isinstance(env, dict) else None, body.space_id)
        _note_feedback(
            question=body.question,
            space_id=body.space_id,
            envelope=env if isinstance(env, dict) else None,
            error=None,
            executed=executed,
        )
        note_answer(request, env)
        return env
    finally:
        finish_ask(stream_token)
        release_clock(clock_token)


def _pipeline_notify(request: Request, env: dict[str, Any] | None, space_id: str | None) -> None:
    """Flag off returns before any webhook import. The envelope is not edited."""
    if os.environ.get("DMS_PIPELINE_HOOKS", "0").strip() != "1":
        return
    if not isinstance(env, dict):
        return
    try:
        from dms_api.routes.webhooks import notify_envelope

        notify_envelope(request.app, env, space_id=space_id)
    except Exception:
        logger.warning("pipeline webhook notify skipped")


def _choice_yes(value: bool | str) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().casefold() == "yes"


def _text_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _clarify_event_context(
    ask: AskServicePort, clarify_id: str, reading_id: str | None
) -> dict[str, Any]:
    """What a pick is about, for the F5 event: the card's question, its Space and,
    for a reading pick, the reading's text. Never its stored SQL (ASKBACK-PICK-01)."""
    peek = getattr(ask, "clarify_pending", None)
    card = peek(clarify_id) if callable(peek) else None
    if not isinstance(card, dict):
        return {}
    out: dict[str, Any] = {
        "original_question": _text_or_none(card.get("question")),
        "space_id": _text_or_none(card.get("space_id")),
    }
    if reading_id:
        for item in card.get("readings") or []:
            if isinstance(item, dict) and item.get("id") == reading_id:
                out["reading"] = _text_or_none(item.get("text"))
                break
    return out


def _confirm_event_context(pending: dict[str, Any], yes: bool | str) -> dict[str, Any]:
    """What a confirm is about, for the F5 event: the question Yes would run, the
    question it came from, the Space, and the choice."""
    if not pending:
        return {"choice": "yes" if _choice_yes(yes) else "no"}
    suggested = _text_or_none(pending.get("suggested_question"))
    original = _text_or_none(pending.get("question"))
    return {
        "question": suggested or original,
        "original_question": original,
        "space_id": _text_or_none(pending.get("space_id")),
        "choice": "yes" if _choice_yes(yes) else "no",
    }


def _offer_reconfirm(
    ask: AskServicePort, env: dict[str, Any], body: AskBody, cortex: Any
) -> dict[str, Any]:
    clarify = env.get("clarify") if isinstance(env, dict) else None
    if isinstance(clarify, dict) and clarify.get("blocks") is True:
        return env
    block = env.get("reconfirm") if isinstance(env, dict) else None
    if isinstance(block, dict) and block.get("reason_code") == "not_in_data":
        return env
    offer = getattr(ask, "offer_reconfirm", None)
    if not callable(offer):
        return env
    return offer(
        env,
        question=body.question,
        space_id=body.space_id,
        session_id=body.session_id,
        tables=body.grounded_tables,
        ask_path=body.ask_path,
        cortex=cortex,
    )


def _map_live_exception(
    exc: Exception,
    *,
    settings: Settings,
    store: SpaceStorePort,
    ask: AskServicePort,
    question: str,
    space_id: str | None,
    session_id: str | None,
    grounded_tables: list[str] | None,
) -> dict[str, Any]:
    """The /ask error map. Returns an envelope or raises the HTTP error."""
    if isinstance(exc, GroundingRefused):
        # Refusing is the fix, not the failure: this used to widen the manifest
        # to the whole demo warehouse while the UI read "Grounded in 1 file".
        # Demo fallback must not catch this either — answering from demo numbers
        # after refusing the requested scope is the same lie in a new costume.
        raise HTTPException(
            status_code=403,
            detail={
                "code": exc.code,
                "message": exc.message,
                "ungrantable_tables": list(exc.ungrantable),
                "grantable_tables": list(exc.grantable),
            },
        ) from exc
    if isinstance(exc, AskServiceError):
        # A grounded question that needs a table the user did not tick is not a
        # failure — it is the scope working. Saying so beats handing back
        # "path_not_allowed: table 'alerts' is not named by this manifest",
        # which reads as a bug rather than as the answer to what was asked.
        if exc.code == "path_not_allowed" and grounded_tables:
            missing = _missing_table(exc.detail)
            chosen = ", ".join(grounded_tables)
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "outside_grounded_scope",
                    "message": (
                        f"That needs {missing or 'a table'}, which is not in the "
                        f"{len(grounded_tables)} file(s) you grounded this question in "
                        f"({chosen}). Widen the selection or clear it to use the whole Space."
                    ),
                    "grounded_tables": list(grounded_tables),
                    "required_table": missing,
                },
            ) from exc

        # The Space boundary refusing is the control working, and dms#2 requires
        # it to arrive as an envelope with abstained: true and a reason - not as
        # a raw "path_not_allowed / Unexpected status code: 403", which reads as
        # a crash. This is the half of the demo that must look deliberate.
        if exc.code == "path_not_allowed" and space_id:
            space = store.get(space_id)
            missing = _missing_table(exc.detail)
            return _space_refusal_envelope(
                space_id=space_id,
                space_name=getattr(space, "name", None),
                missing_table=missing,
                session_id=session_id,
            )

        # Never mask policy refusals with demo numbers (0 confidently wrong).
        if settings.dms_demo_fallback and exc.code not in _POLICY_CODES:
            logger.warning("live ask failed (%s); demo fallback", exc.code)
            env = ask.demo_ask(question, space_id=space_id, allow_live=False)
            if isinstance(env, dict) and env.get("ask_mode") == "demo":
                return _stamp_demo_fallback(env, f"fallback after live error: {exc.code}")
        raise HTTPException(
            status_code=_status_for(exc.code, exc.detail),
            detail={"code": exc.code, "message": exc.detail or exc.code},
        ) from exc
    if settings.dms_demo_fallback:
        logger.warning("live ask failed: %s; demo fallback", exc)
        env = ask.demo_ask(question, space_id=space_id, allow_live=False)
        if isinstance(env, dict) and env.get("ask_mode") == "demo":
            return _stamp_demo_fallback(env, "fallback — live ask failed")
    # A slow engine and a broken one are different answers. 504 tells the
    # caller to try again; 503 says the dependency is out. The launcher
    # prints "Cortex ok" the moment /health responds, which is before the
    # first submit can actually complete, so on a cold start this branch is
    # reached by a timeout more often than by a real outage.
    timed_out = _looks_like_timeout(str(exc), type(exc).__name__)
    raise HTTPException(
        status_code=504 if timed_out else 503,
        detail={
            "code": "live_ask_timeout" if timed_out else "live_ask_failed",
            "message": str(exc)[:400],
            "retryable": timed_out,
        },
    ) from exc


def _answer_ask(
    body: AskBody,
    decision: Any,
    *,
    settings: Settings,
    store: SpaceStorePort,
    cortex: CortexClient | None,
    ask: AskServicePort,
    request: Request,
    caller_actor: str | None = None,
) -> dict[str, Any]:
    """The ask ladder after the compliance gate. Moved here unchanged by BANK-02
    so ``chat_ask`` can record the outcome; the gate stays in the route."""
    from dms_core.people_map import bind_caller, reset_caller, space_map_store

    from dms_api.persona_actor import resolve_space_caller

    active_caller = (
        caller_actor
        if caller_actor is not None
        else resolve_space_caller(request, settings, space_id=body.space_id)
    )
    want_demo = settings.dms_ask_mode == "demo"
    if want_demo:
        if not decision.allowed and decision.reason not in _SOFT_GATE:
            raise HTTPException(status_code=403, detail=decision.reason)
        demo_caller = bind_caller(active_caller)
        try:
            env = ask.demo_ask(body.question, space_id=body.space_id)
        finally:
            reset_caller(demo_caller)
        # None: a customer Space that still needs the live path. A live
        # envelope keeps its own ask_mode, including the rules_off ask-back
        # when no model client is configured. Only a demo-router envelope
        # is labelled demo.
        if isinstance(env, dict):
            # live_ask already scrubbed with this turn's grants. _release
            # grants nothing, so it must not run over that envelope.
            if env.get("ask_mode") == "live":
                return env
            env["ask_mode"] = "demo"
            return _release(env)

    if not decision.allowed and decision.reason not in _SOFT_GATE:
        raise HTTPException(status_code=403, detail=decision.reason)

    has_ops = bool(body.space_id and space_map_store().has_space_ops(body.space_id))
    if cortex is None and not has_ops:
        if settings.dms_demo_fallback:
            env = ask.demo_ask(body.question, space_id=body.space_id, allow_live=False)
            if isinstance(env, dict) and env.get("ask_mode") == "demo":
                return _release(_stamp_demo_fallback(env, "fallback — Cortex client missing"))
        raise HTTPException(
            status_code=503,
            detail={"code": "cortex_unavailable", "message": "Cortex client not configured"},
        )

    caller_token = bind_caller(active_caller)
    begin = getattr(ask, "begin_client_watch", None)
    watch = begin() if callable(begin) else None
    task = _arm_client_disconnect(request, watch[1]) if watch is not None else None
    try:
        try:
            # live_ask scrubs its own envelope with its turn's grant set.
            return ask.live_ask(
                body.question,
                space_id=body.space_id,
                session_id=body.session_id,
                tables=body.grounded_tables,
                ask_path=body.ask_path,
                ask_context=body.context,
            )
        except Exception as exc:  # noqa: BLE001
            return _release(
                _map_live_exception(
                    exc,
                    settings=settings,
                    store=store,
                    ask=ask,
                    question=body.question,
                    space_id=body.space_id,
                    session_id=body.session_id,
                    grounded_tables=body.grounded_tables,
                )
            )
    finally:
        reset_caller(caller_token)
        if watch is not None and watch[1].disconnected.is_set():
            mark_cancelled()
        _stop_client_disconnect(task)
        if watch is not None:
            end = getattr(ask, "end_client_watch", None)
            if callable(end):
                end(watch[0])


@contextmanager
def _naming_rules(rule_ids: list[str] | None) -> Iterator[None]:
    """DMS_COMPANY_RULES: the rules the person named go with this ask. Off: nothing."""
    if not rule_ids:
        yield
        return
    from dms_api.wiring import naming_company_rules

    with naming_company_rules(rule_ids):
        yield


def _rules_pick_caller(request: Request, settings: Settings, space_id: str | None) -> Any:
    """DMS_COMPANY_RULES: a picked rule may run on a connected database, so the pick
    names the person as the ask does (``resolve_space_caller``). Off: nothing is bound."""
    from dms_api.wiring import company_rules_enabled

    if not company_rules_enabled():
        return None
    from dms_core.people_map import bind_caller

    from dms_api.persona_actor import resolve_space_caller

    return bind_caller(resolve_space_caller(request, settings, space_id=space_id))


@router.post("/clarify/pick")
def chat_clarify_pick(
    body: ClarifyPickBody,
    cortex: CortexDep,
    ask: AskServiceDep,
    request: Request,
    settings: SettingsDep,
) -> dict[str, Any]:
    """Run the chosen reading. The preview SQL is not the answer."""
    # Free text is a new question: the gate sees the text that will run.
    typed = " ".join(str(body.text or "").split())
    meta: dict[str, Any] = {"clarify_id": body.clarify_id[:12], "task_id": "chat.ask"}
    if typed:
        meta["question"] = typed
    else:
        meta["reading_id"] = str(body.reading_id or "")[:32]
    meta.update(_clarify_event_context(ask, body.clarify_id, None if typed else body.reading_id))
    decision = compliance_gate(action="chat.ask", metadata=meta, client=cortex)
    if not decision.allowed and decision.reason not in _SOFT_GATE:
        raise HTTPException(status_code=403, detail=decision.reason)
    from dms_api.settings import get_settings

    guard_feature(get_settings(), "ask")
    pick = getattr(ask, "clarify_pick", None)
    if not callable(pick):
        raise HTTPException(
            status_code=501,
            detail={"code": "clarify_unsupported", "message": "this ask service has no clarify"},
        )
    from dms_core.request_owner import bind_owner, choice_owner, current_owner, reset_owner

    # SSO already bound the principal. With it off, the body names the session
    # or the Space the choice was stored for. A different owner is a 404.
    owned = None
    if current_owner() is None:
        fallback = choice_owner(body.space_id, body.session_id)
        if fallback is not None:
            owned = bind_owner(fallback)
    caller = _rules_pick_caller(request, settings, body.space_id)
    try:
        try:
            env = pick(body.clarify_id, reading_id=body.reading_id, text=body.text)
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail={"code": "clarify_unknown", "message": "that clarify id is unknown"},
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "clarify_pick", "message": str(exc)},
            ) from exc
    finally:
        if caller is not None:
            from dms_core.people_map import reset_caller

            reset_caller(caller)
        if owned is not None:
            reset_owner(owned)
    if not isinstance(env, dict):
        raise HTTPException(
            status_code=400,
            detail={"code": "clarify_pick", "message": "empty clarify pick"},
        )
    space = env.get("space_id") if isinstance(env.get("space_id"), str) else None
    _pipeline_notify(request, env, space)
    note_answer(request, env)
    return env


@router.post("/ask/confirm")
def chat_ask_confirm(
    body: ConfirmBody,
    settings: SettingsDep,
    store: SpaceStoreDep,
    cortex: CortexDep,
    ask: AskServiceDep,
    audit: AskAuditDep,
    request: Request,
) -> dict[str, Any]:
    """Yes re-runs the suggested question. No logs a pipeline-failure ticket."""
    take_executed(ask)
    # A peek, not a take: the gate sees what Yes would run, before anything runs.
    # The token is a capability handle and is not sent (GATE-CARRY-01).
    pending_of = getattr(ask, "reconfirm_pending", None)
    pending = pending_of(body.token) if callable(pending_of) else None
    pending = pending if isinstance(pending, dict) else {}
    decision = compliance_gate(
        action="chat.ask",
        metadata={"task_id": "chat.ask", **_confirm_event_context(pending, body.yes)},
        client=cortex,
    )
    if not decision.allowed and decision.reason not in _SOFT_GATE:
        raise HTTPException(status_code=403, detail=decision.reason)
    guard_feature(settings, "ask")
    confirm = getattr(ask, "confirm_reconfirm", None)
    if not callable(confirm):
        raise HTTPException(
            status_code=501,
            detail={"code": "reconfirm_unsupported", "message": "this ask service has no confirm"},
        )
    path_of = getattr(ask, "reconfirm_ask_path", None)
    stored_path = path_of(body.token) if callable(path_of) else None
    grounded = pending.get("tables")
    grounded_tables = list(grounded) if isinstance(grounded, list) else None
    if stored_path in _HARNESS_ASK_PATHS and not settings.dms_harness_ask_paths:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "ask_path_not_allowed",
                "message": (
                    f"ask_path '{stored_path}' is a measurement lane and this server "
                    "does not run it."
                ),
            },
        )
    asked_at = datetime.now(UTC)
    stream_token = bind_ask(request.headers.get("x-dms-ask-id"))
    try:
        try:
            try:
                env = confirm(body.token, _choice_yes(body.yes))
            except KeyError as exc:
                raise HTTPException(
                    status_code=404,
                    detail={
                        "code": "reconfirm_unknown",
                        "message": "that confirm token is unknown",
                    },
                ) from exc
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail={"code": "reconfirm_empty", "message": str(exc)},
                ) from exc
            except Exception as exc:  # noqa: BLE001
                # Same map as /ask. Yes re-enters live_ask, so a grounding refusal
                # or an engine error must not become an unmapped 500.
                env = _release(
                    _map_live_exception(
                        exc,
                        settings=settings,
                        store=store,
                        ask=ask,
                        question=str(pending.get("question") or ""),
                        space_id=pending.get("space_id")
                        if isinstance(pending.get("space_id"), str)
                        else None,
                        session_id=pending.get("session_id")
                        if isinstance(pending.get("session_id"), str)
                        else None,
                        grounded_tables=grounded_tables,
                    )
                )
        except Exception as exc:
            record_ask(
                audit,
                settings,
                question=str(pending.get("question") or ""),
                space_id=pending.get("space_id")
                if isinstance(pending.get("space_id"), str)
                else None,
                asked_at=asked_at,
                error=exc,
                executed=take_executed(ask),
            )
            _note_feedback(
                question=str(pending.get("question") or ""),
                space_id=pending.get("space_id")
                if isinstance(pending.get("space_id"), str)
                else None,
                envelope=None,
                error=exc,
            )
            raise
        executed = take_executed(ask)
        record_ask(
            audit,
            settings,
            question=str(env.get("question") or ""),
            space_id=env.get("space_id"),
            asked_at=asked_at,
            envelope=env,
            executed=executed,
        )
        # A reconfirm or clarify Yes is never recorded for a feedback Yes; the
        # executor refuses that envelope (CONFIRM-YES-01).
        _note_feedback(
            question=str(env.get("question") or ""),
            space_id=env.get("space_id") if isinstance(env.get("space_id"), str) else None,
            envelope=env if isinstance(env, dict) else None,
            error=None,
            executed=executed,
        )
        note_answer(request, env)
        return env
    finally:
        finish_ask(stream_token)


@router.post("/drillthrough")
def chat_drillthrough(
    body: DrillthroughBody,
    settings: SettingsDep,
    cortex: CortexDep,
    request: Request,
) -> dict[str, Any]:
    """T7 — show contributing rows for a live answer token (contract 1.2)."""
    decision = compliance_gate(
        action="chat.drillthrough",
        metadata={"task_id": "chat.drillthrough", "token_prefix": body.token[:12]},
        client=cortex,
    )
    if not decision.allowed and decision.reason not in _SOFT_GATE:
        raise HTTPException(status_code=403, detail=decision.reason)

    if body.token.startswith("dtinplace"):
        from dms_api.wiring import inplace_drillthrough

        resolved = inplace_drillthrough(body.token)
        if resolved is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "drillthrough_not_found", "message": "drillthrough token unknown"},
            )
        return resolved

    if cortex is None:
        raise HTTPException(
            status_code=503,
            detail={"code": "cortex_unavailable", "message": "Cortex client not configured"},
        )
    from dms_api.figure_drill import DrillthroughRefused, enabled, page_drillthrough

    if enabled():
        try:
            page = page_drillthrough(
                cortex,
                token=body.token,
                figure_ref=body.figure_ref,
                offset=body.offset,
                limit=body.limit,
                client_filter=body.filter,
                granted=None,
                space_id=None,
            )
            note_answer(request, page)
            return page
        except DrillthroughRefused as exc:
            raise HTTPException(
                status_code=exc.status,
                detail={"code": exc.code, "message": exc.message},
            ) from exc
        except Exception as exc:  # noqa: BLE001
            logger.warning("drillthrough failed")
            raise HTTPException(
                status_code=502,
                detail={"code": "drillthrough_failed", "message": str(exc)[:400]},
            ) from exc

    try:
        from cortex_client.models import DrillthroughRequest

        resp = cortex.drillthrough(DrillthroughRequest(token=body.token))
        return resp.model_dump(mode="json")
    except Exception as exc:  # noqa: BLE001
        logger.warning("drillthrough failed: %s", exc)
        raise HTTPException(
            status_code=502,
            detail={"code": "drillthrough_failed", "message": str(exc)[:400]},
        ) from exc


@router.post("/export.xlsx")
def chat_export_xlsx(
    body: ExportXlsxBody,
    cortex: CortexDep,
) -> Response:
    """Excel from a real ask envelope. Copies rows; does not invent or re-ask."""
    peek = body.envelope if isinstance(body.envelope, dict) else {}
    decision = compliance_gate(
        action="chat.export",
        metadata={
            "task_id": "chat.export",
            "answer_id": str(peek.get("answer_id") or "")[:80],
        },
        client=cortex,
    )
    # Serializer of bytes the caller already holds — not a lake write.
    enforce(decision, mutation=False)
    try:
        data, filename = export_envelope_xlsx(body.envelope)
    except EnvelopeExportError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    return Response(
        content=data,
        media_type=("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/export.bi")
def chat_export_bi(
    body: ExportBiBody,
    cortex: CortexDep,
) -> dict[str, Any]:
    """Power BI / Superset stubs from a real ask envelope. No invented metrics."""
    peek = body.envelope if isinstance(body.envelope, dict) else {}
    decision = compliance_gate(
        action="chat.export",
        metadata={
            "task_id": "chat.export",
            "answer_id": str(peek.get("answer_id") or "")[:80],
            "target": body.target or "powerbi,superset",
        },
        client=cortex,
    )
    # Serializer of the caller envelope — not a lake write or live BI connector.
    enforce(decision, mutation=False)
    try:
        return export_envelope_bi(body.envelope, target=body.target)
    except EnvelopeExportError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc


@router.post("/grant-askback")
def chat_grant_askback(
    body: GrantAskbackBody,
    settings: SettingsDep,
    cortex: CortexDep,
    ask: AskServiceDep,
    request: Request,
) -> dict[str, Any]:
    """Steward allow grants, then the original question is asked again.

    Flag off is a missing route. The ask itself never grants.
    """
    if os.environ.get("DMS_GRANT_ASKBACK", "0").strip() != "1":
        raise HTTPException(status_code=404, detail="Not Found")
    decision = compliance_gate(
        action="chat.grant_askback",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "chat.grant_askback", "action": body.action},
        client=cortex,
    )
    enforce(decision)
    from dms_api.wiring import apply_grant_askback

    try:
        env = apply_grant_askback(
            token=body.token,
            action=body.action,
            allow=body.allow,
            role=settings.dms_actor_role,
            actor=settings.dms_actor_user_id,
            rerun=ask.live_ask,
            warehouse=getattr(ask, "_warehouse", None),
            dialect=getattr(ask, "dialect", None),
            formula=body.formula,
            candidate=body.candidate,
        )
        note_answer(request, env)
        return env
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except KeyError:
        raise HTTPException(status_code=404, detail="grant_askback_unknown") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
