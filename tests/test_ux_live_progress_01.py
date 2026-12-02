"""UX-LIVE-PROGRESS-01. Create live slot and GET. Not an ask-path change."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dms_core.create_progress import bound, clear, note_poll, read, valid_token

_TOKEN = "create-live-token-01"


@pytest.fixture(autouse=True)
def _reset_slots() -> None:
    clear()
    yield
    clear()


def test_token_shape() -> None:
    assert valid_token(_TOKEN)
    assert valid_token("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    assert not valid_token("short")
    assert not valid_token("bad token")
    assert not valid_token(None)


def test_bound_slot_and_poll_elapsed() -> None:
    with bound(_TOKEN, "generate"):
        before = read(_TOKEN)
        assert before is not None
        assert before["step"] == "generate"
        assert before["label"] == "Asking the generator"
        assert before["status"] == "started"
        note_poll("CREATING")
        after = read(_TOKEN)
    assert after is not None
    assert after["step"] == "generate"
    assert after["status"] == "started"
    assert after["t_ms"] >= before["t_ms"]
    assert "t0" in after


def test_unbound_poll_is_a_noop() -> None:
    note_poll("CREATING")
    assert read(_TOKEN) is None


def test_live_get_returns_the_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    from cortex_client.gate import ComplianceDecision
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    def allow(*, action: str, actor: str | None = None, **_: Any) -> ComplianceDecision:
        del actor
        assert action == "studio.create_live"
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    monkeypatch.setattr("dms_api.routes.studio_create.compliance_gate", allow)
    get_settings.cache_clear()
    app = create_app()
    app.state.cortex = SimpleNamespace(base_url="")
    client = TestClient(app)
    empty = client.get(f"/v1/studio/create/live/{_TOKEN}")
    assert empty.status_code == 200, empty.text
    assert empty.json() == {"step": None, "label": None, "status": None, "t_ms": 0}
    with bound(_TOKEN, "app"):
        note_poll("RUNNING")
        got = client.get(f"/v1/studio/create/live/{_TOKEN}")
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["step"] == "generate"
    assert body["label"] == "Asking the generator"
    assert body["status"] == "started"
    assert isinstance(body["t_ms"], int)
    assert "t0" not in body
    missing = client.get("/v1/studio/create/live/nope")
    assert missing.status_code == 404


def test_ui_keeps_the_seed_when_the_stream_fails() -> None:
    root = Path(__file__).resolve().parents[1]
    ask = (root / "apps/ui/src/components/studio/AskStages.tsx").read_text(encoding="utf-8")
    assert "streamOff" not in ask
    assert "inFlight" in ask
    assert 'stage: "understand"' in ask
    create = (root / "apps/ui/src/components/studio/CreateSurface.tsx").read_text(encoding="utf-8")
    assert "create-stages" in create
    assert "useCreateLive" in create
    app = (root / "apps/ui/src/components/studio/CreateAppPanel.tsx").read_text(encoding="utf-8")
    assert "create-stages" in app
    assert "X-Dms-Create-Id" in app
    gen = (root / "packages/core/dms_core/create_generator.py").read_text(encoding="utf-8")
    assert "note_poll" in gen
