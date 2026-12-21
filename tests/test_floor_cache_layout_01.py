"""NL-67a: floor prompt builders mark a stable prefix, then the volatile fields.

Must-fail on main: ``floor_cache`` is a hidden catalog key, ``Today is`` sits on
the system string, and the schema is in the user turn. After: explicit
``cache_control`` on the last stable block; question, date, attempts, and
examples sit after it. Insights still cannot carry parts (no system / messages
field on InsightsAskIn), so the Cortex POST body stays the concatenated
question and does not grow a ``cache_control`` key.
"""

from __future__ import annotations

from typing import Any

from dms_executor.ai_floor import _catalog
from dms_executor.ai_floor_direct import _prompt
from dms_executor.sell_profile import ov_messages

CACHE = {"type": "ephemeral"}


def _blocks(messages: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any] | None]]:
    out: list[tuple[str, dict[str, Any] | None]] = []
    for msg in messages:
        msg_cc = msg.get("cache_control")
        msg_cc = msg_cc if isinstance(msg_cc, dict) else None
        content = msg.get("content")
        if isinstance(content, str):
            out.append((content, msg_cc))
            continue
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            text = str(part.get("text") or "")
            part_cc = part.get("cache_control")
            cc = part_cc if isinstance(part_cc, dict) else msg_cc
            out.append((text, cc))
    return out


def _last_mark(messages: list[dict[str, Any]]) -> int:
    blocks = _blocks(messages)
    marked = [i for i, (_, cc) in enumerate(blocks) if cc == CACHE]
    assert marked, f"no cache_control={CACHE!r} in {messages!r}"
    return marked[-1]


def _after_mark(messages: list[dict[str, Any]]) -> str:
    blocks = _blocks(messages)
    return "\n".join(text for text, _ in blocks[_last_mark(messages) + 1 :])


def _up_to_mark(messages: list[dict[str, Any]]) -> str:
    blocks = _blocks(messages)
    return "\n".join(text for text, _ in blocks[: _last_mark(messages) + 1])


def test_direct_prompt_marks_schema_and_puts_volatile_after() -> None:
    messages = _prompt(
        "how many orders?",
        "orders(id int)",
        "duckdb",
        (
            {
                "sql": "select amout from orders",
                "error": "BinderException: amout",
            },
        ),
        today="2026-12-02",
    )
    assert "cache_control" not in messages[-1]
    marked = _up_to_mark(messages)
    after = _after_mark(messages)
    assert "DATABASE (DuckDB):" in marked
    assert "orders(id int)" in marked
    assert "You write one read-only" in marked
    assert "Today is 2026-12-02" not in marked
    assert "how many orders?" not in marked
    assert "select amout from orders" not in marked
    assert "Today is 2026-12-02" in after
    assert "QUESTION: how many orders?" in after
    assert "select amout from orders" in after
    assert "BinderException" in after


def test_floor_catalog_marks_static_prefix_not_hidden_key() -> None:
    one = _catalog(
        "How many suppliers",
        "SCHEMA",
        "ONT",
        "EX-ONE",
        tool_result="<tool_result>miss</tool_result>",
        escalate=False,
        timeout=None,
    )
    two = _catalog(
        "Freight by country",
        "SCHEMA",
        "ONT",
        "EX-TWO",
        tool_result="",
        escalate=False,
        timeout=None,
    )
    assert "floor_cache" not in one
    assert "floor_cache" not in two
    messages = one["sql_vote_messages"]
    assert isinstance(messages, list) and messages
    marked = _up_to_mark(messages)
    after = _after_mark(messages)
    assert "<schema>" in marked and "SCHEMA" in marked
    assert "<ontology>" in marked and "ONT" in marked
    assert "<tools>" in marked
    assert "How many suppliers" not in marked
    assert "EX-ONE" not in marked
    assert "<tool_result>" not in marked
    assert "<question>" in after and "How many suppliers" in after
    assert "EX-ONE" in after
    assert "<tool_result>miss</tool_result>" in after
    assert _up_to_mark(two["sql_vote_messages"]) == marked


def test_sell_profile_posts_first_content_part_with_cache_control() -> None:
    catalog = _catalog(
        "How many SKUs?",
        "SCHEMA",
        "ONT",
        "EX",
        tool_result="",
        escalate=False,
        timeout=4.5,
    )
    messages = ov_messages(catalog)
    after = _after_mark(messages)
    assert "How many SKUs?" in after
    assert "SCHEMA" in _up_to_mark(messages)
    assert messages[-1].get("cache_control") != CACHE


def test_sell_profile_old_catalog_body_unchanged() -> None:
    """A catalog without parts keeps today's OpenVault message shape."""
    messages = ov_messages(
        {"sql_vote_prompt": "<question>How many SKUs?</question>", "floor_timeout_s": 4.5}
    )
    assert len(messages) == 2
    assert messages[0]["role"] == "system"
    assert isinstance(messages[0]["content"], str)
    assert "cache_control" not in messages[0]
    assert messages[1] == {
        "role": "user",
        "content": "<question>How many SKUs?</question>",
    }
