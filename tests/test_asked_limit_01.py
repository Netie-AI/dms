"""ASKED-LIMIT-01: a number the asker typed is not an invented figure.

"How many orders were worth more than 10,000?" ran the right query, returned 10 and
was withheld, because the answer repeated the question's 10,000 and no row holds it.
"""

from __future__ import annotations

from typing import Any

import pytest
from dms_executor.envelope import ASKED_LIMIT, assert_envelope_valid, build_answer_envelope

ASK = "How many orders were worth more than 10,000 after discount?"
SQL = (
    "SELECT COUNT(*) AS n FROM (SELECT order_id FROM bronze.lines GROUP BY order_id "
    "HAVING SUM(price * qty) > 10000) AS t"
)


def _env(text: str, *, question: str = ASK, sql: str = SQL, n: int = 10) -> dict[str, Any]:
    env = build_answer_envelope(
        answer_id="a1",
        audit_id="au1",
        text=text,
        badge="AI_SQL_RAN",
        values=[{"id": "v0", "value": float(n), "label": "n"}],
        rows=[{"n": n}],
        sql_used=sql,
        question=question,
    )
    assert_envelope_valid(env)
    return env


def test_the_askers_own_limit_is_kept_beside_the_figure() -> None:
    env = _env("10 orders were worth more than 10,000 after discount.")
    assert not env["abstained"]
    assert env["text"] == "10 orders were worth more than 10,000 after discount."
    assert env["rows"] == [{"n": 10}]
    assert [v["value"] for v in env["values"] if v["label"] == ASKED_LIMIT] == [10000.0]
    assert env["values"][0]["value"] == 10.0  # the answer still comes first


def test_a_limit_written_without_a_comma_in_the_question() -> None:
    env = _env("10 orders were above 10,000.", question="orders worth more than 10000?")
    assert not env["abstained"]


@pytest.mark.parametrize(
    ("text", "question", "sql"),
    [
        # another number the model made up
        ("10 orders were worth more than 12,500.", ASK, SQL),
        ("10 orders above 10,000 brought in 410,220.50.", ASK, SQL),
        # the limit offered as the answer, with no returned figure beside it
        ("The total is 10,000.", ASK, SQL),
        # typed by the asker, but the query did not use it
        ("10 orders were worth more than 10,000.", ASK, "SELECT COUNT(*) AS n FROM bronze.lines"),
        # used by the query, but never typed by the asker
        ("10 orders were worth more than 10,000.", "How many large orders are there?", SQL),
        # an equality is a looked-up value, not a limit
        (
            "10 orders cost 10,000.",
            "Which orders cost 10,000?",
            "SELECT COUNT(*) AS n FROM bronze.lines WHERE price = 10000",
        ),
    ],
)
def test_every_other_loose_number_is_still_withheld(text: str, question: str, sql: str) -> None:
    env = _env(text, question=question, sql=sql)
    assert env["abstained"]
    assert not env["rows"] and not env["values"]
