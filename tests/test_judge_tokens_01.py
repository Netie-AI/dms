"""JUDGE-TOKENS-01 (#647): the judge names its output budget, so its verdict is not cut off.

A2's live 15 on the VM at 770c81b5 (which has JUDGE-PARSE-01): F4 and W1 were
still ``judge_unparseable``. JUDGE-PARSE-01's record in the VM's
``/tmp/dms-pipeline-failures.jsonl`` names the shape: ``finish_reason:
length``, 1,336 and 1,133 characters, six braces opened and five closed. The
reply was cut at its token cap, so no parser could read it. The judge body
named no ``max_tokens``, so OpenVault reserved its default of 1024 output
tokens, and a reasoning model spends most of those before the reply.

The provider below does what that path does: it stops at the body's
``max_tokens``, or 1024 when none is named, after hidden reasoning. Asserted
on ``POST /v1/chat/ask`` (rules 10/10a).

F-TBD-89: the budget is now bound with ``dms_core.ov_chat.output_budget``
around the judge's transport, and ``post_chat`` sends it. The provider below
reads it from there, as OpenVault would receive it.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

import pytest
import test_judge_parse_01 as jp
from dms_core.ov_chat import current_output_budget
from dms_executor import qualifier_ai

#: OpenVault's reservation when the body names none (ratelimit.DEFAULT_MAX_OUTPUT_TOKENS).
OV_DEFAULT_MAX_TOKENS = 1024
#: Hidden reasoning a ``reason``-role model spends before its visible reply.
REASONING_TOKENS = 760
CHARS_PER_TOKEN = 4

#: An honored verdict about as long as the live cut replies (1,133 to 1,336 chars).
LONG_HONORED = {
    "requirements": [
        {
            "requirement": f"the answer counts each SKU in inventory exactly once ({n})",
            "verdict": "honored",
            "sql_fragment": "COUNT(DISTINCT sku)",
            "column": "sku",
            "literal": None,
        }
        for n in range(1, 8)
    ],
    "suggested_question": None,
    "fixed_sql": None,
}


def _provider(bodies: list[dict[str, Any]]) -> Any:
    def reply() -> dict[str, Any]:
        body = bodies[-1]
        # What post_chat sends: the body's own max_tokens, else the bound budget.
        budget = int(body.get("max_tokens") or current_output_budget() or OV_DEFAULT_MAX_TOKENS)
        visible = max(0, budget - REASONING_TOKENS) * CHARS_PER_TOKEN
        text = json.dumps(LONG_HONORED)
        if len(text) > visible:
            return jp._chat(text[:visible], finish="length")
        return jp._chat(text)

    return reply


def _record_bodies(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    bodies: list[dict[str, Any]] = []
    real = qualifier_ai.request_body

    def recorded(**kwargs: Any) -> dict[str, Any]:
        body = real(**kwargs)
        bodies.append(body)
        return body

    monkeypatch.setattr(qualifier_ai, "request_body", recorded)
    return bodies


def test_the_long_verdict_is_longer_than_the_default_budget_leaves() -> None:
    """The danger is real: at OpenVault's default this reply is cut."""
    visible = (OV_DEFAULT_MAX_TOKENS - REASONING_TOKENS) * CHARS_PER_TOKEN
    assert 1_000 < len(json.dumps(LONG_HONORED)), len(json.dumps(LONG_HONORED))
    assert len(json.dumps(LONG_HONORED)) > visible


def test_the_judge_body_names_its_output_budget(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bodies = _record_bodies(monkeypatch)
    env, db, executed = jp._ask(monkeypatch, tmp_path, _provider(bodies))
    assert bodies, "the judge was not asked"
    # F-TBD-89: the budget rides on output_budget, not on the body.
    assert "max_tokens" not in bodies[-1]
    # The whole verdict came back, so the answer is served: rows and text.
    assert env["abstained"] is False, (env.get("abstain_reason"), env.get("text"))
    expected = jp._count(db)
    assert env["rows"] == [{"sku_count": expected}]
    assert executed == [jp.SQL]
    assert str(expected) in str(env.get("text") or ""), env.get("text")
    assert "could not run the answer check" not in str(env.get("text") or "")
    assert not [r for r in jp._records(tmp_path) if r.get("stage") == "judge_unparseable"]


def test_without_a_named_budget_the_cut_verdict_serves_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The live F4/W1 shape, reproduced: a cut reply abstains and is recorded as length."""
    bodies = _record_bodies(monkeypatch)
    real = qualifier_ai.request_body

    def unbudgeted(**kwargs: Any) -> dict[str, Any]:
        body = real(**kwargs)
        bodies[-1] = body
        return body

    monkeypatch.setattr(qualifier_ai, "request_body", unbudgeted)
    monkeypatch.setattr(qualifier_ai, "output_budget", lambda _n: contextlib.nullcontext())
    bodies.append({})
    env, _db, executed = jp._ask(monkeypatch, tmp_path, _provider(bodies))
    assert env["abstained"] is True
    assert env["rows"] == [] and env["values"] == []
    assert executed == []
    assert "could not run the answer check" in str(env.get("text") or "")
    (record,) = [r for r in jp._records(tmp_path) if r.get("stage") == "judge_unparseable"]
    assert record["finish_reason"] == "length"
    assert record["open_braces"] > record["close_braces"]
