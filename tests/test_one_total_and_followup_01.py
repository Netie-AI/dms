"""ONE-TOTAL-01 and INPLACE-FOLLOWUP-01, both met by a mock user on a live database.

"Orders handled by salespeople in the Penang branch" was refused as a breakdown, and
"and the same for 2025?" was sent to the model without the question before it.
"""

from __future__ import annotations

from typing import Any

import pytest
from dms_executor.envelope import ONE_TOTAL, assert_envelope_valid
from dms_executor.inplace_ask import run_inplace_ask
from dms_executor.plain_path import _EARLIER
from test_inplace_peek_01 import _call
from test_join_measured_01 import C, R, space  # noqa: F401 - pytest fixture
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

TOTAL = f"SELECT SUM(amount) AS total FROM {R} WHERE amount < 9"
ANSWER = {"direct_answer": "Those orders come to {f1}.", "figures": [12]}


def _ask(
    space: Any,  # noqa: F811
    question: str,
    sql: str = TOTAL,
    session: str | None = None,
) -> tuple[dict[str, Any], str]:
    own, space_id = space
    sent: list[str] = []

    def chat(messages: list[dict[str, Any]], **_kw: Any) -> dict[str, Any]:
        sent.append(str(messages[1]["content"]))
        ran = any('"rows"' in str(m.get("content")) for m in messages if m.get("role") == "tool")
        return _call("return_answer", ANSWER) if ran else _call("run_sql", {"sql": sql})

    out = run_inplace_ask(
        question,
        warehouse=own.lake,
        grantable=set(),
        dialect="duckdb",
        space_id=space_id,
        session_id=session,
        asker="mei_sg",
        chat=chat,
    )
    env = out.get("envelope") or out
    assert_envelope_valid(env)
    return env, sent[0]


@pytest.mark.parametrize(
    "question",
    [
        "total amount of orders handled by salespeople in the small shops",
        "how much was ordered by customers under nine",
    ],
)
def test_by_whom_is_answered_with_one_total(space: Any, question: str) -> None:  # noqa: F811
    env, _sent = _ask(space, question)
    assert env["abstained"] is False, env["text"]
    assert env["rows"] == [{"total": 12}]
    assert "12" in env["text"]
    assert ONE_TOTAL in env["text"]


@pytest.mark.parametrize(
    "question",
    [
        "total amount for each customer",
        "top 3 customers by amount",
        "breakdown of the order amount",
    ],
)
def test_several_results_are_not_answered_with_one(space: Any, question: str) -> None:  # noqa: F811
    env, _sent = _ask(space, question)
    assert env["abstained"] is True
    assert env["rows"] == []


def test_a_question_without_groups_gets_no_such_line(space: Any) -> None:  # noqa: F811
    env, _sent = _ask(space, "what do the orders under nine come to")
    assert env["rows"] == [{"total": 12}]
    assert ONE_TOTAL not in env["text"]


def test_a_follow_up_on_a_connected_database_sees_the_question_before(
    space: Any,  # noqa: F811
) -> None:
    _EARLIER.clear()
    _env, first = _ask(space, "what do the orders under nine come to", session="talk")
    assert "earlier_questions" not in first
    _env, second = _ask(space, "and the same for last year?", session="talk")
    assert "what do the orders under nine come to" in second.split("<question>")[0]
    _env, other = _ask(space, "and the same for last year?", session="someone else")
    assert "orders under nine" not in other


def test_a_retried_follow_up_does_not_push_out_the_first_question(
    space: Any,  # noqa: F811
) -> None:
    """Seen with mock users: a follow-up failed, was sent again twice, and the next
    follow-up no longer had the question they all hang on."""
    _EARLIER.clear()
    first = "what do the orders under nine come to"
    _ask(space, first, session="retry")
    for _ in range(4):
        _ask(space, "and for last year?", session="retry")
    _ask(space, "try that again, same as before but for last year", session="retry")
    _env, sent = _ask(space, "and just the north?", session="retry")
    before = sent.split("<question>")[0]
    assert first in before
    assert before.count("and for last year?") == 1
