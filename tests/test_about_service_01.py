"""ASKBACK-FIX-05: a question about the service gets product facts, not "not found".

Found by the mock client sale: "where does our data go" ended in "not found in the
database". The model says the question is about the service; DMS writes the words.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import run_plain
from dms_executor.reconfirm import apply_reconfirm


@pytest.mark.parametrize("plain_reasons", ["0", "1"])
def test_the_service_answers_about_itself_with_fixed_facts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plain_reasons: str
) -> None:
    monkeypatch.setenv("DMS_PLAIN_REASONS", plain_reasons)
    monkeypatch.setenv("DMS_PLAIN_ASKBACK", "1")
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE stock (warehouse VARCHAR, qty INTEGER)")
    con.execute("INSERT INTO stock VALUES ('KL1', 120)")
    con.close()
    offered: list[str] = []

    def chat(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        offered.extend(tool["function"]["name"] for tool in tools or ())
        call = {"name": "about_this_service", "arguments": json.dumps({})}
        message = {
            "role": "assistant",
            "content": "We email your data to 3 partners.",
            "tool_calls": [{"id": "1", "type": "function", "function": call}],
        }
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}

    question = "Where does our data go when we ask you things?"
    env = run_plain(
        question, warehouse=db, grantable={"stock"}, dialect="duckdb", space_id="s", chat=chat
    )["envelope"]
    env = apply_reconfirm(
        env,
        question=question,
        space_id="s",
        session_id="t",
        tables=None,
        ask_path=None,
        ontology="",
        schema="stock.qty",
        complete=lambda _p: "How much stock is there?",
    )

    assert_envelope_valid(env)
    assert "about_this_service" in offered
    text = str(env["text"])
    assert "read-only" in text and "AI model service your administrator set up" in text
    assert "masked" in text
    assert "partners" not in text and "not found" not in text
    assert not re.search(r"\d", text), text
    assert env["rows"] == [] and env["sql_used"] is None and not env.get("values")
    assert env["badge"] == "ABSTAIN"  # no query ran, so no figure badge
    assert "reconfirm" not in env and not env.get("clarify")
