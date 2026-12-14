"""OFFTOPIC-ASKBACK-01 (dms#975, parent #178): a question that is not about the Space's data.

``DMS_ASKBACK_OFFTOPIC=1`` (with ``DMS_ASKBACK_CARDS=1``): the model says whether the question
is about this Space. When it is not, the asker gets one plain sentence and up to three
questions the Space can answer, each a card whose pick runs through every gate. Founder
decision 2026-12-04: ask back, never guess, never a general-knowledge answer (even when the
model volunteers one), never a figure, a value, or a green badge.

Every test asserts the envelope from POST /v1/chat/ask (rule 10a, ``assert_envelope_valid``)
and its rendered text (rule 10).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from test_askback_cards_01 import (
    _BY_QTY,
    _BY_VALUE,
    _abstain,
    _ask,
    _client,
    _db,
    _labels,
    _model_read_ungranted,
    _pick,
    _reset,  # noqa: F401  autouse: DMS_ASKBACK_CARDS=1, DMS_ASKBACK_PICK=1, clean stores
)
from test_askback_cards_01 import _Cortex as _CardsCortex

#: The text the live stack returned before this ticket (DMS e7960da).
_LIVE_REFUSED = (
    "I cannot certify an ontology-grounded query for that question "
    "(gap: insights_refused), so I am not executing one."
)
_LEAD = "That question is not about the data in this Space, so I did not run a query."
_PARIS = "The capital of France is Paris."
_FRANCE = "What is the capital of France?"
_GIBBERISH = "asdf qwer zxcv"
_WRONG_SPACE = "What was our total payroll cost last quarter?"
_LATE = "SELECT ref FROM shipments WHERE delivered > due"
_INTERNAL = ("insights_refused", "gap:", "GEN-01", "unspecified", "reconfirm")


class _Cortex(_CardsCortex):
    """The OpenVault ``reason`` chat, with the model's ``about_space`` verdict."""

    def __init__(
        self,
        readings: list[dict[str, str]] | None,
        *,
        about_space: Any = False,
        general_answer: str | None = None,
    ) -> None:
        super().__init__(readings)
        self.about_space = about_space
        self.general_answer = general_answer

    def transport(self, body: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        reply = super().transport(body, **kwargs)
        payload = json.loads(reply["choices"][0]["message"]["content"])
        if self.about_space is not None:
            payload["about_space"] = self.about_space
        if self.general_answer is not None:
            payload["general_answer"] = self.general_answer
        reply["choices"][0]["message"]["content"] = json.dumps(payload)
        return reply


@pytest.fixture(autouse=True)
def _flags(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DMS_ASKBACK_OFFTOPIC", "1")
    yield


def _assert_no_data_answer(env: dict[str, Any]) -> None:
    """No general-knowledge answer anywhere, and never a value, row, SQL, source, token, badge."""
    assert env["badge"] == "ABSTAIN" and env["abstained"] is True
    assert env["rows"] == [] and env["values"] == [] and env["sql_used"] is None
    assert not env.get("drillthrough_token")
    rest = {k: v for k, v in env.items() if k != "question"}
    assert "Paris" not in json.dumps(rest), "never a general-knowledge answer"


def _assert_offtopic_envelope(env: dict[str, Any], question: str) -> None:
    from dms_executor.envelope import assert_envelope_valid

    assert_envelope_valid(env)
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", "never a green badge"
    assert env["rows"] == [] and env["values"] == [] and env["sql_used"] is None
    assert env["text"].startswith(_LEAD)
    for code in _INTERNAL:
        assert code not in env["text"], f"internal code {code!r} in user text"
    _assert_no_data_answer(env)
    assert "reconfirm" not in env, "the card is the one confirm"
    assert env["askback_cards"] == "offtopic"
    assert 2 <= len(env["clarify"]["readings"]) <= 3
    assert question not in _labels(env)


def test_general_knowledge_question_asks_back_with_runnable_suggestions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    cortex = _Cortex(
        [
            {"text": "Which products have the highest sales value?", "sql": _BY_VALUE},
            {"text": "Which products sold the most units?", "sql": _BY_QTY},
            {"text": "Which shipments arrived after their due date?", "sql": _LATE},
        ],
        general_answer=_PARIS,  # volunteered by the model, never shown
    )
    first = _abstain(_FRANCE, reason="insights_refused", text=_LIVE_REFUSED)
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, _FRANCE)
    _assert_offtopic_envelope(env, _FRANCE)
    assert env["text"] == (
        f"{_LEAD} "
        "These are questions I can answer from this Space: "
        "Which products have the highest sales value? | "
        "Which products sold the most units? | "
        "Which shipments arrived after their due date?"
    )
    assert [item["row_count"] for item in env["clarify"]["readings"]] == [2, 2, 1]
    assert "gap" not in cortex.prompts[0], "the refusal text is not the model's hint"
    gated: list[str] = []

    def _gate(_sql: str, *, question: str, **_kw: Any) -> None:
        gated.append(question)

    monkeypatch.setattr("dms_executor.generative_ask.validated_sql_reason", _gate)
    ran = _pick(client, env, "r2")  # the pick runs through the existing Yes gates
    assert_envelope_valid(ran)
    assert ran["abstained"] is False
    assert ran["sql_used"] == _BY_QTY
    assert ran["rows"] == [{"product": "mug", "units": 7}, {"product": "kettle", "units": 1}]
    assert gated == ["Which products sold the most units?"], (
        "the SQL was written for the suggestion, so it is gated as that question (#645)"
    )
    assert _FRANCE not in ran["text"]


def test_gibberish_gets_the_same_plain_ask_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cortex = _Cortex(
        [
            {"text": "Which products have the highest sales value?", "sql": _BY_VALUE},
            {"text": "Which shipments arrived after their due date?", "sql": _LATE},
        ],
        general_answer="",
    )
    first = _abstain(_GIBBERISH, reason="insights_refused", text=_LIVE_REFUSED)
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, _GIBBERISH)
    _assert_offtopic_envelope(env, _GIBBERISH)
    assert _labels(env) == [
        "Which products have the highest sales value?",
        "Which shipments arrived after their due date?",
    ]
    assert env["text"].startswith(f"{_LEAD} These are")


def test_a_data_question_in_the_wrong_space_asks_back_and_never_guesses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Payroll is data, but this Space (sales, shipments) holds none. A suggestion whose
    SELECT did not run is a rephrase card, and a pick asks it on the normal path."""
    cortex = _Cortex(
        [
            {"text": "Which products have the highest sales value?", "sql": _BY_VALUE},
            {
                "text": "Which shipments were delivered late?",
                "sql": "SELECT ref FROM shipments WHERE late_flag",
            },
            {"text": "Which shipments arrived after their due date?", "sql": _LATE},
        ]
    )
    first = _abstain(_WRONG_SPACE, reason="insights_refused", text=_LIVE_REFUSED)
    reasks: list[dict[str, Any]] = []
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex, reasks=reasks)
    env = _ask(client, _WRONG_SPACE)
    from dms_executor.envelope import assert_envelope_valid

    assert_envelope_valid(env)
    assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
    assert env["text"].startswith(_LEAD)
    assert "payroll" not in env["text"].casefold().replace(_WRONG_SPACE.casefold(), "")
    for code in _INTERNAL:
        assert code not in env["text"]
    _assert_offtopic_envelope(env, _WRONG_SPACE)
    # two suggestions ran (run cards); the one whose SELECT failed is dropped, since only
    # a card that ran is a run card
    assert env["text"] == (
        f"{_LEAD} These are questions I can answer from this Space: "
        "Which products have the highest sales value? | "
        "Which shipments arrived after their due date?"
    )
    assert _labels(env)[:2] == [
        "Which products have the highest sales value?",
        "Which shipments arrived after their due date?",
    ]
    ran = _pick(client, env, "r1")
    assert ran["abstained"] is False and ran["rows"] == [
        {"product": "kettle", "sales": 90.0},
        {"product": "mug", "sales": 20.0},
    ]


def test_suggestions_that_do_not_run_are_rephrase_cards_never_one_table_cards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cortex = _Cortex(
        [
            {
                "text": "Which shipments were delivered late?",
                "sql": "SELECT ref FROM shipments WHERE late_flag",
            },
            {"text": "How many units did each product sell?", "sql": "SELECT * FROM sales LIMIT 0"},
        ]
    )
    first = _abstain(_FRANCE, reason="insights_refused", text=_LIVE_REFUSED)
    reasks: list[dict[str, Any]] = []
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex, reasks=reasks)
    env = _ask(client, _FRANCE)
    from dms_executor.envelope import assert_envelope_valid

    assert_envelope_valid(env)
    assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
    assert env["text"] == (
        f"{_LEAD} These are questions I can answer from this Space: "
        "Which shipments were delivered late? | How many units did each product sell?"
    )
    assert [r["kind"] for r in env["clarify"]["readings"]] == ["rephrase", "rephrase"]
    assert not any("only" in label for label in _labels(env)), "no one-table card"
    ran = _pick(client, env, "a1")
    assert reasks == [{"question": "Which shipments were delivered late?", "tables": None}]
    assert ran["abstained"] is False


def test_a_suggestion_that_reads_no_granted_table_is_dropped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A card needs a SELECT on a granted table, so general knowledge cannot ride on one."""
    cortex = _Cortex(
        [
            {"text": "The capital of France is Paris", "sql": "SELECT 'Paris'"},
            {"text": "Paris is the capital of France", "sql": ""},
            {"text": "Which products have the highest sales value?", "sql": _BY_VALUE},
        ]
    )
    first = _abstain(_FRANCE, reason="insights_refused", text=_LIVE_REFUSED)
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, _FRANCE)
    from dms_executor.envelope import assert_envelope_valid

    assert_envelope_valid(env)
    assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
    _assert_no_data_answer(env)
    assert _labels(env) == ["Which products have the highest sales value?"]


def test_no_grounded_suggestion_is_still_a_plain_abstain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cortex = _Cortex(
        [{"text": "Paris is the capital of France", "sql": ""}],
        general_answer=_PARIS,
    )
    first = _abstain(_FRANCE, reason="insights_refused", text=_LIVE_REFUSED)
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, _FRANCE)
    from dms_executor.envelope import assert_envelope_valid

    assert_envelope_valid(env)
    assert env["abstained"] is True and env["badge"] == "ABSTAIN"
    assert env["text"] == _LEAD
    assert env["rows"] == [] and env["values"] == []
    _assert_no_data_answer(env)
    assert not env.get("clarify")


@pytest.mark.parametrize("verdict", [True, None])
def test_an_in_space_or_missing_verdict_keeps_the_existing_cards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, verdict: Any
) -> None:
    cortex = _Cortex(
        [{"text": "Products ranked by sales value", "sql": _BY_VALUE}], about_space=verdict
    )
    first = _abstain("which products are doing best", reason="unspecified", text="Which one?")
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, "which products are doing best")
    assert env["askback_cards"] == "readings"
    assert _LEAD not in env["text"]


def test_flag_off_is_the_existing_reply(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DMS_ASKBACK_OFFTOPIC", "0")
    cortex = _Cortex([{"text": "Which products have the highest sales value?", "sql": _BY_VALUE}])
    first = _abstain(_FRANCE, reason="insights_refused", text=_LIVE_REFUSED)
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, _FRANCE)
    assert env["askback_cards"] == "readings"
    assert _LEAD not in env["text"]
    assert "about_space" not in cortex.prompts[0], "flag off sends the card prompt as before"


def test_an_ungranted_read_is_not_called_off_topic(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cortex = _Cortex([{"text": "Which products have the highest sales value?", "sql": _BY_VALUE}])
    first = _model_read_ungranted("show payroll")
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, "show payroll")
    assert _LEAD not in env["text"]
    assert "about_space" not in cortex.prompts[0]


def test_a_general_answer_the_model_volunteers_is_never_shown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cortex = _Cortex(
        [{"text": "Which products have the highest sales value?", "sql": _BY_VALUE}],
        general_answer=_PARIS,
    )
    first = _abstain(_FRANCE, reason="insights_refused", text=_LIVE_REFUSED)
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, _FRANCE)
    from dms_executor.envelope import assert_envelope_valid

    assert_envelope_valid(env)
    assert env["text"] == (
        f"{_LEAD} These are questions I can answer from this Space: "
        "Which products have the highest sales value?"
    )
    assert env["abstained"] is True and env["badge"] == "ABSTAIN"
    _assert_no_data_answer(env)
    assert "general_answer" not in cortex.prompts[0], "the prompt never asks for one"
    assert "Never answer a question that is not about this data" in cortex.prompts[0]
