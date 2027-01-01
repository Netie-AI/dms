"""A busy wait that runs out says the service is busy, not that the query failed."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from dms_executor.envelope import assert_envelope_valid
from test_ov_wait_01 import _SPACE, _ask_client, _Cortex

_OLD = "I could not complete a query for this question."
_BUSY = {"error": {"type": "openvault_all_hops_busy", "message": "all hops busy"}}


class _AlwaysBusy:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.calls += 1
        return httpx.Response(429, json=_BUSY, headers={"Retry-After": "5"})


def _ask(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    reasons: str | None,
) -> dict[str, Any]:
    monkeypatch.setenv("DMS_PLAIN_PATH", "1")
    monkeypatch.setenv("DMS_BUSY_WAIT_S", "0.4")
    monkeypatch.setenv("DMS_SERVING_DEADLINE_S", "8")
    if reasons is None:
        monkeypatch.delenv("DMS_PLAIN_REASONS", raising=False)
    else:
        monkeypatch.setenv("DMS_PLAIN_REASONS", reasons)
    ov = _AlwaysBusy()
    monkeypatch.setattr(httpx, "post", ov)
    client = _ask_client(tmp_path, monkeypatch, _Cortex())
    try:
        resp = client.post(
            "/v1/chat/ask",
            json={
                "question": "How many SKUs do we have in inventory?",
                "space_id": _SPACE,
                "session_id": "ses_busy_wait",
            },
        )
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert_envelope_valid(body)
    assert ov.calls >= 1
    return body


@pytest.mark.parametrize("reasons", [None, "0"])
def test_wait_spent_says_busy_not_query_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reasons: str | None
) -> None:
    body = _ask(tmp_path, monkeypatch, reasons=reasons)
    text = str(body["text"])
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["rows"] == [] and body["values"] == []
    assert "busy" in text.lower(), text
    assert _OLD not in text, text
