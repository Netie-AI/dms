"""STUDIO-SIGNIN-01: a person signs in to Studio, and a SQL connect is theirs.

``DMS_CONNECT_AUTH=1`` (#774) refuses an anonymous SQL connect. The Studio form
sends no service bearer, and must never hold one. So Studio signs a person in
with the existing ``DMS_SSO=1`` login, and the browser carries that person's
session bearer on its calls.

Pinned here, with ``DMS_SSO=1`` and ``DMS_CONNECT_AUTH=1``:
- a signed-in steward's SQL connect reaches the gate and the connection, and
  the gate (the F5 event) names that person, not the deployment actor;
- signed out, the same connect is 401 with no gate call and no connection;
- Sign out ends the session on the server, so the same token is then refused;
- any signed-in role may sign out, an analyst still may not connect;
- the service bearer keeps the deployment actor;
- chat keeps working for a signed-in person: the ask answers with an envelope
  that passes ``assert_envelope_valid``, and is 401 when signed out.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from cortex_client.gate import ComplianceDecision
from dms_api.app import create_app
from dms_api.settings import get_settings
from fastapi.testclient import TestClient

SERVICE_TOKEN = "studio-signin-service-bearer"
PASSWORD = "correct-horse-12"
STEWARD = "aunty@example.com"
ANALYST = "analyst@example.com"
SQL_PATH = "/v1/studio/sources/sql"
SQL_BODY = {
    "kind": "sqlserver",
    "host": "10.0.0.5",
    "database": "sales",
    "user": "reader",
    "password": "p",
    "port": 1433,
    "space_id": "cccccccc-cccc-cccc-cccc-cccccccccccc",
}


@dataclass
class Probe:
    gate: list[tuple[str, str | None]] = field(default_factory=list)
    connect: list[dict[str, Any]] = field(default_factory=list)

    def allow(self, *, action: str, actor: str | None = None, **_: Any) -> ComplianceDecision:
        self.gate.append((action, actor))
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    def actions(self) -> list[str]:
        return [action for action, _ in self.gate]


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[tuple[TestClient, Probe]]:
    import dms_api.routes.auth_sso as auth_routes
    import dms_api.routes.studio as studio_routes
    from dms_api.auth_sso import provision_tenant, provision_user, reset_for_tests

    for key in ("DMS_HARNESS_SEC", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setenv("DMS_CONNECT_AUTH", "1")
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", SERVICE_TOKEN)
    monkeypatch.setenv("DMS_ASK_MODE", "demo")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(tmp_path / "wh.duckdb"))
    get_settings.cache_clear()

    probe = Probe()
    monkeypatch.setattr(auth_routes, "compliance_gate", probe.allow)
    monkeypatch.setattr(studio_routes, "compliance_gate", probe.allow)

    def connect(**kwargs: Any) -> dict[str, Any]:
        probe.connect.append(kwargs)
        return {"ok": True}

    monkeypatch.setattr(studio_routes, "sql_source_ingest", connect)

    reset_for_tests()
    tenant = get_settings().dms_tenant_id
    provision_tenant(tenant, "Alpha")
    provision_user(email=STEWARD, password=PASSWORD, role="steward", tenant_id=tenant)
    provision_user(email=ANALYST, password=PASSWORD, role="analyst", tenant_id=tenant)
    try:
        with TestClient(create_app()) as client:
            # SPACE-ACCESS-01: both people are members of the Space they work in.
            for email in (STEWARD, ANALYST):
                client.app.state.space_store.set_member(  # type: ignore[attr-defined]
                    SQL_BODY["space_id"], email, True
                )
            yield client, probe
    finally:
        reset_for_tests()
        get_settings.cache_clear()
        try:
            from dms_api.tenant_scope import clear_for_tests

            clear_for_tests()
        except ImportError:
            pass


def _sign_in(client: TestClient, email: str) -> tuple[dict[str, str], str]:
    res = client.post("/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert res.status_code == 200, res.text
    body = res.json()
    return {"Authorization": f"Bearer {body['token']}"}, body["user_id"]


def test_a_signed_in_person_connects_and_the_gate_names_them(
    rig: tuple[TestClient, Probe],
) -> None:
    client, probe = rig
    headers, user_id = _sign_in(client, STEWARD)

    me = client.get("/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["email"] == STEWARD

    res = client.post(SQL_PATH, json=SQL_BODY, headers=headers)
    assert res.status_code == 200, res.text
    assert res.json() == {"ok": True}
    assert len(probe.connect) == 1, "a signed-in steward did not reach the connection"
    assert ("studio.sql_source", user_id) in probe.gate, probe.gate
    assert user_id != get_settings().dms_actor_user_id


def test_signed_out_the_connect_is_401_before_gate_and_connection(
    rig: tuple[TestClient, Probe],
) -> None:
    client, probe = rig
    for headers in ({}, {"Authorization": "Bearer not-a-session"}):
        res = client.post(SQL_PATH, json=SQL_BODY, headers=headers)
        assert res.status_code == 401, res.text
    assert "studio.sql_source" not in probe.actions()
    assert probe.connect == []


def test_sign_out_ends_the_session_on_the_server(rig: tuple[TestClient, Probe]) -> None:
    client, probe = rig
    headers, _ = _sign_in(client, STEWARD)

    out = client.post("/v1/auth/logout", headers=headers)
    assert out.status_code == 200, out.text
    assert out.json() == {"ok": True}
    assert "auth.logout" in probe.actions()

    assert client.get("/v1/auth/me", headers=headers).status_code == 401
    res = client.post(SQL_PATH, json=SQL_BODY, headers=headers)
    assert res.status_code == 401, res.text
    assert probe.connect == []


def test_an_analyst_may_sign_out_but_not_connect(rig: tuple[TestClient, Probe]) -> None:
    client, probe = rig
    headers, _ = _sign_in(client, ANALYST)

    res = client.post(SQL_PATH, json=SQL_BODY, headers=headers)
    assert res.status_code == 403, res.text
    assert probe.connect == []

    assert client.post("/v1/auth/logout", headers=headers).status_code == 200
    assert client.get("/v1/auth/me", headers=headers).status_code == 401


def test_the_service_bearer_keeps_the_deployment_actor(rig: tuple[TestClient, Probe]) -> None:
    client, probe = rig
    res = client.post(SQL_PATH, json=SQL_BODY, headers={"Authorization": f"Bearer {SERVICE_TOKEN}"})
    assert res.status_code == 200, res.text
    assert ("studio.sql_source", get_settings().dms_actor_user_id) in probe.gate, probe.gate


def test_chat_keeps_working_for_a_signed_in_person(rig: tuple[TestClient, Probe]) -> None:
    from dms_executor.envelope import assert_envelope_valid

    client, _ = rig
    question = {
        "question": "What is total stock value by category?",
        "space_id": SQL_BODY["space_id"],
    }

    assert client.post("/v1/chat/ask", json=question).status_code == 401

    headers, _ = _sign_in(client, ANALYST)
    res = client.post("/v1/chat/ask", json=question, headers=headers)
    assert res.status_code == 200, res.text
    envelope = res.json()
    assert_envelope_valid(envelope)
    # The warehouse here is empty, so the honest answer is an abstention in words,
    # with no figure stated and no green badge.
    assert envelope["badge"] == "ABSTAIN", envelope
    assert envelope["values"] == []
    assert "cannot answer" in envelope["text"]
