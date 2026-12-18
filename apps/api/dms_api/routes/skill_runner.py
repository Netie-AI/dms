"""Live skill runner. Guarded by ``DMS_SKILL_RUNNER=1``. Default off.

Does not replace ``routes/skills.py`` (``DMS_SKILLS``). Every endpoint
returns 404 while the flag is off. POST /run is a mutation and calls
``compliance_gate``.
"""

from __future__ import annotations

from typing import Any

from cortex_client import compliance_gate
from dms_core.skills.pack_loader import FLAG, PackPathError, packs_as_dicts
from dms_core.skills.runner import enabled, list_runs, run_skill
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from dms_api.deps import CortexDep, SettingsDep, SpaceStoreDep
from dms_api.gatekeeping import enforce

router = APIRouter(prefix="/v1/studio/skill-runner", tags=["skill-runner"])


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pack_id: str = Field(min_length=1, max_length=80)
    skill_id: str = Field(min_length=1, max_length=80)
    space_id: str = Field(min_length=1, max_length=200)
    prompt: str = Field(default="", max_length=4000)
    inputs: dict[str, str] = Field(default_factory=dict)
    schema_context: str = Field(default="", max_length=8000)
    verified_sql: list[str] = Field(default_factory=list, max_length=12)


def _require() -> None:
    if not enabled():
        raise HTTPException(status_code=404, detail="Not Found")


def _chat(request: Request) -> Any:
    override = getattr(request.app.state, "skill_runner_chat", None)
    return override if callable(override) else None


@router.get("/status")
def skill_runner_status() -> dict[str, Any]:
    _require()
    return {"enabled": True, "flag": FLAG}


@router.get("/packs")
def skill_runner_packs() -> dict[str, Any]:
    _require()
    return {"packs": packs_as_dicts()}


@router.get("/runs")
def skill_runner_runs(
    space_id: str = Query(default="", max_length=200),
    limit: int = Query(default=20, ge=1, le=50),
) -> dict[str, Any]:
    _require()
    rows = list_runs(space_id=space_id or None, limit=limit)
    return {"runs": [row.as_dict() for row in rows]}


@router.post("/run")
def skill_runner_run(
    body: RunIn,
    request: Request,
    cortex: CortexDep,
    settings: SettingsDep,
    spaces: SpaceStoreDep,
) -> dict[str, Any]:
    _require()
    decision = compliance_gate(
        action="studio.skill_runner_run",
        actor=settings.dms_actor_user_id,
        resource=body.space_id,
        metadata={"task_id": "studio.skill_runner_run", "space_id": body.space_id},
        client=cortex,
    )
    enforce(decision)
    record = spaces.get(body.space_id)
    space_name = record.name if record is not None else ""
    try:
        result = run_skill(
            pack_id=body.pack_id,
            skill_id=body.skill_id,
            space_id=body.space_id,
            question=body.prompt,
            inputs=body.inputs,
            schema_context=body.schema_context,
            verified_sql=body.verified_sql,
            space_name=space_name,
            chat=_chat(request),
        )
    except PackPathError as exc:
        raise HTTPException(status_code=400, detail=exc.code) from exc
    return result.as_dict()
