"""Company-rules checker: cache_control on the stable prefix, JSON after a sentence."""

from __future__ import annotations

from dms_executor.company_rules import (
    _json_reply,
    check_request_body,
    extract_request_body,
    parse_model_json,
)


def test_checker_request_marks_the_system_prefix_for_cache() -> None:
    body = check_request_body("new rule", [{"id": "A1", "text": "old"}])
    system = body["messages"][0]
    assert system["role"] == "system"
    part = system["content"][0]
    assert part["cache_control"] == {"type": "ephemeral"}
    assert "conflicts" in part["text"]
    user = body["messages"][1]
    assert user["role"] == "user"
    assert "cache_control" not in str(user)


def test_extractor_request_marks_the_system_prefix_for_cache() -> None:
    body = extract_request_body([{"passage": 1, "text": "Ship only paid orders."}])
    part = body["messages"][0]["content"][0]
    assert part["cache_control"] == {"type": "ephemeral"}


def test_sentence_before_json_still_parses() -> None:
    raw = 'These two look related. {"conflicts": ["A1"]}'
    assert parse_model_json(raw) == {"conflicts": ["A1"]}
    assert _json_reply(raw, "conflicts") == ["A1"]


def test_fenced_json_and_openai_envelope_parse() -> None:
    fenced = '```json\n{"conflicts": []}\n```'
    assert _json_reply(fenced, "conflicts") == []
    envelope = {"choices": [{"message": {"content": 'Here you go. {"rules": []}'}}]}
    assert _json_reply(envelope, "rules") == []
