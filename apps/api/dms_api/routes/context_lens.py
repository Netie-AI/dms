"""CONTEXT-LENS-01: the context behind an answer, and the same question without it.

Mounted only while ``DMS_CONTEXT_LENS`` is the digit 1. The answer with context is the
product's own ``/v1/chat/ask``; this router never serves one.
"""

from __future__ import annotations

from typing import Any

from cortex_client import compliance_gate
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from dms_api.deps import AskServiceDep, CortexDep, SettingsDep, SpaceStoreDep
from dms_api.gatekeeping import enforce
from dms_api.gov_guard import guard_feature, guard_text
from dms_api.wiring import context_bare_ask, context_map

router = APIRouter(prefix="/v1/context", tags=["context"])


class BareAsk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2000)
    space_id: str = Field(min_length=1, max_length=128)


@router.get("/map")
def read_context_map(space_id: str, store: SpaceStoreDep, ask: AskServiceDep) -> dict[str, Any]:
    if store.get(space_id) is None:
        raise HTTPException(status_code=404, detail="space_not_found")
    return {"space_id": space_id, **context_map(ask, space_id=space_id)}


@router.post("/bare")
def ask_without_context(
    body: BareAsk,
    settings: SettingsDep,
    store: SpaceStoreDep,
    cortex: CortexDep,
    ask: AskServiceDep,
) -> dict[str, Any]:
    """Same gate and text guard as an ask: the question reaches the same model."""
    if store.get(body.space_id) is None:
        raise HTTPException(status_code=404, detail="space_not_found")
    decision = compliance_gate(
        action="chat.ask",
        metadata={"question": body.question, "space_id": body.space_id, "task_id": "chat.ask"},
        client=cortex,
    )
    enforce(decision)
    guard_feature(settings, "ask")
    question = guard_text(settings, body.question, source="ask")
    return context_bare_ask(ask, space_id=body.space_id, question=question)
