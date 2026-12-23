"""``POST /v1/insight-evidence/pack`` (flag ``DMS_INSIGHT_EVIDENCE``, default off).

The hand-off from DMS answers to the generators (deck engine, app engine).
Given a Space and a list of management questions, each question goes through
the same ask ladder as ``POST /v1/chat/ask`` (its own ``chat.ask`` gate, the
governance guards, one ask-audit row), and the served envelopes become one
evidence pack: SQL, full result rows from the result store, a marked display
preview, figures with units, attached prediction outputs and a verification
block. Schema: ``docs/INSIGHT_EVIDENCE_PACK.md``.

With the flag off ``app.py`` does not mount this router, so every path here is
a 404 and the OpenAPI document is unchanged. The pack call itself is gated as
a mutation (it runs asks and writes audit rows): no gate decision is a 403.
The route never reads ``DMS_DEMO_FALLBACK``; a demo-fallback envelope is
marked ``unverified`` (``demo_fallback``) by the builder, never verified.
It reaches the executor only through ``dms_api.wiring``.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime
from typing import Annotated, Any

from cortex_client import CortexClient, compliance_gate
from cortex_client.ask_clock import ensure_clock, release_clock
from dms_core.ask import AskServicePort
from dms_core.control_plane.ask_audit import AskAuditStorePort
from dms_core.control_plane.spaces import SpaceStorePort
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from dms_api.ask_audit import record_ask, take_executed
from dms_api.deps import AskAuditDep, AskServiceDep, CortexDep, SettingsDep, SpaceStoreDep
from dms_api.gatekeeping import enforce
from dms_api.gov_guard import guard_feature, guard_text
from dms_api.settings import Settings
from dms_api.wiring import insight_evidence_pack, ml_read

logger = logging.getLogger(__name__)

FLAG = "DMS_INSIGHT_EVIDENCE"
ACTION = "insight_evidence.pack"
MAX_QUESTIONS = 20
MAX_ML_RUNS = 10

router = APIRouter(prefix="/v1/insight-evidence", tags=["insight-evidence"])

Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
RunId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


def enabled() -> bool:
    """``DMS_INSIGHT_EVIDENCE=1`` exactly. Unset, ``true`` and ``01`` stay off."""
    return os.environ.get(FLAG, "0").strip() == "1"


class PackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    space_id: str = Field(min_length=1, max_length=200)
    questions: list[Question] = Field(min_length=1, max_length=MAX_QUESTIONS)
    #: Saved modelling-studio runs (``/v1/studio/ml/runs``) in this Space to
    #: attach as prediction outputs. Only runs this actor started are readable.
    ml_run_ids: list[RunId] = Field(default_factory=list, max_length=MAX_ML_RUNS)
    session_id: str = Field(default="insight-evidence", pattern=r"^[A-Za-z0-9_.:-]{1,128}$")
    #: False keeps the pack small for very large results: ``full.rows`` is null,
    #: ``full.inline`` is false and ``full.download`` names the stored result.
    #: Never a silent cut: row_count and checksums still describe every row.
    inline_full_rows: bool = True


def _code(exc: BaseException) -> str:
    if isinstance(exc, HTTPException):
        detail = exc.detail
        if isinstance(detail, dict) and detail.get("code"):
            return str(detail["code"])[:120]
        if isinstance(detail, str) and detail:
            return detail[:120]
        return f"http_{exc.status_code}"
    code = getattr(exc, "code", None)
    return str(code)[:120] if code else type(exc).__name__


def _ask_one(
    question: str,
    *,
    space_id: str,
    session_id: str,
    settings: Settings,
    store: SpaceStorePort,
    cortex: CortexClient | None,
    ask: AskServicePort,
    audit: AskAuditStorePort,
    request: Request,
) -> tuple[str, dict[str, Any] | None, str | None]:
    """One question through the chat ask ladder. Never raises."""
    from dms_api.routes.chat import AskBody, _answer_ask

    take_executed(ask)
    asked_at = datetime.now(UTC)
    clock = ensure_clock()
    env: dict[str, Any] | None = None
    error: BaseException | None = None
    asked = question
    try:
        decision = compliance_gate(
            action="chat.ask",
            metadata={"question": question, "space_id": space_id, "task_id": "chat.ask"},
            client=cortex,
        )
        guard_feature(settings, "ask")
        asked = guard_text(settings, question, source="ask")
        got = _answer_ask(
            AskBody(question=asked, space_id=space_id, session_id=session_id),
            decision,
            settings=settings,
            store=store,
            cortex=cortex,
            ask=ask,
            request=request,
        )
        env = got if isinstance(got, dict) else None
        if env is None:
            error = RuntimeError("no_envelope")
    except Exception as exc:  # noqa: BLE001 - one failed question is one error item
        error = exc
    finally:
        release_clock(clock)
    record_ask(
        audit,
        settings,
        question=asked,
        space_id=space_id,
        asked_at=asked_at,
        envelope=env,
        error=error if env is None else None,
        executed=take_executed(ask),
    )
    if env is None:
        return asked, None, _code(error) if error is not None else "ask_failed"
    return asked, env, None


@router.post("/pack")
def build_pack(
    body: PackIn,
    request: Request,
    settings: SettingsDep,
    store: SpaceStoreDep,
    cortex: CortexDep,
    ask: AskServiceDep,
    audit: AskAuditDep,
) -> dict[str, Any]:
    if not enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    space = store.get(body.space_id)
    if space is None:
        raise HTTPException(status_code=404, detail="space_not_found")
    decision = compliance_gate(
        action=ACTION,
        actor=settings.dms_actor_user_id,
        metadata={
            "task_id": ACTION,
            "space_id": body.space_id,
            "question_count": len(body.questions),
            "ml_run_count": len(body.ml_run_ids),
        },
        client=cortex,
    )
    enforce(decision, mutation=True)

    actor = str(settings.dms_actor_user_id or "")
    runs: list[dict[str, Any]] = []
    for run_id in body.ml_run_ids:
        doc = ml_read(run_id, actor=actor, space_id=body.space_id)
        if doc is None:
            raise HTTPException(status_code=404, detail="ml_run_not_found")
        runs.append(doc)

    asked = [
        _ask_one(
            q,
            space_id=body.space_id,
            session_id=body.session_id,
            settings=settings,
            store=store,
            cortex=cortex,
            ask=ask,
            audit=audit,
            request=request,
        )
        for q in body.questions
    ]
    try:
        return insight_evidence_pack(
            space_id=body.space_id,
            space_name=getattr(space, "name", None),
            asked=asked,
            ml_runs=runs,
            inline_full_rows=body.inline_full_rows,
        )
    except ValueError as exc:
        logger.error("insight evidence pack failed its schema check")
        raise HTTPException(status_code=500, detail={"code": "insight_evidence_schema"}) from exc
