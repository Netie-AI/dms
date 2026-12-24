"""``DMS_SECOND_DRAFT=1``: a plain SQL draft votes on a connected-database answer.

One harness run and one plain draft (a single model call over the same granted
schema) start together. The draft goes through every check ``run_sql`` has
before it executes. It only votes: a figure that is served always comes from
one harness run, so from one gated statement and the figure trace.

Same result set: serve. Otherwise a second harness run, and a result two of the
three share is served, saying that one differed. Still split: no figure, and the
person picks a reading described in words with its row count. A picked reading
runs again through every check under the grants as they are then.

Agreement is never reported as verification. Off, callers do not enter.
"""

from __future__ import annotations

import contextvars
import os
import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from dms_core.ids import mint_id

from dms_executor import inplace_ask as base
from dms_executor.abstain import build_abstain
from dms_executor.envelope import assert_envelope_valid, attach_clarify_block
from dms_executor.sql_vote import result_key

FLAG = "DMS_SECOND_DRAFT"
_DRAFT = (
    "You write one SQL query that answers the question in <question>.\n"
    "<schema> lists the tables with sample values, and <ontology> what the data "
    "means. Call run_sql once with one read-only SELECT that returns exactly the "
    "columns the question asks for, in that order."
)
_DESCRIBE = (
    "Queries that answer the question below returned different results. For each "
    "query write one short sentence, for a person who does not read SQL, saying "
    "what it counts or lists and how it differs from the others. State no result "
    "and no figure. Call describe_readings with one description per query, in order."
)
_NOTE = "Note: another draft of this query returned a different result."
_SPLIT = (
    "Drafts of this query did not return the same result, so I am not stating a "
    "figure. Pick the reading you meant."
)


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_SECOND_DRAFT`` is the digit 1."""
    source = os.environ if env is None else env
    return str(source.get(FLAG) or "").strip() == "1"


def _counting(chat: base.Chat | None, calls: list[int]) -> base.Chat:
    inner = base._guarded_ov() if chat is None else chat

    def call(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        calls.append(1)
        return inner(messages, **kwargs)

    return call


def _state_for(question: str, kwargs: Mapping[str, Any]) -> base._InplaceState:
    """A fresh view of the Space under the caller's grants."""
    catalog = base.build_space_catalog(
        space_id=kwargs["space_id"],
        warehouse=kwargs.get("warehouse"),
        lake_grantable={str(n).casefold() for n in kwargs.get("grantable") or ()},
        caller_person_id=kwargs.get("asker"),
        secret_resolver=kwargs.get("secret_resolver"),
    )
    mapped = base._format_prefix(catalog, kwargs.get("ontology_items"))
    return base._InplaceState(
        question=question,
        catalog=catalog,
        mapped=mapped,
        messages=[
            base._system_message(mapped["prefix"]),
            {"role": "user", "content": base._user_prompt(question, catalog["snapshot"], "")},
        ],
        space_id=kwargs["space_id"],
        caller_person_id=kwargs.get("asker"),
        base_unmask=base._column_grant(kwargs.get("unmask_columns")),
    )


def _draft(question: str, chat: base.Chat, kwargs: Mapping[str, Any]) -> Any:
    """The state of an executed plain draft, or None. It is never served."""
    try:
        state = _state_for(question, kwargs)
        context = state.mapped["prefix"].replace(base._SYSTEM_INSTRUCTIONS, _DRAFT, 1)
        reply = chat(
            [base._system_message(context), state.messages[1]],
            tools=[base._inplace_tools()[2]],
            timeout=max(base.STATEMENT_TIMEOUT_S, base.model_call_s()),
        )
        for call in base._tool_calls(reply):
            if call["name"] == "run_sql":
                base._handle_run_sql(state, str(call["args"].get("sql") or ""))
                break
    except Exception:  # noqa: BLE001 - no draft is no vote
        return None
    return state if _key(state) is not None else None


def _key(state: Any) -> Any:
    if state is None or not state.rows or state.denied_source is not None:
        return None
    return result_key(state.rows)


def _harness(question: str, chat: base.Chat, kwargs: Mapping[str, Any]) -> tuple[Any, Any]:
    states: list[Any] = []
    out = base.run_inplace_ask(
        question, chat=chat, ledger_append=None, probe=states.append, **kwargs
    )
    return out, states[0] if states else None


def _served(out: Mapping[str, Any], state: Any) -> Any:
    """The result key of a run that answered, or None."""
    env = out.get("envelope")
    if not isinstance(env, dict) or env.get("abstained"):
        return None
    return _key(state)


def _refused_by_grant(state: Any) -> bool:
    """A grant or permission refusal is not voted around."""
    return state is None or bool(
        state.denied_source is not None or state.ask_back or (state.ungranted and not state.rows)
    )


def run(question: str, **kwargs: Any) -> dict[str, Any]:
    """Same arguments and same result shape as ``run_inplace_ask``."""
    started = time.perf_counter()
    chat = kwargs.pop("chat", None)
    ledger = kwargs.pop("ledger_append", None)
    calls: list[int] = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        # Each thread keeps the request's caller and deadline.
        first_job = pool.submit(
            contextvars.copy_context().run,
            _harness,
            question,
            _counting(chat, calls),
            kwargs,
        )
        draft_job = pool.submit(
            contextvars.copy_context().run,
            _draft,
            question,
            _counting(chat, calls),
            kwargs,
        )
        out, state = first_job.result()
        draft = draft_job.result()

    def finish(out: dict[str, Any], status: str, runs: int) -> dict[str, Any]:
        env = out.get("envelope")
        if not isinstance(env, dict):
            return out
        if status == "majority":
            for key in ("text", "answer"):
                if isinstance(env.get(key), str):
                    env[key] = f"{env[key]} {_NOTE}".strip()
            assert_envelope_valid(env)
        env["second_draft"] = {"status": status, "runs": runs, "model_calls": len(calls)}
        if ledger is not None and not env.get("abstained") and env.get("sql_used"):
            try:
                ledger({"sql": env["sql_used"], "run_id": str(env.get("answer_id") or "")})
            except Exception:  # noqa: BLE001
                env["assumptions"] = [*(env.get("assumptions") or []), "ledger_append_failed"]
        return base._pack_result(env, started=started, cost=0.0, turns=out.get("tool_turns", 0))

    if out.get("fall_through") or _refused_by_grant(state):
        return finish(out, "not_voted", 1)
    first, drafted = _served(out, state), _key(draft)
    if first is not None and first == drafted:
        return finish(out, "agreed", 1)

    again, state_two = _harness(question, _counting(chat, calls), kwargs)
    second = _served(again, state_two)
    if first is not None and first == second:
        return finish(out, "majority", 2)
    if second is not None and second == drafted:
        return finish(again, "majority", 2)
    if first is None and second is None:
        return finish(out, "not_voted", 2)

    readings: dict[Any, Any] = {}
    for item, key in ((state, first), (state_two, second), (draft, drafted)):
        if key is not None:
            readings.setdefault(key, item)
    env = _split_envelope(question, list(readings.values()), _counting(chat, calls), kwargs)
    return finish({"envelope": env, "tool_turns": out.get("tool_turns", 0)}, "split", 2)


def _descriptions(question: str, states: list[Any], chat: base.Chat) -> list[str]:
    """Plain words for each reading. One that states a value or a figure is dropped."""
    queries = "\n".join(f"<query>\n{base._xml(s.sql or '')}\n</query>" for s in states)
    tool = base._tool(
        "describe_readings",
        "Return one plain sentence per query, in order.",
        {"descriptions": {"type": "array", "items": {"type": "string"}}},
        ["descriptions"],
    )
    given: list[Any] = []
    try:
        reply = chat(
            [
                base._system_message(_DESCRIBE),
                {
                    "role": "user",
                    "content": f"<question>\n{base._xml(question)}\n</question>\n{queries}",
                },
            ],
            tools=[tool],
            timeout=max(base.STATEMENT_TIMEOUT_S, base.model_call_s()),
        )
        for call in base._tool_calls(reply):
            given = list(call["args"].get("descriptions") or [])
            break
    except Exception:  # noqa: BLE001 - the fallback words still name the tables
        given = []
    asked = question.casefold()
    values = {
        str(v).casefold()
        for s in states
        for row in s.rows
        for v in row.values()
        if isinstance(v, str) and len(v) > 1
    }
    out: list[str] = []
    for index, state in enumerate(states):
        text = " ".join(str(given[index]).split()) if index < len(given) else ""
        low = text.casefold()
        leaks = any(ch.isdigit() and ch not in asked for ch in text) or any(
            v in low and v not in asked for v in values
        )
        if not text or leaks:
            tables = sorted({t for s in state.exec_result.sources_touched for t in s["tables"]})
            letter = "ABC"[index]
            text = f"Reading {letter}: a query over {', '.join(tables)}"
        out.append(text)
    return out


def _split_envelope(
    question: str, states: list[Any], chat: base.Chat, kwargs: Mapping[str, Any]
) -> dict[str, Any]:
    from dms_executor.clarify import save_sql_readings

    env = build_abstain(
        reason="second_draft_split",
        question=question,
        stage="plain",
        abstain_reason="second_draft_split",
        answer_id=mint_id("ans"),
        text=_SPLIT,
        values=[],
        rows=[],
        sql_used=None,
        assumptions=["second_draft_split"],
        space_id=kwargs["space_id"],
        session_id=kwargs.get("session_id"),
        ask_mode="live",
        route="abstain",
    )
    words = _descriptions(question, states, chat)
    clarify_id = mint_id("clr")
    save_sql_readings(
        clarify_id,
        question=question,
        readings=[
            {"id": f"r{n}", "text": text, "sql": str(s.sql)}
            for n, (s, text) in enumerate(zip(states, words, strict=True), start=1)
        ],
        space_id=kwargs["space_id"],
        session_id=kwargs.get("session_id"),
        warehouse=str(kwargs.get("warehouse") or ""),
        space_sql=True,
    )
    attach_clarify_block(
        env,
        question=question,
        readings=[
            {"id": f"r{n}", "text": text, "row_count": len(s.rows), "preview_rows": []}
            for n, (s, text) in enumerate(zip(states, words, strict=True), start=1)
        ],
        clarify_id=clarify_id,
    )
    env["askback_specific"] = "picks"  # the card is the one question asked
    assert_envelope_valid(env)
    return env


def run_reading(question: str, sql: str, **kwargs: Any) -> dict[str, Any]:
    """A picked reading: every ``run_sql`` check again, then the figure trace."""
    ledger = kwargs.pop("ledger_append", None)
    chat = base._guarded_ov()
    state = _state_for(question, kwargs)
    base._handle_run_sql(state, sql)
    if state.rows and state.denied_source is None:
        base._compose_answer(state, chat)
    env = base._build_envelope(state, session_id=kwargs.get("session_id"))
    if ledger is not None and state.rows and not env.get("abstained"):
        try:
            ledger({"sql": state.sql, "run_id": str(env.get("answer_id") or "")})
        except Exception:  # noqa: BLE001
            env["assumptions"] = [*(env.get("assumptions") or []), "ledger_append_failed"]
    assert_envelope_valid(env)
    return env


__all__ = ["FLAG", "enabled", "run", "run_reading"]
