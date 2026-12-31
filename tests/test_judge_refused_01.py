"""JUDGE-REFUSED-01: a gate that reads the question's words asks before it withholds.

A mock user on a live database typed "I don't need 2025 on its own", and a right answer was
withheld for naming 2025. ``DMS_JUDGE_GATES=refused`` asks the model check only then.
"""

from __future__ import annotations

from typing import Any

import pytest
from dms_executor import answer_check
from dms_executor.envelope import assert_envelope_valid
from dms_executor.inplace_ask import run_inplace_ask
from test_inplace_peek_01 import _call
from test_join_measured_01 import R, space  # noqa: F401 - pytest fixture
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

SQL = f"SELECT SUM(amount) AS total FROM {R} WHERE amount < 9"
SAID = {"direct_answer": "Those orders come to {f1}.", "figures": [12]}
NAMES_A_YEAR = "what do all orders under nine come to, I do not need 2025 on its own"


def _ask(
    space: Any,  # noqa: F811
    question: str,
    verdict: Any,
) -> tuple[dict[str, Any], int]:
    own, space_id = space
    asked = 0

    def chat(messages: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
        nonlocal asked
        tools = [t["function"]["name"] for t in kw.get("tools") or []]
        if tools == [answer_check.TOOL]:
            asked += 1
            return _call(answer_check.TOOL, verdict)
        ran = any('"rows"' in str(m.get("content")) for m in messages if m.get("role") == "tool")
        return _call("return_answer", SAID) if ran else _call("run_sql", {"sql": SQL})

    out = run_inplace_ask(
        question,
        warehouse=own.lake,
        grantable=set(),
        dialect="duckdb",
        space_id=space_id,
        asker="mei_sg",
        chat=chat,
    )
    env = out.get("envelope") or out
    assert_envelope_valid(env)
    return env, asked


def test_a_right_answer_is_served_when_the_check_agrees(
    space: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(answer_check.FLAG, "refused")
    env, asked = _ask(space, NAMES_A_YEAR, {"answers": True, "why": ""})
    assert env["abstained"] is False, env["text"]
    assert env["rows"] == [{"total": 12}]
    assert "12" in env["text"]
    assert asked == 1


@pytest.mark.parametrize(
    "verdict",
    [{"answers": False, "why": "not limited to 2025"}, {"why": "?"}, {"answers": "yes", "why": ""}],
)
def test_the_refusal_stands_without_a_clear_yes(
    space: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    verdict: dict[str, Any],
) -> None:
    monkeypatch.setenv(answer_check.FLAG, "refused")
    env, asked = _ask(space, NAMES_A_YEAR, verdict)
    assert env["abstained"] is True
    assert env["rows"] == []
    assert "12" not in env["text"]
    assert asked == 1


def test_an_ordinary_answer_costs_no_check(
    space: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(answer_check.FLAG, "refused")
    env, asked = _ask(space, "what do the orders under nine come to", {"answers": False, "why": ""})
    assert env["rows"] == [{"total": 12}]
    assert asked == 0


def test_kill_switch_zero_keeps_the_word_gate(
    space: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(answer_check.FLAG, "0")
    env, asked = _ask(space, NAMES_A_YEAR, {"answers": True, "why": ""})
    assert env["abstained"] is True
    assert asked == 0
