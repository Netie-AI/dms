"""BUSY-LINE-02 and SESSION-KEEP-01: the gaps an independent check found in the line."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
from dms_api import auth_sso
from dms_api.ask_gate import AskGate
from dms_core import ov_chat, ov_line
from fastapi import FastAPI

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "install"))

EGRESS = ov_chat.Egress(role="sql", sends=frozenset({ov_chat.Sends.SCHEMA}))
TENANT = "11111111-1111-4111-8111-111111111111"
PASSWORD = "not-a-real-password-1"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setenv("DMS_BUSY_WAIT_S", "5")
    monkeypatch.setenv("DMS_SSO", "1")
    ov_line.LINE.reset()
    auth_sso.reset_for_tests()
    yield
    auth_sso.reset_for_tests()
    ov_line.LINE.reset()


# 1. the operator's cap
def test_upgrade_without_people_keeps_a_tighter_cap(tmp_path):
    import server

    env = tmp_path / "dms.env"
    env.write_text("DMS_BUDGET_CALLS_PER_DAY=50\n")
    server.set_limits(env, None)
    assert "DMS_BUDGET_CALLS_PER_DAY=50\n" in env.read_text()


@pytest.mark.parametrize("given", ["0", "-1", "501", "twelve"])
def test_people_out_of_range_is_refused(given, capsys):
    import server

    with pytest.raises(SystemExit):
        server.main(["install", "--people", given])
    assert "1 to 500" in capsys.readouterr().err


# 2. one 429 cannot close the line for an hour
def test_a_long_retry_after_is_capped_then_one_probe_goes(monkeypatch):
    monkeypatch.setenv("DMS_BUSY_WAIT_S", "1")
    ov_line.LINE.hold(3600)
    assert ov_line.LINE.take_turn("ana", time.monotonic() + 1.0)
    # the probe is out: nobody else goes until it settles
    assert not ov_line.LINE.take_turn("ben", time.monotonic() + 0.4)
    ov_line.LINE.settled()
    assert ov_line.LINE.take_turn("ben", time.monotonic() + 0.4)


def test_a_probe_that_never_sent_does_not_keep_the_line_shut(monkeypatch):
    """A spent ask took the probe turn and raised before sending; nobody else could go."""
    monkeypatch.setenv("DMS_BUSY_WAIT_S", "1")
    sent: list[str] = []

    def post(url, **_kw):
        sent.append(url)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    def call(deadline):
        return ov_chat.post_chat(
            {"messages": []},
            egress=EGRESS,
            url="http://ov.test/v1/chat/completions",
            api_key="ov_test",
            upstream_s=1.0,
            deadline=deadline,
            post=post,
        )

    ov_line.LINE.hold(3600)
    with pytest.raises(ov_chat.OvCallError):
        call(time.monotonic() - 1)
    assert sent == []
    ov_line._ASK_END.set(None)
    call(time.monotonic() + 3)
    assert len(sent) == 1


# 3. health does not stand behind the asks
def test_asks_over_the_bound_are_told_too_busy_and_health_still_answers(monkeypatch):
    monkeypatch.setenv("DMS_ASK_MAX_IN_FLIGHT", "3")
    release = threading.Event()
    app = FastAPI()

    @app.post("/v1/chat/ask")
    def ask():
        release.wait(5)
        return {"ok": True}

    @app.get("/health")
    def health():
        return {"ok": True}

    app.add_middleware(AskGate)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            asks = [asyncio.create_task(c.post("/v1/chat/ask", json={})) for _ in range(8)]
            await asyncio.sleep(0.3)
            started = time.monotonic()
            assert (await c.get("/health")).status_code == 200
            assert time.monotonic() - started < 1
            release.set()
            return await asyncio.gather(*asks)

    answers = asyncio.run(run())
    assert sorted(a.status_code for a in answers) == [200] * 3 + [429] * 5
    told = next(a for a in answers if a.status_code == 429)
    assert told.json()["detail"]["code"] == "too_busy"
    assert "try again" in told.json()["detail"]["message"]


# 4. a closed browser stops costing model calls
def test_a_gone_client_is_seen_by_the_ask():
    seen: list[bool] = []
    app = FastAPI()

    @app.post("/v1/chat/ask")
    def ask():
        end = time.monotonic() + 3
        while time.monotonic() < end and not ov_line.client_gone():
            time.sleep(0.02)
        seen.append(ov_line.client_gone())
        return {"ok": True}

    async def run():
        first = [{"type": "http.request", "body": b"{}", "more_body": False}]

        async def receive():
            if first:
                return first.pop()
            await asyncio.sleep(0.2)
            return {"type": "http.disconnect"}

        async def send(_message):
            return None

        scope = {
            "type": "http", "method": "POST", "path": "/v1/chat/ask", "raw_path": b"/v1/chat/ask",
            "query_string": b"", "headers": [(b"content-type", b"application/json")],
            "root_path": "", "scheme": "http", "server": ("t", 80), "http_version": "1.1",
        }  # fmt: skip
        await AskGate(app)(scope, receive, send)

    asyncio.run(run())
    assert seen == [True]


def test_no_model_call_is_sent_for_a_gone_client(monkeypatch):
    monkeypatch.setattr(ov_chat, "require_leave", lambda *a, **k: None)
    monkeypatch.setattr(ov_chat, "_require_budget", lambda: None)
    gone = threading.Event()
    gone.set()
    sent: list[int] = []
    token = ov_line.bind_client(gone)
    try:
        with pytest.raises(ov_chat.OvCallError):
            ov_chat.post_chat(
                {"model": "m", "messages": []},
                egress=EGRESS,
                url="http://127.0.0.1:1/x",
                post=lambda *a, **k: sent.append(1),
            )
    finally:
        ov_line.reset_client(token)
    assert sent == []


# 5. restore says what it set aside
def test_restore_says_where_later_changes_went():
    import server_backup

    said = server_backup.set_aside_note(Path("/var/lib/netie/before-restore-1"), "dms_before_1")
    assert "after this backup" in said
    assert "/var/lib/netie/before-restore-1" in said and "dms_before_1" in said


# 6. sessions survive a restart
class Kept:
    def __init__(self):
        self.rows: dict[str, tuple[str, str, str, float]] = {}

    def put(self, digest, email, tenant_id, mark, expires):
        self.rows[digest] = (email, tenant_id, mark, expires)

    def get(self, digest):
        return self.rows.get(digest)

    def drop(self, digest):
        self.rows.pop(digest, None)


def _start(kept, *, role="analyst", password_hash=None, people=True):
    """One API process: the users file is read, the session store is the database."""
    auth_sso.reset_for_tests()
    auth_sso.set_session_store(kept)
    auth_sso.provision_tenant(TENANT, "Acme")
    if people:
        auth_sso.provision_hash(
            email="ana@acme.test", password_hash=password_hash, role=role, tenant_id=TENANT
        )


def test_a_session_survives_a_restart_and_ends_when_it_should():
    kept = Kept()
    hashed = auth_sso.hash_password(PASSWORD)
    _start(kept, password_hash=hashed)
    token = auth_sso.login(email="ana@acme.test", password=PASSWORD, company=None)["token"]
    assert token not in str(kept.rows)

    _start(kept, password_hash=hashed, role="viewer")
    assert auth_sso.principal_for_token(token).role == "viewer"

    _start(kept, password_hash=hashed, people=False)
    assert auth_sso.principal_for_token(token) is None

    _start(kept, password_hash=auth_sso.hash_password("another-password-22"))
    assert auth_sso.principal_for_token(token) is None

    _start(kept, password_hash=hashed)
    auth_sso.logout({"authorization": f"Bearer {token}"})
    assert auth_sso.principal_for_token(token) is None and kept.rows == {}


def test_an_expired_kept_session_is_refused():
    kept = Kept()
    hashed = auth_sso.hash_password(PASSWORD)
    _start(kept, password_hash=hashed)
    token = auth_sso.login(email="ana@acme.test", password=PASSWORD, company=None)["token"]
    kept.rows = {k: (*v[:3], time.time() - 1) for k, v in kept.rows.items()}
    _start(kept, password_hash=hashed)
    assert auth_sso.principal_for_token(token) is None


def test_the_app_with_sign_in_starts_and_answers_health():
    from dms_api.app import create_app
    from fastapi.testclient import TestClient

    with TestClient(create_app()) as client:
        assert client.get("/health").status_code == 200


class Down(Kept):
    def get(self, digest):
        raise OSError("connection refused")


def test_a_database_outage_is_said_plainly_and_signs_nobody_out():
    from fastapi.testclient import TestClient

    _start(Down(), password_hash=auth_sso.hash_password(PASSWORD))
    app = FastAPI()
    app.add_middleware(auth_sso.AuthRequiredMiddleware)
    got = TestClient(app).get("/v1/spaces", headers={"authorization": "Bearer from-before"})
    assert got.status_code == 503
    assert "database is not answering" in got.json()["detail"]["message"]


def test_a_sign_out_the_database_cannot_save_is_a_503_not_a_500(monkeypatch):
    from dms_api.routes import auth_sso as route
    from fastapi import HTTPException

    class Stuck(Kept):
        def drop(self, digest):
            raise OSError("connection refused")

    monkeypatch.setattr(route, "compliance_gate", lambda **k: None)
    monkeypatch.setattr(route, "enforce", lambda d: None)
    _start(Stuck(), password_hash=auth_sso.hash_password(PASSWORD))
    request = type("R", (), {"headers": {"authorization": "Bearer x"}})()
    with pytest.raises(HTTPException) as told:
        route.auth_logout(request, None)
    assert told.value.status_code == 503
