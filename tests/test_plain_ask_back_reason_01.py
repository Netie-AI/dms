"""A question back says it is a question back, not that a table was withheld.

TRIAL-01: the Studio printed "This question needs a table this Space has not
granted" under a clarification about void invoices. Both uses shared one reason.
"""

from __future__ import annotations

from dms_executor.plain_path import _envelope, _Loop
from dms_executor.plain_reasons import plain_sentence


def test_several_readings_do_not_claim_a_missing_grant() -> None:
    state = _Loop(
        question="How are we doing?",
        mapped={},
        grants=set(),
        messages=[],
        space_id="sp",
        unmask_columns=set(),
    )
    state.asked = {
        "why": "several_readings",
        "message": "Which one would you like to see?",
        "readings": ["Sales this year", "Money owed to us"],
    }

    env = _envelope(state, space_id="sp", session_id="s")

    shown = " ".join(str(a) for a in env.get("assumptions") or [])
    assert env["abstained"] and env["text"] == "Which one would you like to see?"
    assert not env.get("rows")
    assert "two_readings" in shown and "plain_ask_back" not in shown
    assert "granted" not in plain_sentence("two_readings")
