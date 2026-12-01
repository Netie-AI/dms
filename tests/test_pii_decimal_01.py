"""PII-DECIMAL-01: a decimal figure in the answer text is never masked as an account.

Live on 2026-11-30 the answer "outbound_share_pct=40.1119776044791" reached the
buyer as "40.DMSMASK_account_01": the 13 digits after the point pass the Luhn
check, so the free-text digit-run rule took them for a card. Digits on either
side of a decimal point are one number. A real card number in prose stays
masked. Asserted on the served envelope (``build_answer_envelope``).
"""

from __future__ import annotations

import pytest
from dms_executor.envelope import build_answer_envelope

SHARE = 2006 / 5001 * 100  # 40.1119776044791: the fraction digits pass Luhn


def _served(text: str, rows: list[dict]) -> dict:
    env = build_answer_envelope(
        answer_id="ans_decimal",
        text=text,
        badge="L2_VALIDATED",
        sql_used="SELECT 1",
        rows=rows,
        audit_id="aud_decimal",
        as_of="2026-11-30T00:00:00Z",
        ask_mode="live",
    )
    assert env["abstained"] is False, env.get("text")
    return env


@pytest.mark.parametrize(
    "figure",
    [
        f"{SHARE}",  # fraction digits pass Luhn
        "1234567897.25",  # integer part is a Luhn-valid 10-digit run
        "0.4111111111111111",
    ],
)
def test_a_decimal_figure_stays_visible(figure: str) -> None:
    text = f"Found 1 row(s). - outbound_share_pct={figure}"
    env = _served(text, [{"outbound_share_pct": float(figure)}])
    assert figure in env["text"]
    assert "DMSMASK" not in env["text"]


def test_a_card_number_in_prose_is_still_masked() -> None:
    env = _served("Card on file 4111111111111111 was charged.", [{"n": 1}])
    assert "4111111111111111" not in env["text"]
    assert "DMSMASK_account_" in env["text"]


def test_a_card_number_ending_a_sentence_is_still_masked() -> None:
    env = _served("The card was 4111111111111111.", [{"n": 1}])
    assert "4111111111111111" not in env["text"]
    assert "DMSMASK_account_" in env["text"]
