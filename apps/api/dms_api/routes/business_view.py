"""BUSINESS-VIEW-01 routes. Mounted only while ``DMS_BUSINESS_VIEW`` is the digit 1."""

from __future__ import annotations

from typing import Any

from cortex_client import compliance_gate
from fastapi import APIRouter, HTTPException

from dms_api.deps import AskServiceDep, CortexDep, SettingsDep, SpaceStoreDep
from dms_api.gatekeeping import enforce
from dms_api.gov_guard import guard_feature
from dms_api.wiring import (
    business_fit,
    business_insights,
    business_tile_question,
    business_view,
)

router = APIRouter(prefix="/v1/business", tags=["business"])


def _space(store: Any, space_id: str) -> None:
    if store.get(space_id) is None:
        raise HTTPException(status_code=404, detail="space_not_found")


def _gate(cortex: Any, settings: Any, question: str, space_id: str) -> None:
    """The gate an ask passes: these calls send the same data to the same model."""
    decision = compliance_gate(
        action="chat.ask",
        metadata={"question": question, "space_id": space_id, "task_id": "chat.ask"},
        client=cortex,
    )
    enforce(decision)
    guard_feature(settings, "ask")


@router.get("/{space_id}")
def read_view(space_id: str, store: SpaceStoreDep, ask: AskServiceDep) -> dict[str, Any]:
    _space(store, space_id)
    return business_view(ask, space_id=space_id)


@router.post("/{space_id}/tiles/{tile_id}/fit")
def fit_one_tile(
    space_id: str,
    tile_id: str,
    settings: SettingsDep,
    store: SpaceStoreDep,
    cortex: CortexDep,
    ask: AskServiceDep,
) -> dict[str, Any]:
    _space(store, space_id)
    question = business_tile_question(tile_id)
    if question is None:
        raise HTTPException(status_code=404, detail="tile_not_found")
    _gate(cortex, settings, question, space_id)
    return business_fit(ask, space_id=space_id, tile_id=tile_id)


@router.post("/{space_id}/insights")
def make_insights(
    space_id: str,
    settings: SettingsDep,
    store: SpaceStoreDep,
    cortex: CortexDep,
    ask: AskServiceDep,
) -> dict[str, Any]:
    _space(store, space_id)
    _gate(cortex, settings, "What needs attention in this business?", space_id)
    return business_insights(ask, space_id=space_id)
