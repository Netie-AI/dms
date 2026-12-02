"""NL61 ask-back choices. Flag default off. The digit 1 only.

``DMS_ASKBACK_CHOICES`` off: callers do not enter, and the SQL-writer
question is unchanged.

On, an ask-back that has no card yet is one OpenVault call (role ``reason``).
The model reads the granted schema, the ontology, verified examples, and the
earlier attempt, and calls ``offer_choices``. It returns two to four choices:

* ``reading``: a likely reading, the column or metric it uses, and one SELECT.
  A pick runs that stored SELECT. The model is not called again.
* ``connect``: the schema has nothing that can answer, so the choice asks to
  add a connector or upload data. A pick keeps the plan and does not recompute.
* ``define``: a business constant is not in the schema or the definitions, so
  the choice asks for the number or the definition. A pick keeps the plan.

The three blanket gates stay gates. ``JoinChecker.check`` refuses a set
operation (space_ontology.py lines 1485-1486), a CTE over a join (lines
1487-1488), and a filter in a LEFT JOIN ON (line 1524), because each can
change which rows count. Those refusals are the earlier attempt the model
sees. They are not a branch in this module, and they are not a sentence we
write. A closed refusal (PII, a destructive statement) is left alone.

The SQL writer, on the same flag, is told the output contract: ``sql`` and
``output_columns``, and the SELECT list is exactly the columns the question
asks to see. A declared list that the SELECT does not match is sent back as
a repair reason. Nothing here drops a column after the fact.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ENV = "DMS_ASKBACK_CHOICES"
TOOL_NAME = "offer_choices"
_KIND = frozenset({"reading", "connect", "define"})
_MIN = 2
_MAX = 4
_TEXT_CAP = 400
_CONTRACT: ContextVar[list[str] | None] = ContextVar("dms_output_contract", default=None)

_SYSTEM = (
    "You help someone choose what a question means before any figure is given. "
    "Offer two to four concrete choices by calling the offer_choices tool. "
    "A reading names the column or metric it uses and includes one read-only SELECT. "
    "Use connect when the granted schema has no column that can answer, and write "
    "that choice as asking them to add a connector or upload data. "
    "Use define when a business constant is not in the schema or the definitions, "
    "and write that choice as asking them for the number or the definition. "
    "Do not add a connect or define choice when a reading can answer. "
    "Do not state a figure. The examples are steward-approved questions and SQL; "
    "follow their shape, and do not copy one as this answer."
)

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["choices"],
    "properties": {
        "choices": {
            "type": "array",
            "minItems": _MIN,
            "maxItems": _MAX,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["kind", "text", "uses", "sql"],
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["reading", "connect", "define"],
                        "description": (
                            "reading: a column or metric in the schema can answer. "
                            "connect: no granted column can answer. "
                            "define: a number or definition is not in the schema."
                        ),
                    },
                    "text": {
                        "type": "string",
                        "description": "One concrete choice in the user's words. No figure.",
                    },
                    "uses": {
                        "type": "string",
                        "description": (
                            "The column or metric this reading uses. "
                            "Empty when kind is connect or define."
                        ),
                    },
                    "sql": {
                        "type": "string",
                        "description": (
                            "One read-only SELECT for a reading, projecting only "
                            "the columns the choice needs. Empty for connect and define."
                        ),
                    },
                },
            },
        }
    },
}

_TOOL = {
    "name": TOOL_NAME,
    "description": (
        "Offer two to four choices when a question has more than one reading, "
        "or the granted schema cannot answer it as asked. "
        "Use a reading when a granted column or metric can answer, and name it in uses. "
        "Use connect only when no granted column can answer, to ask for a connector or an upload. "
        "Use define only when the question depends on a number or a definition "
        "that is not in the schema or the definitions. "
        "A reading's sql is one read-only SELECT. connect and define leave sql empty. "
        "Do not answer the question in this call."
    ),
    "strict": True,
    "input_schema": _SCHEMA,
    "parameters": _SCHEMA,
}

Reply = Callable[[dict[str, Any]], Any]


def enabled() -> bool:
    """True only when ``DMS_ASKBACK_CHOICES`` is the digit 1."""
    return os.environ.get(ENV) == "1"


def tool_schema() -> dict[str, Any]:
    """The offer_choices tool. Tests read this; the model call sends it."""
    return json.loads(json.dumps(_TOOL))


def reset_output_contract() -> None:
    """Drop a previous ask's declared columns."""
    _CONTRACT.set(None)


def note_output_contract(payload: dict[str, Any] | None, sql: str | None) -> str | None:
    """Remember ``output_columns``. Flag off returns ``sql`` and does not parse it.

    A JSON object in ``sql`` is the output contract. The SELECT inside it is
    what runs. A plain SELECT is returned as it was given.
    """
    if not enabled():
        return sql
    declared = _columns_of(payload)
    inner: str | None = None
    if isinstance(sql, str):
        parsed = _json_object(sql)
        if parsed is not None:
            declared = declared or _columns_of(parsed)
            found = str(parsed.get("sql") or "").strip()
            inner = found or None
    _CONTRACT.set(declared)
    return inner or sql


def output_contract_reason(sql: str) -> str | None:
    """A repair reason when the SELECT list is not the declared columns.

    No declaration means no reason. The SQL is not rewritten here.
    """
    if not enabled():
        return None
    wanted = _CONTRACT.get()
    if not wanted:
        return None
    got = _select_names(sql)
    if got is None:
        return None
    if [name.casefold() for name in got] == [name.casefold() for name in wanted]:
        return None
    return (
        "output_contract: the SELECT list is "
        + ", ".join(got)
        + "; output_columns is "
        + ", ".join(wanted)
        + ". Rewrite sql so the SELECT list is exactly output_columns, "
        + "and output_columns is only what the question asks to see."
    )


def attach_choices(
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
    """Model choices on an ask-back with none. Flag off is a no-op."""
    if not enabled() or not isinstance(env, dict):
        return env
    if _skip(env, question):
        return env
    if not callable(reply):
        return env
    try:
        body = _request(
            question,
            env,
            warehouse=warehouse,
            grantable=grantable,
            dialect=dialect,
            space_id=space_id,
        )
        parsed = _parse_choices(reply(body))
        return _attach(
            env,
            question=question,
            choices=parsed,
            space_id=space_id,
            session_id=session_id,
            warehouse=warehouse,
            grantable={str(name) for name in grantable if str(name).strip()},
            dialect=dialect,
        )
    except Exception:
        return env


def resume_choice(choice: dict[str, Any]) -> dict[str, Any]:
    """The connect or define pick. The stored plan stays. No model call."""
    from dms_executor.abstain import build_abstain
    from dms_executor.envelope import assert_envelope_valid

    kind = str(choice.get("kind") or "")
    text = " ".join(str(choice.get("text") or "").split())
    plan_id = str(choice.get("plan_id") or "")
    env = build_abstain(
        reason=f"askback_choices:{kind}",
        question=str(choice.get("question") or ""),
        stage="clarify_pick",
        answer_id="ans_askback_choice",
        text=text,
        abstain_reason=f"askback_choices:{kind}",
        rows=[],
        sql_used=None,
        values=[],
        assumptions=[f"askback_choices:{kind}", f"askback_choices:plan:{plan_id}"],
        space_id=choice.get("space_id") if isinstance(choice.get("space_id"), str) else None,
        session_id=choice.get("session_id") if isinstance(choice.get("session_id"), str) else None,
        ask_mode="live",
        route="needs_clarification",
    )
    assert_envelope_valid(env)
    return env


def choices_reply() -> Reply:
    """One OpenVault chat call (role ``reason``). The whole completion."""
    from dms_executor.qualifier_ai import ROLE_ALIAS, default_transport

    def _reply(body: dict[str, Any]) -> Any:
        sent = dict(body)
        sent["role"] = ROLE_ALIAS
        return default_transport(sent)

    return _reply


def _skip(env: dict[str, Any], question: str) -> bool:
    from dms_executor.askback_cards import _closed
    from dms_executor.reconfirm import _unchecked
    from dms_executor.reply_hygiene import transport_code

    if not _unchecked(env):
        return True
    clarify = env.get("clarify")
    if isinstance(clarify, dict) and clarify.get("readings"):
        return True
    if env.get("access_needed") or isinstance(env.get("retry"), dict):
        return True
    if transport_code(env) is not None:
        return True
    if _closed(env, question):
        return True
    return str(env.get("abstain_reason") or "").startswith("ov_busy")


def _request(
    question: str,
    env: dict[str, Any],
    *,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
    space_id: str | None,
) -> dict[str, Any]:
    from dms_executor.askback_specific import _examples_prompt, _ontology_prompt, schema_block
    from dms_executor.qualifier_ai import ROLE_ALIAS

    turn = SimpleNamespace(
        question=question,
        warehouse=warehouse,
        grantable=set(grantable),
        dialect=dialect or "",
        space_id=space_id,
        ontology=None,
    )
    user = "\n".join(
        [
            "<schema>",
            schema_block(turn),
            "</schema>",
            "<ontology>",
            _ontology_prompt(turn),
            "</ontology>",
            "<examples>",
            _examples_prompt(turn),
            "</examples>",
            "<earlier_attempt>",
            _earlier(env),
            "</earlier_attempt>",
            "<question>",
            question,
            "</question>",
        ]
    )
    return {
        "role": ROLE_ALIAS,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": user},
        ],
        "tools": [_TOOL],
        "tool_choice": "auto",
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": TOOL_NAME, "schema": _SCHEMA},
        },
    }


def _earlier(env: dict[str, Any]) -> str:
    """The refusal the model is choosing around. Codes live on the envelope."""
    parts: list[str] = []
    reason = str(env.get("abstain_reason") or "").strip()
    if reason:
        parts.append(reason)
    assumptions = env.get("assumptions")
    if isinstance(assumptions, list):
        for item in assumptions:
            text = str(item).strip()
            if text and text not in parts:
                parts.append(text)
    block = env.get("reconfirm")
    if isinstance(block, dict):
        text = str(block.get("reason_text") or "").strip()
        if text and text not in parts:
            parts.append(text)
    sql = env.get("sql_used")
    if isinstance(sql, str) and sql.strip():
        parts.append(sql.strip()[:1500])
    if not parts:
        text = str(env.get("text") or "").strip()
        if text:
            parts.append(text[:1500])
    return "\n".join(parts)[:2000]


def _attach(
    env: dict[str, Any],
    *,
    question: str,
    choices: list[dict[str, str]],
    space_id: str | None,
    session_id: str | None,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
) -> dict[str, Any]:
    from dms_core.ids import mint_id

    from dms_executor.askback_specific import _probe
    from dms_executor.clarify import save_choice_plan
    from dms_executor.envelope import assert_envelope_valid, attach_clarify_block

    readings = [item for item in choices if item["kind"] == "reading" and item["sql"]]
    turn = SimpleNamespace(
        warehouse=warehouse,
        grantable=grantable,
        dialect=dialect or "",
        space_id=space_id,
    )
    ran = {
        item["sql"]: item for item in _probe(turn, readings) if int(item.get("row_count") or 0) > 0
    }
    kept: list[dict[str, str]] = []
    for item in choices:
        if item["kind"] == "reading":
            if item["sql"] not in ran:
                continue
        kept.append(item)
        if len(kept) == _MAX:
            break
    if len(kept) < _MIN:
        return env
    plan_id = mint_id("pln")
    clarify_id = mint_id("clr")
    stored: list[dict[str, str]] = []
    counts = {"reading": 0, "connect": 0, "define": 0}
    prefix = {"reading": "r", "connect": "c", "define": "d"}
    for item in kept:
        kind = item["kind"]
        counts[kind] += 1
        stored.append({"id": f"{prefix[kind]}{counts[kind]}", **item})
    save_choice_plan(
        clarify_id,
        question=question,
        plan_id=plan_id,
        readings=stored,
        space_id=space_id,
        session_id=session_id,
        warehouse=str(warehouse) if warehouse is not None else "",
    )
    out = dict(env)
    block = out.pop("reconfirm", None)
    lines = [
        f"{item['text']} ({item['uses']})" if item["uses"] else item["text"] for item in stored
    ]
    out["text"] = " | ".join(lines)
    out["assumptions"] = [
        *list(out.get("assumptions") or []),
        "askback_choices",
        f"askback_choices:plan:{plan_id}",
    ]
    out["askback_choices"] = "model"
    attach_clarify_block(
        env=out,
        question=question,
        readings=[
            {
                "id": item["id"],
                "text": item["text"],
                "kind": item["kind"],
                "uses": item["uses"],
            }
            for item in stored
        ],
        clarify_id=clarify_id,
    )
    try:
        assert_envelope_valid(out)
    except AssertionError:
        return env
    _drop_reconfirm(block)
    return out


def _drop_reconfirm(block: Any) -> None:
    if not isinstance(block, dict):
        return
    token = block.get("token")
    if isinstance(token, str) and token:
        from dms_executor.reconfirm import take_pending

        take_pending(token)


def _parse_choices(reply: Any) -> list[dict[str, str]]:
    payload = _payload(reply)
    raw = payload.get("choices") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for item in raw:
        parsed = _one(item)
        if parsed is None:
            continue
        key = parsed["text"].casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(parsed)
        if len(out) == _MAX:
            break
    return out


def _one(item: Any) -> dict[str, str] | None:
    if not isinstance(item, dict):
        return None
    kind = str(item.get("kind") or "").strip()
    if kind not in _KIND:
        return None
    text = " ".join(str(item.get("text") or "").split())
    if not text or len(text) > _TEXT_CAP:
        return None
    uses = " ".join(str(item.get("uses") or "").split())
    sql = str(item.get("sql") or "").strip().rstrip(";").strip()
    if kind == "reading":
        if not uses or not sql:
            return None
    else:
        uses = ""
        sql = ""
    return {"kind": kind, "text": text, "uses": uses, "sql": sql}


def _payload(reply: Any) -> dict[str, Any] | None:
    if isinstance(reply, str):
        return _json_object(reply)
    if not isinstance(reply, dict):
        return None
    if isinstance(reply.get("choices"), list) and reply["choices"]:
        first = reply["choices"][0]
        # A tool completion wraps the choices. A direct object is the contract.
        if isinstance(first, dict) and (
            "message" in first or "text" in first and "kind" not in first
        ):
            message = first.get("message") if isinstance(first.get("message"), dict) else None
            found = _from_message(message) if message else None
            if found is not None:
                return found
        if isinstance(first, dict) and "kind" in first:
            return reply
    return _from_message(reply.get("message") if isinstance(reply.get("message"), dict) else reply)


def _from_message(message: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(message, dict):
        return None
    calls = message.get("tool_calls")
    if isinstance(calls, list):
        for call in calls:
            if not isinstance(call, dict):
                continue
            fn = call.get("function") if isinstance(call.get("function"), dict) else call
            if not isinstance(fn, dict) or str(fn.get("name") or "") != TOOL_NAME:
                continue
            args = fn.get("arguments", fn.get("input"))
            if isinstance(args, str):
                parsed = _json_object(args)
            elif isinstance(args, dict):
                parsed = args
            else:
                parsed = None
            if isinstance(parsed, dict) and isinstance(parsed.get("choices"), list):
                return parsed
    content = message.get("content")
    if isinstance(content, dict):
        return content
    if isinstance(content, str):
        return _json_object(content)
    if isinstance(message.get("choices"), list):
        return message
    return None


def _columns_of(payload: Any) -> list[str] | None:
    if not isinstance(payload, dict) or "output_columns" not in payload:
        return None
    raw = payload.get("output_columns")
    if not isinstance(raw, list) or not raw:
        return None
    names: list[str] = []
    for item in raw:
        name = " ".join(str(item).split())
        if name and name not in names:
            names.append(name)
    return names or None


def _json_object(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    if not raw.startswith("{"):
        return None
    try:
        got = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return got if isinstance(got, dict) else None


def _select_names(sql: str) -> list[str] | None:
    import sqlglot
    from sqlglot import exp

    from dms_executor.demo_warehouse import SERVING_DIALECT

    try:
        tree = sqlglot.parse_one(sql, read=SERVING_DIALECT)
    except Exception:
        return None
    node = tree
    while isinstance(node, exp.Union):
        node = node.this
    if not isinstance(node, exp.Select):
        return None
    names: list[str] = []
    for proj in node.expressions:
        if isinstance(proj, exp.Alias):
            names.append(str(proj.alias))
        elif isinstance(proj, exp.Column):
            names.append(str(proj.name))
        else:
            label = str(getattr(proj, "alias_or_name", "") or "").strip()
            if label:
                names.append(label)
    return names or None


__all__ = [
    "ENV",
    "TOOL_NAME",
    "attach_choices",
    "choices_reply",
    "enabled",
    "note_output_contract",
    "output_contract_reason",
    "reset_output_contract",
    "resume_choice",
    "tool_schema",
]
