"""PII-DECIMAL-02 (#272): a ``Decimal`` cell is a number to the PII masker, not text.

A DECIMAL column read where the driver's types are kept (a connected
source's live SELECT, a session follow-up, user SQL) reaches the masker as
``decimal.Decimal``. The masker treated only ``int`` and ``float`` as numbers,
so a Decimal went down the text path, where non-digits are stripped: a total
of 60,000,000.00 read as the ten digits ``6000000000`` and was masked as a
phone number, and E14 then withheld the whole answer. The same figure as a
float was left alone. PII-DECIMAL-01 (#698) fixed decimal text in prose; this
is the typed cell. Asserted on the served envelope (``build_answer_envelope``).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from dms_core.pii import classify_column
from dms_executor.envelope import assert_envelope_valid, build_answer_envelope

SQL = "SELECT region, SUM(amount) AS revenue FROM sales GROUP BY region"


def _served(text: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    env = build_answer_envelope(
        answer_id="ans_decimal_cell",
        text=text,
        badge="L2_VALIDATED",
        sql_used=SQL,
        rows=rows,
        audit_id="aud_decimal_cell",
        as_of="2026-11-30T00:00:00Z",
        ask_mode="live",
    )
    assert_envelope_valid(env)
    return env


def test_a_decimal_total_is_served_not_masked_or_withheld() -> None:
    rows = [
        {"region": "North", "revenue": Decimal("60000000.00")},
        {"region": "South", "revenue": Decimal("1250.50")},
    ]
    env = _served("North revenue is 60,000,000.00 and South is 1,250.50.", rows)
    assert env["abstained"] is False, env.get("text")
    assert env["badge"] == "L2_VALIDATED"
    assert [r["revenue"] for r in env["rows"]] == [Decimal("60000000.00"), Decimal("1250.50")]
    assert "60,000,000.00" in env["text"]
    assert "DMSMASK" not in str(env["text"]) + str(env["rows"])


def test_a_phone_in_a_decimal_typed_column_is_still_masked() -> None:
    # A scale-0 Decimal can be an id or a phone: it keeps the text rules.
    env = _served("North.", [{"region": "North", "contact": Decimal("60123456789")}])
    assert "60123456789" not in str(env["rows"]) + str(env["text"])


@pytest.mark.parametrize(
    "value",
    [Decimal("60000000.00"), Decimal("601234567.89"), Decimal("6012345678.5")],
)
def test_a_decimal_figure_is_not_a_phone(value: Decimal) -> None:
    assert classify_column("total", [float(value)]) is None
    assert classify_column("total", [value]) is None


def test_an_integral_decimal_still_reads_as_an_identifier() -> None:
    # Scale 0 keeps the text rules; a scaled Decimal takes the number path.
    # A 12-digit NRIC shape stays flagged either way, the same as the int.
    assert classify_column("ref", [901010145678]) == "nric"
    assert classify_column("ref", [Decimal("901010145678")]) == "nric"
    assert classify_column("ref", [Decimal("901010145678.00")]) == "nric"
