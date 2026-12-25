"""BUSINESS-VIEW-01 routes. Mounted only while ``DMS_BUSINESS_VIEW`` is the digit 1."""

from __future__ import annotations

from typing import Any

from cortex_client import compliance_gate
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from dms_api.deps import AskServiceDep, CortexDep, SettingsDep, SpaceStoreDep
from dms_api.gatekeeping import enforce
from dms_api.gov_guard import guard_feature
from dms_api.wiring import (
    BUSINESS_HEADLINE_MAX,
    business_fit,
    business_follow,
    business_insights,
    business_template,
    business_tile_question,
    business_unfollow,
    business_view,
)

router = APIRouter(prefix="/v1/business", tags=["business"])


class FollowBody(BaseModel):
    #: Only names a point the server already holds. The text kept is the server's own.
    headline: str = Field(min_length=1, max_length=BUSINESS_HEADLINE_MAX)


class TemplateBody(BaseModel):
    template: str = Field(min_length=1, max_length=40)


def _space(store: Any, space_id: str) -> None:
    if store.get(space_id) is None:
        raise HTTPException(status_code=404, detail="space_not_found")


@router.get("/{space_id}")
def read_view(space_id: str, store: SpaceStoreDep, ask: AskServiceDep) -> dict[str, Any]:
    _space(store, space_id)
    return business_view(ask, space_id=space_id)


@router.post("/{space_id}/template")
def choose_template(
    space_id: str,
    body: TemplateBody,
    settings: SettingsDep,
    store: SpaceStoreDep,
    cortex: CortexDep,
    ask: AskServiceDep,
) -> dict[str, Any]:
    _space(store, space_id)
    # The gate an ask passes. Nothing is sent to a model: this only keeps which page is shown.
    decision = compliance_gate(
        action="chat.ask",
        metadata={"question": "Change the page.", "space_id": space_id, "task_id": "chat.ask"},
        client=cortex,
    )
    enforce(decision)
    guard_feature(settings, "ask")
    chosen = business_template(ask, space_id=space_id, template=body.template)
    if chosen is None:
        raise HTTPException(status_code=404, detail="template_not_found")
    return chosen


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
    # The gate an ask passes: this sends the same data to the same model, or keeps its words.
    decision = compliance_gate(
        action="chat.ask",
        metadata={"question": question, "space_id": space_id, "task_id": "chat.ask"},
        client=cortex,
    )
    enforce(decision)
    guard_feature(settings, "ask")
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
    # The gate an ask passes: this sends the same data to the same model, or keeps its words.
    decision = compliance_gate(
        action="chat.ask",
        metadata={
            "question": "What needs attention in this business?",
            "space_id": space_id,
            "task_id": "chat.ask",
        },
        client=cortex,
    )
    enforce(decision)
    guard_feature(settings, "ask")
    return business_insights(ask, space_id=space_id)


@router.post("/{space_id}/actions", status_code=201)
def follow_point(
    space_id: str,
    body: FollowBody,
    settings: SettingsDep,
    store: SpaceStoreDep,
    cortex: CortexDep,
    ask: AskServiceDep,
) -> dict[str, Any]:
    _space(store, space_id)
    # The gate an ask passes: this sends the same data to the same model, or keeps its words.
    decision = compliance_gate(
        action="chat.ask",
        metadata={"question": body.headline, "space_id": space_id, "task_id": "chat.ask"},
        client=cortex,
    )
    enforce(decision)
    guard_feature(settings, "ask")
    try:
        action = business_follow(ask, space_id=space_id, headline=body.headline)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if action is None:
        raise HTTPException(status_code=404, detail="point_not_found")
    return action


@router.delete("/{space_id}/actions/{action_id}", status_code=204)
def stop_following(
    space_id: str,
    action_id: str,
    settings: SettingsDep,
    store: SpaceStoreDep,
    cortex: CortexDep,
    ask: AskServiceDep,
) -> None:
    _space(store, space_id)
    # The gate an ask passes: this sends the same data to the same model, or keeps its words.
    decision = compliance_gate(
        action="chat.ask",
        metadata={"question": "Stop following.", "space_id": space_id, "task_id": "chat.ask"},
        client=cortex,
    )
    enforce(decision)
    guard_feature(settings, "ask")
    if not business_unfollow(ask, space_id=space_id, action_id=action_id):
        raise HTTPException(status_code=404, detail="action_not_found")
