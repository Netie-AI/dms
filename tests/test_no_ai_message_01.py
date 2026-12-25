"""NO-AI-MESSAGE-01: when the model does not answer, say so, and give no figure."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_core.ov_chat import OvCallError
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import run_plain

SENTENCE = "The AI model did not answer, so no figure was worked out and none was made up."


def _no_model(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
    raise OvCallError("ov_http_503", status=503)


@pytest.mark.parametrize("plain_reasons", ["0", "1"])
def test_model_failure_says_the_ai_did_not_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plain_reasons: str
) -> None:
    monkeypatch.setenv("DMS_PLAIN_REASONS", plain_reasons)
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE stock (warehouse VARCHAR, qty INTEGER)")
    con.execute("INSERT INTO stock VALUES ('KL1', 120)")
    con.close()

    result = run_plain(
        "How much stock is in each warehouse?",
        warehouse=db,
        grantable={"stock"},
        dialect="duckdb",
        space_id="s",
        chat=_no_model,
    )

    env = result["envelope"]
    text = str(env["text"])
    if plain_reasons == "1":
        assert "could not reach the AI service" in text
    else:
        assert text.startswith(SENTENCE)
    assert not re.search(r"\d", text), text
    assert env["abstained"] is True and env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and not env.get("values")
    assert_envelope_valid(env)


class TenantBudgetDenied(OvCallError):
    """The name dms_core.ov_chat gives a budget refusal (HARNESS-BUDGET-01)."""


def _no_budget(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
    raise TenantBudgetDenied("tenant_budget_denied")


@pytest.mark.parametrize("plain_reasons", ["0", "1"])
def test_used_up_budget_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plain_reasons: str
) -> None:
    monkeypatch.setenv("DMS_PLAIN_REASONS", plain_reasons)
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE stock (warehouse VARCHAR, qty INTEGER)")
    con.execute("INSERT INTO stock VALUES ('KL1', 120)")
    con.close()

    env = run_plain(
        "How much stock is in each warehouse?",
        warehouse=db,
        grantable={"stock"},
        dialect="duckdb",
        space_id="s",
        chat=_no_budget,
    )["envelope"]

    text = str(env["text"])
    assert "limit of AI calls is used up" in text
    assert "120" not in text and "KL1" not in text
    assert env["abstained"] is True and env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and not env.get("values")
    assert_envelope_valid(env)
