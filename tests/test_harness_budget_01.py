"""HARNESS-BUDGET-01 (F-TBD-73). The budget probe reads the token deployments set.

Deployments set ``DMS_OV_SERVICE_TOKEN_FILE`` (a 0600 file), not the env token.
The probe read only the env, so with ``DMS_HARNESS_SEC=1`` it never sent a
Bearer and every ask abstained ``tenant_budget_denied``. These tests drive the
real probe through ``httpx.MockTransport`` and assert the ask path's public
outcome, not only the probe's bool.

OpenVault has no budget route. Its 404 now falls to the DMS daily limit
(``dms_core.call_budget``), so the ask is refused only once that limit is spent.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from dms_core.harness_sec import redact, reset_for_tests

_OV = "http://ov.test"
_ENV_TOKEN = "envtoken-3b1e-planted-0001"
_FILE_TOKEN = "filetoken-7f3c9a-planted-0002"

_RealClient = httpx.Client


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DMS_HARNESS_SEC", "1")
    monkeypatch.setenv("OPENVAULT_URL", _OV)
    monkeypatch.setenv("DMS_TENANT_ID", "acme")
    monkeypatch.delenv("DMS_OV_SERVICE_TOKEN", raising=False)
    monkeypatch.delenv("DMS_OV_SERVICE_TOKEN_FILE", raising=False)
    monkeypatch.delenv("DMS_DEMO_KEYS", raising=False)
    reset_for_tests()
    yield
    reset_for_tests()


def _ov(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    body: object | None = None,
) -> list[httpx.Request]:
    """Route every ``httpx.Client`` to a fake OpenVault. Returns the requests seen."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if body is None:
            return httpx.Response(status, json={"detail": "Not Found"})
        return httpx.Response(status, json=body)

    def make(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _RealClient(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "Client", make)
    return seen


def _token_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> Path:
    path = tmp_path / "ov_service_token"
    path.write_text(text + "\n", encoding="utf-8")
    path.chmod(0o600)
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN_FILE", str(path))
    return path


def _probe() -> Callable[[str, int], bool]:
    from cortex_client.harness_budget import ov_remaining

    return ov_remaining


def test_env_token_wins_over_the_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", _ENV_TOKEN)
    _token_file(tmp_path, monkeypatch, _FILE_TOKEN)
    seen = _ov(monkeypatch, 200, {"remaining": 5})
    assert _probe()("acme", 1) is True
    assert len(seen) == 1
    assert seen[0].headers["Authorization"] == f"Bearer {_ENV_TOKEN}"


def test_file_token_is_used_when_the_env_is_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", "   ")
    _token_file(tmp_path, monkeypatch, _FILE_TOKEN)
    seen = _ov(monkeypatch, 200, {"remaining": 5})
    assert _probe()("acme", 1) is True
    assert len(seen) == 1, "the probe never called OpenVault: it did not read the token file"
    assert seen[0].headers["Authorization"] == f"Bearer {_FILE_TOKEN}"
    assert seen[0].method == "GET"
    assert str(seen[0].url) == f"{_OV}/v1/tenants/acme/budget"


def test_file_token_is_scrubbed_from_public_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _token_file(tmp_path, monkeypatch, _FILE_TOKEN)
    _ov(monkeypatch, 200, {"remaining": 5})
    assert _probe()("acme", 1) is True
    assert _FILE_TOKEN not in redact(f"upstream said {_FILE_TOKEN}")


@pytest.mark.parametrize("kind", ["missing", "directory"])
def test_unreadable_token_file_denies_without_a_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    path = tmp_path / "nope"
    if kind == "directory":
        path.mkdir()
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN_FILE", str(path))
    seen = _ov(monkeypatch, 200, {"remaining": 5})
    assert _probe()("acme", 1) is False
    assert seen == []

    from cortex_client.harness_budget import install_ov_budget
    from cortex_client.insights import insights_post

    install_ov_budget()
    out = insights_post("http://cortex.test", question="revenue by month")
    assert out.get("code") == "tenant_budget_denied"


def test_404_from_openvault_abstains_the_ask_with_the_file_token(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """File token sent as Bearer, OV 404s (no route today), no allowance left: abstain."""
    monkeypatch.setenv("DMS_BUDGET_CALLS_PER_DAY", "0")
    _token_file(tmp_path, monkeypatch, _FILE_TOKEN)
    seen = _ov(monkeypatch, 404)

    from cortex_client.harness_budget import install_ov_budget
    from cortex_client.insights import insights_post

    install_ov_budget()
    with caplog.at_level(logging.DEBUG):
        out = insights_post("http://cortex.test", question="revenue by month")

    assert out.get("code") == "tenant_budget_denied"
    assert len(seen) == 1, "the ask never reached OpenVault: the token file was not read"
    req = seen[0]
    assert req.method == "GET"
    assert str(req.url) == f"{_OV}/v1/tenants/acme/budget"
    assert req.headers["Authorization"] == f"Bearer {_FILE_TOKEN}"
    # Only the budget call: a denied ask never reaches Cortex.
    assert all(r.url.host == "ov.test" for r in seen)
    assert _FILE_TOKEN not in json.dumps(out)
    assert _FILE_TOKEN not in caplog.text


def test_reader_names_match_the_minter(monkeypatch: pytest.MonkeyPatch) -> None:
    """One rule for the service token. The probe and the minter read the same names."""
    from dms_core import ov_service_token
    from dms_executor import manifest

    assert ov_service_token.SERVICE_TOKEN_ENV == manifest.SERVICE_TOKEN_ENV
    assert ov_service_token.SERVICE_TOKEN_FILE_ENV == manifest.SERVICE_TOKEN_FILE_ENV
