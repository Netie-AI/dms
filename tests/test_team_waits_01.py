"""TEAM-WAITS-01: both installs for a team let several people ask at once.

The waiting line (BUSY-LINE-01) was built and tested, and only the server install turned it
on. The compose appliance left it off, so a question asked while the vault was busy got no answer.
The rule here is on the installs, so a wait added to one of them cannot be missing in the other.
"""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from dms_core import ov_line
from test_plain_tools_wire_route_978 import (
    OV_URL,
    _assert_served,
    _OpenAiHop,
    _openvault,
    _plain_ask,
    _recorded,
)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "install"))
API = yaml.safe_load((ROOT / "deploy/compose/docker-compose.yml").read_text(encoding="utf-8"))[
    "services"
]["api"]


def _compose_default(name: str) -> str:
    found = re.fullmatch(r"\$\{" + name + r":-(.*)\}", str(API["environment"].get(name, "")))
    assert found, f"{name} does not reach the api in docker-compose.yml"
    return found.group(1)


def _server_waits() -> dict[str, str]:
    import server

    return {"DMS_BUSY_WAIT_S": str(server.BUSY_WAIT_S), **server.WAITS}


def test_the_appliance_waits_as_long_as_the_server_install() -> None:
    waits = _server_waits()
    assert {name: _compose_default(name) for name in waits} == waits


class _BusyFor(_OpenAiHop):
    """OpenVault says 429 for ``busy_s`` seconds after the first call, then answers."""

    def __init__(self, busy_s: float) -> None:
        super().__init__(OV_URL + "/v1/chat/completions", _recorded())
        self.busy_s, self.since, self.refused = busy_s, 0.0, 0

    def __call__(self, url: str, **sent: Any) -> Any:
        if str(url) == self.chat_url:
            self.since = self.since or time.monotonic()
            if time.monotonic() - self.since < self.busy_s:
                self.refused += 1
                body = {"error": {"type": "rate_limited", "limited_by": "requests"}}
                request = httpx.Request("POST", url)
                return httpx.Response(429, json=body, headers={"Retry-After": "1"}, request=request)
        return super().__call__(url, **sent)


@pytest.fixture
def _line() -> Any:
    ov_line.LINE.reset()
    token = ov_line._ASK_END.set(None)
    yield
    ov_line._ASK_END.reset(token)
    ov_line.LINE.reset()


def test_as_installed_a_busy_vault_is_waited_for_and_the_figure_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _line: Any
) -> None:
    for name in _server_waits():
        monkeypatch.setenv(name, _compose_default(name))
    _openvault(monkeypatch)
    hop = _BusyFor(4.0)
    asked = _plain_ask(monkeypatch, tmp_path, hop)
    assert hop.refused >= 1
    _assert_served(asked, hop)


def test_with_the_line_turned_off_the_same_question_gets_no_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _line: Any
) -> None:
    """The control: what the appliance did before. It also keeps the test above honest."""
    for name in _server_waits():
        monkeypatch.setenv(name, "0" if name == "DMS_BUSY_WAIT_S" else "")
    _openvault(monkeypatch)
    asked = _plain_ask(monkeypatch, tmp_path, _BusyFor(4.0))
    assert asked.env["abstained"] is True
    assert not asked.env["values"] and not asked.env["rows"]
    assert not re.search(r"\d", asked.env["text"]), asked.env["text"]


def test_live_answers_at_once_while_everything_behind_it_hangs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dms_api.app import create_app
    from dms_api.routes import health
    from fastapi.testclient import TestClient

    asked: list[str] = []

    def hangs(*args: Any, **kwargs: Any) -> dict[str, Any]:
        asked.append("asked")
        time.sleep(1.0)
        return {"ok": False}

    with TestClient(create_app()) as client:
        for name in ("_probe", "_probe_cortex_contract", "_probe_cortex_jwks_refresh"):
            monkeypatch.setattr(health, name, hangs)
        began = time.monotonic()
        got = client.get("/live")
        took = time.monotonic() - began
        assert (got.status_code, got.json()) == (200, {"status": "ok"})
        assert took < 0.5 and asked == []
        client.get("/health")
        assert asked, "the control: /health does ask"


def test_the_container_check_reads_the_route_that_asks_nobody() -> None:
    check = " ".join(API["healthcheck"]["test"])
    assert "http://127.0.0.1:8080/live" in check
    assert "/health" not in check
