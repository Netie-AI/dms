"""Live skill runner. Guarded by ``DMS_SKILL_RUNNER=1``. Default off.

Does not replace ``routes/skills.py`` (``DMS_SKILLS``). The router is mounted
only when the flag is the digit 1. POST /run is a mutation and calls
``compliance_gate``. Schema and SQL execute come from the granted Space,
not from the Studio client.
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

_SCHEMA_TABLE_CAP = 24
_SCHEMA_COL_CAP = 40
_VERIFIED_SQL_CAP = 12


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pack_id: str = Field(min_length=1, max_length=80)
    skill_id: str = Field(min_length=1, max_length=80)
    space_id: str = Field(min_length=1, max_length=200)
    prompt: str = Field(default="", max_length=4000)
    inputs: dict[str, str] = Field(default_factory=dict)


def _require() -> None:
    if not enabled():
        raise HTTPException(status_code=404, detail="Not Found")


def _chat(request: Request) -> Any:
    override = getattr(request.app.state, "skill_runner_chat", None)
    return override if callable(override) else None


def load_space_schema(space_id: str) -> tuple[str, list[str]]:
    """Granted table names/columns plus stored verified SQL. No domain labels."""
    from dms_api.wiring import (
        bronze_list,
        bronze_preview,
        list_verified_queries,
        warehouse_preview,
        warehouse_tables,
    )

    lines: list[str] = []
    seen: set[str] = set()
    for lister, previewer in (
        (bronze_list, bronze_preview),
        (warehouse_tables, warehouse_preview),
    ):
        try:
            tables = lister(space_id=space_id)
        except Exception:
            tables = []
        if not isinstance(tables, list):
            continue
        for row in tables[:_SCHEMA_TABLE_CAP]:
            if not isinstance(row, dict):
                continue
            name = str(row.get("table") or "").strip()
            key = name.casefold()
            if not name or key in seen:
                continue
            seen.add(key)
            cols: list[str] = []
            try:
                preview = previewer(name, limit=1)
            except Exception:
                preview = {}
            raw_cols = preview.get("columns") if isinstance(preview, dict) else None
            if isinstance(raw_cols, list):
                cols = [str(col) for col in raw_cols[:_SCHEMA_COL_CAP] if str(col).strip()]
            lines.append(f"{name} ({', '.join(cols)})" if cols else name)
    sql_examples: list[str] = []
    try:
        verified = list_verified_queries(space_id=space_id)
    except Exception:
        verified = []
    if isinstance(verified, list):
        for row in verified[:_VERIFIED_SQL_CAP]:
            if not isinstance(row, dict):
                continue
            sql = str(row.get("sql") or "").strip()
            if sql:
                sql_examples.append(sql[:2000])
    if not lines:
        return "", sql_examples
    return "granted tables:\n" + "\n".join(lines), sql_examples


def _schema(request: Request, space_id: str) -> tuple[str, list[str]]:
    override = getattr(request.app.state, "skill_runner_schema", None)
    if callable(override):
        loaded = override(space_id)
        if isinstance(loaded, tuple) and len(loaded) == 2:
            text, sql = loaded
            return str(text or ""), [str(item) for item in sql if str(item).strip()]
        return str(loaded or ""), []
    return load_space_schema(space_id)


def default_execute(sql: str, space_id: str) -> dict[str, Any]:
    from dms_api.wiring import run_gated_sql

    try:
        return run_gated_sql(space_id=space_id, sql=sql)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)[:200]}
    except Exception as exc:
        return {"ok": False, "error": (str(exc) or type(exc).__name__)[:200]}


def _execute(request: Request) -> Any:
    override = getattr(request.app.state, "skill_runner_execute", None)
    return override if callable(override) else default_execute


@router.get("/status")
def skill_runner_status() -> dict[str, Any]:
    _require()
    return {"enabled": True, "flag": FLAG}


@router.get("/packs")
def skill_runner_packs() -> dict[str, Any]:
    _require()
    return {"packs": packs_as_dicts(public=True)}


@router.get("/runs")
def skill_runner_runs(
    cortex: CortexDep,
    settings: SettingsDep,
    space_id: str = Query(default="", max_length=200),
    limit: int = Query(default=20, ge=1, le=50),
) -> dict[str, Any]:
    _require()
    space = space_id.strip()
    if not space:
        raise HTTPException(status_code=422, detail="space_id_required")
    enforce(
        compliance_gate(
            action="studio.skill_runner_runs",
            actor=settings.dms_actor_user_id,
            resource=space,
            metadata={"task_id": "studio.skill_runner_runs", "space_id": space},
            client=cortex,
        )
    )
    rows = list_runs(space_id=space, limit=limit)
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
    schema_context, verified_sql = _schema(request, body.space_id)
    try:
        result = run_skill(
            pack_id=body.pack_id,
            skill_id=body.skill_id,
            space_id=body.space_id,
            question=body.prompt,
            inputs=body.inputs,
            schema_context=schema_context,
            verified_sql=verified_sql,
            space_name=space_name,
            chat=_chat(request),
            execute=_execute(request),
        )
    except PackPathError as exc:
        raise HTTPException(status_code=400, detail=exc.code) from exc
    return result.as_dict()
