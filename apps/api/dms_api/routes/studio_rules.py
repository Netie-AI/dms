"""Company rules from Word and PDF files (DMS_COMPANY_RULES).

``DMS_COMPANY_RULES`` defaults to off. While it is not the digit 1, ``app.py``
does not mount this router, so every path here is a 404.

A steward uploads a PDF or DOCX, reviews the proposed rules (file, place,
quoted line) and approves each one. Revise proposes a new quote from the same
file; withdraw stops a rule. Anyone in the Space can open a cited file at its
place. Every change calls ``compliance_gate`` first.
"""

from __future__ import annotations

import os
from datetime import date
from typing import Any, Literal

from cortex_client import compliance_gate
from dms_core.control_plane.onto_data import ontology_data_store
from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from dms_api.deps import CortexDep, SettingsDep
from dms_api.gatekeeping import enforce
from dms_api.space_access import person_email, person_role
from dms_api.wiring import (
    approve_company_rule,
    company_rule_document_file,
    company_rule_document_passages,
    list_company_rules,
    propose_company_rules,
    revise_company_rule,
    withdraw_company_rule,
)

FLAG = "DMS_COMPANY_RULES"
#: Read one byte past the cap so a larger file is refused, not cut.
MAX_UPLOAD = 50_000_000

router = APIRouter(prefix="/v1/studio/rules", tags=["studio"])

#: One plain sentence per refusal code: what happened, what to do.
_SAY = {
    "rule_not_found": "That rule no longer exists. Reload the rules list.",
    "rule_not_proposed": "That rule is not waiting for approval. Reload the rules list.",
    "rule_from_older_file": (
        "That rule comes from an older version of the file. "
        "Approve the rule from the newest version."
    ),
    "rule_already_ended": "That rule is already withdrawn or replaced.",
    "quote_not_in_file": "That quote is not word for word in the file. Copy it from the file.",
    "quote_length": "A rule must be between 3 and 3,000 characters.",
    "resolve_unknown": "Choose which rule counts, then approve again.",
    "rule_conflict_same_rule": (
        "These are two wordings of the same rule, so only one can count. Choose one."
    ),
    "passage_not_found": "That part of the file was not found. Reload the file.",
    "document_not_found": "That file was not found in this Space. Upload it again.",
    "filename_required": "The file has no name. Choose the file again.",
    "actor_required": "Sign in as a steward to change rules.",
}


def enabled() -> bool:
    """``DMS_COMPANY_RULES=1`` exactly. Unset is off."""
    return os.environ.get(FLAG, "0").strip() == "1"


class ReviseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quote: str = Field(min_length=3, max_length=3000)
    passage: int | None = Field(default=None, ge=0)


class ApproveIn(BaseModel):
    """What the steward chose when an approved rule on the same subject says otherwise."""

    model_config = ConfigDict(extra="forbid")

    resolve: Literal["use_new", "keep_old", "keep_both"] | None = None
    #: The day the new rule counts from, in the company's time zone. None: today.
    starts: date | None = None
    #: The ids of the approved rules the steward was shown with this choice.
    shown: list[str] | None = Field(default=None, max_length=50)
    #: The ids of every approved rule the new one was compared with at that time.
    compared: list[str] | None = Field(default=None, max_length=1000)


STEWARD_ONLY = {
    "code": "steward_grant_required",
    "message": "Only a steward can change company rules. Ask a steward of this Space to do it.",
}


def _steward(settings: Any) -> str:
    """Who changes the rule: the signed-in steward, else the deployment's steward.

    With ``DMS_SSO=1`` the person signed in must hold the steward (or admin) role;
    ``space_access`` has already checked they are a member of the rule's Space.
    Their sign-in email is what "Approved by" shows. Without sign-in the
    deployment's steward grant decides, as before.
    """
    actor = "" if settings.dms_actor_user_id is None else str(settings.dms_actor_user_id).strip()
    if not ontology_data_store().holds_steward_grant(role=settings.dms_actor_role, actor_id=actor):
        raise HTTPException(status_code=403, detail=dict(STEWARD_ONLY))
    role = person_role()
    if role is None:
        return actor
    if role not in {"steward", "admin"}:
        raise HTTPException(status_code=403, detail=dict(STEWARD_ONLY))
    return person_email() or actor


def _http(exc: BaseException) -> HTTPException:
    kind = type(exc).__name__
    if kind == "RulesDisabled":
        return HTTPException(status_code=404, detail="Not Found")
    if kind == "RuleConflict":
        # Both texts, so the steward sees what each says before choosing.
        return HTTPException(status_code=409, detail=exc.detail())  # type: ignore[attr-defined]
    if kind == "RulesChanged":
        detail = {"code": exc.code, "message": exc.sentence}  # type: ignore[attr-defined]
        return HTTPException(status_code=409, detail=detail)
    if kind == "RuleCheckDown":
        detail = {"code": exc.code, "message": exc.sentence}  # type: ignore[attr-defined]
        return HTTPException(status_code=503, detail=detail)
    if kind == "RuleDocPagesWithoutText":
        return HTTPException(
            status_code=409,
            detail={
                "code": exc.code,  # type: ignore[attr-defined]
                "message": exc.sentence,  # type: ignore[attr-defined]
                "pages": exc.pages,  # type: ignore[attr-defined]
            },
        )
    sentence = getattr(exc, "sentence", None)
    code = getattr(exc, "code", None)
    if isinstance(sentence, str) and isinstance(code, str):
        return HTTPException(status_code=422, detail={"code": code, "message": sentence})
    if isinstance(exc, ValueError) and exc.args and isinstance(exc.args[0], str):
        code = exc.args[0]
        message = _SAY.get(code, "The change was refused. Reload and try again.")
        status = 404 if code.endswith("_not_found") else 400
        return HTTPException(status_code=status, detail={"code": code, "message": message})
    raise exc


def _meta(task: str, **meta: Any) -> dict[str, Any]:
    return {"task_id": task, **meta}


@router.post("/documents")
async def upload_rule_document(
    cortex: CortexDep,
    settings: SettingsDep,
    space_id: str = Query(..., min_length=1, max_length=128),
    file: UploadFile = File(...),
    replaces: str | None = Query(None, min_length=1, max_length=64),
    pages_left_out: bool = Query(False),
) -> Any:
    """Store one PDF or DOCX and propose its rules for a steward.

    ``replaces``: the earlier file in this Space this one is a newer version of.
    ``pages_left_out``: the steward confirms that PDF pages with no text are left out.
    """
    actor = _steward(settings)
    name = str(file.filename or "")
    decision = compliance_gate(
        action="studio.rules_upload",
        actor=settings.dms_actor_user_id,
        metadata=_meta("studio.rules_upload", space_id=space_id, filename=name[:200]),
        client=cortex,
    )
    enforce(decision, mutation=True)
    raw = await file.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD:
        from dms_api.wiring import company_rule_error

        exc = company_rule_error("document_too_large", name)
        return JSONResponse(
            status_code=422, content={"detail": {"code": exc.code, "message": exc.sentence}}
        )
    try:
        # Reading, the model and the store run off the event loop: one upload
        # never holds up another person's request.
        return await run_in_threadpool(
            propose_company_rules,
            space_id=space_id,
            filename=name,
            data=raw,
            actor=actor,
            replaces=replaces,
            pages_left_out=pages_left_out,
        )
    except (ValueError, RuntimeError) as exc:
        raise _http(exc) from None


@router.get("")
def list_rules(
    cortex: CortexDep,
    settings: SettingsDep,
    space_id: str = Query(..., min_length=1, max_length=128),
    include_ended: bool = Query(False),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    _steward(settings)
    decision = compliance_gate(
        action="studio.rules_list",
        actor=settings.dms_actor_user_id,
        metadata=_meta("studio.rules_list", space_id=space_id),
        client=cortex,
    )
    enforce(decision, mutation=False)
    try:
        return list_company_rules(
            space_id=space_id, include_ended=include_ended, limit=limit, offset=offset
        )
    except (ValueError, RuntimeError) as exc:
        raise _http(exc) from None


@router.post("/{rule_id}/approve")
def approve_rule(
    rule_id: str, cortex: CortexDep, settings: SettingsDep, body: ApproveIn | None = None
) -> dict[str, Any]:
    actor = _steward(settings)
    chosen = body or ApproveIn()
    decision = compliance_gate(
        action="studio.rules_approve",
        actor=settings.dms_actor_user_id,
        metadata=_meta("studio.rules_approve", rule_id=rule_id, resolve=chosen.resolve or ""),
        client=cortex,
    )
    enforce(decision, mutation=True)
    try:
        return approve_company_rule(
            rule_id=rule_id,
            actor=actor,
            resolve=chosen.resolve,
            starts=chosen.starts,
            shown=chosen.shown,
            compared=chosen.compared,
        )
    except (ValueError, RuntimeError) as exc:
        raise _http(exc) from None


@router.post("/{rule_id}/withdraw")
def withdraw_rule(rule_id: str, cortex: CortexDep, settings: SettingsDep) -> dict[str, Any]:
    actor = _steward(settings)
    decision = compliance_gate(
        action="studio.rules_withdraw",
        actor=settings.dms_actor_user_id,
        metadata=_meta("studio.rules_withdraw", rule_id=rule_id),
        client=cortex,
    )
    enforce(decision, mutation=True)
    try:
        return withdraw_company_rule(rule_id=rule_id, actor=actor)
    except (ValueError, RuntimeError) as exc:
        raise _http(exc) from None


@router.post("/{rule_id}/revise")
def revise_rule(
    rule_id: str, body: ReviseIn, cortex: CortexDep, settings: SettingsDep
) -> dict[str, Any]:
    actor = _steward(settings)
    decision = compliance_gate(
        action="studio.rules_revise",
        actor=settings.dms_actor_user_id,
        metadata=_meta("studio.rules_revise", rule_id=rule_id),
        client=cortex,
    )
    enforce(decision, mutation=True)
    try:
        return revise_company_rule(
            rule_id=rule_id, quote=body.quote, passage=body.passage, actor=actor
        )
    except (ValueError, RuntimeError) as exc:
        raise _http(exc) from None


@router.get("/documents/{doc_id}/passages")
def rule_document_passages(
    doc_id: str,
    cortex: CortexDep,
    settings: SettingsDep,
    space_id: str = Query(..., min_length=1, max_length=128),
) -> dict[str, Any]:
    """The file's text, in order, so a citation opens at its place."""
    decision = compliance_gate(
        action="studio.rules_read",
        actor=settings.dms_actor_user_id,
        metadata=_meta("studio.rules_read", space_id=space_id),
        client=cortex,
    )
    enforce(decision, mutation=False)
    try:
        return company_rule_document_passages(doc_id=doc_id, space_id=space_id)
    except (ValueError, RuntimeError) as exc:
        raise _http(exc) from None


_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


@router.get("/documents/{doc_id}/file")
def rule_document_file(
    doc_id: str,
    cortex: CortexDep,
    settings: SettingsDep,
    space_id: str = Query(..., min_length=1, max_length=128),
) -> Response:
    """The uploaded file itself. A PDF opens in the browser; a page anchor is kept."""
    decision = compliance_gate(
        action="studio.rules_read",
        actor=settings.dms_actor_user_id,
        metadata=_meta("studio.rules_read", space_id=space_id),
        client=cortex,
    )
    enforce(decision, mutation=False)
    try:
        name, kind, data = company_rule_document_file(doc_id=doc_id, space_id=space_id)
    except (ValueError, RuntimeError) as exc:
        raise _http(exc) from None
    safe = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "._- ") else "_" for ch in name)
    disposition = "inline" if kind == "pdf" else "attachment"
    return Response(
        content=data,
        media_type=_TYPES.get(kind, "application/octet-stream"),
        headers={
            "Content-Disposition": f'{disposition}; filename="{safe or "rules"}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
