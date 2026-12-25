"""An engine refusal is never offered to the customer as a suggested question.

Found in the client rehearsal: with a rejected model key, ask-back read
"did you mean: FreeRoute not armed: OpenVault rejected the credential ...".
"""

from __future__ import annotations

from typing import Any

import pytest
from cortex_client import client as client_mod
from dms_executor.reconfirm import complete_with_model

REFUSED = {
    "ok": False,
    "status": "REFUSE",
    "answer": "FreeRoute not armed: OpenVault rejected the credential (HTTP 401).",
}


def _suggest(monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]) -> str:
    monkeypatch.setattr(client_mod, "insights_post", lambda *a, **k: payload)
    cortex = client_mod.CortexClient("http://127.0.0.1:9", api_key="k")
    return complete_with_model(cortex, "write the closest question")


def test_a_refused_generate_gives_no_suggestion(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _suggest(monkeypatch, REFUSED) == ""


def test_a_written_question_is_still_offered(monkeypatch: pytest.MonkeyPatch) -> None:
    written = {"ok": True, "status": "ABSTAIN", "answer": "How many invoices are there?"}
    assert _suggest(monkeypatch, written) == "How many invoices are there?"


class _Engine:
    def complete(self, prompt: str) -> dict[str, Any]:
        return REFUSED


def test_a_completer_that_returns_a_refusal_payload_is_ignored() -> None:
    assert complete_with_model(_Engine(), "write the closest question") == ""
