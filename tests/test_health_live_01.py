"""Liveness asks nobody. /health probes run together so a 5 s check can pass."""

from __future__ import annotations

import time
from typing import Any

import pytest
from dms_api.app import create_app
from dms_api.routes import health as health_mod
from dms_api.settings import get_settings
from fastapi.testclient import TestClient

_DELAY = 0.35


def _client() -> TestClient:
    get_settings.cache_clear()
    return TestClient(create_app())


def test_live_asks_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("/live must not probe a dependency")

    monkeypatch.setattr(health_mod, "_probe", boom)
    monkeypatch.setattr(health_mod, "_probe_cortex_contract", boom)
    monkeypatch.setattr(health_mod, "_probe_cortex_jwks_refresh", boom)
    monkeypatch.setattr(health_mod, "_probe_openvault_trust", boom)
    monkeypatch.setattr(health_mod, "_openvault_liveness", boom)
    monkeypatch.setattr(health_mod, "vault_locked", boom)
    monkeypatch.setattr(health_mod, "_database_reachable", boom)
    started = time.monotonic()
    got = _client().get("/live")
    assert time.monotonic() - started < 1
    assert got.status_code == 200
    assert got.json() == {"status": "ok", "product": "dms"}


def test_health_probes_run_together(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow_probe(url: str, path: str = "/health", timeout: float = 1.2) -> dict[str, Any]:
        time.sleep(_DELAY)
        return {"ok": False, "error": "slow", "url": f"{url.rstrip('/')}{path}"}

    def slow_contract(*_a: Any, **_k: Any) -> dict[str, Any]:
        time.sleep(_DELAY)
        return {"ok": False, "contract_routes": False}

    def slow_jwks(*_a: Any, **_k: Any) -> dict[str, Any]:
        time.sleep(_DELAY)
        return {"ok": False, "refresh_ok": False}

    def slow_trust(*_a: Any, **_k: Any) -> dict[str, Any]:
        time.sleep(_DELAY)
        return {"ok": False, "jwks_ok": False}

    def slow_ov(*_a: Any, **_k: Any) -> dict[str, Any]:
        time.sleep(_DELAY)
        return {"ok": False, "error": "slow"}

    def slow_sealed(*_a: Any, **_k: Any) -> bool:
        time.sleep(_DELAY)
        return False

    monkeypatch.setattr(health_mod, "_probe", slow_probe)
    monkeypatch.setattr(health_mod, "_probe_cortex_contract", slow_contract)
    monkeypatch.setattr(health_mod, "_probe_cortex_jwks_refresh", slow_jwks)
    monkeypatch.setattr(health_mod, "_probe_openvault_trust", slow_trust)
    monkeypatch.setattr(health_mod, "_openvault_liveness", slow_ov)
    monkeypatch.setattr(health_mod, "vault_locked", slow_sealed)
    started = time.monotonic()
    got = _client().get("/health")
    spent = time.monotonic() - started
    assert got.status_code == 200
    body = got.json()
    assert body["product"] == "dms"
    assert "dependencies" in body
    # Six independent probes of 0.35 s. Sequential would take about 2.1 s.
    assert spent < 1.2, spent
