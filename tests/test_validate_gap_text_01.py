"""F-TBD-23 VALIDATE-GAP-TEXT-01: what #958 (VALIDATE-SENTENCE-01) left generic.

#958 names every code the SQL check returns. Two ``validate:`` reasons were still
wrong on main 84a9c27b:

- ``validate:keep_gt_empty`` (generative lane, threshold filter left no row) fell
  to the generic "cannot certify" sentence.
- ``validate:ungranted:file`` (the query read a file) was told as a grant miss,
  which sends the user to a steward for a grant that would not help.

The guard reads every literal ``validate:<code>`` the executor writes, not only
the SQL check's returns, so a new literal reason without a sentence fails CI.
No model is called (PROVIDER: none).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from dms_executor.gen_path_refuse import UNGRANTED_TEXT, customer_abstain_text

_EXEC = Path(__file__).resolve().parents[1] / "packages" / "executor" / "dms_executor"
_GENERIC = customer_abstain_text("no_such_reason_at_all")
_LITERAL = re.compile(r"validate:([a-z][a-z_]*)(?::([a-z_]+))?")


def _literal_validate_reasons() -> set[str]:
    found: set[str] = set()
    for path in sorted(_EXEC.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if _LITERAL.fullmatch(node.value):
                    found.add(node.value)
    return found


def test_the_scan_finds_the_literal_reasons() -> None:
    """The guard can fail: a scan that finds nothing would pass it."""
    assert "validate:keep_gt_empty" in _literal_validate_reasons()


@pytest.mark.parametrize("reason", sorted(_literal_validate_reasons()))
def test_every_literal_validate_reason_has_a_named_sentence(reason: str) -> None:
    text = customer_abstain_text(reason)
    assert text != _GENERIC, f"{reason} renders the generic sentence"
    assert "No figure was returned." in text, reason


@pytest.mark.parametrize("prefix", ["validate:", "checker:"])
def test_threshold_filter_that_left_no_row_says_so(prefix: str) -> None:
    text = customer_abstain_text(f"{prefix}keep_gt_empty")
    assert text != _GENERIC
    assert "could not confirm that any row it returned is above the threshold" in text
    # A renamed measure column makes ``_rows_gt`` drop rows unread, so the
    # sentence cannot say that none passed.
    assert "no row passed" not in text
    assert "keep_gt_empty" not in text


@pytest.mark.parametrize("reason", ["validate:ungranted:file", "checker:ungranted:file"])
def test_file_read_is_not_told_as_a_grant_miss(reason: str) -> None:
    text = customer_abstain_text(reason)
    assert text != UNGRANTED_TEXT, "a file read sent the user to a steward for a grant"
    assert "read a file" in text
    assert "'" not in text, "name_echo: no apostrophes in check sentences"


def test_a_real_grant_miss_still_gets_the_grant_sentence() -> None:
    for reason in ("validate:ungranted", "validate:ungranted:shipments", "ungranted"):
        assert customer_abstain_text(reason) == UNGRANTED_TEXT, reason
        assert "shipments" not in customer_abstain_text(reason)
