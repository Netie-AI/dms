"""EXPL-05: every code build_abstain can emit has a plain sentence.

Unknown codes fail this test, not the user: reason_sentence still returns
text. Flag off keeps the generic fallthrough bytes.
"""

from __future__ import annotations

from dms_executor.gen_path_refuse import (
    _GENERIC_ABSTAIN,
    REASON_SENTENCES,
    customer_abstain_text,
    reason_sentence,
)
from test_ux_plain_01 import emitted_reason_codes


def test_every_build_abstain_code_has_a_sentence() -> None:
    missing = sorted(emitted_reason_codes() - set(REASON_SENTENCES))
    assert not missing, missing
    for code, sentence in REASON_SENTENCES.items():
        assert sentence.strip(), code
        assert code not in sentence, code


def test_unknown_code_returns_a_sentence_not_a_raise() -> None:
    text = reason_sentence("not_a_real_code_xyz")
    assert text.strip()
    assert text == _GENERIC_ABSTAIN
    assert reason_sentence("").strip()
    assert reason_sentence("unverified_join:cte_over_join").startswith("The query joins")


def test_flag_off_fallthrough_stays_generic(monkeypatch) -> None:
    monkeypatch.delenv("DMS_EXPLAIN", raising=False)
    generic = customer_abstain_text("submit_failed")
    assert generic == _GENERIC_ABSTAIN
    named = customer_abstain_text("unknown_measure: no measure named 'profit'")
    assert "gap:" in named
    assert "profit" in named


def test_flag_on_replaces_generic_fallthrough(monkeypatch) -> None:
    monkeypatch.setenv("DMS_EXPLAIN", "1")
    text = customer_abstain_text("submit_failed")
    assert text != _GENERIC_ABSTAIN
    assert "could not be submitted" in text.lower()
    assert "submit_failed" not in text
    # Named gaps keep the gap token so hard rule 10 still holds.
    named = customer_abstain_text("unknown_measure: no measure named 'profit'")
    assert "gap:" in named
