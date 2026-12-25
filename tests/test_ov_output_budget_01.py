"""F-TBD-89: one output budget for every OpenVault call, through ``post_chat``.

With no ``max_tokens`` in the body OpenVault holds its default of 1024 and
bounds the upstream call to it. The ontology draft (A2) and the judge (A1, F4
and W1) came back finish_reason=length. ``dms_core.ov_chat.output_budget``
binds a budget for a block; ``post_chat`` sends it on a body that names none,
and ao_vendor's request body reads the same value.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from dms_core.ov_chat import (
    MAX_OUTPUT_BUDGET,
    Egress,
    Sends,
    current_output_budget,
    output_budget,
    post_chat,
)

EG = Egress(role="reason", sends=frozenset({Sends.QUESTION}))


class _OV:
    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.bodies.append(dict(kwargs["json"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENVAULT_API_KEY", "ov_test_output_budget_01")
    monkeypatch.setenv("OPENVAULT_URL", "http://ov.invalid")
    monkeypatch.delenv("CORTEX_API_KEY", raising=False)


def test_post_chat_sends_the_bound_budget_and_only_inside_the_block() -> None:
    ov = _OV()
    post_chat({"role": "reason"}, egress=EG, post=ov)
    with output_budget(4096):
        assert current_output_budget() == 4096
        post_chat({"role": "reason"}, egress=EG, post=ov)
    post_chat({"role": "reason"}, egress=EG, post=ov)
    assert "max_tokens" not in ov.bodies[0]
    assert ov.bodies[1]["max_tokens"] == 4096
    assert "max_tokens" not in ov.bodies[2]
    assert current_output_budget() is None


def test_a_body_that_names_its_own_max_tokens_keeps_it() -> None:
    ov = _OV()
    body = {"role": "reason", "max_tokens": 512}
    with output_budget(8192):
        post_chat(body, egress=EG, post=ov)
    assert ov.bodies[0]["max_tokens"] == 512
    assert body == {"role": "reason", "max_tokens": 512}  # the caller's body is not changed


def test_the_budget_is_bounded() -> None:
    with output_budget(10**9):
        assert current_output_budget() == MAX_OUTPUT_BUDGET
    with output_budget(0):
        assert current_output_budget() == 1
