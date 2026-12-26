"""Slides from a chat, streamed as they are drawn (SLIDES-STUDIO-01). ``DMS_SLIDES``, default off.

The model never gives a figure: see ``dms_core.slides``. Every route that makes or changes a deck
passes ``compliance_gate``.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from functools import partial
from typing import Any

from cortex_client import compliance_gate
from dms_core import deck_engine, slides
from dms_core.ov_chat import load_api_key
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from dms_api.connect_auth import connect_actor
from dms_api.deps import AskServiceDep, CortexDep, SettingsDep, SpaceStoreDep
from dms_api.gatekeeping import enforce
from dms_api.gov_guard import guard_feature
from dms_api.persona_actor import resolve_space_caller
from dms_api.space_access import person_email
from dms_api.wiring import business_view, rows_again

router = APIRouter(prefix="/v1/slides", tags=["slides"])
logger = logging.getLogger(__name__)
enabled = slides.enabled

_MEDIA = {
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "pdf": "application/pdf",
}


class AnswerIn(BaseModel):
    """Rows are not taken: the SQL is run again."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(default="", max_length=2000)
    text: str = Field(default="", max_length=8000)
    sql: str = Field(default="", max_length=8000)


class StartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    space_id: str = Field(min_length=1, max_length=200)
    answers: list[AnswerIn] = Field(default_factory=list, max_length=slides.MAX_ANSWERS)
    business: bool = False
    title: str = Field(default="", max_length=160)


class ChangeIn(BaseModel):
    """One of the three. ``ask`` is empty for "make it better"."""

    model_config = ConfigDict(extra="forbid")

    ask: str | None = Field(default=None, max_length=400)
    look: str | None = Field(default=None, max_length=40)
    undo: bool = False


def _run(run_id: str) -> dict[str, Any]:
    run = slides.load(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run_not_found")
    return run


def _stream(events: Iterator[dict[str, Any]]) -> StreamingResponse:
    def frames() -> Iterator[bytes]:
        try:
            for event in events:
                yield _frame(event)
        except (slides.SlidesError, deck_engine.DeckEngineError) as exc:
            yield _frame({"type": "failed", "code": exc.code})
        except Exception:  # noqa: BLE001 - the stream has begun, so the failure is told in it
            logger.exception("slides: the stream stopped")
            yield _frame({"type": "failed", "code": "slides_failed"})
        yield _frame({"type": "end"})

    headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
    return StreamingResponse(frames(), media_type="text/event-stream", headers=headers)


def _frame(event: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n".encode()


@router.post("")
def start_slides(
    body: StartIn,
    request: Request,
    store: SpaceStoreDep,
    ask: AskServiceDep,
    cortex: CortexDep,
    settings: SettingsDep,
) -> StreamingResponse:
    space = store.get(body.space_id)
    if space is None:
        raise HTTPException(status_code=404, detail="space_not_found")
    enforce(
        compliance_gate(
            action="slides.start",
            actor=connect_actor(settings),
            metadata={"task_id": "slides.start"},
            client=cortex,
        )
    )
    guard_feature(settings, "create")
    # Read here and not in the stream: who is asking is known while the request is open.
    caller = resolve_space_caller(request, settings, space_id=body.space_id)
    sections, left_out = slides.collect(
        [a.model_dump() for a in body.answers],
        space_id=body.space_id,
        run_sql=partial(rows_again, ask, caller=caller),
    )
    if body.business:
        tiles = business_view(ask, space_id=body.space_id).get("tiles") or []
        sections.extend(slides.from_tiles(tiles, len(sections) + 1))
    try:
        run = slides.new_run(
            sections,
            title=body.title,
            org=str(space.name),
            space_id=body.space_id,
            maker=person_email() or "",
        )
    except slides.SlidesError as exc:
        raise HTTPException(status_code=422, detail=exc.code) from None

    def events() -> Iterator[dict[str, Any]]:
        yield {"type": "figures", "parts": len(sections), "left_out": left_out}
        yield from slides.start(run)

    return _stream(events())


@router.post("/{run_id}/change")
def change_slides(
    run_id: str, body: ChangeIn, cortex: CortexDep, settings: SettingsDep
) -> StreamingResponse:
    enforce(
        compliance_gate(
            action="slides.change",
            actor=connect_actor(settings),
            metadata={"task_id": "slides.change", "run_id": run_id},
            client=cortex,
        )
    )
    guard_feature(settings, "create")
    run = _run(run_id)
    if body.undo:
        return _stream(slides.undo(run))
    if body.look is not None:
        return _stream(slides.change_look(run, body.look))
    return _stream(slides.design(run, api_key=load_api_key(), ask=body.ask or ""))


@router.get("/{run_id}/file/{fmt}")
def slides_file(run_id: str, fmt: str) -> Response:
    run = _run(run_id)
    try:
        data = slides.file(run, fmt)
    except slides.SlidesError as exc:
        raise HTTPException(status_code=404, detail=exc.code) from None
    except deck_engine.DeckEngineError as exc:
        raise HTTPException(status_code=502, detail=exc.code) from None
    title = str((slides.current(run).get("meta") or {}).get("title") or "")
    name = re.sub(r"[^A-Za-z0-9 _-]+", "", title.replace("==", "")).strip()[:60] or "Slides"
    return Response(
        content=data,
        media_type=_MEDIA[fmt],
        headers={"Content-Disposition": f'attachment; filename="{name}.{fmt}"'},
    )
