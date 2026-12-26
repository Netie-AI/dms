"""TEAM-2: the model is told the Space's name.

"Total invoiced for Rimbun in July" was asked inside the Rimbun Space. The model
did not know that was the company whose books these are, looked for a customer
called Rimbun and withheld the answer.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from dms_core import ask_context

from tests.test_followup_and_spellings_01 import Model, _ask, lake  # noqa: F401
from tests.test_space_access_01 import Rig, rig  # noqa: F401 - the signed-in company


class Prefix(Model):
    system = ""

    def __call__(self, messages: Any, **kwargs: Any) -> dict[str, Any]:
        self.system = str(messages[0]["content"])
        return super().__call__(messages, **kwargs)


def _count(_sent: str) -> tuple[str, dict[str, Any]]:
    return "run_sql", {"sql": "SELECT COUNT(*) AS n FROM debtor"}


def test_the_space_name_is_in_the_model_context(lake: Path) -> None:  # noqa: F811
    model = Prefix(_count)
    token = ask_context.set_space_name("Rimbun <Hardware>")
    try:
        _ask(lake, "How many debtors does Rimbun have?", model)
    finally:
        ask_context.reset_space_name(token)
    assert "Rimbun &lt;Hardware&gt;" in model.system
    _ask(lake, "How many debtors?", model, session="s2")
    assert "Rimbun" not in model.system


def test_the_ask_route_binds_the_name_of_the_space_asked(
    rig: Rig, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    seen: list[str] = []

    def demo_ask(question: str, *, space_id: str | None = None, **_: Any) -> dict[str, Any]:
        seen.append(ask_context.space_name())
        return {"answer_id": "a", "ask_mode": "live", "space_id": space_id, "text": "x"}

    service = rig.client.app.state.ask_service  # type: ignore[attr-defined]
    monkeypatch.setattr(service, "demo_ask", demo_ask)
    monkeypatch.setattr(service, "offer_reconfirm", lambda env, **_: env, raising=False)
    rig.join("ana", rig.payroll)
    res = rig.client.post(
        "/v1/chat/ask", json={"question": "Pay?", "space_id": rig.payroll},
        headers=rig.sign_in("ana"),
    )
    assert res.status_code == 200, res.text
    name = rig.client.app.state.space_store.get(rig.payroll).name  # type: ignore[attr-defined]
    assert seen == [name]
    assert ask_context.space_name() == ""
