"""Async query jobs. Mounted only when ``DMS_QUERY_JOBS`` is the digit 1.

POST /v1/query-jobs                      gate and queue one read-only SELECT (202)
GET  /v1/query-jobs/{job_id}             the job record (estimate, progress, result)
GET  /v1/query-jobs/{job_id}/events      progress as server-sent events, until it ends
POST /v1/query-jobs/{job_id}/cancel      stop it, queued or running
GET  /v1/query-jobs/{job_id}/rows        one masked page of the full result

Every read names the Space; a job is visible only to the actor and Space
that submitted it. Submit and cancel are mutations and call
``compliance_gate`` first. This route does not import the executor.
Wiring does.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from typing import Any

from cortex_client import compliance_gate
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from dms_api.deps import CortexDep, SettingsDep
from dms_api.gatekeeping import enforce
from dms_api.wiring import (
    QueryJobRefused,
    QueryJobsBusy,
    query_job_cancel,
    query_job_read,
    query_job_rows,
    query_job_submit,
    query_job_wait_events,
    query_jobs_enabled,
)

FLAG = "DMS_QUERY_JOBS"

router = APIRouter(prefix="/v1/query-jobs", tags=["query-jobs"])


def enabled() -> bool:
    """True only when the value is the digit 1. Unset, true, and 01 stay off."""
    return os.environ.get(FLAG) == "1" and query_jobs_enabled()


class JobIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    space_id: str = Field(min_length=1, max_length=200)
    sql: str = Field(min_length=1, max_length=100_000)
    timeout_s: float | None = Field(default=None, gt=0, le=6 * 3600)


def _actor(settings: Any) -> str:
    return str(settings.dms_actor_user_id or "")


def _allow_read(cortex: Any, settings: Any, action: str, space_id: str) -> None:
    decision = compliance_gate(
        action=action,
        actor=settings.dms_actor_user_id,
        metadata={"task_id": action, "space_id": space_id},
        client=cortex,
    )
    enforce(decision, mutation=False)


@router.post("", status_code=202)
def submit_job(body: JobIn, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    if not enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    decision = compliance_gate(
        action="query_job.submit",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "query_job.submit", "space_id": body.space_id},
        client=cortex,
    )
    enforce(decision)
    try:
        return query_job_submit(
            sql=body.sql,
            space_id=body.space_id,
            actor=_actor(settings),
            event_id=getattr(decision, "event_id", None),
            timeout_s=body.timeout_s,
        )
    except PermissionError:
        raise HTTPException(status_code=404, detail="Not Found") from None
    except QueryJobsBusy:
        raise HTTPException(status_code=429, detail="query_jobs_busy") from None
    except QueryJobRefused as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/{job_id}")
def read_job(
    job_id: str,
    cortex: CortexDep,
    settings: SettingsDep,
    space_id: str = Query(..., min_length=1, max_length=200),
) -> dict[str, Any]:
    if not enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    _allow_read(cortex, settings, "query_job.read", space_id)
    doc = query_job_read(job_id, actor=_actor(settings), space_id=space_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    return doc


@router.post("/{job_id}/cancel")
def cancel_job(
    job_id: str,
    cortex: CortexDep,
    settings: SettingsDep,
    space_id: str = Query(..., min_length=1, max_length=200),
) -> dict[str, Any]:
    if not enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    decision = compliance_gate(
        action="query_job.cancel",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "query_job.cancel", "space_id": space_id},
        client=cortex,
    )
    enforce(decision)
    doc = query_job_cancel(job_id, actor=_actor(settings), space_id=space_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    return doc


@router.get("/{job_id}/rows")
def job_rows(
    job_id: str,
    cortex: CortexDep,
    settings: SettingsDep,
    space_id: str = Query(..., min_length=1, max_length=200),
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
) -> dict[str, Any]:
    if not enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    _allow_read(cortex, settings, "query_job.rows", space_id)
    doc = query_job_rows(
        job_id, actor=_actor(settings), space_id=space_id, offset=offset, limit=limit
    )
    if doc is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    return doc


def _frame(event: dict[str, Any]) -> bytes:
    body = json.dumps(event, separators=(",", ":"), sort_keys=True, default=str)
    from dms_core.harness_sec import redact_sse

    return f"data: {redact_sse(body)}\n\n".encode()


async def _event_frames(job_id: str, actor: str, space_id: str) -> AsyncIterator[bytes]:
    yield b"retry: 86400000\n\n"
    index = 0
    while True:
        got = await asyncio.to_thread(
            query_job_wait_events,
            job_id,
            actor=actor,
            space_id=space_id,
            index=index,
            timeout=1.0,
        )
        if got is None:
            return
        batch, done = got
        for event in batch:
            index += 1
            yield _frame(event)
        if done:
            return


@router.get("/{job_id}/events")
def job_events(
    job_id: str,
    cortex: CortexDep,
    settings: SettingsDep,
    space_id: str = Query(..., min_length=1, max_length=200),
) -> StreamingResponse:
    if not enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    _allow_read(cortex, settings, "query_job.events", space_id)
    actor = _actor(settings)
    if query_job_read(job_id, actor=actor, space_id=space_id) is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    return StreamingResponse(
        _event_frames(job_id, actor, space_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
