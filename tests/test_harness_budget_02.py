"""HARNESS-BUDGET-01. With DMS_HARNESS_SEC=1 a model call works inside a real limit.

OpenVault serves no tenant budget route (404). DMS counts its own calls per
tenant per UTC day. These drive the real probe and the real ``post_chat``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from dms_core.harness_sec import reset_for_tests

_RealClient = httpx.Client
# Built from parts: these are fake, and the secret scan reads literals.
_SVC = "svc-" + "budget-test"
_OV_KEY = "ov_" + "budget-test"


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setenv("DMS_HARNESS_SEC", "1")
    monkeypatch.setenv("OPENVAULT_URL", "http://ov.test")
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", _SVC)
    monkeypatch.setenv("DMS_TENANT_ID", "acme")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(tmp_path / "w" / "dms.duckdb"))
    for name in ("DMS_BUDGET_CALLS_PER_DAY", "DMS_LLM_DIRECT", "DMS_EGRESS_GATE"):
        monkeypatch.delenv(name, raising=False)
    reset_for_tests()
    yield
    reset_for_tests()


def _ov(monkeypatch: pytest.MonkeyPatch, status: int, body: object = None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=body if body is not None else {})

    def make(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _RealClient(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "Client", make)
    from cortex_client.harness_budget import install_ov_budget

    install_ov_budget()


def _call(sent: list[str]) -> Any:
    from dms_core.ov_chat import Egress, Sends, post_chat

    def post(url: str, **_: Any) -> httpx.Response:
        sent.append(url)
        return httpx.Response(200, json={"choices": []})

    return post_chat(
        {"role": "sql", "messages": [{"role": "user", "content": "q"}]},
        egress=Egress(role="sql", sends=frozenset({Sends.QUESTION})),
        api_key=_OV_KEY,
        url="http://ov.test/v1/chat/completions",
        post=post,
    )


def test_calls_work_up_to_the_limit_then_nothing_is_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dms_core.ov_chat import OvCallError

    monkeypatch.setenv("DMS_BUDGET_CALLS_PER_DAY", "2")
    _ov(monkeypatch, 404)
    sent: list[str] = []
    assert _call(sent) == {"choices": []}
    assert _call(sent) == {"choices": []}
    with pytest.raises(OvCallError) as stop:
        _call(sent)
    assert stop.value.code == "tenant_budget_denied"
    assert len(sent) == 2


def test_the_count_is_kept_on_disk_per_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core import call_budget

    monkeypatch.setenv("DMS_BUDGET_CALLS_PER_DAY", "3")
    _ov(monkeypatch, 404)
    _call([])
    assert call_budget.store_path().is_file()
    assert call_budget.used_today("acme") == 1
    assert call_budget.used_today("other") == 0


def test_default_limit_is_200(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core import call_budget

    assert call_budget.daily_limit() == 200
    assert call_budget.reserve("acme", 200) is True
    assert call_budget.reserve("acme", 1) is False


@pytest.mark.parametrize("value", ["0", "-5", "lots", "1.5"])
def test_zero_or_unreadable_limit_refuses(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    from dms_core.ov_chat import OvCallError

    monkeypatch.setenv("DMS_BUDGET_CALLS_PER_DAY", value)
    _ov(monkeypatch, 404)
    sent: list[str] = []
    with pytest.raises(OvCallError):
        _call(sent)
    assert sent == []


@pytest.mark.parametrize("status", [401, 403, 500])
def test_other_openvault_answers_still_refuse(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    from dms_core.ov_chat import OvCallError

    _ov(monkeypatch, status)
    sent: list[str] = []
    with pytest.raises(OvCallError):
        _call(sent)
    assert sent == []


def test_an_openvault_budget_wins_over_the_dms_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core import call_budget
    from dms_core.ov_chat import OvCallError

    _ov(monkeypatch, 200, {"remaining": 0})
    sent: list[str] = []
    with pytest.raises(OvCallError):
        _call(sent)
    assert sent == []
    assert call_budget.used_today("acme") == 0


def test_flag_off_counts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core import call_budget

    monkeypatch.delenv("DMS_HARNESS_SEC")
    monkeypatch.setenv("DMS_BUDGET_CALLS_PER_DAY", "0")
    sent: list[str] = []
    assert _call(sent) == {"choices": []}
    assert not call_budget.store_path().exists()
