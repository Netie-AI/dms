"""CURRENCY-TOTALS-01: one total per currency is the total, and a breakdown still is not."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid, build_answer_envelope
from dms_executor.plain_figures import _display

ASK = "What is the total invoiced?"
SQL = "SELECT split_part(t, ' ', 1) AS k, SUM(x) AS total FROM bronze.invoices GROUP BY 1"


def _env(rows: list[dict[str, Any]], badge: str = "AI_SQL_RAN") -> dict[str, Any]:
    env = build_answer_envelope(
        answer_id="a1",
        audit_id="au1",
        text="Invoiced in total: RM 1200 and SGD 500.",
        badge=badge,
        values=[
            {"id": f"v{i}", "value": r["total"], "label": "total"} for i, r in enumerate(rows)
        ],
        rows=[dict(r) for r in rows],
        sql_used=SQL,
        question=ASK,
    )
    assert_envelope_valid(env)
    return env


@pytest.mark.parametrize(
    "rows",
    [
        [{"currency": "RM", "total": 1200}, {"currency": "SGD", "total": 500}],
        [{"k": "MYR", "total": "1200.00"}, {"k": "SGD", "total": "500.00"}],
        [{"k": "RM", "total": 1200, "invoices": 2}, {"k": "SGD", "total": 500, "invoices": 2}],
    ],
)
def test_the_total_in_each_currency_is_served(rows: list[dict[str, Any]]) -> None:
    env = _env(rows)
    assert not env["abstained"] and env["rows"] == rows
    assert "RM 1200 and SGD 500" in env["text"]


@pytest.mark.parametrize(
    "rows",
    [
        [{"client": "Kedai", "total": 1200}, {"client": "Acme", "total": 500}],
        [{"k": "RM", "total": 1200}, {"k": "MYR", "total": 500}],  # one currency, split
        [{"k": "RM", "total": 1200}, {"k": "", "total": 500}],
        [
            {"k": "RM", "client": "Kedai", "total": 1200},
            {"k": "SGD", "client": "Acme", "total": 500},
        ],
    ],
)
def test_any_other_breakdown_is_still_withheld(rows: list[dict[str, Any]]) -> None:
    env = _env(rows)
    assert env["abstained"] and not env["rows"]


@pytest.mark.parametrize(
    ("value", "shown"),
    [("1200.0", "1200"), ("1200.00", "1200"), ("-3.0", "-3"), ("1E+3", "1000"), ("8.5", "8.50")],
)
def test_a_whole_figure_shows_no_empty_decimals(value: str, shown: str) -> None:
    assert _display(Decimal(value)) == shown
