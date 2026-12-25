"""Ontology review and DMS's own objects over HTTP (dms#283, dms#284, dms#280).

``/v1/ontology/review`` exists while ``DMS_ONTO_ASK`` is the exact digit 1, and
``/v1/ontology/things`` while ``DMS_ONTO_ACTIONS`` is. Otherwise a route here does not match,
so the answer is the one the ontology router gives today, and nothing is in the OpenAPI
schema either way.

Every write: the steward grant and the configured identity (DR-0004: the actor is never
taken from the request), then ``compliance_gate``, then the check on the data, then one
entry in the Cortex ledger, then the write. A decision whose write fails after its entry
gets a ``.void`` entry. An apply appends inside its own transaction.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from cortex_client import compliance_gate
from cortex_client.models import LedgerAppendRequest
from dms_core.control_plane import onto_actions as engine
from dms_core.control_plane.onto_data import (
    APPROVAL_NOT_SAVED,
    approval_would_be_lost,
    ontology_data_store,
)
from fastapi import APIRouter, HTTPException
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from starlette.routing import Match
from starlette.types import Scope

from dms_api import wiring
from dms_api.auth_sso import bound_tenant_id
from dms_api.deps import CortexDep, SettingsDep
from dms_api.gatekeeping import enforce
from dms_api.routes.actions import _require_approval_ref, _require_steward_identity


def _flagged(on: Callable[[], bool]) -> type[APIRoute]:
    class Flagged(APIRoute):
        def matches(self, scope: Scope) -> tuple[Match, Scope]:
            return super().matches(scope) if on() else (Match.NONE, {})

    return Flagged


review_router = APIRouter(
    prefix="/v1/ontology/review",
    route_class=_flagged(wiring.onto_ask_enabled),
    include_in_schema=False,
)
things_router = APIRouter(
    prefix="/v1/ontology/things", route_class=_flagged(engine.enabled), include_in_schema=False
)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    space_id: str = Field(min_length=1, max_length=200)


class NeedBody(_Body):
    kind: Literal["measure", "link", "object"]
    words: str = Field(default="", max_length=400)
    from_object: str = Field(default="", max_length=200)
    to_object: str = Field(default="", max_length=200)


class MeasureBody(_Body):
    title: str = Field(min_length=1, max_length=80)
    counted_on: str = Field(min_length=1, max_length=200)
    expression: str = Field(min_length=1, max_length=400)
    description: str = Field(default="", max_length=400)
    unit: str = Field(default="", max_length=40)
    as_of: str = Field(default="", max_length=200)


class DecisionBody(_Body):
    decision: Literal["confirm", "refuse"]
    changes: dict[str, str] = Field(default_factory=dict)


class OwnTypeBody(_Body):
    title: str = Field(min_length=1, max_length=80)
    key: str = Field(min_length=1, max_length=64)


class DeclareBody(_Body):
    own_properties: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    rules: list[dict[str, Any]] = Field(default_factory=list, max_length=50)


class RunBody(_Body):
    steps: list[dict[str, Any]] | None = None
    function: dict[str, Any] | None = None


class ApplyBody(_Body):
    approval_ref: str = Field(max_length=400)


def _about(task: str, actor: str, space: str) -> dict[str, Any]:
    """What every gate call here says: the task, the configured actor and the Space."""
    return {"action": task, "actor": actor, "metadata": {"task_id": task, "space_id": space}}


def _refused(exc: Exception) -> HTTPException:
    code = str(getattr(exc, "code", "refused"))
    status = 404 if code.endswith("_not_found") else 409
    return HTTPException(status_code=status, detail={"code": code, "message": str(exc)})


def _append(cortex: Any, actor: str, event: str, payload: dict[str, Any]) -> str:
    try:
        got = cortex.ledger_append(
            LedgerAppendRequest(event_type=event, payload=payload, actor=actor)
        )
        entry = str(got.entry_id or "").strip()
    except Exception as exc:  # noqa: BLE001 - no entry, no write
        raise HTTPException(status_code=503, detail={"code": "ledger_append_failed"}) from exc
    if not entry:
        raise HTTPException(status_code=503, detail={"code": "ledger_append_failed"})
    return entry


# ---------------------------------------------------------------- review
@review_router.get("")
def read_review(space_id: str, settings: SettingsDep, cortex: CortexDep) -> dict[str, Any]:
    if wiring.onto_demo_space(space_id):
        # A seeded Space keeps its built-in ontology, so this page would govern nothing.
        raise HTTPException(status_code=404, detail="unknown ontology section: review")
    actor = _require_steward_identity(settings)
    decision = compliance_gate(client=cortex, **_about("ontology.review", actor, space_id))
    enforce(decision, mutation=False)
    return {**wiring.onto_review_page(space_id), "actions": engine.enabled()}


@review_router.post("/propose")
def propose(body: _Body, settings: SettingsDep, cortex: CortexDep) -> dict[str, Any]:
    actor = _require_steward_identity(settings)
    decision = compliance_gate(client=cortex, **_about("ontology.propose", actor, body.space_id))
    enforce(decision)
    return wiring.onto_review_propose(
        body.space_id, actor=actor, tenant_id=bound_tenant_id(settings.dms_tenant_id)
    )


@review_router.post("/need")
def propose_need(body: NeedBody, settings: SettingsDep, cortex: CortexDep) -> dict[str, Any]:
    actor = _require_steward_identity(settings)
    decision = compliance_gate(client=cortex, **_about("ontology.propose", actor, body.space_id))
    enforce(decision)
    need = {"kind": body.kind, "words": body.words, "from": body.from_object, "to": body.to_object}
    try:
        return wiring.onto_review_need(
            body.space_id, need, actor=actor, tenant_id=bound_tenant_id(settings.dms_tenant_id)
        )
    except ValueError as exc:
        raise _refused(exc) from exc


@review_router.post("/measure")
def write_measure(body: MeasureBody, settings: SettingsDep, cortex: CortexDep) -> dict[str, Any]:
    actor = _require_steward_identity(settings)
    decision = compliance_gate(client=cortex, **_about("ontology.propose", actor, body.space_id))
    enforce(decision)
    try:
        return wiring.onto_review_measure(
            body.space_id,
            body.model_dump(exclude={"space_id"}),
            actor=actor,
            tenant_id=bound_tenant_id(settings.dms_tenant_id),
        )
    except ValueError as exc:
        raise _refused(exc) from exc


@review_router.post("/items/{item_id}")
def decide(
    item_id: str, body: DecisionBody, settings: SettingsDep, cortex: CortexDep
) -> dict[str, Any]:
    actor = _require_steward_identity(settings)
    decision = compliance_gate(
        client=cortex, **_about(f"ontology.{body.decision}", actor, body.space_id)
    )
    enforce(decision)
    try:
        row, payload = wiring.onto_review_decide(
            body.space_id, item_id, body.decision, body.changes
        )
    except ValueError as exc:
        raise _refused(exc) from exc
    return _record(cortex, actor, body.space_id, row, payload, f"ontology.{body.decision}")


def _record(
    cortex: Any,
    actor: str,
    space: str,
    row: dict[str, Any],
    payload: dict[str, Any] | None,
    event: str,
) -> dict[str, Any]:
    """The ledger entry, then the write. A write that fails voids its entry."""
    if payload is not None and approval_would_be_lost():
        raise HTTPException(
            status_code=409,
            detail={"code": "approval_not_saved", "message": APPROVAL_NOT_SAVED},
        )
    told = {
        "schema": "dms.onto_item/1",
        "item_id": row["id"],
        "kind": row["kind"],
        "space_id": space,
        "before": engine.digest(row["payload"]),
        "after": engine.digest(row["payload"] if payload is None else payload),
    }
    entry = _append(cortex, actor, event, told)
    store = ontology_data_store()
    try:
        done = (
            store.revoke(row["id"], actor=actor)
            if payload is None
            else store.approve(row["id"], actor=actor, payload=payload)
        )
        if done is None:
            raise KeyError(row["id"])
    except Exception as exc:
        _append(cortex, actor, f"{event}.void", {"entry_id": entry, "item_id": row["id"]})
        raise HTTPException(status_code=503, detail={"code": "write_failed"}) from exc
    return {"item_id": row["id"], "status": done.status, "entry_id": entry}


# ---------------------------------------------------------------- things
@things_router.get("/runs")
def list_runs(space_id: str, settings: SettingsDep, cortex: CortexDep) -> dict[str, Any]:
    actor = _require_steward_identity(settings)
    decision = compliance_gate(client=cortex, **_about("onto_action.list", actor, space_id))
    enforce(decision, mutation=False)
    space = wiring.onto_space_id(space_id)
    return {"runs": [vars(r) for r in engine.things_store().runs(space)]}


@things_router.get("")
def list_things(
    space_id: str, type: str, settings: SettingsDep, cortex: CortexDep, find: str = ""
) -> dict[str, Any]:
    actor = _require_steward_identity(settings)
    decision = compliance_gate(client=cortex, **_about("onto_action.list", actor, space_id))
    enforce(decision, mutation=False)
    try:
        return wiring.onto_things(space_id, type, find)
    except ValueError as exc:
        raise _refused(exc) from exc


@things_router.post("/types")
def add_type(body: OwnTypeBody, settings: SettingsDep, cortex: CortexDep) -> dict[str, Any]:
    actor = _require_steward_identity(settings)
    decision = compliance_gate(client=cortex, **_about("ontology.propose", actor, body.space_id))
    enforce(decision)
    try:
        return wiring.onto_own_type(
            body.space_id,
            body.title,
            body.key,
            actor=actor,
            tenant_id=bound_tenant_id(settings.dms_tenant_id),
        )
    except ValueError as exc:
        raise _refused(exc) from exc


@things_router.post("/types/{item_id}")
def declare(
    item_id: str, body: DeclareBody, settings: SettingsDep, cortex: CortexDep
) -> dict[str, Any]:
    """The steward's properties and rules for one confirmed thing, checked as declared."""
    actor = _require_steward_identity(settings)
    decision = compliance_gate(client=cortex, **_about("ontology.declare", actor, body.space_id))
    enforce(decision)
    try:
        row, payload = wiring.onto_declare(body.space_id, item_id, body.own_properties, body.rules)
    except ValueError as exc:
        raise _refused(exc) from exc
    return _record(cortex, actor, body.space_id, row, payload, "ontology.declare")


@things_router.post("/runs")
def propose_run(body: RunBody, settings: SettingsDep, cortex: CortexDep) -> dict[str, Any]:
    actor = _require_steward_identity(settings)
    decision = compliance_gate(client=cortex, **_about("onto_action.propose", actor, body.space_id))
    enforce(decision)
    request = {
        k: v for k, v in (("steps", body.steps), ("function", body.function)) if v is not None
    }
    try:
        return vars(wiring.onto_run_propose(body.space_id, request, actor=actor))
    except engine.ActionRefused as exc:
        raise _refused(exc) from exc


@things_router.post("/runs/{run_id}/apply")
def apply_run(
    run_id: str, body: ApplyBody, settings: SettingsDep, cortex: CortexDep
) -> dict[str, Any]:
    actor = _require_steward_identity(settings)
    decision = compliance_gate(client=cortex, **_about("onto_action.apply", actor, body.space_id))
    enforce(decision)
    ref = _require_approval_ref(body.approval_ref)
    try:
        run = wiring.onto_run_apply(
            body.space_id,
            run_id,
            actor=actor,
            approval_ref=ref,
            append=lambda event, payload: _append(cortex, actor, event, payload),
        )
    except engine.ActionRefused as exc:
        raise _refused(exc) from exc
    return vars(run)


@things_router.post("/runs/{run_id}/decline")
def decline_run(
    run_id: str, body: _Body, settings: SettingsDep, cortex: CortexDep
) -> dict[str, Any]:
    actor = _require_steward_identity(settings)
    decision = compliance_gate(client=cortex, **_about("onto_action.decline", actor, body.space_id))
    enforce(decision)
    space = wiring.onto_space_id(body.space_id)
    try:
        return vars(engine.decline(run_id, engine.things_store(), space=space, actor=actor))
    except engine.ActionRefused as exc:
        raise _refused(exc) from exc


@things_router.post("/runs/{run_id}/undo")
def undo_run(run_id: str, body: _Body, settings: SettingsDep, cortex: CortexDep) -> dict[str, Any]:
    actor = _require_steward_identity(settings)
    decision = compliance_gate(client=cortex, **_about("onto_action.undo", actor, body.space_id))
    enforce(decision)
    space = wiring.onto_space_id(body.space_id)
    try:
        return vars(engine.undo(run_id, engine.things_store(), space=space, actor=actor))
    except engine.ActionRefused as exc:
        raise _refused(exc) from exc
