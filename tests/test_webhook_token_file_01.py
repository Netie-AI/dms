"""F-TBD-73, second site: the webhook secret resolver reads the OpenVault
service token the way deployments set it (``DMS_OV_SERVICE_TOKEN``, else the
file named by ``DMS_OV_SERVICE_TOKEN_FILE``), as the budget probe does since
dms#771. Before this, a VM that sets only the file sent no bearer and every
OpenVault-held webhook secret failed to resolve."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from dms_api.routes import webhooks
from dms_api.settings import get_settings


class _Res:
    status_code = 200

    def json(self) -> dict[str, Any]:
        return {"secret": "whsec-value"}


def _capture(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_get(url: str, *, headers: dict[str, str], timeout: float) -> _Res:
        calls.append({"url": url, "headers": dict(headers)})
        return _Res()

    monkeypatch.setattr(webhooks.httpx, "get", fake_get)
    monkeypatch.setenv("OPENVAULT_URL", "http://ov.test")
    get_settings.cache_clear()
    return calls


def _ref() -> str:
    return "dms/key_0123456789abcdef"


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("DMS_OV_SERVICE_TOKEN", raising=False)
    monkeypatch.delenv("DMS_OV_SERVICE_TOKEN_FILE", raising=False)
    yield
    get_settings.cache_clear()


def _resolvable(ref: str) -> bool:
    return webhooks.ref_key_id(ref) is not None


def test_file_token_is_sent_when_the_env_is_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret_file = tmp_path / "dms_ov_service_token"
    secret_file.write_text("ov_svc_from_file_0123456789\n", encoding="utf-8")
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN_FILE", str(secret_file))
    calls = _capture(monkeypatch)
    ref = _ref()
    assert _resolvable(ref), "fixture ref must be a valid OpenVault reference"
    assert webhooks._openvault_resolver(ref) == b"whsec-value"
    assert calls[0]["headers"]["Authorization"] == "Bearer ov_svc_from_file_0123456789"


def test_env_token_wins_over_the_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    secret_file = tmp_path / "t"
    secret_file.write_text("ov_svc_from_file_0123456789", encoding="utf-8")
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN_FILE", str(secret_file))
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", "ov_svc_from_env_0123456789")
    calls = _capture(monkeypatch)
    webhooks._openvault_resolver(_ref())
    assert calls[0]["headers"]["Authorization"] == "Bearer ov_svc_from_env_0123456789"


def test_missing_file_sends_no_bearer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN_FILE", str(tmp_path / "absent"))
    calls = _capture(monkeypatch)
    webhooks._openvault_resolver(_ref())
    assert "Authorization" not in calls[0]["headers"]
