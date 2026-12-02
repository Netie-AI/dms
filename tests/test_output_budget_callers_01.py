"""F-TBD-89: every reasoning-role caller that answers in JSON binds an output budget.

Lane B's audit: the judge (qualifier_ai), loop_call, join_repair,
compile_honour and the arbiter's shape check (shape_check) all sent no
``max_tokens``, so OpenVault held its default of 1024 and a reasoning model's
JSON came back cut (live F4/W1, finish_reason=length). Each now binds
``JSON_REPLY_BUDGET`` with ``output_budget`` around its transport, injected or
default, and ``post_chat`` sends it. The judge's answer-path effect is asserted
on ``POST /v1/chat/ask`` in ``test_judge_tokens_01``. This file pins the
wiring of the other four.
"""

from __future__ import annotations

from typing import Any

import pytest
from dms_core.ov_chat import JSON_REPLY_BUDGET, current_output_budget
from pydantic import BaseModel


def _seen() -> tuple[list[int | None], Any]:
    seen: list[int | None] = []

    def transport(_body: dict[str, Any]) -> dict[str, Any]:
        seen.append(current_output_budget())
        return {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}

    return seen, transport


def test_the_budget_is_unbound_outside_a_call() -> None:
    assert current_output_budget() is None
    assert 1024 < JSON_REPLY_BUDGET <= 32000


def test_loop_call_binds_the_budget() -> None:
    from dms_executor.loop_call import LoopCallError, structured_call

    class _Reply(BaseModel):
        ok: bool

    seen, transport = _seen()
    with pytest.raises(LoopCallError):
        structured_call(
            role="reason",
            schema_name="Probe",
            model=_Reply,
            system="s",
            user={"q": "x"},
            transport=transport,
        )
    assert seen == [JSON_REPLY_BUDGET]
    assert current_output_budget() is None


def test_join_repair_binds_the_budget() -> None:
    from dms_executor.join_repair import _generate

    seen, transport = _seen()
    assert _generate("SELECT 1 FROM t", "unverified_join:fan_trap", transport) is None
    assert seen == [JSON_REPLY_BUDGET]


def test_compile_honour_binds_the_budget() -> None:
    from dms_executor.compile_honour import _send

    seen, transport = _seen()
    _send({"messages": []}, transport)
    assert seen == [JSON_REPLY_BUDGET]


def test_shape_check_binds_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.shape_check import check_answer_shape

    monkeypatch.setenv("DMS_SHAPE_CHECK", "1")
    seen, transport = _seen()
    check_answer_shape(
        "How many SKUs?",
        "SELECT COUNT(*) AS n FROM inventory",
        rows=[{"n": 7}],
        columns=[{"name": "n", "type": "BIGINT"}],
        row_count=1,
        transport=transport,
    )
    assert seen == [JSON_REPLY_BUDGET]
