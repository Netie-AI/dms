"""SPACE-ACCESS-01: every route has a stated rule, and no id goes unchecked.

This walks the real route table with every feature flag on. It fails when

- a route is mounted without ``require_space_access`` in front of it;
- a route has no rule, so nobody decided who may call it;
- a route takes an id (a Space, table, answer, source, artifact, file...) and its
  rule says "no Space data", unless it is in ``ID_BUT_PUBLIC`` with a reason;
- a rule needs a Space the route does not take;
- something is mounted that the dependency cannot see.

A new route: add its rule to ``dms_api.space_access.RULES``. Until then it is
closed to people.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from dms_api import space_access
from dms_api.space_access import rule_for, space_field

ROOT = Path(__file__).resolve().parents[1]

#: Turn on nothing that changes how the process itself runs.
_NOT_A_SWITCH = re.compile(r"_(DB|DIR|FILE|PATH|URL|S|MODE|ENV|ROOT|KEY|KEYS|MS|TOKEN|ID)$")
_LEAVE_OFF = {"DMS_LLM_DIRECT", "DMS_EVAL_MODE", "DMS_DEMO_FALLBACK"}

#: Fields that name one thing somebody owns.
_ID = re.compile(r"(^|_)(id|ids|token|table|tables|source|sources|path|envelope|file|files)$")

#: Takes something that looks like an id, and answers with no Space data. Each line
#: says why that is safe. Keep it short: this is the list an attacker reads.
ID_BUT_PUBLIC = {
    # Budget rows of a person in the caller's own company, manager role only.
    "gov.gov_assign",
    # A fetched skill package and its version. Skills hold instructions, not rows, and
    # changing the shelf takes the steward role.
    "skills.skills_install",
    "skills.skills_grant",
    "skills.skills_revoke",
    # A PDF the caller already holds. The answer is about those bytes, and names a
    # document only to a member of its Space (test_space_access_create_01.py).
    "sign.verify_upload",
    # Stage and table names of one ask, sent only to the person who posted it. Anyone
    # else who guesses the id gets no events (test_team2_progress_01.py).
    "studio_chat.studio_ask_events",
}

#: Every input an "open" route takes. A new name here needs the same question: does
#: it lead to something a person may not see?
OPEN_FIELDS = {
    *("email", "password", "company", "provider", "redirect_uri", "code", "state"),  # sign-in
    *("message", "question", "clarify_reply", "preview", "text", "q", "name"),  # typed text
    *("outcome", "limit"),  # benchmark filter
    *("url", "ref", "fetch_id", "catalog", "version_id", "surfaces"),  # the skill shelf
    "pdf_b64",  # bytes to verify
    "file",
    "ask_id",  # one's own ask's progress
    *("brand", "guides", "tools", "examples", "templates"),  # the company's brand guide
    # the budget console, manager role
    *("subject_id", "assignment", "ask", "create", "connectors", "upload", "redact_sensitive"),
    *("daily_usd", "monthly_usd", "daily_tokens", "monthly_tokens"),
}


def _flags() -> list[str]:
    found: set[str] = set()
    for base in ("apps/api/dms_api", "packages"):
        for path in (ROOT / base).rglob("*.py"):
            found |= set(re.findall(r'"(DMS_[A-Z0-9_]+)"', path.read_text(encoding="utf-8")))
    return sorted(f for f in found if not _NOT_A_SWITCH.search(f) and f not in _LEAVE_OFF)


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    from dms_api.app import create_app
    from dms_api.settings import get_settings

    patch = pytest.MonkeyPatch()
    for name in _flags():
        if not os.environ.get(name):
            patch.setenv(name, "1")
    # Switches the search above cannot see: settings fields, and a name ending in PATH.
    for name in ("DMS_FORECAST_PATH", "DMS_MCP", "DMS_MCP_V2", "DMS_CONNECT_API"):
        patch.setenv(name, "1")
    # Slides are mounted only where a deck engine is named.
    patch.setenv("DECK_ENGINE_URL", "http://127.0.0.1:1")
    patch.delenv("DATABASE_URL", raising=False)
    patch.delenv("DMS_TENANT_ID", raising=False)
    patch.setenv("DMS_ACTOR_USER_ID", "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
    patch.setenv("DMS_ACTOR_ROLE", "steward")
    patch.setenv("DMS_WAREHOUSE_DB", str(tmp_path_factory.mktemp("lake") / "lake.duckdb"))
    get_settings.cache_clear()
    try:
        yield create_app()
    finally:
        patch.undo()
        get_settings.cache_clear()


def _routes(app: Any) -> tuple[list[Any], list[str]]:
    """(every endpoint as FastAPI serves it, every other mounted path)."""
    endpoints: list[Any] = []
    others: list[str] = []
    for route in app.routes:
        if hasattr(route, "effective_route_contexts"):
            endpoints += list(route.effective_route_contexts())
        elif hasattr(route, "dependant"):
            endpoints.append(route)
        else:
            others.append(str(getattr(route, "path", route)))
    return endpoints, others


def _calls(dependant: Any) -> set[Any]:
    found = {dependant.call}
    for child in dependant.dependencies:
        found |= _calls(child)
    return found


def _fields(dependant: Any) -> set[str]:
    out = {p.alias for p in (*dependant.path_params, *dependant.query_params)}
    for param in dependant.body_params:
        names = getattr(param.field_info.annotation, "model_fields", None)
        out |= set(names) if names else {param.alias}
    return out


def _all(app: Any) -> list[tuple[str, Any]]:
    endpoints, _ = _routes(app)
    return [(space_access.endpoint_name(r.endpoint), r) for r in endpoints]


def test_the_walk_sees_the_whole_api(app: Any) -> None:
    """Guards the test itself: a FastAPI change must not turn this walk into a no-op."""
    names = {name for name, _ in _all(app)}
    assert len(names) > 250, len(names)
    for must in ("chat.chat_ask", "actions.apply_action_route", "library.preview_bronze",
                 "query_jobs.job_rows", "sign.document_file", "forecast.run"):
        assert must in names


def test_every_route_goes_through_the_check(app: Any) -> None:
    missing = [
        name for name, r in _all(app)
        if space_access.require_space_access not in _calls(r.dependant)
    ]
    assert missing == []


def test_every_route_has_a_stated_rule(app: Any) -> None:
    missing = sorted({name for name, r in _all(app) if rule_for(r.endpoint) is None})
    assert missing == [], "add a rule to dms_api.space_access.RULES"


def test_an_id_is_never_public_without_a_reason(app: Any) -> None:
    loose = {
        name
        for name, r in _all(app)
        if rule_for(r.endpoint).kind == "open"
        and any(_ID.search(f) for f in _fields(r.dependant))
    }
    assert loose == ID_BUT_PUBLIC


def test_open_routes_take_only_these_fields(app: Any) -> None:
    """The name pattern above cannot know every id, so the full list is pinned."""
    taken: set[str] = set()
    for _, r in _all(app):
        if rule_for(r.endpoint).kind == "open":
            taken |= _fields(r.dependant)
    assert taken == OPEN_FIELDS


def test_a_route_that_takes_a_space_checks_it(app: Any) -> None:
    """And the other way round: a Space rule on a route that takes no Space is a typo."""
    wrong = []
    for name, r in _all(app):
        rule, at = rule_for(r.endpoint), space_field(r.dependant)
        if rule.kind in {"space", "maybe"} and at is None:
            wrong.append(f"{name}: needs a Space it does not take")
        if at is not None and rule.kind == "open":
            wrong.append(f"{name}: takes a Space nobody checks")
        if rule.kind == "maybe" and not name.startswith("ontology."):
            wrong.append(f"{name}: may a person call it with no Space?")
    assert wrong == []


def test_open_and_closed_rules_say_why(app: Any) -> None:
    named = {**space_access.RULES, **space_access.CLOSED_MODULES}
    assert [n for n, r in named.items() if r.kind in {"open", "closed"} and not r.why] == []
    found = {n: r for n, r in named.items() if r.kind == "found"}
    assert [n for n, r in found.items() if not r.find or not r.missing] == []


def test_no_rule_is_left_for_a_route_that_is_gone(app: Any) -> None:
    names = {name for name, _ in _all(app)}
    modules = {name.split(".", 1)[0] for name in names}
    stale = [n for n in space_access.RULES if not n.endswith(".*") and n not in names]
    stale += [n for n in space_access.CLOSED_MODULES if n not in modules]
    assert stale == []


def test_nothing_else_is_mounted_unseen(app: Any) -> None:
    """These are served outside the dependency, so each is named here."""
    _, others = _routes(app)
    api_docs = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}  # no data
    assert set(others) - api_docs == set(space_access.CLOSED_MOUNTS)


def test_a_route_with_no_rule_is_closed_to_people() -> None:
    from fastapi import HTTPException, Request

    def brand_new() -> None: ...

    assert rule_for(brand_new) is None
    with pytest.raises(HTTPException) as refused:
        space_access._decide(Request({"type": "http"}), None, {})
    assert refused.value.status_code == 403
