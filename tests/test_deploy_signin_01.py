"""Appliance and host-install deploys run with sign-in on.

Loopback pytest, the guest demo, and the compose ``dev`` profile stay as they
were. This file pins the shipped install: compose ``api``, the API image, and
an unauthenticated client at 203.0.113.9 (TEST-NET-3) on every non-public route.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest
from dms_api.auth_sso import anonymous_allowed, reset_for_tests
from fastapi.testclient import TestClient
from test_bank04_tls_appliance import (
    BASE_COMPOSE,
    DOCKERFILE,
    dockerfile_instructions,
    load_compose,
)

ROOT = Path(__file__).resolve().parents[1]
REMOTE = "203.0.113.9"
_PARAM = re.compile(r"\{[^}]+\}")
_HTTP = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_WORKFLOW = ROOT / ".github" / "workflows" / "supply-chain.yml"


def _concrete(path: str) -> str:
    return _PARAM.sub("probe", path)


def _walk_routes(routes: object, found: list[tuple[str, str]]) -> None:
    for route in routes:  # type: ignore[union-attr]
        methods = getattr(route, "methods", None) or set()
        path = getattr(route, "path", None)
        if path:
            for method in methods:
                if method in _HTTP:
                    found.append((method, path))
        nested = getattr(route, "original_router", None)
        if nested is not None:
            _walk_routes(nested.routes, found)
        sub = getattr(route, "routes", None)
        if sub:
            _walk_routes(sub, found)


def _code(response) -> str | None:
    if "json" not in response.headers.get("content-type", ""):
        return None
    detail = response.json().get("detail")
    if isinstance(detail, dict):
        return detail.get("code")
    return None


def _remote_client(app: object) -> TestClient:
    kwargs: dict[str, object] = {"base_url": f"http://{REMOTE}"}
    if "client" in inspect.signature(TestClient.__init__).parameters:
        kwargs["client"] = (REMOTE, 50000)
    return TestClient(app, **kwargs)  # type: ignore[arg-type]


def test_compose_api_requires_sign_in() -> None:
    doc = load_compose(BASE_COMPOSE)
    env = doc["services"]["api"]["environment"]
    assert env["DMS_SSO"] == "1"
    assert env["DMS_REQUIRE_SIGNIN"] == "1"
    assert "DMS_SSO_BOOTSTRAP_FILE" in env
    users = [v for v in doc["services"]["api"]["volumes"] if "sso_users.txt" in str(v)]
    assert users, "compose api must mount the sign-in users file"


def test_compose_dev_profile_is_loopback_only() -> None:
    doc = load_compose(BASE_COMPOSE)
    dev = doc["services"]["api_dev"]
    assert "dev" in (dev.get("profiles") or [])
    assert dev["environment"]["DMS_REQUIRE_SIGNIN"] == "0"
    assert dev["ports"] == ["127.0.0.1:8090:8080"]


def test_api_image_runs_unprivileged_and_requires_sign_in() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    instructions = dockerfile_instructions(text)
    users = [arg for ins, arg in instructions if ins == "USER"]
    assert users, "apps/api/Dockerfile has no USER"
    last = users[-1].split(":")[0]
    assert last not in {"root", "0"}, f"final USER is {users[-1]}"
    envs = [arg for ins, arg in instructions if ins == "ENV"]
    joined = " ".join(envs)
    assert "DMS_REQUIRE_SIGNIN=1" in joined
    assert "mkdir -p /app/data /app/lake" in text
    assert "chown -R dms:dms /app/data /app/lake" in text


def test_host_install_and_image_entrypoint_refuse_open() -> None:
    start = (ROOT / "deploy" / "systemd" / "bin" / "start-dms.sh").read_text(encoding="utf-8")
    entry = (ROOT / "apps" / "api" / "entrypoint.sh").read_text(encoding="utf-8")
    netie = (ROOT / "scripts" / "install" / "netie.py").read_text(encoding="utf-8")
    server = (ROOT / "scripts" / "install" / "server.py").read_text(encoding="utf-8")
    assert 'DMS_SSO="${DMS_SSO:-1}"' in start
    assert "refusing to start open" in start
    assert "DMS_REQUIRE_SIGNIN" in entry and "refusing to start open" in entry
    assert 'DMS_SSO="1"' in netie
    assert '"DMS_SSO": "1"' in server


def test_deployed_config_refuses_an_unauthenticated_remote_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compose api env (DMS_SSO=1) plus client 203.0.113.9: non-public is 401/403."""
    monkeypatch.setenv("DMS_SSO", "1")
    reset_for_tests()
    from dms_api.app import create_app
    from dms_api.tenant_scope import clear_for_tests

    app = create_app()
    seen: list[tuple[str, str]] = []
    try:
        with _remote_client(app) as client:
            _walk_routes(client.app.routes, seen)
            assert ("GET", "/health") in seen
            assert ("GET", "/v1/spaces") in seen
            health = client.get("/health")
            assert health.status_code != 401
            assert _code(health) != "auth_required"
            for method, path in seen:
                hit = _concrete(path)
                res = client.request(method, hit)
                if anonymous_allowed(method, hit):
                    assert _code(res) != "auth_required", f"{method} {path}"
                    continue
                assert res.status_code in (401, 403), f"{method} {path} -> {res.status_code}"
    finally:
        clear_for_tests()
        reset_for_tests()


def test_supply_chain_workflow_pins_non_root_osv_and_gitleaks() -> None:
    text = _WORKFLOW.read_text(encoding="utf-8")
    assert "apps/api/Dockerfile" in text
    assert "osv-scanner" in text
    assert "HIGH" in text and "CRITICAL" in text
    assert "gitleaks" in text
    assert ".github/gitleaks.toml" in text
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "osv-scanner" not in ci
