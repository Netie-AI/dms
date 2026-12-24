"""SPACE-ACCESS-01 (dms#268, dms#287): which Spaces a signed-in person may reach.

``DMS_SSO=1`` proves who a person is. This says what they may touch: only the
Spaces they are a member of (``dms.space_members``, by sign-in email).

One dependency, ``require_space_access``, runs before every route of the app, and
``RULES`` holds one rule per endpoint. An endpoint with no rule is closed to
people, so a new route starts closed instead of open.
``tests/test_space_access_routes_01.py`` walks the route table and fails until
the new route has a rule.

Three things it does not decide:

- ``DMS_SSO`` off: nothing here runs, and the app is as it was.
- The OpenVault service bearer is the deployment, not a person. It keeps every
  route it had.
- What a role may change stays with ``auth_sso.role_allows``.

"Not a member" and "no such Space" get the same status and the same body, taken
from the route's own not-found answer.

The executor asks again (``request_owner.may_use_space``) before it grants a
table, so a route that got its rule wrong still reads nothing.
"""

from __future__ import annotations

import hashlib
import logging
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from typing import Any, Literal

from dms_core.request_owner import owner_key
from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from dms_api import auth_sso

logger = logging.getLogger(__name__)

Kind = Literal["open", "space", "maybe", "listed", "found", "envelope", "closed"]


@dataclass(frozen=True)
class Rule:
    """What one endpoint needs from a signed-in person.

    - ``open``: no Space data. ``why`` says what it answers instead.
    - ``space``: the request names a Space, and the person is a member of it.
    - ``maybe``: as ``space``, but the route answers "pick a Space" without one.
    - ``listed``: the route lists Spaces itself and drops the others.
    - ``found``: ``find`` turns the id in the request into its Space first.
    - ``envelope``: the posted answer names its Space.
    - ``closed``: people are refused. ``why`` is the known gap.
    """

    kind: Kind
    why: str = ""
    find: Callable[[Request, dict[str, Any]], str | None] | None = None
    missing: Any = None


# --- ids that lead to a Space ----------------------------------------------------

#: Ids an answer handed out: hash of the id to (Space, person). In process: after a
#: restart nobody holds a session either, and an unknown id is refused.
_ISSUED: OrderedDict[str, tuple[str, str]] = OrderedDict()
_ISSUED_CAP = 50_000
_ISSUED_LOCK = Lock()


def _key(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _person() -> auth_sso.Principal | None:
    found = auth_sso.current_principal() if auth_sso.enabled() else None
    return found if found is not None and found.kind == "user" else None


def _ids_in(body: Any) -> list[str]:
    """Every id in an answer that opens rows later."""
    if not isinstance(body, dict):
        return []
    result = body.get("result")
    figures = body.get("figure_drill")
    found = [
        body.get("drillthrough_token"),
        body.get("permalink_token"),
        result.get("id") if isinstance(result, dict) else None,
        *(f.get("token") for f in (figures if isinstance(figures, list) else [])
          if isinstance(f, dict)),
    ]
    return [i for i in found if isinstance(i, str) and i]


def note_issued(body: Any, space_id: str | None) -> None:
    """Remember which Space, and which person, the ids in this answer belong to."""
    person = _person()
    owner = owner_key(person.tenant_id, person.user_id) if person is not None else None
    if owner is None or not space_id:
        return
    with _ISSUED_LOCK:
        for value in _ids_in(body):
            _ISSUED[_key(value)] = (space_id, owner)
            _ISSUED.move_to_end(_key(value))
        while len(_ISSUED) > _ISSUED_CAP:
            _ISSUED.popitem(last=False)


def _issued_space(value: Any) -> str | None:
    person = _person()
    if person is None or not isinstance(value, str):
        return None
    with _ISSUED_LOCK:
        held = _ISSUED.get(_key(value))
    if held is None or held[1] != owner_key(person.tenant_id, person.user_id):
        return None
    return held[0]


def _by_token(_request: Request, body: dict[str, Any]) -> str | None:
    return _issued_space(body.get("token"))


def _by_result(request: Request, _body: dict[str, Any]) -> str | None:
    return _issued_space(request.path_params.get("result_id"))


def _card(name: str, field: str) -> Callable[[Request, dict[str, Any]], str | None]:
    """A stored card. The store already hides another person's card."""

    def find(request: Request, body: dict[str, Any]) -> str | None:
        from dms_api.deps import get_ask_service

        peek = getattr(get_ask_service(request), name, None)
        held = peek(str(body.get(field) or "")) if callable(peek) else None
        if not isinstance(held, dict):
            return None
        # A card with no Space is only opened by the person it was made for, and
        # the executor grants them no table outside a Space.
        return str(held.get("space_id") or "") or NO_SPACE

    return find


def _by_grant_card(_request: Request, body: dict[str, Any]) -> str | None:
    from dms_api.wiring import grant_askback_space

    return grant_askback_space(str(body.get("token") or ""))


def _by_proposal(request: Request, body: dict[str, Any]) -> str | None:
    """The Space of a proposal, when the confirm token is that same proposal's."""
    from dms_core.control_plane.proposals import proposal_space

    from dms_api.settings import get_settings

    settings = get_settings()
    if not settings.database_url:
        return None
    return proposal_space(
        settings.database_url,
        tenant_id=auth_sso.bound_tenant_id(settings.dms_tenant_id),
        proposal_id=str(request.path_params.get("proposal_id") or ""),
        idempotency_token=str(body.get("idempotency_token") or ""),
    )


#: A found card that names no Space (see ``_card``).
NO_SPACE = "-"


# --- the rules -------------------------------------------------------------------

SPACE = Rule("space")
MAYBE = Rule("maybe")
LISTED = Rule("listed")
ENVELOPE = Rule("envelope")
_NOT_FOUND = "space_not_found"


def _open(why: str) -> Rule:
    return Rule("open", why)


def _closed(why: str) -> Rule:
    return Rule("closed", why)


def _found(find: Callable[[Request, dict[str, Any]], str | None], missing: Any) -> Rule:
    return Rule("found", find=find, missing=missing)


_STATUS = _open("says whether a feature is on")
_LOGIN = _open("sign-in itself")
_GOV = _open("the route asks for the manager role itself, per company; no table rows")
_SHELF = _open("the company's skill shelf: a steward's change, no Space data")
_CATALOG = _open("the shared skill catalog, no Space data")

_COMPANY = _closed("works on the whole company's lake, not on one Space")
_CONNECT = _closed("the service bearer's own connect routes")
_PATH = _closed("takes a server file path or a pack id with no Space on record")
_ENGINE = _closed("the engine answers from its own catalog and takes no DMS membership")
_NO_SPACE_ON_ID = _closed("the id carries no Space yet")
_CREATE = _closed("Create drafts, apps and documents are not tied to a member yet")
_SIGN = _closed("signed documents are not tied to a Space")
_UNSCOPED = _closed("reads or changes every Space's records at once")

#: ``module.function`` of each endpoint. The path is not the key: one endpoint can
#: be mounted twice, and a nested router does not see its own prefix.
RULES: dict[str, Rule] = {
    # no Space data
    "health.health": _STATUS,
    "features.read_features": _STATUS,
    "ping.skeleton_ping": _STATUS,
    "auth_sso.auth_login": _LOGIN,
    "auth_sso.auth_logout": _LOGIN,
    "auth_sso.auth_me": _LOGIN,
    "auth_sso.oidc_start": _LOGIN,
    "auth_sso.oidc_callback": _LOGIN,
    "freeroute.freeroute_providers": _open("names of model providers"),
    "trust.trust_summary": _open("benchmark counts, no customer data"),
    "trust.trust_run": _open("benchmark outcomes, no question and no SQL"),
    "insights.insights_law": _open("the engine's fixed rules text"),
    "audit.list_ledger_refs": _open("ledger entry ids and times"),
    "audit.verify_ledger": _open("whether the ledger is intact"),
    "studio_adjust.adjust_status": _STATUS,
    "studio_create.create_status": _STATUS,
    "studio_apps.app_status": _STATUS,
    "studio_apps.app_contract": _open("the fixed shape of an app"),
    "studio_workflows.workflows_status": _STATUS,
    "create_docs.create_docs_status": _STATUS,
    "feedback.feedback_status": _STATUS,
    "insight_proof.insight_proof_status": _STATUS,
    "sign.sign_status": _STATUS,
    "skills.skills_status": _STATUS,
    "skills.skills_catalog": _CATALOG,
    "skills.skills_catalog_preview": _CATALOG,
    "skills.skills_installed": _CATALOG,
    "skills.skills_google": _STATUS,
    "skills.skills_fetch": _SHELF,
    "skills.skills_install": _SHELF,
    "skills.skills_grant": _SHELF,
    "skills.skills_revoke": _SHELF,
    "skill_runner.skill_runner_status": _STATUS,
    "skill_runner.skill_runner_packs": _CATALOG,
    "web_insight.web_status": _STATUS,
    "web_insight.web_tool": _STATUS,
    "web_insight.web_overview": _open("searches the web for the typed question only"),
    "actions.list_action_types": _open("the fixed list of action types"),
    "studio_chat.studio_chat_plan": _open("a person gets no engine catalog from it"),
    "studio_chat.studio_chat_confirm": _open("echoes the question it was sent"),
    "gov.gov_session": _GOV,
    "gov.gov_dashboard": _GOV,
    "gov.gov_assignments": _GOV,
    "gov.gov_assign": _GOV,
    "gov.gov_upload_rule": _GOV,
    "gov.gov_audit": _GOV,
    "gov.gov_spend_csv": _GOV,
    "gov.gov_scan": _open("scans the text it was sent"),
    # Spaces and their members
    "spaces.list_spaces": LISTED,
    "spaces.create_space": _open("makes a new Space; its maker is its only member"),
    "space_members.read_members": LISTED,
    "space_members.change_member": LISTED,
    "audit.export_asks": LISTED,
    "spaces.get_space": SPACE,
    "spaces.space_sources": SPACE,
    "spaces.get_space_ontology": SPACE,
    "spaces.activate_space_ontology": SPACE,
    "spaces.derive_space_ontology": SPACE,
    "spaces.get_orphan_threshold": SPACE,
    "spaces.put_orphan_threshold": SPACE,
    "space_ops.get_space_people_map": SPACE,
    "space_ops.upsert_space_person": SPACE,
    "space_ops.upsert_space_data_source": SPACE,
    "space_ops.register_space_inplace_source": SPACE,
    "space_ops.run_space_inplace_query": SPACE,
    "space_ops.list_space_data_requests": SPACE,
    "space_ops.create_space_data_request": SPACE,
    "space_ops.update_space_data_request": SPACE,
    # ask, and what an answer leads to
    "chat.chat_ask": SPACE,
    "chat.chat_clarify_pick": _found(
        _card("clarify_pending", "clarify_id"),
        {"code": "clarify_unknown", "message": "that clarify id is unknown"},
    ),
    "chat.chat_ask_confirm": _found(
        _card("reconfirm_pending", "token"),
        {"code": "reconfirm_unknown", "message": "that confirm token is unknown"},
    ),
    "chat.chat_grant_askback": _found(_by_grant_card, "grant_askback_unknown"),
    "chat.chat_drillthrough": _found(
        _by_token,
        {"code": "drillthrough_not_found", "message": "drillthrough token unknown"},
    ),
    "chat.chat_export_xlsx": ENVELOPE,
    "chat.chat_export_bi": ENVELOPE,
    "results.get_result_page": _found(_by_result, {"code": "result_not_found"}),
    "results.download_result": _found(_by_result, {"code": "result_not_found"}),
    # tables, files and documents
    "library.list_sources": SPACE,
    "library.search_chunks": SPACE,
    "library.data_map": SPACE,
    "library.library_tree_route": SPACE,
    "library.list_wh_tables": SPACE,
    "library.preview_wh_table": SPACE,
    "library.preview_bronze": SPACE,
    "studio.ingest_file": SPACE,
    "studio.ingest_batch_files": SPACE,
    "studio.list_bronze": SPACE,
    "studio.list_chunks": SPACE,
    "studio.sql_source_ingest_route": SPACE,
    "studio.register_verified_query_route": SPACE,
    "studio.list_verified_queries_route": SPACE,
    "sources.list_sources": SPACE,
    "sources.test_source": SPACE,
    "sources.connect_source": SPACE,
    "sources.change_source": SPACE,
    "sources.disconnect_source": SPACE,
    "sources.copy_now": SPACE,
    "sources.look_again": SPACE,
    "runs.list_runs": SPACE,
    "semantic_import.*": SPACE,
    # proposals and ontology
    "amend.list_proposals": SPACE,
    "amend.propose": SPACE,
    "amend.confirm": _found(_by_proposal, "proposal_not_found"),
    "actions.list_action_proposals_route": SPACE,
    "actions.propose_action_route": SPACE,
    "actions.apply_action_route": _found(_by_proposal, {"code": "proposal_not_found"}),
    "actions.decline_action_route": _found(_by_proposal, {"code": "proposal_not_found"}),
    "actions.list_action_objects": SPACE,
    "actions.list_action_decisions": SPACE,
    "actions.get_action_decision": SPACE,
    "actions.revert_action_decision": _NO_SPACE_ON_ID,
    "onto_review.read_review": SPACE,
    "onto_review.propose": SPACE,
    "onto_review.propose_need": SPACE,
    "onto_review.write_measure": SPACE,
    "onto_review.decide": SPACE,
    "onto_review.list_runs": SPACE,
    "onto_review.list_things": SPACE,
    "onto_review.add_type": SPACE,
    "onto_review.declare": SPACE,
    "onto_review.propose_run": SPACE,
    "onto_review.apply_run": SPACE,
    "onto_review.decline_run": SPACE,
    "onto_review.undo_run": SPACE,
    "ontology.ontology_summary": MAYBE,
    "ontology.ontology_graph": MAYBE,
    "ontology.ontology_section": MAYBE,
    "ontology.compile_ontology_data": SPACE,
    "ontology.propose_ontology_data": SPACE,
    "ontology.ontology_advice": SPACE,
    "ontology.ontology_draft_job": SPACE,
    "ontology.preview_non_personal_tag": SPACE,
    "ontology.tag_non_personal": SPACE,
    "ontology.diff_ontology_data": _closed(
        "with DMS_ONTO_SPACE_SCOPE off it ignores the Space it is given"
    ),
    "ontology.approve_ontology_version": _NO_SPACE_ON_ID,
    "ontology.approve_ontology_item": _NO_SPACE_ON_ID,
    "ontology.revoke_ontology_item": _NO_SPACE_ON_ID,
    # one Space each, off by default
    "space_period.read_period": SPACE,
    "space_period.set_period": SPACE,
    "business_view.read_view": SPACE,
    "business_view.choose_template": SPACE,
    "business_view.fit_one_tile": SPACE,
    "business_view.make_insights": SPACE,
    "business_view.follow_point": SPACE,
    "business_view.stop_following": SPACE,
    "context_lens.read_context_map": SPACE,
    "context_lens.ask_without_context": SPACE,
    "profile.space_profile": SPACE,
    "query_jobs.submit_job": SPACE,
    "query_jobs.read_job": SPACE,
    "query_jobs.cancel_job": SPACE,
    "query_jobs.job_rows": SPACE,
    "query_jobs.job_events": SPACE,
    "ml_studio.start_run": SPACE,
    "ml_studio.read_run": SPACE,
    "forecast.run": SPACE,
    "space_bench.list_benchmarks": SPACE,
    "space_bench.create_benchmark": SPACE,
    "space_bench.update_benchmark": SPACE,
    "space_bench.delete_benchmark": SPACE,
    "space_bench.from_examples": SPACE,
    "space_bench.start_run": SPACE,
    "space_bench.get_run": SPACE,
    "space_bench.cancel_run": SPACE,
    "space_bench.review_result": SPACE,
    "studio_adjust.adjust_run": SPACE,
    "studio_adjust.adjust_save": SPACE,
    "studio_knowledge.list_knowledge": SPACE,
    "studio_knowledge.propose_knowledge": SPACE,
    "studio_knowledge.approve_knowledge": _NO_SPACE_ON_ID,
    "studio_knowledge.revise_knowledge": _NO_SPACE_ON_ID,
    "insight_proof.insight_proof_run": SPACE,
    "insight_proof.insight_proof_pins": SPACE,
    "insight_proof.insight_proof_pin_preview": SPACE,
    "insight_proof.insight_proof_pin_confirm": _NO_SPACE_ON_ID,
    "insight_proof.insight_proof_pin_replay": _NO_SPACE_ON_ID,
    "insight_proof.insight_proof_pin_revoke": _NO_SPACE_ON_ID,
    "feedback.post_thumb": SPACE,
    "feedback.post_fix": SPACE,
    "feedback.post_review": SPACE,
    "feedback.post_report": SPACE,
    "feedback.post_approve": _NO_SPACE_ON_ID,
    "feedback.list_feedback_audit": _UNSCOPED,
    "feedback.list_feedback_reviews": _UNSCOPED,
    "webhooks.register_webhook": SPACE,
    "webhooks.list_webhooks": SPACE,
    "webhooks.fetch_proof": SPACE,
    "skills.skills_context": SPACE,
    "skills.skills_documents": SPACE,
    "skills.skills_upload": SPACE,
    "skills.skills_google_insights": SPACE,
    "skill_runner.skill_runner_runs": SPACE,
    "skill_runner.skill_runner_run": SPACE,
    # known gaps: people are refused, the service bearer is not
    "studio_chat.studio_ask_events": _NO_SPACE_ON_ID,
    "studio.xlsx_orch_crosscheck_route": _PATH,
    "studio.xlsx_orch_extract_route": _PATH,
    "studio.xlsx_orch_golden_route": _PATH,
    "library.reveal_path_route": _PATH,
    "pipelines.run_pipeline": _COMPANY,
    "pipelines.get_pipeline_receipts": _COMPANY,
    "pipelines.infer_contract": _COMPANY,
    "pipelines.sign_gold": _COMPANY,
    "insights.insights_ask": _ENGINE,
    "insights.insights_ontology": _ENGINE,
    "insights.insights_keys": _ENGINE,
    "insights.insights_identity": _ENGINE,
    "admin.admin_overview": _UNSCOPED,
    "connect.connect_source": _CONNECT,
    "connect.grant_source": _CONNECT,
    "connect.revoke_source": _CONNECT,
    "connect.list_connect_audit": _CONNECT,
    "connect.list_sources": _CONNECT,
    "connect.test_source": _CONNECT,
    "connect.source_schema": _CONNECT,
    "connect.query_source": _CONNECT,
    "connect.cancel_query": _CONNECT,
    "studio_sql_bind.grant_bound_sql_source": _NO_SPACE_ON_ID,
    "catalog.list_catalog": _UNSCOPED,
    "catalog.list_clusters": _UNSCOPED,
    "catalog.propose_clusters": _UNSCOPED,
    "catalog.confirm_cluster": _UNSCOPED,
    "catalog.reject_cluster": _UNSCOPED,
    "learned_memory.confirm_answer": _NO_SPACE_ON_ID,
    "learned_memory.fix_answer": _NO_SPACE_ON_ID,
    "mcp.mcp_tools": _UNSCOPED,
    "mcp.mcp_call": _UNSCOPED,
    "skills.skills_audit": _UNSCOPED,
    "skills.skills_document_grant": _NO_SPACE_ON_ID,
}

#: Whole modules whose every endpoint is the same known gap.
CLOSED_MODULES: dict[str, Rule] = {
    "ready": _closed("company set-up, done by the operator with the service bearer"),
    "sign": _SIGN,
    "studio_apps": _CREATE,
    "studio_create": _CREATE,
    "studio_workflows": _CREATE,
    "create_docs": _CREATE,
    "onto_readiness": _closed("works on a posted snapshot with no Space check"),
    "ml_insights": _closed("works on posted rows with no Space check"),
}

#: Mounted apps that are not FastAPI endpoints. The dependency never sees them, so
#: the login middleware refuses people here.
CLOSED_MOUNTS = ("/mcp",)


def endpoint_name(endpoint: Any) -> str:
    return f"{endpoint.__module__.rsplit('.', 1)[-1]}.{endpoint.__name__}"


def rule_for(endpoint: Any) -> Rule | None:
    """The stated rule. None means nobody decided, and people are refused."""
    name = endpoint_name(endpoint)
    module = name.split(".", 1)[0]
    return RULES.get(name) or RULES.get(f"{module}.*") or CLOSED_MODULES.get(module)


# --- the check -------------------------------------------------------------------


def space_check(app: Any, principal: auth_sso.Principal) -> Callable[[str], bool]:
    """Membership for one request: one store read per Space, kept until it ends."""
    seen: dict[str, bool] = {}

    def check(space_id: str) -> bool:
        if space_id not in seen:
            seen[space_id] = bool(
                principal.email and app.state.space_store.is_member(space_id, principal.email)
            )
        return seen[space_id]

    return check


def note_answer(request: Request, body: Any) -> None:
    """``note_issued`` for the Space this request was let in for."""
    space = getattr(request.state, "space_id", None)
    if space is None and isinstance(body, dict):
        space = body.get("space_id")
    note_issued(body, space if isinstance(space, str) else None)


def person_role() -> str | None:
    """The signed-in person's role, or None when no person is signed in."""
    person = _person()
    return person.role if person is not None else None


def _refuse(detail: Any = _NOT_FOUND, status: int = 404) -> HTTPException:
    return HTTPException(status_code=status, detail=detail)


async def _body(request: Request) -> dict[str, Any]:
    """The posted fields, read the way the route will read them (both are cached)."""
    kind = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if kind in {"multipart/form-data", "application/x-www-form-urlencoded"}:
        form = await request.form()
        named = [v for v in form.getlist("space_id") if isinstance(v, str)]
        return {"space_id": named} if named else {}
    try:
        got = await request.json()
    except Exception:  # noqa: BLE001 - the route answers 422 for a body it cannot read
        return {}
    return got if isinstance(got, dict) else {}


def space_field(dependant: Any) -> str | None:
    """Where an endpoint takes its Space from: ``path``, ``query`` or ``body``."""
    for place in ("path", "query"):
        if any(p.alias == "space_id" for p in getattr(dependant, f"{place}_params")):
            return place
    for param in dependant.body_params:
        fields = getattr(param.field_info.annotation, "model_fields", {})
        if param.alias == "space_id" or "space_id" in fields:
            return "body"
    return None


def _named_spaces(request: Request, body: dict[str, Any]) -> dict[str, list[Any]]:
    """Every Space the request names, by where it names it."""
    posted = body.get("space_id")
    found: dict[str, list[Any]] = {
        "path": [request.path_params.get("space_id")],
        "query": request.query_params.getlist("space_id"),
        "body": posted if isinstance(posted, list) else [posted],
    }
    return {at: [s for s in named if s not in (None, "")] for at, named in found.items()}


def _member_of_all(request: Request, spaces: list[Any]) -> bool:
    check = getattr(request.state, "space_check", None)
    if check is None:
        raise _refuse({"code": "space_members_unavailable"}, 503)
    try:
        return all(isinstance(s, str) and check(s) for s in spaces)
    except Exception as exc:
        logger.error("space members unreadable: %s", type(exc).__name__)
        raise _refuse({"code": "space_members_unavailable"}, 503) from None


def _decide(request: Request, rule: Rule | None, body: dict[str, Any]) -> str | None:
    """The Space this request is about, or a refusal."""
    if rule is None or rule.kind == "closed":
        raise _refuse(
            {
                "code": "not_open_to_people",
                "message": "This is not available to signed-in people yet.",
            },
            403,
        )
    if rule.kind in {"open", "listed"}:
        return None
    named = _named_spaces(request, body)
    # Each Space it names must be theirs, also one the route would not read.
    if not _member_of_all(request, [s for at in named.values() for s in at]):
        raise _refuse(rule.missing or _NOT_FOUND)
    if rule.kind == "found" and rule.find is not None:
        space = rule.find(request, body)
        if space == NO_SPACE:
            return None
        if space is None or not _member_of_all(request, [space]):
            raise _refuse(rule.missing)
        return space
    if rule.kind == "envelope":
        envelope = body.get("envelope")
        held = envelope.get("space_id") if isinstance(envelope, dict) else None
        used = [held] if held else []
        if not _member_of_all(request, used):
            raise _refuse()
    else:
        # The one the route reads: a Space named elsewhere does not stand in for it.
        used = named.get(space_field(request.scope["route"].dependant) or "", [])
    if used:
        return str(used[0])
    if rule.kind == "maybe":
        return None
    raise _refuse(
        {"code": "space_required", "message": "Pick one of your Spaces first."}, 422
    )


async def require_space_access(request: Request) -> None:
    """Runs before every route while ``DMS_SSO`` is on. See the module docstring."""
    if not auth_sso.enabled():
        return
    principal = auth_sso.current_principal()
    if principal is None:
        if auth_sso.anonymous_allowed(request.method, request.url.path):
            return
        raise HTTPException(status_code=401, detail={"code": "auth_required"})
    if principal.kind != "user":
        return
    rule = rule_for(request.scope["endpoint"])
    body = await _body(request) if rule is not None and rule.kind != "open" else {}
    request.state.space_id = await run_in_threadpool(_decide, request, rule, body)


def clear_for_tests() -> None:
    with _ISSUED_LOCK:
        _ISSUED.clear()
