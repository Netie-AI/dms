"""DMS_PLAYBOOK_AGENT. Default off.

On only when the flag is the digit 1. Off, ``take_playbook`` returns None
without opening the database or calling a model, and the live ask path is
unchanged.

On, one agent loop answers from the Space playbook. The model gets the
question plus a cached system prefix (playbook, schema, ontology) and tools
to list tables, describe a table, sample values, run read-only SQL, and look
up a rule or an example. Checks that used to refuse (fan-out, join, personal
data, mixed units) come back as tool errors so the model can repair the SQL
or ask one specific question. Extra SQL runs only after a failed check or
when two results disagree.

The model writes the SQL and the answer. This module is the harness.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from dms_executor.playbook import enabled, load, lookup_example, lookup_rule, render

logger = logging.getLogger(__name__)

FLAG = "DMS_PLAYBOOK_AGENT"
ROLE = "sql"
MAX_TURNS = 6
SAMPLE_N = 12
BADGE = "AI_SQL_RAN"

Chat = Callable[..., dict[str, Any]]


def take_playbook(
    question: str,
    *,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
    space_id: str | None,
    session_id: str | None,
    chat: Chat | None = None,
    ontology_items: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """The ask envelope when the flag is on. None when it is off, so the old path runs.

    Off does not open the database. On returns None when there is no warehouse
    or no model, so a deployment without a model still reaches the old path.
    """
    if not enabled():
        return None
    if warehouse is None or not Path(warehouse).exists():
        return None
    try:
        return run_playbook(
            question,
            warehouse=Path(warehouse),
            grantable=grantable,
            dialect=dialect,
            space_id=space_id,
            session_id=session_id,
            chat=chat,
            ontology_items=ontology_items,
        )
    except Exception:
        logger.exception("playbook_agent_failed")
        return None


def run_playbook(
    question: str,
    *,
    warehouse: Path,
    grantable: set[str],
    dialect: str | None,
    space_id: str | None,
    session_id: str | None,
    chat: Chat | None = None,
    ontology_items: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any] | None:
    from dms_executor.plain_path import schema_map

    mapped = schema_map(
        warehouse,
        grantable,
        dialect=dialect,
        space_id=space_id,
        ontology_items=ontology_items,
    )
    schema_text = _schema_from_map(mapped)
    book = load(
        space_id,
        schema_text=schema_text,
        ontology_text=str(mapped.get("onto_text") or ""),
    )
    prefix = _system_prompt() + "\n\n" + render(book)
    caller = chat if chat is not None else _default_chat
    if chat is None and not _model_configured():
        return None

    messages: list[dict[str, Any]] = [
        _system_message(prefix),
        {
            "role": "user",
            "content": f"<question>\n{question}\n</question>",
        },
    ]
    tools = _tools()
    last_sql = ""
    last_rows: list[dict[str, Any]] = []
    last_cols: list[str] = []
    candidates: list[tuple[str, str]] = []
    ask_text = ""
    allow_sql = True

    for _turn in range(MAX_TURNS):
        try:
            reply = caller(messages, tools=tools)
        except TypeError:
            reply = caller(messages)
        except Exception:
            logger.exception("playbook_model_failed")
            return None
        calls = _tool_calls(reply)
        if not calls:
            text = _text_of(reply).strip()
            if last_rows and text:
                return _served(
                    question,
                    text=text,
                    sql=last_sql,
                    rows=last_rows,
                    space_id=space_id,
                    session_id=session_id,
                )
            if text:
                ask_text = text
            break
        messages.append(_assistant_message(calls))
        stop = False
        for call in calls:
            name = call["name"]
            args = call["args"]
            if name == "list_tables":
                payload = {"tables": sorted(mapped.get("tables") or {})}
                messages.append(_tool_result(call, payload, False))
            elif name == "describe_table":
                payload, err = _describe(mapped, str(args.get("table") or ""))
                messages.append(_tool_result(call, payload, err))
            elif name == "sample_values":
                payload, err = _sample(
                    warehouse,
                    dialect or str(mapped.get("dialect") or ""),
                    mapped,
                    str(args.get("table") or ""),
                    str(args.get("column") or ""),
                )
                messages.append(_tool_result(call, payload, err))
            elif name == "lookup_rule":
                payload = {"rules": lookup_rule(book, str(args.get("query") or ""))}
                messages.append(_tool_result(call, payload, False))
            elif name == "lookup_example":
                payload = {"examples": lookup_example(book, str(args.get("query") or ""))}
                messages.append(_tool_result(call, payload, False))
            elif name == "run_sql":
                if not allow_sql:
                    messages.append(
                        _tool_result(
                            call,
                            {
                                "error": "extra_sql",
                                "how_to_fix": (
                                    "The last query passed. Call return_answer, "
                                    "or run_sql only after a failed check."
                                ),
                            },
                            True,
                        )
                    )
                    continue
                sql = str(args.get("sql") or "")
                payload, err, rows, cols, ran = _run_checked(
                    sql,
                    question=question,
                    warehouse=warehouse,
                    grantable=grantable,
                    dialect=dialect or str(mapped.get("dialect") or ""),
                    space_id=space_id,
                    mapped=mapped,
                )
                messages.append(_tool_result(call, payload, err))
                if err:
                    allow_sql = True
                    continue
                fingerprint = json.dumps(rows, default=str, sort_keys=True)
                disagreed = bool(candidates and candidates[-1][1] != fingerprint)
                if disagreed:
                    allow_sql = True
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "<check>Two SQL results disagree. Write one SQL that "
                                "matches the playbook and the question, or ask_person."
                                "</check>"
                            ),
                        }
                    )
                else:
                    allow_sql = False
                candidates.append((ran, fingerprint))
                last_sql, last_rows, last_cols = ran, rows, cols
            elif name == "ask_person":
                ask_text = str(args.get("question") or args.get("text") or "").strip()
                stop = True
            elif name == "return_answer":
                text = str(args.get("text") or args.get("answer") or "").strip()
                if last_rows and text and _figures_ok(text, last_rows, question):
                    return _served(
                        question,
                        text=text,
                        sql=last_sql,
                        rows=last_rows,
                        space_id=space_id,
                        session_id=session_id,
                    )
                if last_rows and text:
                    messages.append(
                        _tool_result(
                            call,
                            {
                                "error": "figure_not_in_rows",
                                "how_to_fix": "Use only numbers that appear in the executed rows.",
                            },
                            True,
                        )
                    )
                elif last_rows:
                    return _served(
                        question,
                        text=_rows_sentence(last_rows, last_cols),
                        sql=last_sql,
                        rows=last_rows,
                        space_id=space_id,
                        session_id=session_id,
                    )
                else:
                    messages.append(
                        _tool_result(
                            call,
                            {"error": "no_rows", "how_to_fix": "Call run_sql first."},
                            True,
                        )
                    )
            else:
                messages.append(_tool_result(call, {"error": f"unknown_tool:{name}"}, True))
        if stop:
            break

    if last_rows and not ask_text:
        return _served(
            question,
            text=_rows_sentence(last_rows, last_cols),
            sql=last_sql,
            rows=last_rows,
            space_id=space_id,
            session_id=session_id,
        )
    if ask_text:
        return _ask_back(question, ask_text, space_id=space_id, session_id=session_id)
    return None


def _model_configured() -> bool:
    if os.environ.get("DMS_LLM_DIRECT", "").strip() == "1":
        return True
    return bool(os.environ.get("OPENVAULT_URL", "").strip())


def _default_chat(
    messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    from dms_executor.plain_path import ov_chat

    return ov_chat(messages, tools=tools)


def _system_prompt() -> str:
    path = Path(__file__).resolve().parents[3] / "prompts" / "playbook" / "system.md"
    return path.read_text(encoding="utf-8").strip()


def _system_message(prefix: str) -> dict[str, Any]:
    return {
        "role": "system",
        "content": [
            {
                "type": "text",
                "text": prefix,
                "cache_control": {"type": "ephemeral"},
            }
        ],
    }


def _schema_from_map(mapped: Mapping[str, Any]) -> str:
    tables = mapped.get("tables") or {}
    lines: list[str] = []
    if not isinstance(tables, Mapping):
        return ""
    for _key, info in tables.items():
        if not isinstance(info, Mapping):
            continue
        name = str(info.get("name") or "")
        cols = info.get("columns") or []
        bits = []
        for col in cols:
            if isinstance(col, Mapping):
                bits.append(f"{col.get('name')}:{col.get('type')}")
        lines.append(f"{name} ({', '.join(bits)})")
        for fk in info.get("fks") or []:
            if isinstance(fk, Mapping):
                lines.append(f"  fk {fk.get('column')} -> {fk.get('ref')}({fk.get('ref_column')})")
    return "\n".join(lines)


def _tools() -> list[dict[str, Any]]:
    return [
        _tool(
            "list_tables",
            (
                "List the tables this Space has granted. Use it when the playbook "
                "schema is not enough. It does not return rows."
            ),
            {},
            [],
        ),
        _tool(
            "describe_table",
            (
                "Describe one granted table: columns, types, keys. It does not "
                "return rows. An ungranted table is an error."
            ),
            {"table": {"type": "string", "description": "Granted table name."}},
            ["table"],
        ),
        _tool(
            "sample_values",
            (
                "Show up to 12 distinct values of one granted column, masked when "
                "the column is personal. Use it before filtering on a spelling you "
                "have not seen."
            ),
            {
                "table": {"type": "string"},
                "column": {"type": "string"},
            },
            ["table", "column"],
        ),
        _tool(
            "run_sql",
            (
                "Run one read-only SELECT on granted tables. Return exactly the "
                "columns the question asks for. A check failure comes back as an "
                "error to repair. Personal columns in the result are masked. "
                "Aggregates are allowed."
            ),
            {"sql": {"type": "string", "description": "One read-only SELECT."}},
            ["sql"],
        ),
        _tool(
            "lookup_rule",
            (
                "Find approved company rules in the playbook by id or words. The "
                "playbook prefix already holds the rules; use this when you need "
                "one rule again."
            ),
            {"query": {"type": "string"}},
            ["query"],
        ),
        _tool(
            "lookup_example",
            (
                "Find approved question-to-SQL examples in the playbook. Examples "
                "are context, never a stored answer to replay."
            ),
            {"query": {"type": "string"}},
            ["query"],
        ),
        _tool(
            "ask_person",
            (
                "Ask the person one specific question, or say which data is missing. "
                "Use this when two readings change the figure. It ends the turn."
            ),
            {"question": {"type": "string"}},
            ["question"],
        ),
        _tool(
            "return_answer",
            "Serve the answer. Every measured number in text must appear in the last run_sql rows.",
            {"text": {"type": "string"}},
            ["text"],
        ),
    ]


def _tool(
    name: str, description: str, properties: dict[str, Any], required: list[str]
) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": schema},
    }


def _describe(mapped: Mapping[str, Any], table: str) -> tuple[dict[str, Any], bool]:
    tables = mapped.get("tables") or {}
    key = table.strip().lower()
    info = None
    if isinstance(tables, Mapping):
        info = tables.get(key) or next(
            (
                item
                for item in tables.values()
                if isinstance(item, Mapping)
                and str(item.get("name") or "").lower() in {key, key.split(".")[-1]}
            ),
            None,
        )
    if not isinstance(info, Mapping):
        return {"error": "ungranted", "table": table}, True
    return {
        "table": info.get("name"),
        "columns": info.get("columns") or [],
        "fks": info.get("fks") or [],
    }, False


def _sample(
    warehouse: Path,
    dialect: str,
    mapped: Mapping[str, Any],
    table: str,
    column: str,
) -> tuple[dict[str, Any], bool]:
    info, err = _describe(mapped, table)
    if err:
        return info, True
    cols = {
        str(c.get("name") or "").lower()
        for c in (info.get("columns") or [])
        if isinstance(c, Mapping)
    }
    if column.strip().lower() not in cols:
        return {"error": "unknown_column", "column": column}, True
    ident_t = _quote_table(str(info.get("table") or table))
    ident_c = _quote_ident(column)
    sql = f"SELECT DISTINCT {ident_c} AS v FROM {ident_t} LIMIT {SAMPLE_N}"
    from dms_executor.plain_path import _execute

    result, problem = _execute(warehouse, dialect, sql, store=False)
    if problem or result is None:
        return {"error": problem or "sample_failed"}, True
    values = [row.get("v") for row in result.get("rows") or []]
    values = [_mask_value(column, v) for v in values]
    return {"table": info.get("table"), "column": column, "values": values}, False


def _run_checked(
    sql: str,
    *,
    question: str,
    warehouse: Path,
    grantable: set[str],
    dialect: str,
    space_id: str | None,
    mapped: Mapping[str, Any],
) -> tuple[dict[str, Any], bool, list[dict[str, Any]], list[str], str]:
    from dms_executor.ai_floor_direct import check_sql
    from dms_executor.plain_path import _evaluate_join_and_union, _execute, join_fanout_reason
    from dms_executor.sql_currency import currency_mismatch_reason

    statement = (sql or "").strip()
    if not statement:
        return {"error": "empty_sql"}, True, [], [], ""
    why = check_sql(statement, dialect, grantable)
    if why:
        return (
            {
                "error": why,
                "how_to_fix": "Write one read-only SELECT on granted tables only.",
            },
            True,
            [],
            [],
            statement,
        )
    join, _bases = _evaluate_join_and_union(statement, space_id=space_id, mapped=mapped)
    if join:
        return (
            {
                "error": join,
                "how_to_fix": (
                    "Join on the verified key named in the playbook, bare column = bare column."
                ),
            },
            True,
            [],
            [],
            statement,
        )
    fanout = join_fanout_reason(
        statement,
        warehouse,
        dialect,
        tables=mapped.get("tables") if isinstance(mapped, Mapping) else None,
    )
    if fanout:
        return (
            {
                "error": fanout,
                "how_to_fix": "Total first in a subquery, then join the one-row-per-key result.",
            },
            True,
            [],
            [],
            statement,
        )
    unit = currency_mismatch_reason(question, statement, warehouse=warehouse)
    if unit:
        return (
            {
                "error": unit,
                "how_to_fix": "Use the stored unit, or ask which currency the figure should use.",
            },
            True,
            [],
            [],
            statement,
        )
    result, problem = _execute(warehouse, dialect, statement)
    if problem or result is None:
        return (
            {
                "error": problem or "execute_failed",
                "how_to_fix": "Fix the SQL from the database error and run again.",
            },
            True,
            [],
            [],
            statement,
        )
    cols = [str(c) for c in (result.get("columns") or [])]
    rows = [_mask_row(row) for row in (result.get("rows") or []) if isinstance(row, dict)]
    preview = rows[:20]
    return (
        {
            "columns": cols,
            "row_count": len(rows),
            "rows": preview,
        },
        False,
        rows,
        cols,
        statement,
    )


def _mask_row(row: Mapping[str, Any]) -> dict[str, Any]:
    return {str(k): _mask_value(str(k), v) for k, v in row.items()}


def _mask_value(column: str, value: Any) -> Any:
    if value is None:
        return None
    from dms_core.pii import Masker, classify_column, is_mask_token

    if is_mask_token(value):
        return value
    try:
        kind = classify_column(column, (value,))
    except Exception:
        kind = "unknown"
    if not kind:
        return value
    return Masker().token(kind, value)


def _figures_ok(text: str, rows: list[dict[str, Any]], question: str) -> bool:
    from dms_executor.plain_figures import numbers_backed

    return numbers_backed(text, rows, question)


def _rows_sentence(rows: list[dict[str, Any]], cols: list[str]) -> str:
    if not rows:
        return "No rows matched."
    if len(rows) == 1 and len(rows[0]) == 1:
        value = next(iter(rows[0].values()))
        return str(value)
    return f"{len(rows)} rows."


def _served(
    question: str,
    *,
    text: str,
    sql: str,
    rows: list[dict[str, Any]],
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    from dms_core.ids import mint_id

    from dms_executor.envelope import build_answer_envelope

    answer_id = mint_id("ans")
    env = build_answer_envelope(
        answer_id=answer_id,
        text=text,
        badge=BADGE,
        abstained=False,
        sql_used=sql,
        rows=rows,
        values=rows,
        space_id=space_id,
        session_id=session_id,
        question=question,
        ask_mode="live",
        route="sql",
        audit_id=answer_id,
    )
    env["provenance"] = "ai"
    env["playbook_agent"] = True
    env["plan_origin"] = "playbook_agent"
    return env


def _ask_back(
    question: str,
    text: str,
    *,
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    from dms_core.ids import mint_id

    from dms_executor.abstain import build_abstain

    env = build_abstain(
        reason="playbook_ask_back",
        question=question,
        stage="playbook",
        answer_id=mint_id("ans"),
        text=text,
        values=[],
        rows=[],
        sql_used=None,
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="abstain",
    )
    env["playbook_agent"] = True
    env["clarify"] = {"question": text, "blocks": False}
    return env


def _tool_calls(reply: Mapping[str, Any]) -> list[dict[str, Any]]:
    from dms_executor.plain_path import _tool_calls as plain_calls

    return plain_calls(reply)


def _text_of(reply: Mapping[str, Any]) -> str:
    choices = reply.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], Mapping):
        message = choices[0].get("message")
        if isinstance(message, Mapping):
            content = message.get("content")
            if isinstance(content, str):
                return content
    content = reply.get("content")
    return content if isinstance(content, str) else ""


def _assistant_message(calls: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": call["id"],
                "type": "function",
                "function": {
                    "name": call["name"],
                    "arguments": json.dumps(call["args"], default=str),
                },
            }
            for call in calls
        ],
    }


def _tool_result(call: dict[str, Any], payload: Any, is_error: bool) -> dict[str, Any]:
    body = payload if isinstance(payload, str) else json.dumps(payload, default=str)
    out: dict[str, Any] = {
        "role": "tool",
        "tool_call_id": call["id"],
        "content": body,
    }
    if is_error:
        out["is_error"] = True
    return out


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _quote_table(name: str) -> str:
    parts = [p for p in str(name).split(".") if p]
    return ".".join(_quote_ident(p) for p in parts)
