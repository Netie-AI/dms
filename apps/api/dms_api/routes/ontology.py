"""Ontology the product renders, read from the Space's own store.

DMS does not proxy Cortex ``/dms/ontology`` (that route is gone). Object types,
links, and approved measures come from ``space_ontology`` plus the approved
onto_data items for the Space named by ``space_id``. A missing Space id, an
empty store, or an unreadable store is ``ok: false`` with a named ``reason``.
The response never substitutes another Space or the pack spine.

``pack`` stays on the signature so older clients and the MCP metrics tool keep
calling the same function. It does not select a Cortex pack or a default Space.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

from cortex_client import compliance_gate
from dms_core.control_plane.onto_data import (
    APPROVAL_NOT_SAVED,
    _public_item,
    approval_would_be_lost,
    ontology_data_store,
    tag_payload,
)
from dms_core.request_owner import person_bound
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from dms_api.auth_sso import bound_tenant_id
from dms_api.deps import AskAuditDep, AskServiceDep, CortexDep, SettingsDep
from dms_api.gatekeeping import enforce
from dms_api.space_access import require_one_space_reach, steward_actor
from dms_api.wiring import read_live_ontology

router = APIRouter(prefix="/v1/ontology", tags=["ontology"])

#: Allowlist, not a wildcard. An unknown section is 404.
SECTIONS = frozenset({"", "objects", "links", "actions", "functions", "metrics", "graph"})


def _read(section: str, *, space_id: str | None, pack: str | None) -> dict[str, Any]:
    _ = pack
    return read_live_ontology(section, space_id=space_id)


@router.get("")
def ontology_summary(
    settings: SettingsDep,
    pack: str | None = None,
    space_id: str | None = None,
) -> dict[str, Any]:
    _ = settings
    return _read("summary", space_id=space_id, pack=pack)


@router.get("/graph")
def ontology_graph(
    settings: SettingsDep,
    pack: str | None = None,
    space_id: str | None = None,
) -> dict[str, Any]:
    _ = settings
    return _read("graph", space_id=space_id, pack=pack)


def _require_steward(settings: SettingsDep) -> None:
    store = ontology_data_store()
    if not store.holds_steward_grant(
        role=settings.dms_actor_role, actor_id=settings.dms_actor_user_id
    ):
        raise HTTPException(status_code=403, detail="steward_grant_required")


def _require_durable_approval() -> None:
    """Never answer 200 to an approval the next restart forgets."""
    if approval_would_be_lost():
        raise HTTPException(
            status_code=409,
            detail={"code": "approval_not_saved", "message": APPROVAL_NOT_SAVED},
        )


@router.post("/data/compile")
def compile_ontology_data(
    settings: SettingsDep,
    cortex: CortexDep,
    space_id: str | None = None,
    tenant_wide: bool = False,
) -> dict[str, Any]:
    """Store a ``compile_source`` proposal as proposed items. Never served.

    ``tenant_wide`` marks a version with no Space as shared. It is ignored
    when ``space_id`` is set. The read flag still defaults off.
    """
    _require_steward(settings)
    decision = compliance_gate(
        action="ontology.compile",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "ontology.compile", "space_id": space_id or ""},
        client=cortex,
    )
    enforce(decision)
    from dms_api.wiring import compile_ontology_proposal

    return compile_ontology_proposal(
        actor=settings.dms_actor_user_id,
        tenant_id=bound_tenant_id(settings.dms_tenant_id),
        space_id=space_id,
        tenant_wide=tenant_wide,
    )


@router.post("/data/propose")
def propose_ontology_data(
    settings: SettingsDep,
    cortex: CortexDep,
    space_id: str,
) -> dict[str, Any]:
    """ONTO-PROPOSE-02 (dms#282): the model drafts this Space's ontology.

    ``DMS_ONTO_PROPOSE_AI`` off is 404 and nothing runs. On, every drafted
    item is checked against the data and stored ``proposed``; none is served
    until a steward approves it.
    """
    if os.environ.get("DMS_ONTO_PROPOSE_AI", "").strip() != "1":
        raise HTTPException(status_code=404, detail="onto_propose_off")
    space = (space_id or "").strip()
    if not space:
        raise HTTPException(status_code=400, detail="space_id_required")
    _require_steward(settings)
    decision = compliance_gate(
        action="ontology.propose",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "ontology.propose", "space_id": space},
        client=cortex,
    )
    enforce(decision)
    from dms_api.wiring import propose_ontology_ai

    return propose_ontology_ai(
        actor=settings.dms_actor_user_id,
        tenant_id=bound_tenant_id(settings.dms_tenant_id),
        space_id=space,
    )


@router.post("/data/versions/{version_id}/approve")
def approve_ontology_version(
    version_id: str,
    settings: SettingsDep,
    cortex: CortexDep,
) -> dict[str, Any]:
    """ONTO-CONFIRM-01 (dms#283): confirm every still-proposed item of a version.

    ``DMS_ONTO_CONFIRM`` off is 404. A rejected (revoked) item stays revoked.
    All items share one ``approval_ref``.
    """
    if os.environ.get("DMS_ONTO_CONFIRM", "").strip() != "1":
        raise HTTPException(status_code=404, detail="onto_confirm_off")
    actor = steward_actor(settings)
    require_one_space_reach()
    decision = compliance_gate(
        action="ontology.approve_version",
        actor=actor,
        metadata={"task_id": "ontology.approve_version", "version_id": version_id},
        client=cortex,
    )
    enforce(decision)
    _require_durable_approval()
    try:
        count = ontology_data_store().approve_version(version_id, actor)
    except KeyError:
        raise HTTPException(status_code=404, detail="ontology_version_not_found") from None
    return {"version_id": version_id, "approved": count}


@router.get("/advice")
def ontology_advice(
    settings: SettingsDep,
    cortex: CortexDep,
    audit: AskAuditDep,
    space_id: str,
) -> dict[str, Any]:
    """FDE-ADVISOR-01 (dms#651): up to three next steps, each citing measured facts.

    ``DMS_FDE_ADVISOR`` off is 404. ``DMS_ONTO_SPACE_SCOPE`` off is 409, so no
    other Space's items are counted. Steward only. Read-only: nothing is applied.
    """
    if os.environ.get("DMS_FDE_ADVISOR", "").strip() != "1":
        raise HTTPException(status_code=404, detail="fde_advisor_off")
    from dms_core.control_plane.onto_data import onto_space_scope_enabled

    # Off, the store ignores space_id and the facts would count other Spaces.
    if not onto_space_scope_enabled():
        raise HTTPException(status_code=409, detail="onto_space_scope_required")
    space = (space_id or "").strip()
    if not space:
        raise HTTPException(status_code=400, detail="space_id_required")
    _require_steward(settings)
    decision = compliance_gate(
        action="ontology.advice",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "ontology.advice", "space_id": space},
        client=cortex,
    )
    enforce(decision, mutation=False)
    from dms_api.wiring import fde_advice

    return fde_advice(space_id=space, audit_store=audit)


@router.get("/data/jobs")
def ontology_draft_job(
    settings: SettingsDep,
    cortex: CortexDep,
    space_id: str | None = None,
    job_id: str | None = None,
) -> dict[str, Any]:
    """ONTO-AUTODRAFT-01: the draft job a landing queued, by Space or by id.

    ``DMS_AUTO_ONTO`` and ``DMS_SEMANTIC_DRAFT`` both off is 404. Steward
    only. Read-only. ``status`` is ``queued``, ``running``, ``proposed``,
    ``refused`` or ``failed`` (with a named ``reason``); ``served`` is always
    false. The drafted items are read with ``/data/diff``.
    """
    auto_on = os.environ.get("DMS_AUTO_ONTO", "").strip() == "1"
    semantic_on = os.environ.get("DMS_SEMANTIC_DRAFT") == "1"
    if not auto_on and not semantic_on:
        raise HTTPException(status_code=404, detail="auto_onto_off")
    space = (space_id or "").strip()
    jid = (job_id or "").strip()
    if not space and not jid:
        raise HTTPException(status_code=400, detail="space_id_or_job_id_required")
    _require_steward(settings)
    decision = compliance_gate(
        action="ontology.draft_job",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "ontology.draft_job", "space_id": space},
        client=cortex,
    )
    enforce(decision, mutation=False)
    from dms_api.wiring import auto_onto_status

    found = auto_onto_status(space_id=space or None, job_id=jid or None)
    if found is None:
        raise HTTPException(status_code=404, detail="no_draft_job")
    return found


@router.get("/data/diff")
def diff_ontology_data(
    settings: SettingsDep,
    cortex: CortexDep,
    version_id: str | None = None,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Proposed items in one version against approved items.

    ``DMS_ONTO_SPACE_SCOPE`` off ignores ``space_id``. On, the diff is that
    Space plus steward-marked tenant-wide rows.
    """
    _require_steward(settings)
    from dms_core.control_plane.onto_data import onto_space_scope_enabled

    metadata: dict[str, Any] = {"task_id": "ontology.diff"}
    if onto_space_scope_enabled():
        metadata["space_id"] = space_id or ""
    decision = compliance_gate(
        action="ontology.diff",
        actor=settings.dms_actor_user_id,
        metadata=metadata,
        client=cortex,
    )
    enforce(decision, mutation=False)
    return ontology_data_store().diff(version_id, space_id=space_id)


@router.post("/data/items/{item_id}/approve")
def approve_ontology_item(
    item_id: str,
    settings: SettingsDep,
    cortex: CortexDep,
) -> dict[str, Any]:
    actor = steward_actor(settings)
    require_one_space_reach()
    decision = compliance_gate(
        action="ontology.approve",
        actor=actor,
        metadata={"task_id": "ontology.approve", "item_id": item_id},
        client=cortex,
    )
    enforce(decision)
    _require_durable_approval()
    row = ontology_data_store().approve(item_id, actor=actor)
    if row is None:
        raise HTTPException(status_code=404, detail="ontology_item_not_found")
    return _public_item(row)


@router.post("/data/items/{item_id}/revoke")
def revoke_ontology_item(
    item_id: str,
    settings: SettingsDep,
    cortex: CortexDep,
) -> dict[str, Any]:
    actor = steward_actor(settings)
    require_one_space_reach()
    decision = compliance_gate(
        action="ontology.revoke",
        actor=actor,
        metadata={"task_id": "ontology.revoke", "item_id": item_id},
        client=cortex,
    )
    enforce(decision)
    row = ontology_data_store().revoke(item_id, actor=actor)
    if row is None:
        raise HTTPException(status_code=404, detail="ontology_item_not_found")
    return _public_item(row)


class NonPersonalTagBody(BaseModel):
    space_id: str = Field(min_length=1, max_length=200)
    table: str = Field(min_length=1, max_length=200)
    column: str = Field(min_length=1, max_length=200)
    #: 124c TAG-PREVIEW: the digest the preview returned. Required: no path around it.
    digest: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")
    #: The steward's evidence. Defaults: the steward, and the column itself.
    source: str | None = Field(default=None, max_length=200)
    field: str | None = Field(default=None, max_length=200)


def _tag_names(settings: Any, space_id: str, table: str, column: str) -> dict[str, str]:
    """Flag, steward and names, before the gate. Gate metadata carries names only."""
    if os.environ.get("DMS_ONTO_REVIEW_UI", "").strip() != "1":
        raise HTTPException(status_code=404, detail="onto_review_off")
    _require_steward(settings)
    space, table, column = space_id.strip(), table.strip(), column.strip()
    if not (space and table and column):
        raise HTTPException(status_code=400, detail="space_table_column_required")
    return {"space_id": space, "column": f"{table}.{column}"}


def _checked_tag(svc: Any, space_id: str, table: str, column: str) -> Any:
    """The tag-time PII check on every listing lake, run after the route's gate.

    A refusal is 409 naming the column and the kind, never a value. Returns the
    clear check, which holds the samples (``TagCheck.samples``). No sampled value is
    logged or written to the ledger.
    """
    table, column = table.strip(), column.strip()
    if person_bound() and not _granted_here(svc, space_id.strip(), table):
        # SPACE-ACCESS-01: the check reads the lake by table name and shows values, so
        # a table of another Space answers like one that cannot be read.
        svc = SimpleNamespace(non_personal_tag_check=lambda *_: None)
    checker = getattr(svc, "non_personal_tag_check", None)
    if not callable(checker):
        raise HTTPException(status_code=503, detail="tag_check_unavailable")
    from dms_api.wiring import tag_refusal_text

    try:
        check = checker(table, column)
    except Exception:  # noqa: BLE001 - an unchecked tag is refused
        check = None
    if check is None or not getattr(check, "ok", False):
        code = getattr(check, "code", "unreadable")
        kind = getattr(check, "kind", None) if code == "personal" else None
        raise HTTPException(
            status_code=409,
            detail={
                "code": "tag_refused_personal" if code == "personal" else "tag_unchecked",
                "column": f"{table}.{column}",
                "kind": kind,
                "message": tag_refusal_text(table, column, check),
            },
        )
    return check


def _granted_here(svc: Any, space_id: str, table: str) -> bool:
    """Is ``table`` one of this Space's, by full name or by bare name?"""
    wanted = table.casefold()
    for name in svc.grantable_tables(space_id=space_id):
        held = str(name).casefold()
        if wanted in (held, held.rsplit(".", 1)[-1]):
            return True
    return False


@router.get("/data/tags/non-personal/preview")
def preview_non_personal_tag(
    space_id: str,
    table: str,
    column: str,
    settings: SettingsDep,
    cortex: CortexDep,
    svc: AskServiceDep,
) -> dict[str, Any]:
    """124c TAG-PREVIEW: what a ``non_personal`` tag would release, before it is written.

    The same check as the tag POST runs first; a refusal carries the kind only. Clear:
    every value each listing door would print for the column, per lake, plus the digest
    the POST must carry. The values go to the steward's screen only.
    """
    named = _tag_names(settings, space_id, table, column)
    decision = compliance_gate(
        action="ontology.tag_non_personal.preview",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "ontology.tag_non_personal.preview", **named},
        client=cortex,
    )
    enforce(decision, mutation=False)
    check = _checked_tag(svc, space_id, table, column)
    from dms_api.wiring import tag_sample_digest

    samples = [list(s) for s in check.samples]
    shown = sorted({v for s in samples for v in s})
    return {
        "column": f"{table.strip()}.{column.strip()}",
        "values": shown,
        "samples": samples,
        "digest": tag_sample_digest(check),
    }


@router.post("/data/tags/non-personal")
def tag_non_personal(
    body: NonPersonalTagBody,
    settings: SettingsDep,
    cortex: CortexDep,
    svc: AskServiceDep,
) -> dict[str, Any]:
    """ONTO-CONFIRM-UX-01: a steward marks one column as not personal.

    The tag lets the F-TBD-124 refusal list that column's stored values. Amendment
    2026-12-03g/i: first the column's sample (the 40 values each listing door reads,
    on every lake a door lists from) goes through ``column_classed_personal``. True
    refuses with 409, naming the column and the kind found, never a value, and nothing
    is stored. An unreadable column is refused too. 124c: the body carries the digest
    of the preview the steward saw; a sample that changed since is 409
    ``tag_sample_changed`` and nothing is stored. ``DMS_ONTO_REVIEW_UI`` off is 404.
    """
    named = _tag_names(settings, body.space_id, body.table, body.column)
    decision = compliance_gate(
        action="ontology.tag_non_personal",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "ontology.tag_non_personal", **named},
        client=cortex,
    )
    enforce(decision, mutation=True)
    check = _checked_tag(svc, body.space_id, body.table, body.column)
    table, column = body.table.strip(), body.column.strip()
    from dms_api.wiring import tag_sample_digest

    if tag_sample_digest(check) != body.digest:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "tag_sample_changed",
                "column": f"{table}.{column}",
                "message": (
                    f"The stored values of {table}.{column} changed since you looked. "
                    "Look at them again before marking the column."
                ),
            },
        )
    try:
        payload = tag_payload(
            table,
            column,
            source=(body.source or "").strip() or "steward",
            field=(body.field or "").strip() or column,
        )
    except ValueError:
        raise HTTPException(status_code=400, detail="space_table_column_required") from None
    row = ontology_data_store().store_tag(
        payload,
        actor=settings.dms_actor_user_id,
        space_id=body.space_id.strip(),
        tenant_id=bound_tenant_id(settings.dms_tenant_id),
    )
    return _public_item(row)


@router.get("/{section}")
def ontology_section(
    section: str,
    settings: SettingsDep,
    pack: str | None = None,
    space_id: str | None = None,
) -> dict[str, Any]:
    _ = settings
    if section not in SECTIONS or section == "":
        raise HTTPException(status_code=404, detail=f"unknown ontology section: {section}")
    return _read(section, space_id=space_id, pack=pack)
