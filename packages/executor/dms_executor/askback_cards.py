"""ASKBACK-CARDS-01 (F-TBD-81, dms#654). Every ask-back offers cards. Flag default off.

``DMS_ASKBACK_CARDS`` is the digit 1 only. Off, ``attach_cards`` returns the
same object and calls nothing.

On, an ask-back that reaches the reply with no card gets one, on the clarify
card the client already renders:

* Readings. One model reply (OpenVault role ``reason``) writes readings of the
  question on the granted schema, each with its own SELECT. The reply so far
  is the hint, so readings it already named get SQL. Each SELECT is checked
  and probed read-only; only one that ran and returned rows is a card, with
  its row count and first rows (rule 12: a probe that matched nothing is not
  offered as a run). A pick runs that SQL and nothing else.
* Actions, when no reading ran. A reading the model wrote that did not run,
  or ran and matched nothing, is a rephrase card; a pick asks that wording on
  the normal path. A granted table the readings named (or every granted table
  when there are three or fewer) is a card that asks the original question on
  that table only.

The envelope stays an abstain: no rows, no values, no SQL used, nothing
certified. A closed refusal (PII, a destructive statement, a file read, a
non-read statement), a transport retry or busy model, a card already there,
and a reconfirm whose Yes runs held SQL, answers Cortex, or files a definition
are left alone. A model SQL that read an ungranted table is not closed here:
each reading is re-checked against the grant. Any other Yes only re-asks one
question, so the cards replace it, with that question as the readings hint.
Granting a table is the access card (``DMS_GRANT_ASKBACK``), which this
module does not replace.

The cards never stretch the ask past its deadline. The readings call gets the
smaller of ``qualifier_ai.UPSTREAM_S`` and the time the ask has left, split
between OpenVault's queue wait and the model, with a margin to probe and
deliver. When too little is left for a model call, there are no cards: the
plain ask-back goes out as it was.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ENV = "DMS_ASKBACK_CARDS"
#: OFFTOPIC-ASKBACK-01 (dms#975). Digit 1 only, default off, and only with ``ENV``.
OFFTOPIC_ENV = "DMS_ASKBACK_OFFTOPIC"
_CAP = 3
_REPHRASE_CAP = 2
#: A model reply that names no question. Compared with a model output, never a question.
_EMPTY = frozenset({"", "none", "null", "n/a", "no"})
_READINGS_LEAD = "Which reading should I run?"
#: Fixed copy. The model says whether the question is about this Space
#: (``about_space``), may add a short general-knowledge answer for a real question
#: (founder ruling 2026-12-04), and writes the questions below it. The answer sits
#: in the text only, under a label that says it is not from the data and not checked.
_GENERAL_LABEL = "General knowledge, not from your data, not checked:"
_GENERAL_MAX = 500
_OFFTOPIC_LEAD = "That question is not about the data in this Space, so I did not run a query."
_OFFTOPIC_READINGS = "These are questions I can answer from this Space:"
_ACTIONS_LEAD = "Pick one of these to try next."
#: The second button when only one reading survives: a one-choice pick reads
#: as a Yes/No. It runs nothing; the reply asks the user to type the question.
_NEITHER = "Neither of these: I'll rephrase"
#: Said first on every card offered after an ungranted read. It names no table:
#: the asked-for table is not shown, and no granted one stands in for it.
_UNGRANTED_LEAD = (
    "Part of this question needs a table this Space is not granted, "
    "so I cannot answer it as asked. "
    "Each option below answers a narrower question from the tables this Space can see."
)

#: After the model replies: probe the readings and deliver the envelope.
_DELIVER_S = 1.0
#: The least queue wait OpenVault is given inside the deadline.
_QUEUE_S = 1.0
#: Less model time than this is not worth a call: the cards are skipped.
_MIN_MODEL_S = 3.0

Reply = Callable[[str], Any]


def enabled() -> bool:
    """True only when ``DMS_ASKBACK_CARDS`` is the digit 1."""
    return os.environ.get(ENV, "0").strip() == "1"


def offtopic_enabled() -> bool:
    """True only when ``DMS_ASKBACK_OFFTOPIC`` is the digit 1."""
    return os.environ.get(OFFTOPIC_ENV, "0").strip() == "1"


def attach_cards(
    env: dict[str, Any],
    *,
    question: str,
    space_id: str | None,
    session_id: str | None,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
    reply: Reply | None,
) -> dict[str, Any]:
    """Readings or action cards on an ask-back with none. Flag off is a no-op."""
    if not enabled() or not isinstance(env, dict):
        return env
    if not _needs_cards(env, question):
        return env
    if _model_budget() is False:  # never stretch the ask past its deadline
        from cortex_client.ask_clock import note_skipped

        note_skipped("askback_cards")
        return env
    try:
        return _carded(
            env,
            question=question,
            space_id=space_id,
            session_id=session_id,
            warehouse=warehouse,
            grantable={str(name) for name in grantable if str(name).strip()},
            dialect=dialect,
            reply=reply,
        )
    except Exception:
        return env


#: Closed codes a card may follow: the model's own SQL read a table this Space
#: was not granted. Every reading is re-checked against the grant before it is
#: offered, so a card never widens it. PII, a file read, and a non-read
#: statement stay closed.
_CARDABLE_DIRECT = frozenset({"ungranted", "sql_relation_not_granted"})


def _closed(env: dict[str, Any], question: str) -> bool:
    """A closed refusal a card must not follow."""
    from dms_executor.grant_struct import customer_grant_reason
    from dms_executor.pipeline_failure import _direct_refusal
    from dms_executor.reconfirm import _refusal_codes, direct_abstain_reason

    if direct_abstain_reason(env, question) is None:
        return False
    if direct_abstain_reason({}, question) is not None:
        return True  # PII or a destructive statement in the question itself
    sql_used = env.get("sql_used")
    if isinstance(sql_used, str) and direct_abstain_reason({"sql_used": sql_used}, ""):
        return True
    for code in _refusal_codes(env):
        if not _direct_refusal(code):
            continue
        raw = code.strip().casefold()
        if raw.startswith("validate:"):
            raw = raw[len("validate:") :]
        if customer_grant_reason(raw) not in _CARDABLE_DIRECT:
            return True
    return False


def _ungranted(env: dict[str, Any]) -> bool:
    """The refusal was a read of a table this Space is not granted."""
    from dms_executor.grant_struct import customer_grant_reason
    from dms_executor.reconfirm import _refusal_codes

    for code in _refusal_codes(env):
        raw = code.strip().casefold()
        if raw.startswith("validate:"):
            raw = raw[len("validate:") :]
        if customer_grant_reason(raw) in _CARDABLE_DIRECT:
            return True
    return False


def _needs_cards(env: dict[str, Any], question: str) -> bool:
    from dms_executor.reconfirm import _unchecked
    from dms_executor.reply_hygiene import transport_code

    if not _unchecked(env):
        return False
    clarify = env.get("clarify")
    if isinstance(clarify, dict) and clarify.get("readings"):
        return False
    if env.get("access_needed") or isinstance(env.get("retry"), dict):
        return False
    if transport_code(env) is not None:
        return False
    if _closed(env, question):
        return False
    if str(env.get("abstain_reason") or "").startswith("ov_busy"):
        return False
    block = env.get("reconfirm")
    if not isinstance(block, dict):
        return True
    if block.get("reason_code") == "not_in_data" or block.get("actions"):
        return False
    # A Yes that runs held SQL, answers Cortex, or files a definition does
    # something a card cannot. Any other Yes only re-asks one question, so the
    # cards replace it; its question is the hint for the readings (F-TBD-81).
    return not (block.get("definition") or _held(block.get("token")))


def _held(token: Any) -> bool:
    """A Yes that runs held SQL, or answers Cortex, is already a real option."""
    if not isinstance(token, str) or not token:
        return False
    from dms_executor.reconfirm import peek_pending

    pending = peek_pending(token) or {}
    return bool(
        str(pending.get("sql") or "").strip()
        or pending.get("cortex_confirm")
        or pending.get("join_confirm")
    )


def _carded(
    env: dict[str, Any],
    *,
    question: str,
    space_id: str | None,
    session_id: str | None,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
    reply: Reply | None,
) -> dict[str, Any]:
    from dms_executor.askback_specific import _attach_picks, _probe, schema_block
    from dms_executor.envelope import assert_envelope_valid

    turn = SimpleNamespace(
        warehouse=warehouse, grantable=grantable, dialect=dialect or "", space_id=space_id
    )
    ungranted = _ungranted(env)
    # An ungranted read is its own card (the asked-for table is not granted); it is
    # never "not about this Space".
    probe_topic = offtopic_enabled() and not ungranted
    items: list[dict[str, str]] = []
    about_space: bool | None = None
    if callable(reply) and grantable:
        try:
            # The earlier reply carries the internal refusal, so the topic call omits it.
            prompt = _prompt(
                question,
                schema_block(turn),
                "" if probe_topic else _hint(env),
                ungranted=ungranted,
                topic=probe_topic,
            )
            raw_reply = reply(prompt)
            items = _items(raw_reply)
            about_space = _about_space(raw_reply) if probe_topic else None
        except Exception:
            items = []
    if about_space is False:
        return _offtopic(
            env,
            turn=turn,
            question=question,
            items=items,
            general=_general_answer(raw_reply),
            space_id=space_id,
            session_id=session_id,
            warehouse=warehouse,
            grantable=grantable,
            dialect=dialect,
        )
    if ungranted:
        # A granted table never stands in for the asked one: a reading that only
        # repeats the question would read as its answer.
        asked = " ".join(question.split()).rstrip("?").casefold()
        items = [i for i in items if i["text"].rstrip("?").casefold() != asked]
    # Rule 12: a reading whose probe matched nothing is not offered as a run.
    # Its wording can still be a rephrase card below.
    runnable = [
        item
        for item in _probe(turn, [item for item in items if item.get("sql")])
        if int(item.get("row_count") or 0) > 0
    ]
    runnable += _value_lists(turn, env)
    out = dict(env)
    block = out.pop("reconfirm", None)
    assumptions = list(out.get("assumptions") or [])
    if runnable:
        texts = [str(item["text"]) for item in runnable]
        out["assumptions"] = [*assumptions, "askback_cards:readings"]
        _attach_picks(
            out,
            question=question,
            runnable=runnable,
            space_id=space_id,
            session_id=session_id,
            warehouse=str(warehouse) if warehouse is not None else "",
            neither=_NEITHER if len(runnable) == 1 else None,
        )
        kind = "readings"
        if len(runnable) == 1:
            texts.append(_NEITHER)
        lead = f"{_READINGS_LEAD} " + " | ".join(texts)
        if ungranted:
            lead = f"{_UNGRANTED_LEAD} {lead}"
    else:
        actions = _actions(question, items, block, grantable, dialect)
        if not actions:
            return env
        _attach_actions(
            out,
            question=question,
            actions=actions,
            space_id=space_id,
            session_id=session_id,
        )
        out["assumptions"] = [*assumptions, "askback_cards:actions"]
        kind = "actions"
        lead = " ".join(
            part
            for part in (
                str(env.get("text") or "").strip(),
                _UNGRANTED_LEAD if ungranted else "",
                _ACTIONS_LEAD,
            )
            if part
        )
    out["askback_cards"] = kind
    short = _READINGS_LEAD if kind == "readings" else _ACTIONS_LEAD
    if ungranted:
        short = f"{_UNGRANTED_LEAD} {short}"
    for text in (lead, short):
        out["text"] = text
        try:
            assert_envelope_valid(out)
        except AssertionError:
            continue
        _drop_token(block)
        return out
    return env


def _about_space(reply: Any) -> bool | None:
    """The model's own verdict (``about_space``). None when it gave none."""
    from dms_executor.askback_specific import _json_dict

    payload: dict[str, Any] | None = None
    if isinstance(reply, dict):
        payload = reply
        if "about_space" not in payload:
            for key in ("text", "answer", "content"):
                body = payload.get(key)
                if isinstance(body, str):
                    payload = _json_dict(body) or payload
                    break
    elif isinstance(reply, str):
        payload = _json_dict(reply)
    verdict = payload.get("about_space") if isinstance(payload, dict) else None
    return verdict if isinstance(verdict, bool) else None


def _general_answer(reply: Any) -> str:
    """The model's short general-knowledge answer, or "" (gibberish, unsure, too long)."""
    from dms_executor.askback_specific import _json_dict

    payload: dict[str, Any] | None = reply if isinstance(reply, dict) else None
    if payload is None and isinstance(reply, str):
        payload = _json_dict(reply)
    elif payload is not None and "general_answer" not in payload:
        for key in ("text", "answer", "content"):
            body = payload.get(key)
            if isinstance(body, str):
                payload = _json_dict(body) or payload
                break
    raw = payload.get("general_answer") if isinstance(payload, dict) else None
    text = " ".join(raw.split()) if isinstance(raw, str) else ""
    return text if 0 < len(text) <= _GENERAL_MAX else ""


def _offtopic(
    env: dict[str, Any],
    *,
    turn: Any,
    question: str,
    items: list[dict[str, str]],
    general: str,
    space_id: str | None,
    session_id: str | None,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
) -> dict[str, Any]:
    """The model said the question is not about this Space (dms#975).

    The reply is a fixed sentence plus up to three questions the model wrote from the
    granted schema. A question is offered only when its own SELECT reads a granted
    table; one whose SELECT ran and returned rows is a run card, any other is a
    rephrase card (a pick asks it on the normal path, through every gate). Never a
    one-table card, which would ask the off-topic question again. Nothing is answered
    here: no rows, no values, no SQL used, no figure from the data. The optional
    general-knowledge answer is text only, labelled, and never a badge or a value.
    """
    from dms_executor.askback_specific import _attach_picks, _probe
    from dms_executor.envelope import assert_envelope_valid

    asked = " ".join(question.split()).rstrip("?").casefold()
    grounded = [
        item
        for item in items
        if item["text"].rstrip("?").casefold() != asked
        and item.get("sql")
        and _named_tables([item], grantable, dialect)
    ]
    runnable = [
        {**item, "question": str(item["text"])}
        for item in _probe(turn, grounded)
        if int(item.get("row_count") or 0) > 0
    ]
    out = dict(env)
    block = out.pop("reconfirm", None)
    assumptions = list(out.get("assumptions") or [])
    if runnable:
        out["assumptions"] = [*assumptions, "askback_cards:offtopic"]
        _attach_picks(
            out,
            question=question,
            runnable=runnable,
            space_id=space_id,
            session_id=session_id,
            warehouse=str(warehouse) if warehouse is not None else "",
        )
        texts = [str(item["text"]) for item in runnable]
    else:
        actions = [
            {"kind": "rephrase", "text": i["text"], "ask_question": i["text"], "ask_tables": None}
            for i in grounded
        ][:_CAP]
        if actions:
            _attach_actions(
                out,
                question=question,
                actions=actions,
                space_id=space_id,
                session_id=session_id,
            )
            out["assumptions"] = [*assumptions, "askback_cards:offtopic"]
        texts = [str(a["text"]) for a in actions]
    out["askback_cards"] = "offtopic"
    head = f"{_OFFTOPIC_LEAD} {_GENERAL_LABEL} {general}" if general else _OFFTOPIC_LEAD
    tail = f"{_OFFTOPIC_READINGS} " + " | ".join(texts)
    candidates = [f"{head} {tail}"] if texts else []
    candidates += [head, _OFFTOPIC_LEAD] if general else [_OFFTOPIC_LEAD]
    for text in candidates:
        out["text"] = text
        try:
            assert_envelope_valid(out)
        except AssertionError:
            continue
        _drop_token(block)
        return out
    return env


def _value_lists(turn: Any, env: dict[str, Any]) -> list[dict[str, Any]]:
    """VALUE-LIST-CLEAR-01 (F-TBD-124a): a ``value_not_found`` refusal that withheld every
    stored value of its column offers one reading that lists them.

    Keyed to the structured code and its withheld count, never to question text. The
    reading is probed like any other (grant, validation, read-only run) and its rows
    reach the asker only, through the pick door. A column the classifier marks personal
    by name, or by the values the probe read, gets no reading.
    """
    from dms_executor.askback_specific import _probe
    from dms_executor.reconfirm import _refusal_codes
    from dms_executor.stated_values import (
        column_classed_personal,
        value_list_reading,
        withheld_listing,
    )

    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for code in _refusal_codes(env):
        named = withheld_listing(code)
        if named is None or named in seen:
            continue
        seen.add(named)
        relation, column = named
        if column_classed_personal(relation, column, []):
            continue
        for item in _probe(turn, [value_list_reading(relation, column)]):
            rows = item.get("rows") or []
            values = [str(v) for row in rows for v in row.values() if v is not None]
            if values and not column_classed_personal(relation, column, values):
                out.append(item)
    return out


def _hint(env: dict[str, Any]) -> str:
    """The reply so far, and any readings it named. Text the user was shown."""
    parts: list[str] = []
    block = env.get("reconfirm")
    if isinstance(block, dict):
        reason = str(block.get("reason_text") or "").strip()
        if reason:
            parts.append(reason)
        for key in ("suggested_question", "closest_question"):
            named = " ".join(str(block.get(key) or "").split())
            if named.casefold() not in _EMPTY and named not in parts and named not in reason:
                parts.append("Suggested: " + named)
        raw = block.get("readings")
        if isinstance(raw, list):
            for item in raw[:4]:
                text = item.get("text") if isinstance(item, dict) else item
                if isinstance(text, str) and text.strip():
                    parts.append("Reading: " + " ".join(text.split()))
    if not parts:
        text = str(env.get("text") or "").strip()
        if text:
            parts.append(text)
    return "\n".join(parts)[:1200]


def _prompt(
    question: str,
    schema: str,
    hint: str,
    *,
    ungranted: bool = False,
    topic: bool = False,
) -> str:
    lines = [
        "Reply with a JSON object and nothing else. "
        + (
            "The key about_space is true when the question asks about the data in the "
            "granted schema, and false when it is general knowledge, small talk, "
            "gibberish, or about data this schema does not hold. "
            "When about_space is false, the key general_answer is a short answer "
            "(at most two sentences, no figures about the user's data) from general "
            "knowledge when the question is a real question, and an empty string when "
            "it is gibberish or you are unsure. "
            "Also when about_space is false, write each reading as a question the granted "
            "schema can answer, plain words, no table or column names, no codes, and "
            "never an answer to the question. "
            if topic
            else ""
        )
        + "The key readings is an array of up to 3 items. "
        "Each item has text and sql. "
        "text is one reading of this question, written as a question the user could ask. "
        "sql is one read-only SELECT for that reading, using only the granted schema.",
    ]
    if hint:
        lines.append(
            "An earlier reply to this question said the following. "
            "If it names readings, write one item for each.\n" + hint
        )
    if ungranted:
        lines.append(
            "Part of this question needs a table that is not in the granted schema. "
            "Write each text as the narrower question its SQL answers, naming what it measures. "
            "Do not repeat the question."
        )
    lines.append(f"Granted schema:\n{schema}")
    lines.append(f"Question:\n{question}")
    return "\n".join(lines)


def _items(reply: Any) -> list[dict[str, str]]:
    """Readings from a model reply: text, and SQL when it wrote one."""
    from dms_executor.askback_specific import _canned, _json_dict

    payload: dict[str, Any] | None
    if isinstance(reply, str):
        payload = {"text": reply}
    elif isinstance(reply, dict):
        payload = reply
    else:
        return []
    raw = payload.get("readings")
    if not isinstance(raw, list):
        for key in ("text", "answer", "content", "query_sql"):
            body = payload.get(key)
            if isinstance(body, str):
                parsed = _json_dict(body)
                if isinstance(parsed, dict) and isinstance(parsed.get("readings"), list):
                    raw = parsed["readings"]
                    break
    if not isinstance(raw, list):
        return []
    canned = _canned()
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        text = " ".join(str(item.get("text") or "").split())
        if not text or text in canned or text.casefold() in seen:
            continue
        seen.add(text.casefold())
        sql = str(item.get("sql") or "").strip().rstrip(";").rstrip()
        out.append({"text": text, "sql": sql})
        if len(out) == _CAP:
            break
    return out


def _actions(
    question: str,
    items: list[dict[str, str]],
    block: Any,
    grantable: set[str],
    dialect: str | None,
) -> list[dict[str, Any]]:
    """Rephrase cards, then one-table cards, three at most."""
    # A card that asks the asked words again is not an option.
    asked = " ".join(str(question or "").split()).casefold()
    rephrase: list[str] = []
    candidates = [item["text"] for item in items]
    # The reconfirm's own question is a fallback, not a fourth wording.
    if isinstance(block, dict) and not candidates:
        candidates += [
            " ".join(str(block.get(key) or "").split())
            for key in ("closest_question", "suggested_question")
        ]
    for text in candidates:
        folded = text.casefold()
        if folded in _EMPTY or folded == asked or text in rephrase:
            continue
        rephrase.append(text)
    actions: list[dict[str, Any]] = [
        {"kind": "rephrase", "text": text, "ask_question": text, "ask_tables": None}
        for text in rephrase[:_REPHRASE_CAP]
    ]
    tables = _named_tables(items, grantable, dialect)
    if not tables and len(grantable) <= _CAP:
        tables = sorted(grantable, key=str.casefold)
    for table in tables:
        if len(actions) == _CAP:
            break
        actions.append(
            {
                "kind": "pick_table",
                "text": f"Answer it from {table} only",
                "ask_question": question,
                "ask_tables": [table],
            }
        )
    return actions


def _named_tables(
    items: list[dict[str, str]], grantable: set[str], dialect: str | None
) -> list[str]:
    """Granted tables the model's SELECTs read, first-named order."""
    import sqlglot
    from sqlglot import exp

    from dms_executor.demo_warehouse import SERVING_DIALECT

    by_fold = {name.casefold(): name for name in grantable}
    found: list[str] = []
    for item in items:
        sql = item.get("sql") or ""
        if not sql:
            continue
        try:
            tree = sqlglot.parse_one(sql, read=dialect or SERVING_DIALECT)
        except Exception:
            continue
        if tree is None:
            continue
        for table in tree.find_all(exp.Table):
            name = table.name
            full = f"{table.db}.{name}" if table.db else name
            hit = by_fold.get(full.casefold()) or by_fold.get(name.casefold())
            if hit and hit not in found:
                found.append(hit)
    return found


def _attach_actions(
    env: dict[str, Any],
    *,
    question: str,
    actions: list[dict[str, Any]],
    space_id: str | None,
    session_id: str | None,
) -> None:
    """The clarify card, one button per action. A pick asks; nothing runs here."""
    from dms_core.ids import mint_id

    from dms_executor.clarify import save_question_readings
    from dms_executor.envelope import attach_clarify_block

    clarify_id = mint_id("clr")
    readings = [{"id": f"a{n}", **action} for n, action in enumerate(actions, start=1)]
    save_question_readings(
        clarify_id,
        question=question,
        readings=readings,
        space_id=space_id,
        session_id=session_id,
        tables=None,
    )
    attach_clarify_block(
        env,
        question=question,
        readings=[
            {"id": item["id"], "text": item["text"], "kind": item["kind"]} for item in readings
        ],
        clarify_id=clarify_id,
    )


def _drop_token(block: Any) -> None:
    """The card is the one confirm: the reconfirm Yes token it replaced is spent."""
    if not isinstance(block, dict):
        return
    token = block.get("token")
    if isinstance(token, str) and token:
        from dms_executor.reconfirm import take_pending

        take_pending(token)


def _ask_deadline() -> float | None:
    """This ask's deadline on the monotonic clock. None when the ask names none."""
    from cortex_client.ask_clock import current_clock

    deadline = getattr(current_clock(), "deadline", None)
    return None if deadline is None else float(deadline)


def _model_budget() -> tuple[float, float] | None | bool:
    """``(upstream_s, wait_deadline)`` for the readings call, inside the ask deadline.

    None: the ask names no deadline, so the call keeps ``UPSTREAM_S`` as before.
    False: too little time is left for a model call. Otherwise the model gets
    the smaller of ``UPSTREAM_S`` and what is left after the delivery margin
    and the least queue wait, and the queue wait ends where the model time
    must start. The two add up to no more than the time left.
    """
    from dms_executor.qualifier_ai import UPSTREAM_S

    deadline = _ask_deadline()
    if deadline is None:
        return None
    usable = deadline - time.monotonic() - _DELIVER_S
    model_s = min(float(UPSTREAM_S), usable - _QUEUE_S)
    if model_s < _MIN_MODEL_S:
        return False
    # From the deadline itself, not a second clock read: the queue wait plus
    # the model time end exactly the delivery margin before the ask deadline.
    return model_s, deadline - _DELIVER_S - model_s


def readings_reply() -> Reply:
    """One OpenVault chat call (role ``reason``) per prompt; the reply text.

    Not ``compute_insights``: that is Cortex's governed planner, which
    abstains on a readings prompt before any model runs. This is the judge's
    transport, so the key, the egress declaration, and the busy handling are
    the ones that call already has.
    """
    from dms_executor.qualifier_ai import ROLE_ALIAS, default_transport

    def _reply(prompt: str) -> Any:
        body = {"role": ROLE_ALIAS, "messages": [{"role": "user", "content": prompt}]}
        budget = _model_budget()
        if budget is False:
            return None
        if isinstance(budget, tuple):
            upstream_s, wait_deadline = budget
            reply = default_transport(body, upstream_s=upstream_s, deadline=wait_deadline)
        else:
            reply = default_transport(body)
        if isinstance(reply, dict) and isinstance(reply.get("choices"), list) and reply["choices"]:
            first = reply["choices"][0]
            message = first.get("message") if isinstance(first, dict) else None
            content = message.get("content") if isinstance(message, dict) else None
            return content if isinstance(content, str) else None
        return reply

    return _reply


__all__ = ["ENV", "OFFTOPIC_ENV", "attach_cards", "enabled", "offtopic_enabled", "readings_reply"]
