"""One model-judged check of a result against its question (``DMS_JUDGE_GATES``).

On unless the variable is the digit ``0`` (kill-switch). On, and when a judge
chat exists, the envelope gates that read the question's words for its shape or
its filter (grouped or ranked, single figure, negated, named year) are not run
on a result this check passed. Every SQL gate and the figure check still run.
A check that cannot be read passes nothing, so the AST E10/E11/E12 gates stay
in force. Offline or judgeless (no chat) never calls the model: those AST
gates are the fallback.

``refused`` asks the check only when one of those gates is about to withhold a
result, so an ordinary answer costs no extra call. "Due before 23 December 2026,
I don't need 2025 on its own" was withheld for naming 2025 (JUDGE-REFUSED-01).
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from typing import Any

FLAG = "DMS_JUDGE_GATES"
TOOL = "judge_answer"
PROMPT_FILE = "answer_check.md"
MAX_ROWS = 20
MAX_WHY = 300

log = logging.getLogger(__name__)


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """On unless the digit ``0``. Unset is on; ``apply`` still needs a judge chat.

    ``refused`` is the on-refusal mode, not this switch.
    """
    bag = os.environ if env is None else env
    raw = bag.get(FLAG)
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return True
    text = str(raw).strip()
    if text.lower() == "refused":
        return False
    return text != "0"


def on_refusal(env: Mapping[str, str] | None = None) -> bool:
    return (os.environ if env is None else env).get(FLAG) == "refused"


#: What each gate that reads the question's words writes on the envelope it withholds.
_WORD_GATES = ("(E10/FF-01)", "(E11/FF-02)", "(E12/ANS-02)", "history: all-time pad")


def second_look(state: Any, sql: str, make: Callable[[bool], dict[str, Any]]) -> dict[str, Any]:
    """The envelope ``make(judged)`` builds, asked about once if only words withheld it."""
    env = make(state.judged)
    if state.judged or not on_refusal() or env.get("abstained") is not True:
        return env
    notes = [str(a) for a in env.get("assumptions") or ()]
    if state.judge_chat is None or not any(n.endswith(_WORD_GATES) for n in notes):
        return env
    masked = state.rows_masked or []
    columns = list(masked[0]) if masked else []
    answers, _why = _verdict(state, sql, columns, masked, len(state.rows or ()))
    if answers is not True:
        return env
    state.judged = True
    return make(True)


def apply(
    state: Any,
    sql: str,
    columns: Sequence[str],
    masked_rows: Sequence[Mapping[str, Any]],
    row_count: int,
) -> tuple[str, bool, bool] | None:
    """Judge the rows ``run_sql`` just put on ``state``.

    None when the result stays. Otherwise the tool reply that hands the reason
    back to the model; the rows are taken off the state so they cannot be
    served, and a second refusal ends the loop.
    """
    state.judged = False
    if not enabled() or state.judge_chat is None:
        return None
    answers, why = _verdict(state, sql, columns, masked_rows, row_count)
    if answers is None:
        return None
    if answers:
        state.judged = True
        return None
    state.judge_refusals += 1
    state.rows = state.rows_masked = state.result = state.sql = None
    state.join_basis = []
    state.failed = "answer_check"
    reply = json.dumps({"error": f"answer_check: {why}"})
    return reply, True, state.judge_refusals > 1


def _verdict(
    state: Any,
    sql: str,
    columns: Sequence[str],
    masked_rows: Sequence[Mapping[str, Any]],
    row_count: int,
) -> tuple[bool | None, str]:
    from dms_executor.plain_path import (
        _cost,
        _note_model,
        _tool,
        _tool_calls,
        _xml,
        model_call_s,
        prompt_dir,
    )

    try:
        system = (prompt_dir() / PROMPT_FILE).read_text(encoding="utf-8").strip()
        shown = json.dumps(list(masked_rows[:MAX_ROWS]), default=str)
        content = (
            f"<question>\n{_xml(state.question)}\n</question>\n"
            + (
                f"<picked_reading>\n{_xml(picked)}\n</picked_reading>\n"
                if (picked := getattr(state, "picked", None))
                else ""
            )
            +
            f"<sql>\n{_xml(sql)}\n</sql>\n"
            f"<columns>\n{_xml(json.dumps(list(columns), default=str))}\n</columns>\n"
            f"<row_count>{row_count}</row_count>\n"
            f"<rows>\n{_xml(shown)}\n</rows>"
        )
        tools = [
            _tool(
                TOOL,
                "State whether the result answers the question.",
                {
                    "answers": {"type": "boolean"},
                    "why": {
                        "type": "string",
                        "description": "The one mismatch, for the SQL writer. Empty when true.",
                    },
                },
                ["answers", "why"],
            )
        ]
        reply = state.judge_chat(
            [{"role": "system", "content": system}, {"role": "user", "content": content}],
            tools=tools,
            timeout=model_call_s(),
        )
        state.judge_cost += _cost(reply)
        _note_model(state, reply)
        for call in _tool_calls(reply):
            answers = call["args"].get("answers")
            if call["name"] == TOOL and isinstance(answers, bool):
                return answers, str(call["args"].get("why") or "")[:MAX_WHY]
    except Exception as exc:  # noqa: BLE001 - no verdict: the old gates stay
        log.exception("answer check could not run: %s: %s", type(exc).__name__, exc)
    return None, ""
