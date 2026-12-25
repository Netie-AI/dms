"""TRIAL-01: a month-by-month answer the model wrote is not "one total" refused.

The trial company asked for sales over the months; the words "total sales" made
the answer's twelve month rows look like a ranking. The SQL says they are a time
series: every grouping key is a calendar period.
"""

from __future__ import annotations

from typing import Any

import pytest
from dms_executor.envelope import build_answer_envelope

QUESTION = "Show total sales, monthly."
ROWS = [{"m": "2026-01", "total": 10}, {"m": "2026-02", "total": 12}]


def _env(sql: str, badge: str, rows: list[dict[str, Any]] = ROWS) -> dict[str, Any]:
    return build_answer_envelope(
        answer_id="ans_1",
        text="Sales by month are in the table.",
        badge=badge,
        abstained=False,
        sql_used=sql,
        rows=rows,
        assumptions=[],
        question=QUESTION,
        ask_mode="live",
        route="sql",
    )


@pytest.mark.parametrize(
    "sql",
    [
        "select strftime(inv_dt, '%Y-%m') as m, sum(total) as total from s group by 1",
        "select date_trunc('month', inv_dt) as m, sum(total) as total from s "
        "group by date_trunc('month', inv_dt)",
        "select year(inv_dt) as y, month(inv_dt) as m, sum(total) as total from s group by y, m",
        "select pay_mth as m, sum(total) as total from s group by pay_mth",
    ],
)
def test_a_time_series_the_model_wrote_is_served(sql: str) -> None:
    env = _env(sql, "AI_SQL_RAN")

    assert env["abstained"] is False, env["text"]
    assert [r["total"] for r in env["rows"]] == [10, 12]


@pytest.mark.parametrize(
    ("sql", "badge"),
    [
        # a ranking by anything but time still answers a different question
        ("select category as m, sum(total) as total from s group by category", "AI_SQL_RAN"),
        (
            "select category, month(inv_dt) as m, sum(total) as total from s group by 1, 2",
            "AI_SQL_RAN",
        ),
        # a stored query was not written for this question
        (
            "select month(inv_dt) as m, sum(total) as total from s group by 1",
            "L2_VALIDATED",
        ),
    ],
)
def test_other_groupings_are_still_stopped(sql: str, badge: str) -> None:
    env = _env(sql, badge)

    assert env["abstained"] is True
    assert "You asked for one total" in env["text"]
