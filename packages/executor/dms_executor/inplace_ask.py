"""Governed ask harness for Spaces with in-place connected databases or a people-aware data map.

Reuses ``plain_path.ov_chat`` (routing through ``DMS_LLM_DIRECT`` CLI shim or OpenVault
``post_chat`` with zero provider keys in DMS), ``plain_figures.settle`` for figure
verification, and ``envelope.build_answer_envelope`` for E1-E14 compliance.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from dms_core.ids import mint_id
from dms_core.model_pin import says_fallback
from dms_core.people_map import space_map_store
from dms_core.request_owner import sign_in_on

from dms_executor import (
    answer_check,
    answer_declared,
    company_rules,
    join_measured,
    parse_coverage,
    personal_output,
    source_push,
)
from dms_executor.abstain import build_abstain
from dms_executor.chart_spec import grouped_chart
from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.envelope import build_answer_envelope, say_each_currency, say_one_total
from dms_executor.inplace_query import (
    InplaceExecutionResult,
    InplaceQueryError,
    _resolve_table_entry,
    build_space_catalog,
    execute_space_sql,
    replace_drillthrough_rows,
    several_sources,
    validate_space_sql,
)
from dms_executor.plain_askback import join_help, suggest_question
from dms_executor.plain_path import (
    ANSWER_CHECK_TEXT,
    MAX_PEEKS,
    MAX_TOOL_TURNS,
    PEEK_ROWS,
    PLAIN_BADGE,
    STATEMENT_TIMEOUT_S,
    Chat,
    _after_first,
    _answer_tool,
    _asked,
    _asked_envelope,
    _assistant_message,
    _cell,
    _column_grant,
    _compose_rows_preview,
    _cost,
    _fall_through,
    _guarded_ov,
    _is_model_miss,
    _joined_answer,
    _learned_examples,
    _Loop,
    _mask_cell,
    _note_model,
    _note_plain_stage,
    _ontology_text,
    _owners,
    _restore,
    _retry_e4_from_rows,
    _served_rows,
    _served_text,
    _stop_code,
    _system_message,
    _tell_once,
    _text_of,
    _tool,
    _tool_calls,
    _tool_defs,
    _tool_result,
    _try_deterministic_compose,
    _unmask_granted,
    _unread_cells,
    _unread_envelope,
    _with_earlier,
    _xml,
    database_error,
    join_fanout_reason,
    mask_result,
    model_call_s,
    picked,
    picked_block,
    picked_rule,
    pin_code,
    reason_code,
    say_model_pin,
    skip_compose_enabled,
    ungranted_text,
)
from dms_executor.plain_path import enabled as plain_enabled
from dms_executor.plain_reasons import plain_text
from dms_executor.row_notices import notices, unstored_currency

PROMPT_ROWS_WINDOW = 100

_DIRECTORY_UNMASK_COLS = frozenset(
    {
        "person_id",
        "person_name",
        "job_role",
        "team",
        "location",
        "chat_channel",
        "owner_person_id",
        "owner_name",
        "owner_role",
        "owner_team",
        "owner_chat_channel",
        "responsible_person_id",
        "responsible_name",
        "responsible_role",
        "responsible_team",
        "responsible_location",
        "responsible_chat_channel",
        "requested_by_person_id",
        "requested_by_name",
        "request_label",
        "request_detail",
        "allowed_query_people",
        "source_name",
    }
)

#: The one source help says "one flat SELECT". Over two sources that reads whole tables.
_SPLIT_HELP = (
    "The query did not run, because its joins could not be checked. It reads more than one "
    "source. Give each source one CTE that filters, joins on declared keys and adds up only "
    "its own tables, with GROUP BY the key it shares with the other source. Then join those "
    "CTEs on that key, and add nothing up after the join."
)

_SYSTEM_INSTRUCTIONS = "\n\n".join(
    [
        (
            "You are the governed analyst for this Space. Data in this company is "
            "distributed across connected databases (queried live in place) and "
            "files owned by people across teams and locations."
        ),
        (
            "Use only the tables and columns in <schema>. Return exactly the columns "
            "the question asks for, in that order. Do not add a helper column, an extra "
            "id, or a name unless the question asks for it. An aggregate question "
            "returns the aggregate only. Let the database compute every count, sum, "
            "average, filter, and grouping via run_sql. When joining a connected "
            "database table with another source, aggregate the connected database "
            "table by the join key in a subquery or CTE so whole tables are never pulled."
        ),
        (
            "For questions about people, source ownership, which data the caller can "
            "query, who can gather data, or data requests (requested, received, "
            "overdue, who has not yet sent data, who is responsible), query "
            "space_people, space_data_sources, and space_data_requests with run_sql. "
            "Note that space_data_sources.can_caller_query is already evaluated for "
            "the current caller in <asker>."
        ),
        (
            "If the question asks for data from a source listed in "
            "<restricted_sources>, do not guess or substitute another table: call "
            "report_access_denied with that source_id so DMS explains who owns the "
            "source and why access was refused."
        ),
        (
            "When the data you may query does not hold what is asked, call ask_person and "
            "say what is missing. Do not answer a nearby question instead."
        ),
        (
            "After run_sql returns rows, call return_answer. Every measured number in "
            "your answer must come from those rows, listed in figures and cited as "
            "{f1}, {f2} in direct_answer. Do not write a placeholder like 'Here are "
            "the query results'."
        ),
    ]
)


def take_inplace_ask(
    question: str,
    *,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
    space_id: str | None,
    session_id: str | None,
    asker: str | None = None,
    chat: Chat | None = None,
    ledger_append: Callable[[dict[str, Any]], Any] | None = None,
    ontology_items: Sequence[Mapping[str, Any]] | None = None,
    unmask_columns: Collection[str] | None = None,
    secret_resolver: Callable[[str], tuple[str, str]] | None = None,
) -> dict[str, Any] | None:
    """Run the in-place & people-map harness when ``space_id`` has distributed ops configured."""
    if not space_id or not space_map_store().has_space_ops(space_id):
        return None
    if not plain_enabled():
        return None
    out = run_inplace_ask(
        question,
        warehouse=warehouse,
        grantable=grantable,
        dialect=dialect,
        space_id=space_id,
        session_id=session_id,
        asker=asker,
        chat=chat,
        ledger_append=ledger_append,
        ontology_items=ontology_items,
        unmask_columns=unmask_columns,
        secret_resolver=secret_resolver,
    )
    if out.get("fall_through"):
        return None
    env = out.get("envelope")
    return env if isinstance(env, dict) else None


class _InplaceState(_Loop):
    def __init__(
        self,
        *,
        question: str,
        catalog: dict[str, Any],
        mapped: dict[str, Any],
        messages: list[dict[str, Any]],
        space_id: str,
        caller_person_id: str | None,
        base_unmask: set[str],
    ) -> None:
        super().__init__(
            question=question,
            mapped=mapped,
            grants=set(catalog["tables"]),
            messages=messages,
            space_id=space_id,
            unmask_columns=set(base_unmask),
        )
        self.catalog = catalog
        self.space_id: str = space_id
        self.caller_person_id = caller_person_id
        self.base_unmask = set(base_unmask)
        self.exec_result: InplaceExecutionResult | None = None
        self.denied_source: dict[str, Any] | None = None


def _format_prefix(
    catalog: Mapping[str, Any],
    ontology_items: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    masker = catalog["masker"]
    blocks: list[str] = []
    for info in catalog["tables"].values():
        tname = str(info["name"])
        src_tag = (
            "people-map"
            if info.get("kind") == "people_map"
            else (
                "in-place " + str(info.get("kind"))
                if info.get("in_place")
                else "file " + str(info.get("kind"))
            )
        )
        lines = [f"{tname} [{src_tag}: {info.get('source_name')}]"]
        samples_map = info.get("samples") or {}
        is_map_tbl = info.get("kind") == "people_map"
        for col in info.get("columns", []):
            cname = str(col["name"])
            pk_mark = " primary key" if col.get("pk") else ""
            raw_vals = samples_map.get(cname, [])
            if is_map_tbl:
                shown_vals = [_cell(v) for v in raw_vals]
            else:
                shown_vals = [_cell(_mask_cell(masker, tname, cname, v)) for v in raw_vals]
            shown = ", ".join(shown_vals) or "-"
            lines.append(f"  {cname} {col['type']}{pk_mark} samples: {shown}")
        for fk in info.get("fks", []):
            lines.append(f"  fk {fk['column']} -> {fk['ref']}({fk['ref_column']})")
        blocks.append("\n".join(lines))

    snapshot = catalog["snapshot"]
    restricted_lines: list[str] = []
    for src in snapshot.get("sources", []):
        if not src.get("can_caller_query"):
            restricted_lines.append(
                f"source_id={src['source_id']} name={src['name']} kind={src['kind']} "
                f"location={src['location']} owner={src['owner_name']} "
                f"role={src['owner_role']} channel={src['owner_chat_channel']} "
                f"tables={','.join(src.get('tables') or [])}"
            )

    onto = _ontology_text(str(catalog["space_id"]), list(catalog["tables"]), ontology_items)
    head = [_SYSTEM_INSTRUCTIONS]
    plan = catalog.get("mysql_dialect")
    if isinstance(plan, Mapping):
        # DMS_MYSQL_DIALECT only. Absent when the flag is off.
        from dms_executor.mysql_dialect import prompt_block

        dialect_text = prompt_block(str(plan.get("read") or ""))
        if dialect_text:
            # DMS text, not data: no escaping, so the SQL examples read as SQL.
            head.append("<sql_dialect>\n" + dialect_text + "\n</sql_dialect>")
    elif any(source_push.covers(str(t.get("dialect") or "")) for t in catalog["tables"].values()):
        # The schema names the engine, and a model then writes that engine's own functions.
        head.append(source_push.WRITE_DUCKDB)
    prefix = "\n\n".join(
        [
            *head,
            "<schema>\n" + _xml("\n\n".join(blocks)) + "\n</schema>",
            "<restricted_sources>\n"
            + _xml("\n".join(restricted_lines) or "none")
            + "\n</restricted_sources>",
            "<ontology>\n" + _xml(onto or "none") + "\n</ontology>",
            *_offline_block(catalog),
        ]
    )
    return {
        "prefix": prefix,
        "tables": catalog["tables"],
        "ungranted": [
            s["source_id"] for s in snapshot.get("sources", []) if not s.get("can_caller_query")
        ],
        "masker": masker,
        "path": catalog.get("warehouse"),
        "dialect": SERVING_DIALECT,
        "token_columns": catalog["token_columns"],
    }


def _offline_block(catalog: Mapping[str, Any]) -> list[str]:
    offline = catalog.get("offline") or []
    if not offline:
        return []
    return [
        "<offline_sources>\n"
        + _xml(offline_sentence(offline))
        + "\nIf the question needs one of these, do not answer from another table. "
        "Say which source was not read.\n</offline_sources>"
    ]


def _user_prompt(question: str, snapshot: Mapping[str, Any], examples: str) -> str:
    caller = snapshot.get("caller") or {}
    asker_line = (
        f"person_id={caller.get('person_id') or 'anonymous'} "
        f"name={caller.get('name') or 'unregistered'} "
        f"role={caller.get('role') or 'member'} "
        f"team={caller.get('team') or '-'} "
        f"location={caller.get('location') or '-'}"
    )
    today = str(snapshot.get("as_of_date") or datetime.now(UTC).date().isoformat())
    return (
        "<asker>\n"
        + _xml(asker_line)
        + "\n</asker>\n<today>\n"
        + _xml(today)
        + "\n</today>\n<examples>\n"
        + _xml(examples.strip() or "none")
        + "\n</examples>\n<question>\n"
        + _xml(question.strip())
        + "\n</question>"
    )


def _inplace_tools() -> list[dict[str, Any]]:
    return [
        _tool(
            "list_tables",
            (
                "List every table the current caller is permitted to query in this Space, "
                "including connected in-place databases, uploaded files, and the Space "
                "people-map tables (space_people, space_data_sources, space_data_requests). "
                "Does not return rows or restricted tables."
            ),
            {},
            [],
        ),
        _tool(
            "describe_table",
            (
                "Describe one table's columns, types, keys, foreign keys, and source owner. "
                "Use before writing SQL if you need details beyond the schema block. "
                "Returns a permission error if the table belongs to a source the "
                "caller may not query."
            ),
            {"table": {"type": "string", "description": "Table name to inspect."}},
            ["table"],
        ),
        _tool(
            "run_sql",
            (
                "Run one read-only SELECT query. Return exactly the columns the question "
                "asks for, in that order, with no helper id or name unless asked. An "
                "aggregate question returns the aggregate only. Connected database queries "
                "push aggregations and filters directly down to the source engine with no "
                "row cut-off. When joining a connected database with another source, "
                "pre-aggregate the connected database table in a subquery or CTE grouped "
                "by the join key. Refuses writes, ungranted tables, and sources the caller "
                "may not query."
            ),
            {"sql": {"type": "string", "description": "One read-only SELECT statement."}},
            ["sql"],
        ),
        # The system prompt tells the model to look things up with peek_sql. Without
        # it here a lookup went through run_sql, ended the loop and was served as
        # the answer.
        _peek_tool(),
        _not_in_data_tool(),
        _tool(
            "report_access_denied",
            (
                "Call this when the user's question requires querying a source listed in "
                "<restricted_sources> that the current caller does not have permission to query. "
                "Pass the restricted source_id from <restricted_sources>. Do not call this for "
                "sources the caller is allowed to query or for questions about who owns a source."
            ),
            {"source_id": {"type": "string", "description": "Restricted source_id."}},
            ["source_id"],
        ),
    ]


@says_fallback
def run_inplace_ask(
    question: str,
    *,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
    space_id: str,
    session_id: str | None = None,
    asker: str | None = None,
    chat: Chat | None = None,
    ledger_append: Callable[[dict[str, Any]], Any] | None = None,
    ontology_items: Sequence[Mapping[str, Any]] | None = None,
    unmask_columns: Collection[str] | None = None,
    secret_resolver: Callable[[str], tuple[str, str]] | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    _note_plain_stage("understand", "started")
    _note_plain_stage("understand", "done")
    _note_plain_stage("find", "started")

    hopped = {"ok": False}
    caller = _after_first(_guarded_ov() if chat is None else chat, hopped)
    grants = {str(n).casefold() for n in grantable if str(n).strip()}

    try:
        catalog = build_space_catalog(
            space_id=space_id,
            warehouse=warehouse,
            lake_grantable=grants,
            caller_person_id=asker,
            secret_resolver=secret_resolver,
        )
        mapped = _format_prefix(catalog, ontology_items)
    except Exception as exc:  # noqa: BLE001
        env = build_abstain(
            reason=f"schema_unavailable:{type(exc).__name__}",
            question=question,
            stage="plain",
            answer_id=mint_id("ans"),
            text="I could not inspect a connected source for this Space.",
            rows=[],
            values=[],
            assumptions=[f"schema_unavailable:{type(exc).__name__}"],
            space_id=space_id,
            session_id=session_id,
            ask_mode="live",
            route="abstain",
        )
        return _pack_result(env, started=started, cost=0.0, turns=0)

    examples = _learned_examples(question, space_id=space_id, asker=asker or session_id)
    # INPLACE-FOLLOWUP-01: "and the same for 2025?" needs the question before it.
    content = _with_earlier(
        _user_prompt(question, catalog["snapshot"], examples),
        question,
        {str(info["name"]) for info in catalog["tables"].values()},
        session_id,
        space_id,
    )
    # DMS_COMPANY_RULES=1: the Space's approved rules, as on the plain path. Off: None.
    rules = company_rules.begin(question, space_id=space_id)
    if rules is not None and rules.unreadable:
        env = company_rules.unreadable_envelope(question, space_id=space_id, session_id=session_id)
        return _pack_result(env, started=started, cost=0.0, turns=0)
    content = company_rules.with_block(content, rules)
    # DMS_COMPANY_RULES: a rule the person picked runs here as on the plain path.
    chosen = picked() if rules is not None and picked_rule() else None
    if chosen:
        content = picked_block(content, rules)
    messages: list[dict[str, Any]] = [
        _system_message(mapped["prefix"]),
        {"role": "user", "content": content},
    ]
    state = _InplaceState(
        question=question,
        catalog=catalog,
        mapped=mapped,
        messages=messages,
        space_id=space_id,
        caller_person_id=asker,
        base_unmask=_column_grant(unmask_columns),
    )
    state.judge_chat = caller
    state.rules = rules
    state.picked = chosen[0] if chosen else ""

    cost = 0.0
    sending = company_rules.sending(rules)
    sending.__enter__()
    try:
        cost = _run_loop(state, caller)
        if state.rows and state.denied_source is None:
            cost += company_rules.check_and_tell(
                rules,
                state.sql,
                caller,
                state.messages,
                timeout=model_call_s(),
                run=lambda proof: [
                    dict(row) for row in execute_space_sql(proof, state.catalog).rows
                ],
                dialect=SERVING_DIALECT,
            )
            can_skip = (
                skip_compose_enabled()
                and state.tool_turns > 0
                and _try_deterministic_compose(state)
            )
            if not can_skip:
                cost += _compose_answer(state, caller)
            # A claimed rule the SQL does not apply: the figure is said plainly instead.
            company_rules.plain_when_claimed(state)
        elif state.ungranted and state.denied_source is None:
            state.ask_back = True
        elif state.denied_source is None:
            state.failed = state.failed or "no_sql"
    except Exception as exc:  # noqa: BLE001
        if _is_model_miss(exc) and not hopped["ok"]:
            _note_plain_stage("find", "failed")
            return _fall_through(started, getattr(exc, "code", type(exc).__name__))
        state.failed = type(exc).__name__
        state.pin_code = pin_code(exc)
        state.stop_code = _stop_code(exc)
        _note_plain_stage("find", "failed")
    else:
        _note_plain_stage("find", "done")
    finally:
        sending.__exit__(None, None, None)

    cost += state.judge_cost
    env = say_model_pin(_build_envelope(state, session_id=session_id), state)
    company_rules.stamp(env, rules)
    env = company_rules.disputed(
        env, rules, question=question, space_id=space_id, session_id=session_id
    )
    suggest_question(
        env, question=question, system=messages[0], chat=caller, text_of=_text_of
    )
    if ledger_append is not None and state.sql and state.rows and not env.get("abstained"):
        try:
            ledger_append({"sql": state.sql, "run_id": str(env.get("answer_id") or "")})
        except Exception:
            assumptions = env.get("assumptions")
            if isinstance(assumptions, list):
                assumptions.append("ledger_append_failed")
    return _pack_result(env, started=started, cost=cost, turns=state.tool_turns)


def _run_loop(state: _InplaceState, chat: Chat) -> float:
    cost = 0.0
    tools = answer_declared.run_sql_tool(_inplace_tools())
    tools += company_rules.loop_tools(state.rules)
    while state.tool_turns < MAX_TOOL_TURNS:
        reply = chat(
            state.messages,
            tools=tools,
            timeout=max(STATEMENT_TIMEOUT_S, model_call_s()),
        )
        cost += _cost(reply)
        _note_model(state, reply)
        calls = _tool_calls(reply)
        explore = [c for c in calls if c["name"] != "return_answer"]
        if not explore:
            if (
                not getattr(state, "sql_nudge_asked", False)
                and state.rows is None
                and not state.stopped_ungranted
                and state.denied_source is None
            ):
                from dms_executor.plain_path import _nudge_run_sql

                state.sql_nudge_asked = True
                _nudge_run_sql(state, reply)
                continue
            break
        state.tool_turns += 1
        state.messages.append(_assistant_message(reply, explore))
        stop = False
        answered = 0
        for call in explore:
            key = call["name"] + "\n" + json.dumps(call["args"], sort_keys=True, default=str)
            if key in state.seen_calls:
                state.failed = state.failed or "repeated_tool"
                stop = True
                break
            state.seen_calls.add(key)
            payload, is_err, done = _dispatch_tool(state, call)
            if state.repeat_ok:
                # Told something about the statement: sending it again is a decision.
                state.seen_calls.discard(key)
                state.repeat_ok = False
            state.messages.append(_tool_result(call, payload, is_err))
            answered += 1
            if done:
                stop = True
                break
        for skipped_call in explore[answered:]:
            state.messages.append(
                _tool_result(skipped_call, json.dumps({"error": "skipped"}), True)
            )
        if stop or state.rows is not None or state.denied_source is not None:
            break
    else:
        state.failed = state.failed or "tool_cap"
    if state.denied_source is None and not state.ungranted:
        answer_declared.close(state)
    return cost


def _dispatch_tool(state: _InplaceState, call: Mapping[str, Any]) -> tuple[str, bool, bool]:
    name = str(call["name"])
    args = call["args"] if isinstance(call["args"], Mapping) else {}
    if name == "list_tables":
        listing = [
            {
                "table": info["name"],
                "source_id": info["source_id"],
                "source_name": info["source_name"],
                "kind": info["kind"],
                "in_place": info["in_place"],
            }
            for info in state.catalog["tables"].values()
        ]
        return json.dumps(listing), False, False
    if name == "describe_table":
        return _handle_describe(state, str(args.get("table") or ""))
    if name == "report_access_denied":
        return _handle_report_denied(state, str(args.get("source_id") or ""))
    if name == "run_sql":
        declined = answer_declared.on_run_sql(state, args)
        if declined:
            return declined
        return _handle_run_sql(state, str(args.get("sql") or ""))
    if name == "peek_sql":
        return _handle_peek_sql(state, str(args.get("sql") or ""))
    if name == "rules_disagree" and state.rules is not None:
        return company_rules.dispatch_disagree(state, args)
    if name == "ask_person":
        if args.get("why") != "not_in_data":
            # A picked reading cannot be run on this path, so no card is offered.
            told = {"error": "only not_in_data here: answer the plainest reading and name it"}
            return json.dumps(told), True, False
        state.asked = _asked(state, args)
        return json.dumps({"asked": True}), False, True
    return json.dumps({"error": "unknown_tool", "name": name}), True, False


def _handle_describe(state: _InplaceState, raw_table: str) -> tuple[str, bool, bool]:
    low = raw_table.strip().casefold()
    bare = low.split(".")[-1]
    denied = state.catalog["denied_tables"]
    if low in denied or bare in denied:
        info = denied.get(low) or denied[bare]
        state.denied_source = info
        return (
            json.dumps(
                {
                    "error": "source_permission_denied",
                    "source_id": info["source_id"],
                    "source_name": info["source_name"],
                    "owner_name": info["owner_name"],
                }
            ),
            True,
            True,
        )
    entry = state.catalog["tables"].get(low)
    if entry is None:
        for cand in state.catalog["tables"].values():
            if str(cand["bare_name"]).casefold() == bare:
                entry = cand
                break
    if entry is None:
        state.ungranted.append(raw_table)
        return json.dumps({"error": "not_granted", "table": raw_table}), True, False
    owner = space_map_store().source_owner_for_table(state.space_id, str(entry["name"])) or {}
    return (
        json.dumps(
            {
                "table": entry["name"],
                "source_id": entry["source_id"],
                "source_name": entry["source_name"],
                "in_place": entry["in_place"],
                "owner_name": owner.get("owner_name", ""),
                "columns": entry["columns"],
                "foreign_keys": entry["fks"],
            }
        ),
        False,
        False,
    )


def _handle_report_denied(state: _InplaceState, source_id: str) -> tuple[str, bool, bool]:
    store = space_map_store()
    src = store.get_mapped_source(state.space_id, source_id.strip())
    if src is None:
        return json.dumps({"error": "unknown_source_id", "source_id": source_id}), True, False
    if store.can_person_query_source(state.space_id, src.source_id, state.caller_person_id):
        return (
            json.dumps(
                {
                    "error": "caller_has_permission",
                    "detail": "Caller may query this source; use run_sql instead.",
                }
            ),
            True,
            False,
        )
    owner = store.get_person(state.space_id, src.owner_person_id)
    state.denied_source = {
        "source_id": src.source_id,
        "source_name": src.name,
        "kind": src.kind,
        "location": src.location,
        "owner_person_id": src.owner_person_id,
        "owner_name": owner.name if owner else src.owner_person_id,
        "owner_role": owner.job_role if owner else "",
        "owner_team": owner.team if owner else "",
        "owner_chat_channel": owner.chat_channel if owner else "",
    }
    return json.dumps({"status": "permission_denied_recorded"}), False, True


def _handle_run_sql(
    state: _InplaceState, raw_sql: str, *, peek: bool = False
) -> tuple[str, bool, bool]:
    statement = raw_sql.strip()
    if not statement:
        return json.dumps({"error": "empty_sql"}), True, False

    def count(probe: str) -> list[list[Any]]:
        return [list(dict(row).values()) for row in execute_space_sql(probe, state.catalog).rows]

    key = " ".join(statement.split()).casefold()
    if getattr(state, "rules", None) is not None:
        # DMS_COMPANY_RULES: a rule's mask token in the query is never run,
        # also when the same query comes back.
        token = company_rules.masked_sql(state, statement)
        if token:
            return token
    if key in state.seen_sql:
        state.repeated = state.failed
        state.failed = "identical_sql"
        return json.dumps({"error": "identical_sql"}), True, True
    state.seen_sql.add(key)
    by_data = personal_output.enabled()
    if by_data:
        try:
            read_as = validate_space_sql(statement, state.catalog).sql(dialect=SERVING_DIALECT)
        except InplaceQueryError:
            read_as = ""  # execute_space_sql refuses it below, for the same reason
        probe = read_as and personal_output.refuse_probe(state, read_as, count, peek=peek)
        if probe:
            return probe[0], True, probe[1]

    fanout = join_fanout_reason(
        statement,
        state.catalog.get("warehouse"),
        str(state.mapped.get("dialect") or state.catalog.get("dialect") or ""),
        tables=state.mapped.get("tables") or state.catalog.get("tables"),
        measure=join_measured.source_unique(state.catalog) if join_measured.enabled() else None,
    )
    if fanout:
        if not getattr(state, "fanout_asked", False):
            state.fanout_asked = True
            state.failed = fanout
            return json.dumps({"error": fanout}), True, False
        state.failed = fanout
        return json.dumps({"error": fanout}), True, True

    try:
        res = execute_space_sql(statement, state.catalog)
    except InplaceQueryError as exc:
        if exc.code == "source_permission_denied" and exc.denied_source is not None:
            state.denied_source = exc.denied_source
            state.failed = "source_permission_denied"
            return (
                json.dumps(
                    {
                        "error": "source_permission_denied",
                        "source_id": exc.denied_source["source_id"],
                        "source_name": exc.denied_source["source_name"],
                        "owner_name": exc.denied_source["owner_name"],
                    }
                ),
                True,
                True,
            )
        if exc.code == "ungranted":
            missing_tbl = exc.detail.split(":", 1)[-1].strip()
            if _lake_has_ungranted_table(state.catalog.get("warehouse"), missing_tbl):
                if missing_tbl and missing_tbl not in state.ungranted:
                    state.ungranted.append(missing_tbl)
                return json.dumps({"error": "ungranted", "table": missing_tbl}), True, True
            state.sql_failures += 1
            state.failed = f"table_not_found:{missing_tbl}"
            granted_names = sorted(str(t["name"]) for t in state.catalog["tables"].values())
            return (
                json.dumps(
                    {
                        "error": "table_not_found",
                        "table": missing_tbl,
                        "granted_tables": granted_names,
                    }
                ),
                True,
                state.sql_failures > 1,
            )
        state.sql_failures += 1
        state.failed = f"{exc.code}: {exc.detail}" if exc.detail != exc.code else exc.code
        fix = join_help(state.failed)
        if fix and several_sources(statement, state.catalog):
            fix = _SPLIT_HELP
        if fix:
            # One more turn: the refusal is about the statement's shape.
            told = {"error": state.failed, "how_to_fix": fix}
            return json.dumps(told), True, state.sql_failures > 2
        return json.dumps({"error": state.failed}), True, state.sql_failures > 1
    except Exception as exc:  # noqa: BLE001
        state.sql_failures += 1
        state.failed = database_error(exc, statement, SERVING_DIALECT, width=300)
        if by_data:
            state.failed = personal_output.error_text(state, read_as, state.failed, count)
        return json.dumps({"error": state.failed}), True, state.sql_failures > 1

    state.executes += 1
    rows = res.rows
    if not rows:
        state.sql_failures += 1
        state.sql = res.sql_used
        state.failed = "empty_result"
        return (
            json.dumps({"columns": res.columns, "rows": [], "truncated": False}),
            True,
            state.sql_failures > 1,
        )

    unread = _unread_cells(
        state,
        peek=peek,
        find=lambda told: parse_coverage.check(
            res.sql_used, _space_source(state.catalog), told=told
        ),
        sql=statement,
        key=key,
    )
    if unread:
        return unread
    if not peek:
        said = _tell_once(state, key, notices(res.sql_used, _space_source(state.catalog)))
        if said:
            return said, True, False

    # If the query reads from the Space's own People-Aware Data Map tables, allow
    # directory colleague names/channels to unmask on the served envelope.
    touched_ids = {s["source_id"] for s in res.sources_touched}
    state.unmask_columns = set(state.base_unmask)
    if "space_people_map" in touched_ids:
        state.unmask_columns |= _DIRECTORY_UNMASK_COLS
        for col_name in res.columns:
            if col_name.casefold() in _DIRECTORY_UNMASK_COLS:
                state.unmask_columns.add(col_name.casefold())

    rows, masked, lineage = mask_result(state, res.sql_used, rows, count)
    if by_data:
        # The drill-through page serves the rows the answer serves.
        replace_drillthrough_rows(res.drillthrough_token, rows)
        nothing = "" if peek else personal_output.nothing_left(state)
        if nothing:
            return nothing, True, True
    state.owners = {key: _owners(key, lineage) for key in res.columns}
    state.sql = res.sql_used
    state.rows = rows
    state.rows_masked = masked
    state.exec_result = res
    state.failed = ""

    preview = masked[:PROMPT_ROWS_WINDOW]
    payload = {
        "columns": res.columns,
        "rows": preview,
        "row_count": len(rows),
        "preview_capped_for_prompt": len(rows) > PROMPT_ROWS_WINDOW,
        "truncated": False,
        "pushed_queries": [pq.as_dict() for pq in res.pushed_queries],
    }
    if not peek:
        refused = answer_check.apply(state, res.sql_used, res.columns, preview, len(rows))
        if refused:
            state.exec_result = None
            return refused
    return json.dumps(payload, default=str), False, True


#: Engines that read text as a number without an error: ``'RM 5000'`` is 0, ``'1,200'`` is 1.
_SILENT_KINDS = frozenset({"sqlite", "mysql", "mariadb"})


def _space_source(catalog: Mapping[str, Any]) -> parse_coverage.Source:
    """Where PARSE-COVERAGE-02 (dms#947) runs its probe: the same door as the statement."""

    def table(ref: Any) -> tuple[str, dict[str, str]] | None:
        _key, entry = _resolve_table_entry(catalog, ref)
        if entry is None:
            return None
        kinds = {str(c["name"]).lower(): str(c["type"]) for c in entry.get("columns", [])}
        return str(entry["name"]), kinds

    return parse_coverage.Source(
        run=lambda q: [list(dict(row).values()) for row in execute_space_sql(q, catalog).rows],
        table=table,
        silent=any(
            t.get("in_place") and str(t.get("kind")).lower() in _SILENT_KINDS
            for t in catalog["tables"].values()
        ),
    )


def _peek_tool() -> dict[str, Any]:
    return next(t for t in _tool_defs() if t["function"]["name"] == "peek_sql")


def _not_in_data_tool() -> dict[str, Any]:
    """``ask_person`` for the one reason this path can carry through."""
    return _tool(
        "ask_person",
        (
            "Tell the person that the granted data does not hold what they asked for, so any "
            "query would answer a different question. It ends the turn: no query runs after "
            "it. Do not use it for a source in <restricted_sources>, or to ask for table or "
            "column names."
        ),
        {
            "why": {"type": "string", "enum": ["not_in_data"]},
            "message": {
                "type": "string",
                "description": (
                    "One or two plain sentences, in the person's language, that name what is "
                    "missing, with no figures."
                ),
            },
            "closest_question": {
                "type": "string",
                "description": (
                    "The closest question the granted data can answer, in the person's "
                    "language, with no figures. Empty when nothing is close."
                ),
            },
        },
        ["why", "message", "closest_question"],
    )


def _handle_peek_sql(state: _InplaceState, raw_sql: str) -> tuple[str, bool, bool]:
    """``run_sql`` with every check, leaving the answer state as it was."""
    if state.peeks >= MAX_PEEKS:
        return json.dumps({"error": "peek_cap: call run_sql for the answer"}), True, False
    state.peeks += 1
    before = (state.sql_failures, state.failed, len(state.ungranted), set(state.unmask_columns))
    payload, is_error, _done = _handle_run_sql(state, raw_sql, peek=True)
    if state.denied_source is not None or len(state.ungranted) > before[2]:
        return payload, is_error, True
    state.rows = state.rows_masked = state.sql = state.exec_result = None
    state.sql_failures, state.failed, state.unmask_columns = before[0], before[1], before[3]
    # A peeked statement may still be sent to run_sql as the answer.
    state.seen_sql.discard(" ".join(raw_sql.split()).casefold())
    if not is_error:
        body = json.loads(payload)
        body["rows"] = body["rows"][:PEEK_ROWS]
        body["preview_rows"] = len(body["rows"])
        body.pop("pushed_queries", None)
        state.looked_up.append({"sql": raw_sql.strip(), "row_count": body.get("row_count", 0)})
        payload = json.dumps(body, default=str)
    return payload, is_error, False


def _lake_has_ungranted_table(warehouse: Any, missing_tbl: str) -> bool:
    if sign_in_on():
        return False  # another Space's table reads as one that does not exist (dms#268)
    if not missing_tbl or warehouse is None or not Path(warehouse).is_file():
        return False
    low = missing_tbl.casefold()
    bare = low.split(".")[-1]
    try:
        from dms_executor.ai_floor_direct import Db

        with Db(Path(warehouse), SERVING_DIALECT) as db:
            for tname in db.tables():
                tlow = tname.casefold()
                if tlow == low or tlow.split(".")[-1] == bare:
                    return True
    except Exception:
        return False
    return False


def _compose_answer(state: _InplaceState, chat: Chat) -> float:
    from dms_executor.plain_figures import CHECK_UNAVAILABLE, build_summary_stats, settle

    masked = state.rows_masked if state.rows_masked is not None else []
    shown_rows = _compose_rows_preview(masked)
    stats = build_summary_stats(masked)
    state.messages.append(
        {
            "role": "user",
            "content": (
                "<summary_stats>\n"
                + _xml(json.dumps(stats, default=str))
                + "\n</summary_stats>\n"
                f"<row_count>{len(masked)}</row_count>\n<rows>\n"
                + _xml(json.dumps(shown_rows, default=str))
                + "\n</rows>\n<sql>\n"
                + _xml(state.sql or "")
                + "\n</sql>\n"
                "Call return_answer. Write a real 1-3 sentence answer in direct_answer "
                "from <summary_stats> and <rows> that answers the question directly. "
                "Every measured number must appear in <rows> or <summary_stats> (or repeat "
                "a number from the question). List each measured figure in figures and cite "
                "it as {f1}, {f2} in direct_answer. Never write 'Here are the query results'. "
                "Copy DMSMASK tokens exactly."
            ),
        }
    )
    reply = chat(
        state.messages,
        tools=company_rules.answer_tools(_answer_tool(), state.rules),
        timeout=max(STATEMENT_TIMEOUT_S, model_call_s()),
    )
    _note_model(state, reply)
    if answer_declared.on_answer(state, reply):
        return _cost(reply)
    ok, spent = settle(state, reply, chat)
    if ok or state.failed == CHECK_UNAVAILABLE:
        return _cost(reply) + spent
    state.messages.append(
        {
            "role": "user",
            "content": (
                "<check>\nThe previous answer stated a number not backed by the rows, "
                "left an unresolved placeholder, or wrote a generic placeholder sentence. "
                "Call return_answer again using only figures from the rows above.\n</check>"
            ),
        }
    )
    repair = chat(
        state.messages,
        tools=company_rules.answer_tools(_answer_tool(), state.rules),
        timeout=max(STATEMENT_TIMEOUT_S, model_call_s()),
    )
    _note_model(state, repair)
    if answer_declared.on_answer(state, repair):
        return _cost(reply) + _cost(repair) + spent
    ok, again = settle(state, repair, chat)
    if ok:
        state.failed = ""
    else:
        state.answer = ""
        state.explanation = ""
        state.chart_hint = ""
        state.caveats = ""
        state.failed = state.failed or "figure_not_in_rows"
    return _cost(reply) + _cost(repair) + spent + again


def _build_envelope(state: _InplaceState, *, session_id: str | None) -> dict[str, Any]:
    if state.denied_source is not None:
        info = state.denied_source
        owner_desc = info.get("owner_name") or info.get("owner_person_id") or "the source owner"
        if info.get("owner_role"):
            owner_desc = f"{owner_desc} ({info['owner_role']})"
        channel_note = f" in {info['owner_chat_channel']}" if info.get("owner_chat_channel") else ""
        caller_label = state.caller_person_id or "your account"
        text = (
            f"Access denied: {caller_label} does not have permission to query "
            f"{info['source_name']} ({info.get('location') or 'Space'}). "
            f"Contact {owner_desc}{channel_note} to request query access."
        )
        reason = f"source_permission_denied:{info['source_id']}"
        env = build_abstain(
            reason=reason,
            question=state.question,
            stage="plain",
            abstain_reason="source_permission_denied",
            answer_id=mint_id("ans"),
            text=text,
            values=[],
            rows=[],
            sql_used=None,
            assumptions=[reason],
            space_id=state.space_id,
            session_id=session_id,
            ask_mode="live",
            route="abstain",
        )
        env["permission_denied"] = {
            "source_id": info["source_id"],
            "source_name": info["source_name"],
            "location": info.get("location", ""),
            "owner_person_id": info.get("owner_person_id", ""),
            "owner_name": info.get("owner_name", ""),
            "owner_role": info.get("owner_role", ""),
            "owner_chat_channel": info.get("owner_chat_channel", ""),
            "caller_person_id": state.caller_person_id,
        }
        return _stamp_meta(env, state)

    private = personal_output.refusal(state, session_id=session_id)
    if private is not None:
        return _stamp_meta(private, state)

    if state.asked and not state.rows:
        env = _asked_envelope(state, space_id=state.space_id, session_id=session_id)
        return _stamp_meta(env, state)

    if state.ask_back or (state.ungranted and not state.rows):
        tbl = state.ungranted[0] if state.ungranted else "that table"
        text = ungranted_text(tbl)
        env = build_abstain(
            reason="plain_ask_back",
            question=state.question,
            stage="plain",
            answer_id=mint_id("ans"),
            text=text,
            values=[],
            rows=[],
            sql_used=None,
            space_id=state.space_id,
            session_id=session_id,
            ask_mode="live",
            route="abstain",
        )
        return _stamp_meta(env, state)

    if not state.rows and state.unread is not None:
        # A pick runs on the lake, so a connected database is offered the words only.
        env = _unread_envelope(
            state, state.unread, space_id=state.space_id, session_id=session_id, offer=False
        )
        return _stamp_meta(env, state)

    if state.rows and state.exec_result is not None:
        from dms_executor.plain_figures import (
            CHECK_UNAVAILABLE,
            NOT_IN_ROWS,
            PLACEHOLDER_ANSWER,
            recover,
            refusal_text,
        )

        res = state.exec_result
        checked = _joined_answer(state).strip()
        fig_fail = (
            state.failed
            in {NOT_IN_ROWS, CHECK_UNAVAILABLE, PLACEHOLDER_ANSWER, "mask_token_leak"}
            or not checked
        )
        if fig_fail and recover(state):
            checked = _joined_answer(state).strip()
        unstored = unstored_currency(checked, state.stored_codes)
        if (
            unstored
            or not checked
            or state.failed in {NOT_IN_ROWS, CHECK_UNAVAILABLE, "mask_token_leak"}
        ):
            reason = "currency_mismatch" if unstored else state.failed or NOT_IN_ROWS
            text = unstored or personal_output.only_pay(state) or refusal_text(reason)
            env = build_abstain(
                reason=reason,
                question=state.question,
                sql=state.sql,
                stage="plain",
                answer_id=mint_id("ans"),
                text=text,
                sql_used=state.sql,
                rows=[],
                assumptions=[reason],
                space_id=state.space_id,
                session_id=session_id,
                ask_mode="live",
            )
            return _stamp_meta(_restore(env, text=text, rows=[], served=False), state)

        used = {str(t).casefold() for s in res.sources_touched for t in s.get("tables", [])}
        linked = [
            line
            for line, link in (state.catalog.get("measured_links") or {}).items()
            if {link.child.casefold(), link.parent.casefold()} <= used
        ]
        beside = " ".join([*(item.line() for item in state.notices), *linked])
        if state.left_out is not None:
            beside = f"{beside} {state.left_out.left_out_line()}".strip()
        served_rows = _served_rows(state)
        said = say_each_currency(_served_text(state).strip(), served_rows, str(res.sql_used or ""))
        said = say_one_total(said, state.question, served_rows, str(res.sql_used or ""))
        served_text = personal_output.say_withheld(state, f"{said}\n{beside}".strip())
        hint = _unmask_granted(state.mapped["masker"], state.chart_src, state.unmask_columns)
        chart = grouped_chart(served_rows, hint, result_id="", title="")
        grounded = [t for s in res.sources_touched for t in s.get("tables", [])]
        make = partial(
            build_answer_envelope,
            answer_id=mint_id("ans"),
            text=served_text,
            badge=PLAIN_BADGE,
            abstained=False,
            sql_used=res.sql_used,
            rows=served_rows,
            contributing_sources=res.contributing_sources,
            drillthrough_token=res.drillthrough_token,
            grounded_tables=grounded,
            chart=chart,
            assumptions=[f"source:{s['source_id']}:{s['origin_uri']}" for s in res.sources_touched],
            space_id=state.space_id,
            session_id=session_id,
            question=state.question,
            ask_mode="live",
            route="sql",
        )
        env = answer_check.second_look(
            state, str(res.sql_used or ""), lambda judged: make(judged=judged)
        )
        env = _stamp_meta(_restore(env, text=served_text, rows=served_rows, served=True), state)
        if env.get("abstained") is True:
            env = _retry_e4_from_rows(
                state,
                env,
                space_id=state.space_id,
                session_id=session_id,
                lead="",
                chart=chart,
                trace_assumptions=[
                    f"source:{s['source_id']}:{s['origin_uri']}" for s in res.sources_touched
                ],
            )
            if env.get("abstained") is True:
                env.pop("chart_hint", None)
                env.pop("chart_spec", None)
                return env
        personal_output.mark(env, state)
        _attach_lineage(env, res)
        if hint and hint.casefold() != "none":
            env["chart_hint"] = hint
        if chart:
            chart["result_id"] = env.get("answer_id") or chart.get("result_id")
            env["chart"] = chart
        return env

    reason = state.failed or "no_sql"
    env = build_abstain(
        reason=reason,
        question=state.question,
        sql=state.sql,
        stage="plain",
        answer_id=mint_id("ans"),
        text=(
            ANSWER_CHECK_TEXT
            if reason == "answer_check"
            else company_rules.refusal_text(reason)
            or plain_text(
                state.stop_code
                or reason_code((reason == "identical_sql" and state.repeated) or reason),
                "I could not complete a query for this question.",
            )
        ),
        sql_used=state.sql,
        rows=[],
        assumptions=[reason],
        space_id=state.space_id,
        session_id=session_id,
        ask_mode="live",
        route="abstain",
    )
    return _stamp_meta(env, state)


def _attach_lineage(env: dict[str, Any], res: InplaceExecutionResult) -> None:
    pushed_list = [pq.as_dict() for pq in res.pushed_queries]
    source_refs = [
        {
            "source_id": s["source_id"],
            "source_name": s["source_name"],
            "kind": s["kind"],
            "origin_uri": s["origin_uri"],
            "in_place": s["in_place"],
            "owner_person_id": s.get("owner_person_id", ""),
            "owner_name": s.get("owner_name", ""),
            "tables": list(s.get("tables", [])),
        }
        for s in res.sources_touched
    ]
    pushed_sqls = [pq.pushed_sql for pq in res.pushed_queries]
    values = env.get("values")
    value_lineage: list[dict[str, Any]] = []
    if isinstance(values, list):
        for v in values:
            if not isinstance(v, dict):
                continue
            v["query"] = res.sql_used
            if pushed_sqls:
                v["pushed_queries"] = list(pushed_sqls)
            v["sources"] = [
                {
                    "source_id": sr["source_id"],
                    "source_name": sr["source_name"],
                    "origin_uri": sr["origin_uri"],
                    "owner_name": sr["owner_name"],
                }
                for sr in source_refs
            ]
            value_lineage.append(
                {
                    "value_id": v.get("id"),
                    "label": v.get("label"),
                    "value": v.get("value"),
                    "query": res.sql_used,
                    "pushed_queries": list(pushed_sqls),
                    "sources": [sr["source_id"] for sr in source_refs],
                }
            )
    env["truncated"] = False
    env["source_lineage"] = {
        "in_place": any(sr["in_place"] for sr in source_refs),
        "truncated": False,
        "row_count": len(env.get("rows") or []),
        "sql_used": res.sql_used,
        "pushed_queries": pushed_list,
        "sources": source_refs,
        "value_lineage": value_lineage,
    }
    if res.dialect is not None:
        env["source_lineage"]["sql_dialect"] = dict(res.dialect)


def _stamp_meta(env: dict[str, Any], state: _InplaceState) -> dict[str, Any]:
    env["provenance"] = "ai"
    env["plan_origin"] = "generate_sql"
    env["ladder_rung"] = "generate_sql"
    env["plain_tool_turns"] = state.tool_turns
    env["plain_executes"] = state.executes
    if state.served_model:
        env["served_model"] = state.served_model
    if state.served_provider:
        env["served_provider"] = state.served_provider
    return _name_offline(env, state)


#: A probe code in words the person who owns the source can act on.
_OFFLINE_WORDS = {
    "auth": "its login was refused",
    "permission": "its login may not read it",
    "network": "it did not answer",
    "tls": "the secure connection failed",
    "vault": "OpenVault did not return its login",
    "error": "DMS could not read its list of tables",
    "bad_database": "it has no database of that name",
    "bucket_not_found": "there is no bucket or container of that name",
    "wrong_region": "the bucket is in another region",
    "no_tables": "its login may read no table",
}


def offline_sentence(offline: Sequence[Mapping[str, str]]) -> str:
    """Which connected sources were not read, and why. Empty when all were."""
    return " ".join(
        f"{src['name']} was not read: {_OFFLINE_WORDS.get(src['reason'], 'it did not answer')}."
        for src in offline
    )


def _name_offline(env: dict[str, Any], state: _InplaceState) -> dict[str, Any]:
    """Say which source was missing. An answer from the rest must not pass for the whole."""
    offline = list(state.catalog.get("offline") or [])
    if not offline:
        return env
    env["sources_offline"] = offline
    noted = [f"source_offline:{src['source_id']}:{src['reason']}" for src in offline]
    env["assumptions"] = [*(env.get("assumptions") or []), *noted]
    if env.get("abstained"):
        text = f"{env.get('text') or ''} {offline_sentence(offline)}".strip()
        for key in ("text", "answer"):
            if key in env:
                env[key] = text
    return env


def _pack_result(
    env: dict[str, Any],
    *,
    started: float,
    cost: float,
    turns: int,
) -> dict[str, Any]:
    rows = env.get("rows") if isinstance(env.get("rows"), list) else []
    return {
        "envelope": env,
        "text": env.get("text") or "",
        "sql": env.get("sql_used"),
        "rows": rows,
        "provenance": "ai",
        "abstained": bool(env.get("abstained")),
        "ask_back": bool(env.get("clarify")),
        "cost_usd": cost,
        "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        "tool_turns": turns,
    }
