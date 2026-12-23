"""ASKBACK-FIX-02: a Yes/No is offered only when Yes would do something, and No is true.

Found by the mock client sale: an abstain carried a Yes/No with an empty suggestion,
and No answered "not found in the database" when no query had run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from dms_executor.abstain import build_abstain
from dms_executor.envelope import assert_envelope_valid
from dms_executor.reconfirm import (
    _reset_reconfirm,
    apply_reconfirm,
    decline_envelope,
    take_pending,
)


@pytest.fixture(autouse=True)
def _reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_PIPELINE_FAILURE_JSONL", str(tmp_path / "failures.jsonl"))
    monkeypatch.delenv("DMS_REPLY_HYGIENE", raising=False)
    _reset_reconfirm()


def _offer(suggestion: str, sql: str | None = None) -> dict[str, Any]:
    env = build_abstain(
        reason="unknown_measure",
        question="what is the mauve widget total",
        stage="test",
        answer_id="ans_t",
        sql=sql,
        sql_used=sql,
        text="I could not complete a query for this question.",
        rows=[],
        assumptions=["unknown_measure"],
        route="abstain",
        ask_mode="live",
    )
    return apply_reconfirm(
        env,
        question="what is the mauve widget total",
        space_id="sp",
        session_id="ses",
        tables=None,
        ask_path=None,
        ontology="",
        schema="inventory.quantity",
        complete=lambda _prompt: suggestion,
    )


def test_no_suggestion_means_no_yes_no() -> None:
    out = _offer("")
    assert_envelope_valid(out)
    assert "token" not in out["reconfirm"]  # no token, so no Yes and no No
    assert out["reconfirm"]["reason_code"]
    assert out["abstained"] is True
    assert out["rows"] == []
    assert out["text"] == "I could not complete a query for this question."


@pytest.mark.parametrize(
    ("sql", "found_claim"),
    [(None, False), ("SELECT quantity FROM inventory WHERE sku = 'mauve'", True)],
)
def test_no_says_not_found_only_after_a_query_ran(sql: str | None, found_claim: bool) -> None:
    out = _offer("closest stock question", sql)
    pending = take_pending(out["reconfirm"]["token"])
    assert pending is not None
    declined = decline_envelope(pending)
    assert_envelope_valid(declined)
    assert declined["abstained"] is True
    assert declined["rows"] == []
    assert ("not found in the database" in declined["text"]) is found_claim
    if not found_claim:
        assert "Nothing was looked up" in declined["text"]
