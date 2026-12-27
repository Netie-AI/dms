"""SIGNED-CALLS-01: a model may want back what it sent beside a call for a tool.

Gemini 3 signs the first call of an answer. It refuses the whole conversation (HTTP 400) when
that signature does not come back, also when another model made the call. Some other providers
refuse a field they do not know. OpenVault picks the model for each turn and stops at a 400.
On 27 Dec 2026 three of five plain questions to a live DMS ended with "I could not reach the
AI service", and the other two got the fallback text instead of the model's own answer.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from dms_core.ov_chat import UNSIGNED, Egress, OvCallError, Sends, post_chat
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import reset_cache, run_plain

SIGNED = {
    "google": {
        "thought_signature": "ErcBCrQBAVjVB3vIYukgK7X+aK1NCudqs0lPW6VssCstbJXNLILgb+eHuSguaY8E"
    }
}
REFUSED = {
    "error": {
        "message": "request rejected by upstream (non-retryable)",
        "type": "openvault_non_retryable",
    }
}
EG = Egress(role="sql", sends=frozenset({Sends.QUESTION}))


def _use(name: str, args: dict[str, Any], **beside: Any) -> dict[str, Any]:
    call = {
        "id": "t1",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
        **beside,
    }
    return {
        "choices": [
            {
                "message": {"role": "assistant", "content": None, "tool_calls": [call]},
                "finish_reason": "tool_calls",
            }
        ]
    }


def _firsts(body: dict[str, Any]) -> list[Any]:
    """What stands beside the first call of each answer that is sent back."""
    return [
        m["tool_calls"][0].get("extra_content")
        for m in body.get("messages") or []
        if m.get("tool_calls")
    ]


class OneModel:
    """OpenVault with one model behind it.

    ``gemini`` wants its signature back. ``strict`` refuses a field it does not know.
    """

    def __init__(self, model: str, answers: list[dict[str, Any]]) -> None:
        self.model, self.answers, self.bodies = model, list(answers), []

    def __call__(self, _url: str, **how: Any) -> httpx.Response:
        body = json.loads(json.dumps(how["json"]))
        self.bodies.append(body)
        beside = _firsts(body)
        if (self.model == "gemini" and None in beside) or (self.model == "strict" and any(beside)):
            return httpx.Response(400, json=REFUSED)
        return httpx.Response(200, json=self.answers.pop(0))


@pytest.fixture(autouse=True)
def _vault(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENVAULT_API_KEY", "ov_test_signed_01")
    monkeypatch.setenv("OPENVAULT_URL", "http://ov.invalid")
    monkeypatch.delenv("DMS_LLM_DIRECT", raising=False)
    reset_cache()


@pytest.mark.parametrize("signs", [True, False], ids=["signed", "made by another model"])
def test_a_question_that_needs_a_query_is_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signs: bool
) -> None:
    db = tmp_path / "t.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table people (full_name text, qty integer)")
    con.execute("insert into people values ('Ada Lovelace', 2), ('Bea Miles', 5)")
    con.commit()
    con.close()
    beside = {"extra_content": SIGNED} if signs else {}
    said = {
        "direct_answer": "The quantities are 2 and 5.",
        "explanation": "none",
        "chart_hint": "none",
        "caveats": "none",
        "figures": [2, 5],
    }
    model = OneModel(
        "gemini",
        [
            _use("run_sql", {"sql": "select qty from people"}, **beside),
            _use("return_answer", said, **beside),
            _use("list_quantities", {"quantities": [2, 5]}, **beside),
        ],
    )
    monkeypatch.setattr(httpx, "post", model)
    got = run_plain(
        "Which quantities do we have?", warehouse=db, grantable={"people"}, dialect="sqlite"
    )
    assert got["abstained"] is False and "2 and 5" in got["text"]
    assert [row["qty"] for row in got["rows"]] == [2, 5]
    assert_envelope_valid(got["envelope"])
    assert _firsts(model.bodies[1]) == [SIGNED if signs else UNSIGNED]


def test_a_model_that_knows_no_signature_is_asked_without_it() -> None:
    model = OneModel("strict", [_use("return_answer", {})])
    body = {
        "role": "sql",
        "messages": [
            _use("run_sql", {}, extra_content=SIGNED)["choices"][0]["message"],
            {"role": "tool", "tool_call_id": "t1", "content": "[]"},
        ],
    }
    before = json.dumps(body)
    post_chat(body, egress=EG, post=model)
    assert [_firsts(b) for b in model.bodies] == [[SIGNED], [None]]
    assert json.dumps(body) == before, "the caller's own conversation stays as it is"


def test_what_is_refused_for_another_reason_is_asked_no_more_than_that() -> None:
    called = [
        {
            "role": "assistant",
            "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": "run_sql", "arguments": "{}"}}
            ],
        }
    ]
    for messages, times in ((called, 2), ([{"role": "user", "content": "hello"}], 1)):
        sent: list[Any] = []

        def refuse(_url: str, _sent: list[Any] = sent, **how: Any) -> httpx.Response:
            _sent.append(how["json"])
            return httpx.Response(400, json=REFUSED)

        with pytest.raises(OvCallError, match="ov_http_400"):
            post_chat({"role": "sql", "messages": messages}, egress=EG, post=refuse)
        assert len(sent) == times
