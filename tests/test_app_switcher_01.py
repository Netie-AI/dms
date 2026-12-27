"""APP-SWITCHER-01: the menu of Netie apps at the top left gets its list from DMS's own server.

``DMS_SUITE_FILE`` names one small file that lists the apps of this install. The contract is
docs/SUITE.md of Netie Crew. Pinned here:

- unset, nothing is mounted and ``/v1/features`` says so;
- the two files that come from Netie Crew are the ones that were taken (SHA-256);
- a signed-in viewer gets the apps that were opened to viewers and no trace of the rest, and nobody
  is asked about the rest; signed out it is 401;
- what a file holds that is not a clean app (a password in an address, markup, a broken file) never
  reaches the answer, and never breaks it;
- the health address stays on the server.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from dms_api.app import create_app
from dms_api.settings import get_settings
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
BAR = ROOT / "apps" / "ui" / "src" / "netie-bar"
PASSWORD = "correct-horse-12"
SECRET = "hunter2-very-secret"
APPS = [
    {"id": "crew", "name": "Crew", "url": "https://apps.example:8443/app", "viewers": True},
    {"id": "dms", "url": "https://apps.example"},
    {"id": "deck", "url": "http://10.0.0.9:8450", "health": "http://10.0.0.9:8450/health"},
    {"id": "vault", "url": "https://keys.example"},
]


@pytest.fixture
def suite(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Callable[..., TestClient]]:
    """``suite(content)`` starts DMS with that file; ``suite.asked`` is who was asked if it runs."""
    from dms_api import suite_list
    from dms_api.routes import suite as route

    asked: list[str] = []

    def answers(address: str) -> bool:
        asked.append(address)
        return not address.startswith("https://keys")

    monkeypatch.setattr(route, "_health", suite_list.Health(ask=answers))
    for name in ("DMS_SUITE_FILE", "DMS_SSO", "DMS_ACTOR_ROLE", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    file = tmp_path / "suite.json"

    def start(content: Any = None, **env: str) -> TestClient:
        if content is not None:
            text = content if isinstance(content, str) else json.dumps(content)
            file.write_text(text, encoding="utf-8")
            monkeypatch.setenv("DMS_SUITE_FILE", str(file))
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        get_settings.cache_clear()
        return TestClient(create_app())

    start.asked = asked  # type: ignore[attr-defined]
    start.file = file  # type: ignore[attr-defined]
    yield start
    get_settings.cache_clear()


def test_the_copies_are_the_ones_that_were_taken_from_netie_crew() -> None:
    """Never edit a copy. Change it in Netie Crew (packages/netie_bar) and take the files again."""
    copies = {
        "netie-bar.js": BAR / "netie-bar.js",
        "suite_list.py": ROOT / "apps/api/dms_api/suite_list.py",
    }
    lines = (BAR / "netie-bar.js.sha256").read_text(encoding="utf-8").splitlines()
    want = {name: digest for digest, name in (line.split() for line in lines)}
    assert {n: hashlib.sha256(p.read_bytes()).hexdigest() for n, p in copies.items()} == want
    version = (BAR / "VERSION").read_text(encoding="utf-8").strip()
    first = copies["netie-bar.js"].read_text(encoding="utf-8").splitlines()[0]
    assert re.search(rf"Netie bar {re.escape(version)} ", first)


def test_without_the_setting_nothing_is_there(suite: Any) -> None:
    for client in (suite(), suite(DMS_SUITE_FILE="  ")):
        assert client.get("/v1/suite").status_code == 404
        assert client.get("/v1/features").json()["suite"] is False
        assert "/v1/suite" not in client.app.openapi()["paths"]


def test_the_list_without_sign_in(suite: Any) -> None:
    client = suite({"apps": APPS})
    assert client.get("/v1/features").json()["suite"] is True
    got = client.get("/v1/suite")
    assert got.status_code == 200
    body = got.json()
    assert body["here"] == "dms" and set(body) == {"here", "apps"}
    assert [(a["id"], a["name"], a["url"], a["up"], a["needs"]) for a in body["apps"]] == [
        ("crew", "Crew", "https://apps.example:8443/app", True, None),
        ("dms", "DMS", "https://apps.example", True, None),
        ("deck", "Deck Studio", "http://10.0.0.9:8450", True, None),
        ("vault", "OpenVault", "https://keys.example", False, None),
    ]
    assert "health" not in got.text
    assert sorted(suite.asked) == [
        "http://10.0.0.9:8450/health",
        "https://apps.example:8443/app",
        "https://keys.example",
    ], "DMS does not ask itself"
    client.get("/v1/suite")
    assert len(suite.asked) == 3, "once a minute"


def test_a_change_in_the_file_is_there_at_once(suite: Any) -> None:
    client = suite({"apps": APPS})
    assert len(client.get("/v1/suite").json()["apps"]) == 4
    suite.file.write_text(json.dumps({"apps": APPS[:2]}), encoding="utf-8")
    assert [a["id"] for a in client.get("/v1/suite").json()["apps"]] == ["crew", "dms"]
    suite.file.unlink()
    assert client.get("/v1/suite").json() == {"here": "dms", "apps": []}


@pytest.mark.parametrize("role", ["admin", "steward", "analyst", "viewer"])
def test_a_viewer_gets_what_was_opened_to_viewers(suite: Any, monkeypatch: Any, role: str) -> None:
    import dms_api.routes.auth_sso as auth_routes
    from cortex_client.gate import ComplianceDecision
    from dms_api.auth_sso import provision_tenant, provision_user, reset_for_tests

    monkeypatch.setattr(
        auth_routes,
        "compliance_gate",
        lambda *, action, **_: ComplianceDecision(allowed=True, reason="test", action=action),
    )
    reset_for_tests()
    try:
        client = suite({"apps": APPS}, DMS_SSO="1")
        tenant = str(get_settings().dms_tenant_id)
        provision_tenant(tenant, "Company")
        provision_user(email="p@example.com", password=PASSWORD, role=role, tenant_id=tenant)
        assert client.get("/v1/suite").status_code == 401
        assert suite.asked == []
        said = client.post("/v1/auth/login", json={"email": "p@example.com", "password": PASSWORD})
        got = client.get("/v1/suite", headers={"Authorization": f"Bearer {said.json()['token']}"})
        assert got.status_code == 200
        ids = [a["id"] for a in got.json()["apps"]]
        if role == "viewer":
            assert ids == ["crew", "dms"]
            assert "keys.example" not in got.text and "10.0.0.9" not in got.text
            assert suite.asked == ["https://apps.example:8443/app"], "nothing is asked for them"
        else:
            assert ids == ["crew", "dms", "deck", "vault"]
    finally:
        reset_for_tests()


def test_a_guest_of_the_demo_gets_no_other_app(suite: Any) -> None:
    """A guest comes in with one press and is a viewer. The addresses here are not for them."""
    from dms_api.auth_sso import issue_guest_demo, reset_for_tests

    space = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    reset_for_tests()
    try:
        client = suite(
            {"apps": APPS}, DMS_SSO="1", DMS_GUEST_DEMO_ENABLED="1", DMS_GUEST_DEMO_SPACE_ID=space
        )
        said = issue_guest_demo(space_id=space, tenant_id=str(get_settings().dms_tenant_id))
        got = client.get("/v1/suite", headers={"Authorization": f"Bearer {said['token']}"})
        assert got.status_code == 200
        assert [a["id"] for a in got.json()["apps"]] == ["dms"]
        assert "8443" not in got.text and suite.asked == []
    finally:
        reset_for_tests()


def test_without_sign_in_the_set_role_counts(suite: Any) -> None:
    client = suite({"apps": APPS}, DMS_ACTOR_ROLE="viewer")
    assert [a["id"] for a in client.get("/v1/suite").json()["apps"]] == ["crew", "dms"]


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{",
        "[]",
        '{"apps": 3}',
        '{"apps": [{"id": "crew", "url": "' + SECRET + '"}]}',
        "[" * 20000,
        '{"apps": [' + ", ".join(['{"id": "crew", "url": "https://a.example"}'] * 5000) + "]}",
    ],
)
def test_no_file_breaks_it_or_is_repeated(suite: Any, content: str) -> None:
    got = suite(content).get("/v1/suite")
    assert got.status_code == 200 and got.json() == {"here": "dms", "apps": []}
    assert SECRET not in got.text


def test_only_clean_apps_go_out(suite: Any) -> None:
    bad = [
        {"id": "crew", "url": f"https://olga:{SECRET}@apps.example/app"},
        {"id": "deck", "url": "javascript:alert(1)"},
        {"id": "vault", "url": f"https://keys.example/?token={SECRET}"},
        {"id": "shell", "url": "https://apps.example/shell"},
        {
            "id": "meet",
            "name": "<b>Meetings</b>\u202e",
            "url": "https://apps.example:8815",
            "extra": SECRET,
        },
        {"id": "dms", "url": "https://apps.example", "health": "http://169.254.169.254/latest"},
    ]
    got = suite({"apps": bad}).get("/v1/suite")
    assert [(a["id"], a["name"]) for a in got.json()["apps"]] == [
        ("meet", "<b>Meetings</b>"),
        ("dms", "DMS"),
    ], "a name is only text, and the page writes it as text"
    assert SECRET not in got.text and "169.254" not in got.text and "javascript" not in got.text
