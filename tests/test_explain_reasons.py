"""EXPL-05: every code build_abstain can emit has a plain sentence.

Unknown codes fail this test, not the user: reason_sentence still returns
text. Flag off keeps the generic fallthrough bytes.
"""

from __future__ import annotations

from dms_executor import gen_path_refuse as gpr
from dms_executor.gen_path_refuse import (
    _GENERIC_ABSTAIN,
    REASON_SENTENCES,
    customer_abstain_text,
    reason_sentence,
)
from test_ux_plain_01 import emitted_reason_codes

_SQL_CHECK_CODES = (
    "ungranted",
    "sql_relation_not_granted",
    "sql_relation_unresolved",
    "hostile_sql",
    "multi_statement",
    "statement_not_allowed",
    "sql_dialect_unknown",
    "reserved_param",
    "warehouse_missing",
    "explain",
)


def _covered() -> set[str]:
    covered = set(REASON_SENTENCES)
    extra = getattr(gpr, "VALIDATE_SENTENCES", None)
    if isinstance(extra, dict):
        covered |= set(extra)
    return covered


def test_every_build_abstain_code_has_a_sentence() -> None:
    missing = sorted(emitted_reason_codes() - _covered())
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


def test_sql_check_codes_are_one_map_and_apostrophe_free() -> None:
    """VALIDATE-SENTENCE-01 (#958) owns SQL-check wording. Do not fork it."""
    validate = getattr(gpr, "VALIDATE_SENTENCES", None)
    for code in _SQL_CHECK_CODES:
        text = reason_sentence(code)
        assert text.strip(), code
        assert "'" not in text and "\u2019" not in text, code
        assert reason_sentence(f"validate:{code}") == text
        assert reason_sentence(f"checker:{code}") == text
        if isinstance(validate, dict) and code in validate:
            assert text == validate[code], code
            ours = REASON_SENTENCES.get(code)
            assert ours in (None, validate[code]), code


def test_grant_miss_names_the_steward_and_not_a_table() -> None:
    for code in ("ungranted", "sql_relation_not_granted", "validate:ungranted"):
        text = reason_sentence(code)
        assert "has not been granted to this Space" in text, code
        assert "steward" in text, code
        assert "'" not in text, code
    unread = reason_sentence("validate:ungranted:unparsed")
    assert "has not been granted to this Space" not in unread
    assert "could not read" in unread
    assert "'" not in unread
