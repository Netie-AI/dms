"""YEAR-RANGE-01: two named years written as one date range are both in the query."""

from __future__ import annotations

from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid, build_answer_envelope
from dms_executor.sql_currency import bounded_years

ASK = "What was revenue in 1996 and in 1997?"
ROWS = [{"year": 1996, "revenue": 208083.97}, {"year": 1997, "revenue": 617085.2}]
SELECT = "SELECT year(o.d) AS year, SUM(o.x) AS revenue FROM bronze.orders o"
BOTH = "WHERE o.d >= TIMESTAMP '1996-01-01' AND o.d < TIMESTAMP '1998-01-01'"


def _env(where: str, question: str = ASK) -> dict[str, Any]:
    env = build_answer_envelope(
        answer_id="a1",
        audit_id="au1",
        text="Revenue was 208,083.97 in 1996 and 617,085.20 in 1997.",
        badge="AI_SQL_RAN",
        values=[
            {"id": f"v{i}", "value": r["revenue"], "label": "revenue"} for i, r in enumerate(ROWS)
        ],
        rows=[dict(r) for r in ROWS],
        sql_used=f"{SELECT} {where} GROUP BY 1 ORDER BY 1",
        question=question,
    )
    assert_envelope_valid(env)
    return env


def test_both_years_are_served_when_the_range_covers_them() -> None:
    env = _env(BOTH)
    assert not env["abstained"]
    assert "617,085.20" in env["text"] and env["rows"] == ROWS


@pytest.mark.parametrize(
    "where",
    [
        "",  # all history
        "WHERE o.d >= TIMESTAMP '1996-01-01'",  # open ended
        "WHERE o.d >= TIMESTAMP '1996-01-01' AND o.d < TIMESTAMP '1999-01-01'",  # 1998 too
        "WHERE o.d >= TIMESTAMP '1996-01-01' AND o.d < TIMESTAMP '1998-12-01'",  # part of 1998
        "WHERE o.d >= TIMESTAMP '1996-01-01' OR o.d < TIMESTAMP '1998-01-01'",
        "WHERE o.d >= TIMESTAMP '1996-01-01' AND o.due < TIMESTAMP '1998-01-01'",
    ],
)
def test_any_other_span_is_still_withheld(where: str) -> None:
    env = _env(where)
    assert env["abstained"] and not env["rows"]


@pytest.mark.parametrize(
    ("where", "years"),
    [
        (BOTH, {1996, 1997}),
        ("WHERE o.d BETWEEN DATE '1996-01-01' AND DATE '1997-12-31'", {1996, 1997}),
        ("WHERE o.d >= DATE '1996-02-01' AND o.d < DATE '1998-01-01'", set()),
        ("WHERE NOT (o.d >= DATE '1996-01-01' AND o.d < DATE '1998-01-01')", set()),
        ("WHERE o.d > DATE '1996-01-01' AND o.d < DATE '1998-01-01'", set()),
    ],
)
def test_bounded_years(where: str, years: set[int]) -> None:
    assert bounded_years(f"{SELECT} {where} GROUP BY 1") == years
