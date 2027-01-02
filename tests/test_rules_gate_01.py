"""Unit tests for scripts/verify/rules_gate.py (synthetic fixtures only)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "rules_gate", REPO_ROOT / "scripts/verify/rules_gate.py"
)
assert SPEC is not None and SPEC.loader is not None
rules_gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rules_gate)


def test_repo_rules_gate_passes() -> None:
    assert rules_gate.run_repo_checks(REPO_ROOT) == []


def test_self_check_passes() -> None:
    rules_gate.run_self_check()


def test_model_pin_rejects_silent_swap() -> None:
    rules_gate.assert_model_pin("claude-opus-5-6", "claude-opus-5-6")
    with pytest.raises(ValueError, match="model_pin_mismatch"):
        rules_gate.assert_model_pin("claude-opus-5-6", "claude-opus-5-5")
    with pytest.raises(ValueError, match="model_pin_mismatch"):
        rules_gate.assert_model_pin("claude-opus-5-6", "")


def test_live_head_sha_rejects_stale_report() -> None:
    rules_gate.assert_live_head_match("abc1234", "abc1234deadbeef0000000000000000000000000")
    with pytest.raises(ValueError, match="stale_head_sha"):
        rules_gate.assert_live_head_match("1111111", "2222222deadbeef0000000000000000000000000")


def test_pointer_contradiction_and_em_dash_rejected() -> None:
    errs = rules_gate.check_pointer_text(
        "handoff/RULES.md",
        "Pointer without canonical link. Default writers for work Netie Lead starts "
        "are Grok only \u2014 fixed.",
    )
    assert any("CLAUDE.md" in e for e in errs)
    assert any("Duet" in e for e in errs)
    assert any("em dash" in e for e in errs)


def test_bugs_md_escalates_three_open_same_cause() -> None:
    sample = "\n".join([
        "# BUGS",
        "- [open] 2027-01-02 pkg/a.py:10 | synthetic-cause | first instance",
        "- [open] 2027-01-02 pkg/a.py:20 | synthetic-cause | second instance",
        "- [open] 2027-01-02 pkg/a.py:30 | synthetic-cause | third instance",
    ])
    errs = rules_gate.check_bugs_md(sample)
    assert any("synthetic-cause" in e for e in errs)


def test_secret_pattern_caught_in_bugs_or_handoff() -> None:
    errs = rules_gate.check_no_secrets("handoff/LOG.md", "token=ghp_" + "a" * 36)
    assert errs
