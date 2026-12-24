"""Studio forecast workflows. ``DMS_STUDIO_WORKFLOWS`` default off.

Status stays mounted while the flag is off so the UI can probe
``enabled: false``. Recommend and the one-click deck routes stay unmounted
until the digit 1. Mutations call ``compliance_gate``.
"""

from __future__ import annotations

import os
from typing import Any, Literal

from cortex_client import compliance_gate
from dms_core.ov_chat import direct_enabled, direct_requested
from dms_core.studio_workflows.bind import bind_executed_rows
from dms_core.studio_workflows.deck import read_file, start_board_deck
from dms_core.studio_workflows.flag import enabled
from dms_core.studio_workflows.recommend import recommend
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from dms_api.deps import CortexDep, SettingsDep
from dms_api.gatekeeping import enforce
from dms_api.gov_guard import guard_feature
from dms_api.space_access import person_email
from dms_api.wiring import create_caller_key, ml_read, run_gated_sql

router = APIRouter(prefix="/v1/studio/workflows", tags=["studio"])
status_router = APIRouter(prefix="/v1/studio/workflows", tags=["studio"])
deck_router = APIRouter(prefix="/v1/studio/create/docs", tags=["studio"])

_Priority = Literal["high", "medium", "low"]
_Next = Literal["deck", "action_connector", "follow_up_sql"]


class RecommendIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    space_id: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=1, max_length=2000)
    forecast_summary: Any = None
    verified_sql: str = Field(default="", max_length=8000)
    columns: list[str] = Field(default_factory=list, max_length=48)
    rows: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    as_of: str = Field(default="", max_length=40)
    ml_run_id: str = Field(default="", max_length=64)


class ActionCardIn(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = ""
    title: str = ""
    priority: _Priority | str = "medium"
    summary: str = ""
    rationale_numbers: list[str] = Field(default_factory=list)
    estimated_impact: str = ""
    assumptions: list[str] = Field(default_factory=list)
    suggested_next_step: _Next | str = "deck"
    action_hint: dict[str, Any] | None = None


class AnswerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = ""
    text: str = ""
    sql: str = ""
    sql_used: str = ""
    sources: list[str] = Field(default_factory=list)
    as_of: str = ""
    space_id: str | None = None
    rows: list[dict[str, Any]] = Field(default_factory=list)


class DeckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    space_id: str = Field(default="", max_length=200)
    answers: list[AnswerIn] = Field(default_factory=list, max_length=12)
    action_cards: list[ActionCardIn] = Field(default_factory=list, max_length=8)
    forecast_summary: Any = None
    style: dict[str, Any] | None = None
    generate: bool = True


def _require() -> None:
    if not enabled():
        raise HTTPException(status_code=404, detail="Not Found")


def _status_body() -> dict[str, bool]:
    return {
        "enabled": enabled(),
        "ml_studio": os.environ.get("DMS_ML_STUDIO") == "1",
        "create_docs": os.environ.get("DMS_CREATE_DOCS", "0").strip() == "1",
        "llm_direct": direct_enabled() or direct_requested(),
    }


def execute_space_sql(*, space_id: str, sql: str) -> dict[str, Any]:
    """Composition-root execute. Tests patch this name."""
    return run_gated_sql(space_id=space_id, sql=sql)


def _deck_key(request: Request, *, generate: bool) -> str:
    raw = create_caller_key(request.headers.get("x-openvault-key"))
    if not generate:
        return raw
    if direct_enabled():
        return raw
    if not raw.startswith("ov_") or " " in raw or len(raw) <= 3:
        raise HTTPException(status_code=401, detail="ov_api_key_required")
    return raw


@status_router.get("/status")
def workflows_status() -> dict[str, bool]:
    """Flag off is ``enabled: false``. Does not call the gate."""
    return _status_body()


@router.post("/recommend")
def recommend_actions(
    body: RecommendIn, cortex: CortexDep, settings: SettingsDep
) -> dict[str, Any]:
    _require()
    enforce(
        compliance_gate(
            action="studio.workflows_recommend",
            actor=settings.dms_actor_user_id,
            metadata={"task_id": "studio.workflows_recommend", "space_id": body.space_id},
            client=cortex,
        )
    )
    guard_feature(settings, "create")
    sql = body.verified_sql.strip()
    if not sql and body.ml_run_id.strip():
        sql = _sql_from_ml(
            ml_read(
                body.ml_run_id.strip(),
                actor=str(settings.dms_actor_user_id or ""),
                space_id=body.space_id,
            )
        )
    bound = bind_executed_rows(
        space_id=body.space_id,
        sql=sql,
        run_sql=execute_space_sql,
    )
    if not bound["ok"]:
        return {
            "status": "insufficient_evidence",
            "reason": bound["reason"],
            "cards": [],
            "evidence": {"rows": [], "columns": [], "sql": ""},
        }
    out = recommend(
        question=body.question,
        forecast_summary=None,
        verified_sql=bound["sql"],
        columns=bound["columns"],
        rows=bound["rows"],
        as_of="",
    )
    out["evidence"] = {
        "rows": bound["rows"],
        "columns": bound["columns"],
        "sql": bound["sql"],
    }
    return out


@deck_router.post("/runs")
def create_docs_runs(
    body: DeckIn, request: Request, cortex: CortexDep, settings: SettingsDep
) -> dict[str, Any]:
    """One-click board deck. Compatible with ``DMS_CREATE_DECK_ENGINE=1`` via Create docs."""
    _require()
    enforce(
        compliance_gate(
            action="studio.workflows_deck",
            actor=settings.dms_actor_user_id,
            metadata={"task_id": "studio.workflows_deck"},
            client=cortex,
        )
    )
    guard_feature(settings, "create")
    try:
        return start_board_deck(
            [item.model_dump() for item in body.answers],
            style=body.style,
            action_cards=[item.model_dump() for item in body.action_cards],
            forecast_summary=None,
            generate=body.generate,
            api_key=_deck_key(request, generate=body.generate),
            run_sql=execute_space_sql,
            space_id=body.space_id,
            maker=person_email() or "",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/decks/{run_id}/{kind}")
def download_deck(
    run_id: str, kind: str, cortex: CortexDep, settings: SettingsDep
) -> Response:
    _require()
    enforce(
        compliance_gate(
            action="studio.workflows_deck_read",
            actor=settings.dms_actor_user_id,
            metadata={"task_id": "studio.workflows_deck_read", "run_id": run_id},
            client=cortex,
        ),
        mutation=False,
    )
    if kind not in {"pptx", "pdf", "web"}:
        raise HTTPException(status_code=404, detail="artifact_not_found")
    found = read_file(run_id, kind)
    if found is None:
        raise HTTPException(status_code=404, detail="run_not_found")
    data, media, filename = found
    disposition = "inline" if kind == "web" else "attachment"
    return Response(
        content=data,
        media_type=media,
        headers={"Content-Disposition": f'{disposition}; filename="{filename}"'},
    )


def _sql_from_ml(doc: dict[str, Any] | None) -> str:
    if not isinstance(doc, dict):
        return ""
    card = doc.get("card") if isinstance(doc.get("card"), dict) else {}
    for blob in (doc, card):
        sql = blob.get("sql") if isinstance(blob, dict) else None
        if isinstance(sql, str) and sql.strip():
            return sql.strip()
    return ""
