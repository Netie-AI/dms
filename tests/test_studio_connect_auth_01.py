"""STUDIO-CONNECT-AUTH-01: a route that makes the server connect to a caller's host needs a caller.

``POST /v1/studio/sources/sql`` takes a caller's host, user and password, makes the
server connect there, and lands the rows in bronze. With no login in front of
Studio, any anonymous caller could point the server at any host (SSRF, internal
port probing) and write into the lake.

With ``DMS_CONNECT_AUTH=1`` (or ``DMS_HARNESS_SEC=1``, which implies it) each
such route refuses an anonymous caller with 401 ``connect_auth_required``
BEFORE the compliance gate and BEFORE any connection, unless the request
carries a verified SSO principal or the OpenVault service bearer that
``/v1/connect`` accepts. Switch off: unchanged, so the laptop flow keeps working.

Routes of the class covered here:
- ``POST /v1/studio/sources/sql``             (SQL connect + bronze land)
- ``POST /v1/spaces/{id}/ontology/derive``    (SQL connect when ``source`` is given)
- ``POST /v1/studio/skills/fetch``            (git fetch from a caller URL; DMS_SKILLS)
- ``POST /v1/pipeline/webhooks``              (server later POSTs to a caller URL;
                                               DMS_PIPELINE_HOOKS)
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from cortex_client.gate import ComplianceDecision
from dms_api.app import create_app
from dms_api.settings import get_settings
from fastapi.testclient import TestClient

SERVICE_TOKEN = "studio-connect-auth-service-bearer"
SPACE = "cccccccc-cccc-cccc-cccc-cccccccccccc"
LOGIN_PASSWORD = "correct-horse-12"
REFUSAL = "connect_auth_required"

_SWITCHES = ("DMS_CONNECT_AUTH", "DMS_HARNESS_SEC", "DMS_SSO", "DMS_SKILLS", "DMS_PIPELINE_HOOKS")


@dataclass
class Probe:
    """Records the gate and the connection. Neither may run for a refused caller."""

    gate: list[str] = field(default_factory=list)
    connect: list[dict[str, Any]] = field(default_factory=list)

    def allow(self, *, action: str, **_: Any) -> ComplianceDecision:
        self.gate.append(action)
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)


@dataclass(frozen=True)
class Route:
    name: str
    module: str
    target: str  # the function that opens the connection
    path: str
    body: dict[str, Any]
    env: tuple[tuple[str, str], ...] = ()
    ok_status: int = 200


SQL = Route(
    name="studio_sql",
    module="dms_api.routes.studio",
    target="sql_source_ingest",
    path="/v1/studio/sources/sql",
    body={
        "kind": "sqlserver",
        "host": "10.0.0.5",
        "database": "sales",
        "user": "reader",
        "password": "p",
        "port": 22,
        "space_id": SPACE,
    },
)
DERIVE = Route(
    name="spaces_derive",
    module="dms_api.routes.spaces",
    target="space_ontology_rederive",
    path=f"/v1/spaces/{SPACE}/ontology/derive",
    body={
        "source": {
            "kind": "postgresql",
            "host": "169.254.169.254",
            "database": "x",
            "user": "u",
            "password": "p",
            "port": 80,
        }
    },
)
SKILLS = Route(
    name="skills_fetch",
    module="dms_api.routes.skills",
    target="fetch_skill",
    path="/v1/studio/skills/fetch",
    body={"url": "https://git.example.test/org/skill.git"},
    env=(("DMS_SKILLS", "1"),),
)
WEBHOOK = Route(
    name="webhook_register",
    module="dms_api.routes.webhooks",
    target="WebhookSubscription",
    path="/v1/pipeline/webhooks",
    body={
        "space_id": SPACE,
        "url": "https://hooks.example.test/dms",
        "secret_ref": "dms/hookkid",
        "events": ["answer.served"],
    },
    env=(("DMS_PIPELINE_HOOKS", "1"),),
    ok_status=201,
)
ROUTES = (SQL, DERIVE, SKILLS, WEBHOOK)
ROUTE_IDS = [r.name for r in ROUTES]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for key in _SWITCHES:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", SERVICE_TOKEN)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _rig(monkeypatch: pytest.MonkeyPatch, route: Route) -> tuple[TestClient, Probe]:
    import importlib

    for key, value in route.env:
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    probe = Probe()
    mod = importlib.import_module(route.module)
    monkeypatch.setattr(mod, "compliance_gate", probe.allow)
    real = getattr(mod, route.target)

    def connect(*args: Any, **kwargs: Any) -> Any:
        probe.connect.append({"args": args, "kwargs": kwargs})
        if route.target == "WebhookSubscription":
            return real(*args, **kwargs)
        return {"ok": True}

    monkeypatch.setattr(mod, route.target, connect)
    if route is SKILLS:
        # The steward check runs after the gate; give it a steward so a passed
        # caller reaches the fetch.
        monkeypatch.setenv("DMS_ACTOR_ROLE", "steward")
        get_settings.cache_clear()
    if route is WEBHOOK:
        from dms_api.routes import webhooks

        monkeypatch.setattr(webhooks, "ref_key_id", lambda _ref: "hookkid")
    return TestClient(create_app()), probe


def _refused(resp: Any, probe: Probe) -> None:
    assert resp.status_code == 401, resp.text
    assert resp.json()["detail"]["code"] == REFUSAL, resp.text
    assert probe.gate == [], "the gate ran for an anonymous caller"
    assert probe.connect == [], "the server opened a connection for an anonymous caller"


def _proceeded(resp: Any, probe: Probe, route: Route) -> None:
    assert resp.status_code == route.ok_status, resp.text
    assert len(probe.gate) == 1, probe.gate
    assert len(probe.connect) == 1, "a passed caller did not reach the connection"


# --- switch on: anonymous is refused before the gate and before any connection ----


@pytest.mark.parametrize("switch", ["DMS_CONNECT_AUTH", "DMS_HARNESS_SEC"])
@pytest.mark.parametrize("route", ROUTES, ids=ROUTE_IDS)
def test_anonymous_is_refused_before_gate_and_connection(
    monkeypatch: pytest.MonkeyPatch, route: Route, switch: str
) -> None:
    monkeypatch.setenv(switch, "1")
    client, probe = _rig(monkeypatch, route)
    _refused(client.post(route.path, json=route.body), probe)


@pytest.mark.parametrize(
    "header",
    ["Bearer wrong-token", "Basic " + SERVICE_TOKEN, "Bearer ", SERVICE_TOKEN, "Bearer dms-demo-x"],
)
def test_a_bearer_that_connect_would_refuse_is_refused(
    monkeypatch: pytest.MonkeyPatch, header: str
) -> None:
    monkeypatch.setenv("DMS_CONNECT_AUTH", "1")
    client, probe = _rig(monkeypatch, SQL)
    _refused(client.post(SQL.path, json=SQL.body, headers={"Authorization": header}), probe)


def test_derive_without_a_source_opens_no_connection_and_stays_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Re-derive from the lake (no ``source``) connects to nothing: not this class."""
    monkeypatch.setenv("DMS_CONNECT_AUTH", "1")
    client, probe = _rig(monkeypatch, DERIVE)
    resp = client.post(DERIVE.path)
    assert resp.status_code == 200, resp.text
    assert len(probe.gate) == 1


# --- a caller: proceeds to the gate -------------------------------------------------


@pytest.mark.parametrize("switch", ["DMS_CONNECT_AUTH", "DMS_HARNESS_SEC"])
@pytest.mark.parametrize("route", ROUTES, ids=ROUTE_IDS)
def test_service_bearer_proceeds_to_the_gate(
    monkeypatch: pytest.MonkeyPatch, route: Route, switch: str
) -> None:
    monkeypatch.setenv(switch, "1")
    client, probe = _rig(monkeypatch, route)
    resp = client.post(
        route.path, json=route.body, headers={"Authorization": f"Bearer {SERVICE_TOKEN}"}
    )
    _proceeded(resp, probe, route)


@pytest.fixture
def sso(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    import dms_api.routes.auth_sso as auth_routes
    from dms_api.auth_sso import provision_tenant, provision_user, reset_for_tests

    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setattr(auth_routes, "compliance_gate", Probe().allow)
    reset_for_tests()
    tenant = get_settings().dms_tenant_id
    provision_tenant(tenant, "Alpha")
    provision_user(
        email="steward@example.com", password=LOGIN_PASSWORD, role="steward", tenant_id=tenant
    )
    try:
        yield
    finally:
        reset_for_tests()
        try:
            from dms_api.tenant_scope import clear_for_tests

            clear_for_tests()
        except ImportError:
            pass


def _login(client: TestClient) -> dict[str, str]:
    res = client.post(
        "/v1/auth/login",
        json={
            "email": "steward@example.com",
            "password": LOGIN_PASSWORD,
            "company": get_settings().dms_tenant_id,
        },
    )
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


@pytest.mark.parametrize("route", ROUTES, ids=ROUTE_IDS)
def test_sso_principal_proceeds(monkeypatch: pytest.MonkeyPatch, sso: None, route: Route) -> None:
    monkeypatch.setenv("DMS_CONNECT_AUTH", "1")
    client, probe = _rig(monkeypatch, route)
    with client:
        # SPACE-ACCESS-01: being signed in is not enough, the steward is a member too.
        client.app.state.space_store.set_member(SPACE, "steward@example.com", True)  # type: ignore[attr-defined]
        headers = _login(client)
        resp = client.post(route.path, json=route.body, headers=headers)
    _proceeded(resp, probe, route)


def test_sso_on_middleware_already_refuses_the_anonymous_caller(
    monkeypatch: pytest.MonkeyPatch, sso: None
) -> None:
    """Pinned: with DMS_SSO=1 the middleware 401s first, even with the switch off."""
    client, probe = _rig(monkeypatch, SQL)
    with client:
        resp = client.post(SQL.path, json=SQL.body)
    assert resp.status_code == 401, resp.text
    assert resp.json()["detail"]["code"] == "auth_required"
    assert probe.gate == [] and probe.connect == []


# --- switch off: unchanged ----------------------------------------------------------


@pytest.mark.parametrize("value", [None, "0", "true", " 1", "yes"])
@pytest.mark.parametrize("route", ROUTES, ids=ROUTE_IDS)
def test_switch_off_is_unchanged(
    monkeypatch: pytest.MonkeyPatch, route: Route, value: str | None
) -> None:
    """Only the exact digit 1 turns it on; anything else keeps the laptop flow."""
    if value is not None:
        monkeypatch.setenv("DMS_CONNECT_AUTH", value)
    client, probe = _rig(monkeypatch, route)
    _proceeded(client.post(route.path, json=route.body), probe, route)
