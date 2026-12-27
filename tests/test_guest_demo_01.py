"""Guest demo login is opt-in, pinned to one Space, and cannot bypass SSO gates."""

from __future__ import annotations

import pytest
from dms_api.auth_sso import reset_for_tests
from fastapi.testclient import TestClient

_PASSWORD = "correct-horse-12"
_SECRET = "unit-test-oidc-secret-value"
_TENANT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_FINANCE = "cccccccc-cccc-cccc-cccc-cccccccccccc"
_WAREHOUSE = "dddddddd-dddd-dddd-dddd-dddddddddddd"


def _allow_login(monkeypatch: pytest.MonkeyPatch) -> None:
    import dms_api.routes.auth_sso as auth_routes
    from cortex_client.gate import ComplianceDecision

    def allow(*, action: str, **_: object) -> ComplianceDecision:
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    monkeypatch.setattr(auth_routes, "compliance_gate", allow)


def _code(response) -> str | None:
    if "json" not in response.headers.get("content-type", ""):
        return None
    detail = response.json().get("detail")
    if isinstance(detail, dict):
        return detail.get("code")
    return None


@pytest.fixture
def sso(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", "ready02-service-token")
    monkeypatch.delenv("DMS_GUEST_DEMO_ENABLED", raising=False)
    monkeypatch.delenv("DMS_GUEST_DEMO_SPACE_ID", raising=False)
    reset_for_tests()
    from dms_api.app import create_app
    from dms_api.tenant_scope import clear_for_tests

    app = create_app()
    _allow_login(monkeypatch)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client
    clear_for_tests()
    reset_for_tests()


def test_guest_demo_off_is_403_and_hidden(sso: TestClient) -> None:
    found = sso.get("/v1/auth/providers")
    assert found.status_code == 200
    body = found.json()
    assert body["guest_demo"]["enabled"] is False
    refused = sso.post("/v1/auth/guest-demo")
    assert refused.status_code == 403
    assert _code(refused) == "guest_demo_disabled"


def test_guest_demo_flag_without_space_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setenv("DMS_GUEST_DEMO_ENABLED", "1")
    monkeypatch.delenv("DMS_GUEST_DEMO_SPACE_ID", raising=False)
    reset_for_tests()
    from dms_api.app import create_app
    from dms_api.tenant_scope import clear_for_tests

    _allow_login(monkeypatch)
    with TestClient(create_app()) as client:
        found = client.get("/v1/auth/providers")
        assert found.json()["guest_demo"]["enabled"] is False
        assert "DMS_GUEST_DEMO_SPACE_ID" in found.json()["guest_demo"]["missing"]
        refused = client.post("/v1/auth/guest-demo")
        assert refused.status_code == 404
        assert _code(refused) == "guest_demo_space_unconfigured"
    clear_for_tests()
    reset_for_tests()


def test_padded_guest_flag_stays_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setenv("DMS_GUEST_DEMO_ENABLED", " 1 ")
    monkeypatch.setenv("DMS_GUEST_DEMO_SPACE_ID", _FINANCE)
    reset_for_tests()
    from dms_api.app import create_app

    _allow_login(monkeypatch)
    with TestClient(create_app()) as client:
        assert client.post("/v1/auth/guest-demo").status_code == 403
    reset_for_tests()


@pytest.fixture
def guest(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", "ready02-service-token")
    monkeypatch.setenv("DMS_GUEST_DEMO_ENABLED", "1")
    monkeypatch.setenv("DMS_GUEST_DEMO_SPACE_ID", _FINANCE)
    monkeypatch.setenv("DMS_TENANT_ID", _TENANT)
    reset_for_tests()
    from dms_api.app import create_app
    from dms_api.auth_sso import provision_tenant
    from dms_api.tenant_scope import clear_for_tests

    provision_tenant(_TENANT, "Demo")
    app = create_app()
    _allow_login(monkeypatch)
    with TestClient(app) as client:
        yield client
    clear_for_tests()
    reset_for_tests()


def _guest_token(client: TestClient) -> str:
    res = client.post("/v1/auth/guest-demo")
    assert res.status_code == 200, res.text
    token = res.json()["token"]
    assert token
    assert res.json()["guest_demo"] == "true"
    assert res.json()["space_id"] == _FINANCE
    assert res.json()["role"] == "viewer"
    return token


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_guest_demo_is_pinned_to_the_demo_space(guest: TestClient) -> None:
    token = _guest_token(guest)
    me = guest.get("/v1/auth/me", headers=_auth(token))
    assert me.status_code == 200
    assert me.json()["guest_demo"] == "true"
    assert me.json()["space_id"] == _FINANCE
    names = {row["name"] for row in guest.get("/v1/spaces", headers=_auth(token)).json()["spaces"]}
    assert names == {"Finance"}
    assert guest.get(f"/v1/spaces/{_FINANCE}", headers=_auth(token)).status_code == 200
    other = guest.get(f"/v1/spaces/{_WAREHOUSE}", headers=_auth(token))
    assert other.status_code in {403, 404}
    assert _code(other) != "auth_required"


def test_guest_demo_cannot_reach_admin_gov_connect_or_keys(guest: TestClient) -> None:
    token = _guest_token(guest)
    headers = _auth(token)
    for path in ("/v1/admin/overview", "/v1/connect/sources"):
        res = guest.get(path, headers=headers)
        assert res.status_code == 403, (path, res.status_code, res.text)
        assert _code(res) == "guest_demo_forbidden"
        assert _SECRET not in res.text
    sql = guest.post("/v1/studio/sources/sql", headers=headers, json={})
    assert sql.status_code == 403
    assert _code(sql) == "guest_demo_forbidden"
    for path in ("/v1/gov/session", "/keys/services", "/v1/keys"):
        res = guest.get(path, headers=headers)
        assert res.status_code in {403, 404}, (path, res.status_code, res.text)
        if res.status_code == 403:
            assert _code(res) in {"guest_demo_forbidden", "role_forbidden", "not_open_to_people"}


def test_guest_demo_cannot_connect_a_live_database(
    guest: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_CONNECT_AUTH", "1")
    from dms_api.auth_sso import bind_principal, principal_for_token, reset_principal
    from dms_api.connect_auth import require_connect_caller
    from fastapi import HTTPException

    token = _guest_token(guest)
    principal = principal_for_token(token)
    assert principal is not None and principal.guest_demo
    handle = bind_principal(principal)
    try:
        with pytest.raises(HTTPException) as caught:
            require_connect_caller(f"Bearer {token}")
        assert caught.value.status_code == 403
        assert caught.value.detail["code"] == "guest_demo_forbidden"
    finally:
        reset_principal(handle)


def test_guest_demo_cookie_is_httponly_samesite_and_secure_on_https(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setenv("DMS_GUEST_DEMO_ENABLED", "1")
    monkeypatch.setenv("DMS_GUEST_DEMO_SPACE_ID", _FINANCE)
    monkeypatch.setenv("DMS_TENANT_ID", _TENANT)
    reset_for_tests()
    from dms_api.app import create_app
    from dms_api.auth_sso import provision_tenant

    provision_tenant(_TENANT, "Demo")
    _allow_login(monkeypatch)
    app = create_app()
    with TestClient(app, base_url="https://demo.trycloudflare.com") as client:
        res = client.post("/v1/auth/guest-demo")
        assert res.status_code == 200, res.text
        cookie = res.headers.get("set-cookie", "")
        assert "dms_session=" in cookie
        assert "HttpOnly" in cookie
        assert "SameSite=lax" in cookie or "SameSite=Lax" in cookie
        assert "Secure" in cookie
        assert _SECRET not in cookie
        assert res.json()["token"] not in cookie.split(";")[0] or "dms_session=" in cookie
        me = client.get("/v1/auth/me")
        assert me.status_code == 200
        assert me.json()["guest_demo"] == "true"
    reset_for_tests()


def test_guest_demo_cookie_is_not_secure_on_loopback_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setenv("DMS_GUEST_DEMO_ENABLED", "1")
    monkeypatch.setenv("DMS_GUEST_DEMO_SPACE_ID", _FINANCE)
    monkeypatch.setenv("DMS_TENANT_ID", _TENANT)
    reset_for_tests()
    from dms_api.app import create_app
    from dms_api.auth_sso import provision_tenant

    provision_tenant(_TENANT, "Demo")
    _allow_login(monkeypatch)
    with TestClient(create_app(), base_url="http://127.0.0.1:8090") as client:
        res = client.post("/v1/auth/guest-demo")
        cookie = res.headers.get("set-cookie", "")
        assert "HttpOnly" in cookie
        assert "Secure" not in cookie
    reset_for_tests()


def test_forwarded_proto_https_sets_secure_cookie(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setenv("DMS_GUEST_DEMO_ENABLED", "1")
    monkeypatch.setenv("DMS_GUEST_DEMO_SPACE_ID", _FINANCE)
    monkeypatch.setenv("DMS_TENANT_ID", _TENANT)
    reset_for_tests()
    from dms_api.app import create_app
    from dms_api.auth_sso import provision_tenant

    provision_tenant(_TENANT, "Demo")
    _allow_login(monkeypatch)
    with TestClient(create_app(), base_url="http://127.0.0.1:8090") as client:
        res = client.post(
            "/v1/auth/guest-demo",
            headers={"x-forwarded-proto": "https"},
        )
        assert "Secure" in res.headers.get("set-cookie", "")
    reset_for_tests()


def test_providers_discovery_names_missing_env_and_never_leaks_secrets(
    sso: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_OIDC_GOOGLE_CLIENT_ID", "unit-test-client")
    monkeypatch.setenv("DMS_OIDC_GOOGLE_CLIENT_SECRET", _SECRET)
    body = sso.get("/v1/auth/providers").json()
    by_id = {row["id"]: row for row in body["providers"]}
    assert by_id["google"]["configured"] is True
    assert by_id["google"]["missing"] == []
    assert by_id["entra"]["configured"] is False
    assert "DMS_OIDC_ENTRA_CLIENT_ID" in by_id["entra"]["missing"]
    assert "DMS_OIDC_ENTRA_TENANT" in by_id["entra"]["missing"]
    dumped = str(body)
    assert _SECRET not in dumped
    start = sso.get(
        "/v1/auth/oidc/okta/start",
        params={"redirect_uri": "http://127.0.0.1:9/cb"},
        follow_redirects=False,
    )
    assert start.status_code == 404
    assert _code(start) == "oidc_not_configured"
    missing = start.json()["detail"].get("missing") or []
    assert "DMS_OIDC_OKTA_CLIENT_ID" in missing
    assert _SECRET not in start.text


def test_oidc_env_secret_without_cred_ref(sso: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from urllib.parse import parse_qs, urlsplit

    monkeypatch.setenv("DMS_OIDC_GOOGLE_CLIENT_ID", "unit-test-client")
    monkeypatch.setenv("DMS_OIDC_GOOGLE_CLIENT_SECRET", _SECRET)
    monkeypatch.delenv("DMS_OIDC_GOOGLE_CRED_REF", raising=False)
    start = sso.get(
        "/v1/auth/oidc/google/start",
        params={"redirect_uri": "http://127.0.0.1/api/v1/auth/oidc/google/callback"},
        follow_redirects=False,
    )
    assert start.status_code == 302, start.text
    location = start.headers["location"]
    assert _SECRET not in location
    query = parse_qs(urlsplit(location).query)
    assert query["code_challenge_method"] == ["S256"]
    cookie = start.headers.get("set-cookie", "")
    assert "dms_oidc_state=" in cookie
    assert "HttpOnly" in cookie
    assert _SECRET not in cookie
    evil = sso.get(
        "/v1/auth/oidc/google/start",
        params={"redirect_uri": "http://evil.example/cb"},
        follow_redirects=False,
    )
    assert evil.status_code == 400
    assert _code(evil) == "oidc_redirect_rejected"


def test_oidc_redirect_allowlist_rejects_unlisted_https(
    sso: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_OIDC_GOOGLE_CLIENT_ID", "unit-test-client")
    monkeypatch.setenv("DMS_OIDC_GOOGLE_CLIENT_SECRET", _SECRET)
    monkeypatch.setenv(
        "DMS_OIDC_REDIRECT_URIS",
        "https://demo.trycloudflare.com/api/v1/auth/oidc/google/callback",
    )
    ok = sso.get(
        "/v1/auth/oidc/google/start",
        params={"redirect_uri": "https://demo.trycloudflare.com/api/v1/auth/oidc/google/callback"},
        follow_redirects=False,
    )
    assert ok.status_code == 302
    bad = sso.get(
        "/v1/auth/oidc/google/start",
        params={"redirect_uri": "https://evil.example/cb"},
        follow_redirects=False,
    )
    assert bad.status_code == 400
    assert _code(bad) == "oidc_redirect_rejected"


def test_guest_cannot_use_a_steward_token_shape(guest: TestClient) -> None:
    from dms_api.auth_sso import provision_tenant, provision_user

    provision_tenant(_TENANT, "Demo")
    provision_user(email="stew@example.com", password=_PASSWORD, role="steward", tenant_id=_TENANT)
    login = guest.post(
        "/v1/auth/login", json={"email": "stew@example.com", "password": _PASSWORD}
    )
    assert login.status_code == 200
    steward = login.json()["token"]
    guest_tok = _guest_token(guest)
    assert guest_tok != steward
    stolen = guest.get("/v1/admin/overview", headers=_auth(guest_tok))
    assert stolen.status_code == 403
    assert _code(stolen) == "guest_demo_forbidden"
    # The steward token still reaches admin the way it did (closed to people, not guest).
    steward_hit = guest.get("/v1/admin/overview", headers=_auth(steward))
    assert _code(steward_hit) != "guest_demo_forbidden"


def test_oidc_callback_without_state_cookie_is_rejected(
    sso: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from urllib.parse import parse_qs, urlsplit

    monkeypatch.setenv("DMS_OIDC_GOOGLE_CLIENT_ID", "unit-test-client")
    monkeypatch.setenv("DMS_OIDC_GOOGLE_CLIENT_SECRET", _SECRET)
    start = sso.get(
        "/v1/auth/oidc/google/start",
        params={"redirect_uri": "http://127.0.0.1/v1/auth/oidc/google/callback"},
        follow_redirects=False,
    )
    assert start.status_code == 302, start.text
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    sso.cookies.clear()
    refused = sso.get(
        "/v1/auth/oidc/google/callback",
        params={"code": "unit-code", "state": state},
    )
    assert refused.status_code in {400, 403}
    assert _code(refused) == "oidc_state_rejected"
    assert _SECRET not in refused.text


def test_oidc_redirect_refuses_evil_https_when_allowlist_unset(
    sso: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_OIDC_GOOGLE_CLIENT_ID", "unit-test-client")
    monkeypatch.setenv("DMS_OIDC_GOOGLE_CLIENT_SECRET", _SECRET)
    monkeypatch.delenv("DMS_OIDC_REDIRECT_URIS", raising=False)
    stolen = sso.get(
        "/v1/auth/oidc/google/start",
        params={"redirect_uri": "https://evil.example/steal"},
        follow_redirects=False,
    )
    assert stolen.status_code == 400
    assert _code(stolen) == "oidc_redirect_rejected"
    same = sso.get(
        "/v1/auth/oidc/google/start",
        params={"redirect_uri": "http://127.0.0.1/v1/auth/oidc/google/callback"},
        follow_redirects=False,
    )
    assert same.status_code == 302


def test_https_keeps_secure_cookie_when_forwarded_proto_is_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setenv("DMS_GUEST_DEMO_ENABLED", "1")
    monkeypatch.setenv("DMS_GUEST_DEMO_SPACE_ID", _FINANCE)
    monkeypatch.setenv("DMS_TENANT_ID", _TENANT)
    reset_for_tests()
    from dms_api.app import create_app
    from dms_api.auth_sso import provision_tenant

    provision_tenant(_TENANT, "Demo")
    _allow_login(monkeypatch)
    with TestClient(create_app(), base_url="https://demo.trycloudflare.com") as client:
        res = client.post(
            "/v1/auth/guest-demo",
            headers={"x-forwarded-proto": "http"},
        )
        assert res.status_code == 200, res.text
        cookie = res.headers.get("set-cookie", "")
        assert "Secure" in cookie
        assert "HttpOnly" in cookie
    reset_for_tests()


def test_guest_sessions_do_not_share_user_or_history(guest: TestClient) -> None:
    from dms_api.auth_sso import bind_principal, principal_for_token, reset_principal
    from dms_api.space_access import note_issued
    from dms_core.request_owner import owner_key

    first = guest.post("/v1/auth/guest-demo")
    second = guest.post("/v1/auth/guest-demo")
    assert first.status_code == 200 and second.status_code == 200
    one = first.json()
    two = second.json()
    assert one["user_id"] != two["user_id"]
    assert one["token"] != two["token"]
    me1 = guest.get("/v1/auth/me", headers=_auth(one["token"])).json()
    me2 = guest.get("/v1/auth/me", headers=_auth(two["token"])).json()
    assert me1["email"] != me2["email"]
    assert me1["email"].startswith("guest-demo-") and me1["email"].endswith("@invalid")
    assert me2["email"].startswith("guest-demo-") and me2["email"].endswith("@invalid")
    key1 = owner_key(me1["tenant_id"], me1["user_id"])
    key2 = owner_key(me2["tenant_id"], me2["user_id"])
    assert key1 and key2 and key1 != key2

    from dms_api.space_access import _issued_space

    p1 = principal_for_token(one["token"])
    p2 = principal_for_token(two["token"])
    assert p1 is not None and p2 is not None
    token_id = "guest-1-history-token"
    handle = bind_principal(p1)
    try:
        note_issued({"drillthrough_token": token_id}, _FINANCE)
        assert _issued_space(token_id) == _FINANCE
    finally:
        reset_principal(handle)
    handle = bind_principal(p2)
    try:
        assert _issued_space(token_id) is None
    finally:
        reset_principal(handle)


def test_guest_cannot_export_audit_or_chat(guest: TestClient) -> None:
    token = _guest_token(guest)
    headers = _auth(token)
    audit = guest.get("/v1/audit/export", headers=headers)
    assert audit.status_code == 403, audit.text
    assert _code(audit) == "guest_demo_forbidden"
    xlsx = guest.post("/v1/chat/export.xlsx", headers=headers, json={"envelope": {}})
    assert xlsx.status_code == 403, xlsx.text
    assert _code(xlsx) == "guest_demo_forbidden"
    bi = guest.post("/v1/chat/export.bi", headers=headers, json={"envelope": {}})
    assert bi.status_code == 403
    assert _code(bi) == "guest_demo_forbidden"


def test_guest_cannot_read_feedback_or_runs(guest: TestClient) -> None:
    token = _guest_token(guest)
    headers = _auth(token)
    feedback = guest.get("/v1/feedback/audit", headers=headers)
    assert feedback.status_code == 403, feedback.text
    assert _code(feedback) == "guest_demo_forbidden"
    runs = guest.get("/v1/runs", params={"space_id": _FINANCE}, headers=headers)
    assert runs.status_code == 403, runs.text
    assert _code(runs) == "guest_demo_forbidden"


def test_oidc_http_redirect_rejects_spoofed_non_loopback_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setenv("DMS_OIDC_GOOGLE_CLIENT_ID", "unit-test-client")
    monkeypatch.setenv("DMS_OIDC_GOOGLE_CLIENT_SECRET", _SECRET)
    monkeypatch.delenv("DMS_OIDC_REDIRECT_URIS", raising=False)
    reset_for_tests()
    from dms_api.app import create_app

    _allow_login(monkeypatch)
    with TestClient(create_app(), base_url="http://evil.example") as client:
        stolen = client.get(
            "/v1/auth/oidc/google/start",
            params={"redirect_uri": "http://evil.example/v1/auth/oidc/google/callback"},
            follow_redirects=False,
        )
    assert stolen.status_code == 400
    assert _code(stolen) == "oidc_redirect_rejected"
    reset_for_tests()
