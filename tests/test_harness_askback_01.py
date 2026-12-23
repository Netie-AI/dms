"""Harness faults found on BIRD DEV: an empty ask-back, a mute join refusal,
and a substring hint read as a top-N ask."""

from __future__ import annotations

from typing import Any

import pytest
from dms_executor import plain_askback
from dms_executor.envelope import _requests_multiple_rows
from dms_executor.plain_askback import join_help, suggest_question

SYSTEM = {"role": "system", "content": "schema"}


def _abstain(**extra: Any) -> dict[str, Any]:
    return {"abstained": True, "text": "I could not complete a query.", "rows": [], **extra}


def _ask(env: dict[str, Any], reply: str, question: str = "how many orders") -> list[Any]:
    calls: list[Any] = []

    def chat(messages: list[dict[str, Any]], **_: Any) -> dict[str, Any]:
        calls.append(messages)
        return {"content": reply}

    suggest_question(
        env, question=question, system=SYSTEM, chat=chat, text_of=lambda r: r["content"]
    )
    return calls


def test_abstain_carries_the_models_closest_question(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_PLAIN_ASKBACK", "1")
    env = _abstain()
    calls = _ask(env, '"How many orders are there in total?"\nmore')
    assert env["reconfirm"] == {"suggested_question": "How many orders are there in total?"}
    assert "how many orders" in calls[0][1]["content"]
    assert "Yes runs your question alone" in calls[0][1]["content"]
    assert env["text"] == "I could not complete a query."


def test_flag_off_answers_and_refusals_are_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_PLAIN_ASKBACK", raising=False)
    env = _abstain()
    assert _ask(env, "x") == [] and "reconfirm" not in env
    monkeypatch.setenv("DMS_PLAIN_ASKBACK", "1")
    for env in (
        {"abstained": False, "rows": [{"n": 1}]},
        _abstain(clarify={"readings": []}),
        _abstain(permission_denied={"source_id": "s"}),
    ):
        assert _ask(env, "x") == []
    env = _abstain()
    assert _ask(env, "x", question="DROP TABLE orders") == []
    env = _abstain()
    _ask(env, "NONE.")
    assert "reconfirm" not in env


def test_shape_refusal_says_how_to_rewrite_and_a_missing_link_does_not() -> None:
    assert "flat SELECT" in join_help("unverified_join:derived_table_over_join")
    assert join_help("unverified_join:no_plausible_key:a x b") == ""
    assert join_help("empty_result") == ""
    assert plain_askback._SHAPES


def test_characters_of_a_value_are_not_a_top_n_ask() -> None:
    hint = "total use in 2013. The first 4 characters of the date are the year"
    assert not _requests_multiple_rows(hint)
    assert not _requests_multiple_rows("the first 2-digit code of the account")
    assert _requests_multiple_rows("the first 4 customers to pay")
    assert _requests_multiple_rows("top 3 products")


def test_a_long_suggestion_keeps_its_definitions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_PLAIN_ASKBACK", "1")
    long = "How many orders, where " + "an open order means status 1 and " * 30 + "this year?"
    env = _abstain()
    _ask(env, long)
    assert env["reconfirm"]["suggested_question"] == long
