"""DMS_PLAIN_PATH. Default on.

On unless the raw value is the digit ``0``. A typed bool is honoured as
given (True on, False off). Unset is on. Pytest pins 0: the suite has no
model. The stub 52 pins 0 for the same reason.

``DMS_PLAIN_AGENT`` is the same default: on unless the digit ``0``. On, the
direct path is a tool-using agent (search_schema, describe_table,
sample_values, run_sql, answer). The fixed prompt is table names, not
columns or samples, so a 321-table catalog stays under 5,000 tokens.
Off, the path stays the compact schema map and list_tables / describe_table /
run_sql, then a separate return_answer compose. Pytest pins both flags 0.

The model writes the SQL and the answer. This module is the harness:

  a schema map of granted tables, column types, foreign keys and 3 column
  value samples, built once per database and cached (agent-on prefix is
  names only; samples stay a tool)
  that map and the ontology lines sit in a static system prefix with
  ``cache_control``. Raw table rows are not sent. Aggregation stays in SQL.
  tools and replies use the OpenAI wire (OpenVault /v1/chat/completions):
  type function tools, tool_choice auto, choices[0].message.tool_calls, and
  role tool messages carrying tool_call_id
  few-shot examples come from the learned SQL cache only
  an exact known question re-runs its saved SQL live (learned_memory)
  tools list_tables, describe_table, run_sql (agent off) or search_schema,
  describe_table, sample_values, run_sql, answer (agent on)
  at most 6 tool turns, and a repeated call stops
  execute only a read-only SELECT on granted tables, with a statement
  timeout and a row limit
  a join that is not a verified link does not run (rule 16). When the Space
  has no stored links, catalog foreign keys are measured the same way
  one retry after a database error or an empty result; the same SQL stops
  ask back when the question needs a table that is not granted, or when
  the tool loop ends with no rows (empty result, no SQL, or the turn cap)
  one composition call on the masked rows (agent off, or a remembered SQL
  replay). Agent on: the model calls answer in the same loop
  the served text and rows stay masked unless unmask_columns names the column
  every number in the answer has to appear in the rows
  the answer declares its figures; DMS renders them and one list_quantities
  call checks the text (plain_figures.py), so a compose is at most 4 calls
  no key, no URL, or a dead first hop returns None in FIRST_CALL_S so the
  existing path can run; the progress ladder records find failed
  the badge is AI_SQL_RAN: the SQL ran, and Cortex L2 did not

Provenance of a plain-path envelope is ``ai``. No provider and no model id
are named here. No per-run dollar cap.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

FLAG = "DMS_PLAIN_PATH"
AGENT_FLAG = "DMS_PLAIN_AGENT"
PROMPT_VERSION_FILE = "VERSION"
ROW_LIMIT = 200
STATEMENT_TIMEOUT_S = 30.0
#: First OpenVault hop. No key, no URL, or a dead hop must not hold the ask
#: for the serving deadline (the UI then sits on Finding tables). Later hops
#: use STATEMENT_TIMEOUT_S.
FIRST_CALL_S = 3.0
MAX_TOOL_TURNS = 6
SAMPLE_VALUES = 3
ONTOLOGY_CAP = 24
SEARCH_CAP = 24
CELL_WIDTH = 60
ROLE = "sql"
PLAIN_BADGE = "AI_SQL_RAN"
ANSWER_TOOLS = frozenset({"answer", "return_answer"})
AGENT_TOOLS = (
    "search_schema",
    "describe_table",
    "sample_values",
    "run_sql",
    "answer",
)
LEGACY_TOOLS = ("list_tables", "describe_table", "run_sql")

_MISSING = object()
_LOCK = threading.Lock()
_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_BUILDS = {"n": 0}

Chat = Callable[..., dict[str, Any]]


def enabled(value: Any = _MISSING, *, env: Mapping[str, Any] | None = None) -> bool:
    """On unless the raw value is the digit ``0``. A bool is used as given."""
    return _flag_on(FLAG, value, env=env)


def agent_enabled(value: Any = _MISSING, *, env: Mapping[str, Any] | None = None) -> bool:
    """DMS_PLAIN_AGENT. On unless the digit ``0``. A bool is used as given."""
    return _flag_on(AGENT_FLAG, value, env=env)


def _flag_on(
    name: str, value: Any = _MISSING, *, env: Mapping[str, Any] | None = None
) -> bool:
    if value is not _MISSING:
        if isinstance(value, bool):
            return value
        raw: Any = value
    else:
        bag = os.environ if env is None else env
        raw = bag.get(name) if isinstance(bag, Mapping) else None
        if isinstance(raw, bool):
            return raw
        if raw is None:
            return True
    if isinstance(raw, bool):
        return raw
    return str(raw).strip() != "0"


def reset_cache() -> None:
    """Drop the schema map. Tests call this between databases."""
    with _LOCK:
        _CACHE.clear()
        _BUILDS["n"] = 0


def cache_builds() -> int:
    """How many times the schema map was built in this process."""
    return int(_BUILDS["n"])


def prompt_dir() -> Path:
    override = os.environ.get("DMS_PLAIN_PROMPT_DIR", "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[3] / "prompts" / "plain"


def prompt_version() -> str:
    path = prompt_dir() / PROMPT_VERSION_FILE
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise FileNotFoundError("plain prompt version is empty")
    return text


def system_prompt() -> str:
    path = prompt_dir() / "system.md"
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise FileNotFoundError("plain system prompt is empty")
    return text


def agent_system_prompt() -> str:
    path = prompt_dir() / "agent.md"
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise FileNotFoundError("plain agent prompt is empty")
    return text


def fixed_prompt_tokens(mapped: Mapping[str, Any]) -> int:
    """System prefix plus tool schemas. Question and tool results are not in it."""
    from dms_executor.schema_context import estimate_tokens

    prefix = str(mapped.get("prefix") or "")
    return estimate_tokens(prefix) + estimate_tokens(json.dumps(_tool_defs()))


def take_plain(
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
) -> dict[str, Any] | None:
    """The ask envelope when the path is on. ``None`` when it is off.

    Off does not open the database and does not call the model. On returns
    ``None`` when there is no model, or the first call fails or times out,
    so the existing path can run. A failure after a model hop is an envelope.
    """
    if not enabled():
        return None
    result = run_plain(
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
    )
    if result.get("fall_through"):
        return None
    env = result.get("envelope")
    return env if isinstance(env, dict) else None


def run_plain(
    question: str,
    *,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
    space_id: str | None = None,
    session_id: str | None = None,
    asker: str | None = None,
    chat: Chat | None = None,
    ledger_append: Callable[[dict[str, Any]], Any] | None = None,
    ontology_items: Sequence[Mapping[str, Any]] | None = None,
    unmask_columns: Collection[str] | None = None,
) -> dict[str, Any]:
    """Run the plain path. ``fall_through`` is set when the model is missing."""
    started = time.perf_counter()
    _note_plain_stage("understand", "started")
    _note_plain_stage("understand", "done")
    _note_plain_stage("find", "started")
    hopped = {"ok": False}
    caller = _after_first(_guarded_ov() if chat is None else chat, hopped)
    grants = {str(name).lower() for name in grantable if str(name).strip()}
    if warehouse is None or not Path(warehouse).exists():
        return _finish(
            _abstain_env(
                question,
                "no_database",
                space_id=space_id,
                session_id=session_id,
                ask_back=False,
            ),
            started=started,
            cost=0.0,
        )
    try:
        mapped = schema_map(
            Path(warehouse),
            grants,
            dialect=dialect,
            space_id=space_id,
            ontology_items=ontology_items,
        )
    except Exception as exc:  # noqa: BLE001 - a schema miss is an abstain, not a rule answer
        return _finish(
            _abstain_env(
                question,
                f"schema_unavailable: {type(exc).__name__}",
                space_id=space_id,
                session_id=session_id,
                ask_back=False,
            ),
            started=started,
            cost=0.0,
        )
    examples = _learned_examples(question, space_id=space_id, asker=asker or session_id)
    messages: list[dict[str, Any]] = [
        _system_message(mapped["prefix"]),
        {"role": "user", "content": _user_block(question, examples)},
    ]
    state = _Loop(
        question=question,
        mapped=mapped,
        grants=grants,
        messages=messages,
        space_id=space_id,
        unmask_columns=_column_grant(unmask_columns),
    )
    cost = 0.0
    try:
        from dms_executor.learned_memory import exact_action

        action, remembered = exact_action(
            question, space_id=space_id, asker=asker or session_id
        )
        remembered_rows = False
        if action == "run" and remembered:
            _run_sql(state, remembered)
            remembered_rows = bool(state.rows)
        if not remembered_rows and not state.stopped_ungranted:
            # Stored SQL that did not return rows is not replayed. The model
            # writes a new statement. identical_sql still stops a repeat.
            state.failed = ""
            state.sql_failures = 0
            cost = _tool_loop(state, caller)
        if state.rows and not state.got_answer:
            if agent_enabled() and not remembered_rows:
                # The model writes the answer through the answer tool. Do not
                # compose a reply it did not call for.
                state.failed = state.failed or "no_sql"
            else:
                cost += _compose(state, caller)
        elif state.ungranted:
            state.ask_back = True
        else:
            state.failed = state.failed or "no_sql"
    except Exception as exc:  # noqa: BLE001 - miss falls through; a later hop stays an envelope
        if _is_model_miss(exc) and not hopped["ok"]:
            _note_plain_stage("find", "failed")
            return _fall_through(started, getattr(exc, "code", type(exc).__name__))
        state.failed = type(exc).__name__
        _note_plain_stage("find", "failed")
    else:
        _note_plain_stage("find", "done")
    env = _envelope(state, space_id=space_id, session_id=session_id)
    if ledger_append is not None and state.sql and state.rows:
        try:
            ledger_append({"sql": state.sql, "run_id": str(env.get("answer_id") or "")})
        except Exception:
            assumptions = env.get("assumptions")
            if isinstance(assumptions, list):
                assumptions.append("ledger_append_failed")
    return _finish(env, started=started, cost=cost, state=state)


def schema_map(
    warehouse: Path,
    grantable: set[str],
    *,
    dialect: str | None,
    space_id: str | None,
    ontology_items: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Granted schema text, built once per database file and grant set."""
    path = Path(warehouse)
    stamp = (str(path.resolve()), path.stat().st_mtime_ns, path.stat().st_size)
    key = (
        stamp,
        dialect or "",
        tuple(sorted(grantable)),
        space_id or "",
        _onto_key(ontology_items),
        agent_enabled(),
    )
    with _LOCK:
        hit = _CACHE.get(key)
        if hit is not None:
            return hit
        # ponytail: one process-local lock covers the read. Upgrade: a file
        # cache keyed by path and mtime when more than one worker serves a DB.
        built = _build_map(
            path,
            grantable,
            dialect=dialect,
            space_id=space_id,
            ontology_items=ontology_items,
        )
        _CACHE[key] = built
        _BUILDS["n"] = _BUILDS["n"] + 1
        return built


def ov_chat(
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    timeout: float = STATEMENT_TIMEOUT_S,
    deadline: float | None = None,
    default_wait_s: float | None = None,
) -> dict[str, Any]:
    """One OpenVault completion. Role ``sql``. Routing stays in OpenVault."""
    from dms_core.ov_chat import Egress, Sends, post_chat

    body: dict[str, Any] = {
        "role": ROLE,
        "messages": messages,
        "max_tokens": 1500,
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    egress = Egress(
        role=ROLE,
        sends=frozenset({Sends.QUESTION, Sends.SCHEMA, Sends.SAMPLES, Sends.ROWS}),
    )
    if deadline is None and default_wait_s is None:
        reply = post_chat(body, egress=egress, upstream_s=timeout)
    else:
        reply = post_chat(
            body,
            egress=egress,
            upstream_s=timeout,
            deadline=deadline,
            default_wait_s=FIRST_CALL_S if default_wait_s is None else default_wait_s,
        )
    if not isinstance(reply, dict):
        raise ValueError("model_reply_not_an_object")
    return reply


_MISS_CODES: frozenset[str] | None = None


def _miss_codes() -> frozenset[str]:
    global _MISS_CODES
    if _MISS_CODES is None:
        from dms_core.ov_chat import (
            CODE_DEADLINE,
            CODE_KEY_MISSING,
            CODE_UNAUTHORIZED,
            CODE_UNREACHABLE,
            CODE_URL_MISSING,
        )

        _MISS_CODES = frozenset(
            {
                CODE_DEADLINE,
                CODE_KEY_MISSING,
                CODE_UNAUTHORIZED,
                CODE_UNREACHABLE,
                CODE_URL_MISSING,
            }
        )
    return _MISS_CODES


def _is_model_miss(exc: BaseException) -> bool:
    from dms_core.ov_chat import OvCallError

    if not isinstance(exc, OvCallError):
        return False
    return exc.timed_out or exc.code in _miss_codes()


def _after_first(inner: Chat, hopped: dict[str, bool]) -> Chat:
    """Record a completed hop so a later miss stays an envelope, not a fall-through."""

    def call(
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        timeout: float = STATEMENT_TIMEOUT_S,
    ) -> dict[str, Any]:
        reply = inner(messages, tools=tools, timeout=timeout)
        hopped["ok"] = True
        return reply

    return call


def _guarded_ov() -> Chat:
    """The first hop uses FIRST_CALL_S so a dead OpenVault does not hold the ask."""
    first = {"n": 0}

    def call(
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        timeout: float = STATEMENT_TIMEOUT_S,
    ) -> dict[str, Any]:
        if first["n"] == 0:
            first["n"] = 1
            try:
                return ov_chat(
                    messages,
                    tools=tools,
                    timeout=FIRST_CALL_S,
                    deadline=time.monotonic() + FIRST_CALL_S,
                    default_wait_s=FIRST_CALL_S,
                )
            except TypeError:
                return ov_chat(messages, tools=tools, timeout=FIRST_CALL_S)
        return ov_chat(messages, tools=tools, timeout=timeout)

    return call


def _note_plain_stage(stage: str, status: str) -> None:
    from dms_core.ask_stream import note_stage

    note_stage(stage, status)


def _fall_through(started: float, miss: str) -> dict[str, Any]:
    return {
        "envelope": None,
        "fall_through": True,
        "miss": miss,
        "text": "",
        "sql": None,
        "rows": [],
        "provenance": "ai",
        "ask_back": False,
        "cost_usd": 0.0,
        "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        "tool_turns": 0,
    }


# ---------------------------------------------------------------- schema
def _build_map(
    path: Path,
    grantable: set[str],
    *,
    dialect: str | None,
    space_id: str | None,
    ontology_items: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    from dms_core.pii import Masker

    from dms_executor.ai_floor_direct import Db

    db = Db(path, dialect)
    masker = Masker()
    token_columns: dict[str, set[str]] = {}
    masker.token_columns = token_columns  # type: ignore[attr-defined]
    agent = agent_enabled()
    try:
        names = [table for table in db.tables() if _is_granted(table, grantable)]
        ungranted = [table for table in db.tables() if not _is_granted(table, grantable)]
        tables: dict[str, dict[str, Any]] = {}
        blocks: list[str] = []
        for table in names:
            cols = db.columns(table)
            fks = db.foreign_keys(table)
            info_cols = []
            lines = [f"{table}"]
            for name, typ, pk in cols:
                mark = " primary key" if pk else ""
                info_cols.append({"name": name, "type": typ, "pk": pk})
                if agent:
                    continue
                values = [_mask_cell(masker, table, name, raw) for raw in db.samples(table, name)]
                shown = ", ".join(_cell(value) for value in values) or "-"
                lines.append(f"  {name} {typ}{mark} samples: {shown}")
            if not agent:
                for col, ref, ref_col in fks:
                    lines.append(f"  fk {col} -> {ref}({ref_col})")
                blocks.append("\n".join(lines))
            tables[table.lower()] = {
                "name": table,
                "columns": info_cols,
                "fks": [{"column": c, "ref": r, "ref_column": rc} for c, r, rc in fks],
            }
    finally:
        if db.dialect == "sqlite":
            db.close()
    onto = _ontology_text(space_id, list(tables), ontology_items)
    version = prompt_version()
    schema_body = "\n".join(sorted(names)) if agent else "\n\n".join(blocks)
    prefix = "\n\n".join(
        [
            agent_system_prompt() if agent else system_prompt(),
            f"prompt_version: {version}",
            "<schema>\n" + _xml(schema_body) + "\n</schema>",
            "<ontology>\n" + _xml(onto) + "\n</ontology>",
            "<ungranted_tables>\n" + _xml("\n".join(ungranted)) + "\n</ungranted_tables>",
        ]
    )
    return {
        "prefix": prefix,
        "tables": tables,
        "ungranted": ungranted,
        "masker": masker,
        "path": path,
        "dialect": db.dialect,
        "token_columns": token_columns,
    }


def _ontology_text(
    space_id: str | None,
    tables: Sequence[str],
    items: Sequence[Mapping[str, Any]] | None,
) -> str:
    rows: Sequence[Mapping[str, Any]]
    if items is not None:
        rows = items
    else:
        try:
            from dms_core.control_plane.onto_data import approved_items

            rows = approved_items(space_id)
        except Exception:
            return ""
    names = {table.lower() for table in tables}
    lines: list[str] = []
    for item in rows:
        if not isinstance(item, Mapping):
            continue
        payload = item.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        blob = " ".join(
            str(payload.get(key) or "") for key in ("table", "tables", "name", "on")
        ).lower()
        tied = any(name and name in blob for name in names)
        has_table = any(str(payload.get(key) or "").strip() for key in ("table", "tables"))
        if names and has_table and not tied:
            continue
        label = str(payload.get("name") or item.get("kind") or "rule").strip()
        desc = str(payload.get("description") or payload.get("definition") or "").strip()
        if not label and not desc:
            continue
        lines.append(f"{label}: {desc[:240]}".strip())
        if len(lines) >= ONTOLOGY_CAP:
            break
    return "\n".join(lines)


def _onto_key(items: Sequence[Mapping[str, Any]] | None) -> str:
    if items is None:
        return ""
    try:
        return json.dumps([dict(item) for item in items], sort_keys=True, default=str)
    except TypeError:
        return str(len(items))


# ---------------------------------------------------------------- loop
class _Loop:
    def __init__(
        self,
        *,
        question: str,
        mapped: dict[str, Any],
        grants: set[str],
        messages: list[dict[str, Any]],
        space_id: str | None,
        unmask_columns: set[str],
    ) -> None:
        self.question = question
        self.mapped = mapped
        self.grants = grants
        self.messages = messages
        self.space_id = space_id
        self.unmask_columns = unmask_columns
        self.rows: list[dict[str, Any]] | None = None
        self.rows_masked: list[dict[str, Any]] | None = None
        self.sql: str | None = None
        self.reads: tuple[Any, ...] = ()
        self.ungranted: list[str] = []
        self.ask_back = False
        self.failed = ""
        self.stopped_ungranted = False
        self.answer = ""
        self.explanation = ""
        self.chart_hint = ""
        self.caveats = ""
        self.answer_src = ""
        self.explanation_src = ""
        self.chart_src = ""
        self.caveats_src = ""
        self.served_model = ""
        self.served_provider = ""
        self.tool_turns = 0
        self.executes = 0
        self.sql_failures = 0
        self.answer_failures = 0
        self.got_answer = False
        self.seen_calls: set[str] = set()
        self.seen_sql: set[str] = set()


def _tool_loop(state: _Loop, chat: Chat) -> float:
    cost = 0.0
    tools = _tool_defs()
    agent = agent_enabled()
    while state.tool_turns < MAX_TOOL_TURNS:
        reply = chat(state.messages, tools=tools, timeout=STATEMENT_TIMEOUT_S)
        cost += _cost(reply)
        _note_model(state, reply)
        calls = _tool_calls(reply)
        skip = set() if agent else ANSWER_TOOLS
        explore = [call for call in calls if call["name"] not in skip]
        if not explore:
            break
        state.tool_turns += 1
        state.messages.append(_assistant_message(reply, explore))
        stop = False
        handled = 0
        for call in explore:
            key = call["name"] + "\n" + json.dumps(call["args"], sort_keys=True, default=str)
            if key in state.seen_calls:
                if not state.failed:
                    state.failed = "repeated_tool"
                stop = True
                break
            state.seen_calls.add(key)
            payload, is_error, done, extra = _dispatch(state, call, chat)
            cost += extra
            state.messages.append(_tool_result(call, payload, is_error))
            handled += 1
            if done:
                stop = True
                break
        # Every tool_call id needs a tool message, or the next request is invalid.
        for call in explore[handled:]:
            skipped = json.dumps({"error": "skipped"})
            state.messages.append(_tool_result(call, skipped, True))
        if stop:
            break
        if state.rows is not None and not agent:
            break
    else:
        state.failed = state.failed or "tool_cap"
    return cost


def _dispatch(
    state: _Loop, call: dict[str, Any], chat: Chat | None = None
) -> tuple[str, bool, bool, float]:
    name = call["name"]
    args = call["args"]
    if name == "list_tables":
        names = [info["name"] for info in state.mapped["tables"].values()]
        return json.dumps(sorted(names)), False, False, 0.0
    if name == "search_schema":
        return _search_schema(state, str(args.get("query") or ""))
    if name == "describe_table":
        payload, err, done = _describe(state, str(args.get("table") or ""))
        return payload, err, done, 0.0
    if name == "sample_values":
        return _sample_values(
            state, str(args.get("table") or ""), str(args.get("column") or "")
        )
    if name == "run_sql":
        payload, err, done = _run_sql(state, str(args.get("sql") or ""))
        return payload, err, done, 0.0
    if name in ANSWER_TOOLS:
        return _take_answer(state, call, chat)
    return json.dumps({"error": "unknown_tool", "name": name}), True, False, 0.0


def _describe(state: _Loop, table: str) -> tuple[str, bool, bool]:
    info = _table_info(state, table)
    if info is None:
        missing = _known_ungranted(state, table)
        if missing:
            _note_ungranted(state, missing)
            return json.dumps({"error": "ungranted", "table": missing}), True, False
        return json.dumps({"error": "not_granted", "table": table}), True, False
    return (
        json.dumps(
            {"table": info["name"], "columns": info["columns"], "foreign_keys": info["fks"]}
        ),
        False,
        False,
    )


def _search_schema(state: _Loop, query: str) -> tuple[str, bool, bool, float]:
    """Rank granted tables by name overlap. Not a lane or intent rule."""
    tokens = [tok for tok in re.findall(r"[a-z0-9]+", query.lower().replace("_", " ")) if tok]
    if not tokens:
        names = sorted(str(info["name"]) for info in state.mapped["tables"].values())
        return (
            json.dumps({"tables": names, "columns_omitted": True}),
            False,
            False,
            0.0,
        )
    scored: list[tuple[int, str, dict[str, Any]]] = []
    for info in state.mapped["tables"].values():
        name = str(info["name"])
        cols = info.get("columns") if isinstance(info.get("columns"), list) else []
        col_names = [
            str(col.get("name") or "")
            for col in cols
            if isinstance(col, Mapping) and str(col.get("name") or "").strip()
        ]
        blob = (name + " " + " ".join(col_names)).lower().replace("_", " ")
        score = 0
        for tok in tokens:
            if tok in blob:
                score += 1
            if tok in name.lower():
                score += 2
        if not score:
            continue
        scored.append(
            (
                score,
                name.lower(),
                {
                    "table": name,
                    "columns": col_names,
                    "foreign_keys": info.get("fks") or [],
                },
            )
        )
    scored.sort(key=lambda item: (-item[0], item[1]))
    hits = [item[2] for item in scored[:SEARCH_CAP]]
    payload = {"matches": hits, "truncated": len(scored) > SEARCH_CAP}
    if not hits:
        payload["hint"] = "no table or column name matched; try another word or list tables"
    return json.dumps(payload), False, False, 0.0


def _sample_values(
    state: _Loop, table: str, column: str
) -> tuple[str, bool, bool, float]:
    info = _table_info(state, table)
    if info is None:
        missing = _known_ungranted(state, table)
        if missing:
            _note_ungranted(state, missing)
            return json.dumps({"error": "ungranted", "table": missing}), True, False, 0.0
        return json.dumps({"error": "not_granted", "table": table}), True, False, 0.0
    col = column.strip()
    known = [
        str(item.get("name") or "")
        for item in info["columns"]
        if isinstance(item, Mapping) and str(item.get("name") or "").strip()
    ]
    match = next((name for name in known if name.lower() == col.lower()), "")
    if not match:
        return (
            json.dumps(
                {
                    "error": "unknown_column",
                    "table": info["name"],
                    "column": col,
                    "columns": known,
                }
            ),
            True,
            False,
            0.0,
        )
    from dms_executor.ai_floor_direct import Db

    db = Db(state.mapped["path"], state.mapped["dialect"])
    try:
        raw_vals = db.samples(info["name"], match, SAMPLE_VALUES)
    finally:
        if db.dialect == "sqlite":
            db.close()
    values = [_mask_cell(state.mapped["masker"], info["name"], match, raw) for raw in raw_vals]
    return (
        json.dumps(
            {
                "table": info["name"],
                "column": match,
                "values": [_cell(value) for value in values],
            },
            default=str,
        ),
        False,
        False,
        0.0,
    )


def _take_answer(
    state: _Loop, call: dict[str, Any], chat: Chat | None
) -> tuple[str, bool, bool, float]:
    if not state.rows:
        return (
            json.dumps(
                {
                    "error": "no_rows",
                    "hint": "Call run_sql and wait for rows before answer.",
                }
            ),
            True,
            False,
            0.0,
        )
    if chat is None:
        return json.dumps({"error": "no_model"}), True, True, 0.0
    from dms_executor.plain_figures import CHECK_UNAVAILABLE, settle

    reply = {
        "choices": [
            {
                "message": {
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
                    ],
                }
            }
        ]
    }
    ok, spent = settle(state, reply, chat)
    if ok:
        state.got_answer = True
        state.failed = ""
        return json.dumps({"ok": True}), False, True, spent
    state.answer_failures += 1
    stop = state.answer_failures > 1 or state.failed == CHECK_UNAVAILABLE
    return json.dumps({"error": state.failed or "figure_not_in_rows"}), True, stop, spent


def _run_sql(state: _Loop, sql: str) -> tuple[str, bool, bool]:
    statement = sql.strip()
    key = " ".join(statement.split()).casefold()
    if not statement:
        return json.dumps({"error": "empty_sql"}), True, False
    if key in state.seen_sql:
        state.failed = "identical_sql"
        return json.dumps({"error": "identical_sql"}), True, True
    state.seen_sql.add(key)
    why, cited = _check(state, statement)
    if not why:
        from dms_executor.plain_guards import vet

        # The checks every other model-SQL door runs (plain_guards).
        vetted = vet(
            statement,
            state.mapped["path"],
            state.grants,
            state.mapped["dialect"],
            recheck=lambda sql: _check(state, sql)[0],
        )
        statement, why, state.reads = vetted.sql, vetted.refusal, vetted.reads
    if why and why.startswith("ungranted"):
        table = why.split(":", 1)[-1].strip() or (cited[0] if cited else "")
        _note_ungranted(state, table)
        state.stopped_ungranted = True
        return json.dumps({"error": "ungranted", "table": table}), True, True
    if why:
        state.sql_failures += 1
        stop = state.sql_failures > 1
        state.failed = why
        return json.dumps({"error": why}), True, stop
    try:
        result, err = _execute(state.mapped["path"], state.mapped["dialect"], statement)
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {str(exc)[:400]}"
        result = None
    state.executes += 1
    if err or result is None:
        state.sql_failures += 1
        state.failed = err or "execute_failed"
        stop = state.sql_failures > 1
        return json.dumps({"error": state.failed}), True, stop
    rows = result["rows"]
    masked = [_mask_row(state.mapped["masker"], row) for row in rows]
    if not rows:
        state.sql_failures += 1
        state.sql = statement
        stop = state.sql_failures > 1
        state.failed = "empty_result"
        # Leave rows unset so the model gets the one retry. The same SQL
        # already sits in seen_sql, so a repeat stops without a second execute.
        return (
            json.dumps({"columns": result["columns"], "rows": [], "truncated": False}),
            True,
            stop,
        )
    state.sql = statement
    state.rows = rows
    state.rows_masked = masked
    state.failed = ""
    payload = {
        "columns": result["columns"],
        "rows": masked,
        "row_count": len(rows),
        "truncated": result["truncated"],
    }
    # Agent on: rows go back to the model; it calls answer. Agent off: stop
    # and compose.
    return json.dumps(payload, default=str), False, not agent_enabled()


def _compose(state: _Loop, chat: Chat) -> float:
    from dms_executor.plain_figures import CHECK_UNAVAILABLE, settle

    masked = state.rows_masked if state.rows_masked is not None else []
    state.messages.append(
        {
            "role": "user",
            "content": (
                "<rows>\n"
                + _xml(json.dumps(masked, default=str))
                + "\n</rows>\n<sql>\n"
                + _xml(state.sql or "")
                + "\n</sql>\n"
                f"Call {_answer_tool_name()}. Every number must appear in these rows. "
                "List each figure in figures and cite it as {f1}, {f2}. "
                "Copy DMSMASK tokens exactly."
            ),
        }
    )
    reply = chat(state.messages, tools=_answer_tool(), timeout=STATEMENT_TIMEOUT_S)
    _note_model(state, reply)
    ok, spent = settle(state, reply, chat)
    if ok or state.failed == CHECK_UNAVAILABLE:
        # A check that cannot run fails closed: settle dropped the answer.
        return _cost(reply) + spent
    state.messages.append(
        {
            "role": "user",
            "content": (
                "<check>\nThe previous answer used a number that is not in the rows, "
                "stated a quantity that is not in figures, cited a placeholder with "
                "no figure, or left a mask token that could not be restored. "
                f"Call {_answer_tool_name()} again using only the rows above.\n</check>"
            ),
        }
    )
    repair = chat(state.messages, tools=_answer_tool(), timeout=STATEMENT_TIMEOUT_S)
    _note_model(state, repair)
    ok, again = settle(state, repair, chat)
    if ok:
        # The repair passed the same checks as a first answer, so the first
        # answer's failure no longer stands.
        state.failed = ""
    else:
        state.answer = ""
        state.explanation = ""
        state.chart_hint = ""
        state.caveats = ""
        state.failed = state.failed or "figure_not_in_rows"
    return _cost(reply) + _cost(repair) + spent + again


def _apply_answer(state: _Loop, reply: Mapping[str, Any]) -> None:
    fields = _answer_fields(reply)
    masker = state.mapped["masker"]
    state.answer_src = fields["direct_answer"]
    state.explanation_src = fields["explanation"]
    state.chart_src = fields["chart_hint"]
    state.caveats_src = fields["caveats"]
    state.answer = masker.unmask(state.answer_src)
    state.explanation = masker.unmask(state.explanation_src)
    state.chart_hint = masker.unmask(state.chart_src)
    state.caveats = masker.unmask(state.caveats_src)


def _answer_ok(state: _Loop) -> bool:
    text = _joined_answer(state)
    hint = (state.chart_hint or "").strip()
    if hint and hint.casefold() != "none":
        text = f"{text}\n{hint}"
    if "DMSMASK_" in text:
        state.failed = "mask_token_leak"
        return False
    if not _numbers_in_rows(text, state.rows or []):
        state.failed = "figure_not_in_rows"
        return False
    return True


# ---------------------------------------------------------------- execute
def _check(state: _Loop, sql: str) -> tuple[str | None, list[str]]:
    from dms_executor.ai_floor_direct import check_sql

    why = check_sql(sql, state.mapped["dialect"], state.grants)
    cited: list[str] = []
    if why and why.startswith("ungranted"):
        cited = [why.split(":", 1)[-1].strip()]
        return why, cited
    if why:
        return why, cited
    join = _join_reason(
        sql,
        space_id=state.space_id,
        mapped=state.mapped,
        warehouse=state.mapped["path"],
        grantable=state.grants,
    )
    if join:
        return join, []
    return None, []


def _join_reason(
    sql: str,
    *,
    space_id: str | None,
    mapped: Mapping[str, Any],
    warehouse: Path,
    grantable: set[str],
) -> str | None:
    """Rule 16. No Space id is the bench path and is not a Space join.

    A stored ontology with links is measured with ``check_sql_against_space``.
    A Space with no stored links uses catalog foreign keys, measured the same
    way (verify, then the allowlist). No declared FK still refuses. A check
    that cannot finish refuses.
    """
    if not space_id:
        return None
    from dms_executor.space_ontology import (
        Ontology,
        check_sql_against_space,
        load_space_ontology,
        unverified_join_reason,
    )

    columns_of = _columns_of(mapped)
    try:
        onto = load_space_ontology(space_id)
    except Exception:  # noqa: BLE001 - an unread ontology proves no link
        return "unverified_join:check_unavailable"
    if onto is not None and onto.links:
        return check_sql_against_space(sql, onto, warehouse, sorted(grantable))
    catalog = _ontology_from_schema(mapped)
    if catalog is None or not catalog.links:
        return unverified_join_reason(
            sql, onto or Ontology(), [], columns_of=columns_of
        )
    return _measure_catalog_join(sql, catalog, mapped)


def _ontology_from_schema(mapped: Mapping[str, Any]) -> Any:
    """Objects from PKs, links from declared FKs. Nothing is trusted yet."""
    from dms_executor.ontology import Ontology

    tables = mapped.get("tables")
    if not isinstance(tables, Mapping):
        return Ontology()
    onto = Ontology()
    names: dict[str, str] = {}
    for info in tables.values():
        if not isinstance(info, Mapping):
            continue
        name = str(info.get("name") or "").strip()
        if not name:
            continue
        raw_cols = info.get("columns")
        cols = raw_cols if isinstance(raw_cols, list) else []
        pks = [
            str(col.get("name") or "")
            for col in cols
            if isinstance(col, Mapping)
            and col.get("pk")
            and str(col.get("name") or "").strip()
        ]
        if not pks:
            continue
        onto.add_object(name, name, pks)
        names[name.lower()] = name
        names[name.lower().split(".")[-1]] = name
    n = 0
    for info in tables.values():
        if not isinstance(info, Mapping):
            continue
        child = str(info.get("name") or "").strip()
        if child not in onto.objects:
            continue
        raw_fks = info.get("fks")
        fks = raw_fks if isinstance(raw_fks, list) else []
        for fk in fks:
            if not isinstance(fk, Mapping):
                continue
            parent_raw = str(fk.get("ref") or "").strip()
            parent = names.get(parent_raw.lower()) or names.get(
                parent_raw.lower().split(".")[-1]
            )
            col = str(fk.get("column") or "").strip()
            ref_col = str(fk.get("ref_column") or "").strip()
            if not parent or parent not in onto.objects or not col or not ref_col:
                continue
            n += 1
            try:
                onto.add_link(f"fk_{n}", child, [col], parent, [ref_col])
            except (KeyError, ValueError):
                continue
    return onto


class _SqliteDescribe:
    """Lets Ontology.verify run on sqlite. DESCRIBE is DuckDB-only."""

    def __init__(self, con: Any) -> None:
        self._con = con

    def execute(self, sql: str, *args: Any) -> Any:
        text = sql.strip()
        if text[:8].upper() == "DESCRIBE":
            match = re.search(r"(?is)from\s+([^\s;]+)", text)
            rel = (match.group(1) if match else "").strip().strip('"')
            bare = rel.split(".")[-1].strip('"')
            rows = self._con.execute(f'pragma table_info("{bare}")').fetchall()
            return _Rows([(r[1], r[2] or "") for r in rows])
        return self._con.execute(sql, *args)


class _Rows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchall(self) -> list[Any]:
        return list(self._rows)

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None


def _measure_catalog_join(sql: str, onto: Any, mapped: Mapping[str, Any]) -> str | None:
    """Measure catalog FKs on the connection the SQL will run on, then the allowlist."""
    from dms_executor.ai_floor_direct import Db
    from dms_executor.space_ontology import check_sql_against_space, unverified_join_reason

    dialect = str(mapped.get("dialect") or "")
    path = mapped["path"]
    if dialect != "sqlite":
        return check_sql_against_space(sql, onto, path, [])
    db = Db(path, dialect)
    try:
        violations = onto.verify(_SqliteDescribe(db.con))
    except Exception:  # noqa: BLE001 - an unfinished check proves no link
        return "unverified_join:check_unavailable"
    finally:
        db.close()
    return unverified_join_reason(sql, onto, violations, columns_of=_columns_of(mapped))


def _columns_of(mapped: Mapping[str, Any]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    tables = mapped.get("tables")
    if not isinstance(tables, Mapping):
        return out
    for info in tables.values():
        if not isinstance(info, Mapping):
            continue
        columns = info.get("columns")
        if not isinstance(columns, list):
            columns = []
        names = {
            str(col.get("name") or "").lower()
            for col in columns
            if isinstance(col, Mapping) and str(col.get("name") or "").strip()
        }
        label = str(info.get("name") or "").lower()
        if not label:
            continue
        out[label] = names
        out[label.split(".")[-1]] = names
    return out


def _execute(path: Path, dialect: str, sql: str) -> tuple[dict[str, Any] | None, str | None]:
    from dms_executor.ai_floor_direct import Db

    db = Db(path, dialect)
    fired = {"hit": False}

    def _arm() -> None:
        fired["hit"] = True
        interrupt = getattr(db.con, "interrupt", None)
        if callable(interrupt):
            try:
                interrupt()
            except Exception:
                return

    timer = threading.Timer(STATEMENT_TIMEOUT_S, _arm)
    timer.daemon = True
    timer.start()
    try:
        cur = db.con.execute(sql)
        description = cur.description or []
        cols = [item[0] for item in description]
        raw = cur.fetchmany(ROW_LIMIT + 1)
    except Exception as exc:
        if fired["hit"] or "interrupt" in type(exc).__name__.lower():
            return None, "statement_timeout"
        return None, f"{type(exc).__name__}: {str(exc)[:400]}"
    finally:
        timer.cancel()
        if db.dialect == "sqlite":
            db.close()
    truncated = len(raw) > ROW_LIMIT
    rows = [dict(zip(cols, row, strict=False)) for row in raw[:ROW_LIMIT]]
    return {"columns": cols, "rows": rows, "truncated": truncated}, None


# ---------------------------------------------------------------- tools
def _answer_tool_name() -> str:
    return "answer" if agent_enabled() else "return_answer"


def _tool_defs() -> list[dict[str, Any]]:
    describe = _tool(
        "describe_table",
        (
            "Describe one granted table: column names, types, primary keys "
            "and foreign keys. Use it before writing SQL when the schema "
            "block does not show the column you need. "
            "It does not return rows. A table that is not granted comes back as an error."
        ),
        {"table": {"type": "string", "description": "Granted table name."}},
        ["table"],
    )
    run_sql = _tool(
        "run_sql",
        (
            "Run one read-only SELECT on granted tables. "
            "Select only the columns the question asks for. "
            "Let the database do every count, sum, average and grouping. "
            "The harness returns the rows or the database error. "
            "It will not run a second statement, a write, or an ungranted table. "
            "The result is capped and timed out by the harness."
        ),
        {"sql": {"type": "string", "description": "One read-only SELECT."}},
        ["sql"],
    )
    if not agent_enabled():
        return [
            _tool(
                "list_tables",
                (
                    "List the tables this Space has granted. "
                    "Call this when you need the table names and nothing else. "
                    "It does not return columns, rows, or tables that are not granted."
                ),
                {},
                [],
            ),
            describe,
            run_sql,
        ]
    describe["function"]["description"] = (
        "Describe one granted table: column names, types, primary keys "
        "and foreign keys. Use it when search_schema found a table, or when "
        "you already know the name and need types and keys before SQL. "
        "It does not return rows. A table that is not granted comes back as an "
        "error naming that table. Do not call it for a table that is not granted."
    )
    run_sql["function"]["description"] = (
        "Run one read-only SELECT on granted tables. "
        "Select only the columns the question asks for. "
        "Let the database do every count, sum, average and grouping. "
        "The harness returns the rows or the database error. "
        "It will not run a second statement, a write, or an ungranted table. "
        "The result is capped and timed out by the harness. "
        "A database error or empty result is one retry; the same SQL stops."
    )
    return [
        _tool(
            "search_schema",
            (
                "Search granted tables and their column names. "
                "Pass a short query of words from the question: a table, a "
                "column, or the thing being counted. "
                "The harness returns matching tables with column names and "
                "foreign keys, ranked by name overlap, at most 24. "
                "An empty query returns every granted table name and no columns. "
                "It does not run SQL and does not return rows. "
                "Use describe_table when you already know the table and need "
                "types and keys. Use sample_values for a filter encoding."
            ),
            {"query": {"type": "string", "description": "Words to match on names."}},
            ["query"],
        ),
        describe,
        _tool(
            "sample_values",
            (
                "Return a few distinct stored values from one granted column, "
                "masked when the column is personal. "
                "Use it before a WHERE clause so the filter matches the "
                "column's real encoding (case, codes, punctuation). "
                "It does not aggregate and does not return whole rows. "
                "A table or column that is not granted comes back as an error "
                "listing the columns of that table. Cap is three values."
            ),
            {
                "table": {"type": "string", "description": "Granted table name."},
                "column": {"type": "string", "description": "Column to sample."},
            },
            ["table", "column"],
        ),
        run_sql,
        _answer_tool()[0],
    ]


def _answer_tool() -> list[dict[str, Any]]:
    name = _answer_tool_name()
    return [
        _tool(
            name,
            (
                "Organise the final answer from the rows just returned. "
                "direct_answer states the result. explanation is one or two sentences. "
                "chart_hint is a chart kind or none. caveats names a limit or none. "
                "Every number must appear in the rows. Copy mask tokens exactly. "
                "figures lists every quantity the answer states, as numbers from the rows. "
                "Write each one in the text as {f1} for the first figure, {f2} for the "
                "second; DMS checks each figure against the rows and writes its digits in. "
                "A quantity in the text that is not in figures, written in digits or in "
                "words, stops the answer. "
                "Do not call this until run_sql has returned rows."
            ),
            {
                "direct_answer": {"type": "string"},
                "explanation": {"type": "string"},
                "chart_hint": {"type": "string"},
                "caveats": {"type": "string"},
                "figures": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Every quantity the answer states. figures[0] is {f1}.",
                },
            },
            ["direct_answer", "figures"],
        )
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


def _tool_calls(reply: Mapping[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    choices = reply.get("choices")
    message: Any = None
    if isinstance(choices, list) and choices and isinstance(choices[0], Mapping):
        message = choices[0].get("message")
    if isinstance(message, Mapping):
        calls = message.get("tool_calls")
        if isinstance(calls, list):
            for call in calls:
                if not isinstance(call, Mapping):
                    continue
                fn = call.get("function")
                if not isinstance(fn, Mapping):
                    continue
                args = _load_args(fn.get("arguments"))
                found.append(
                    {
                        "id": str(call.get("id") or f"call_{len(found)}"),
                        "name": str(fn.get("name") or ""),
                        "args": args,
                    }
                )
    return [call for call in found if call["name"]]


def _answer_fields(reply: Mapping[str, Any]) -> dict[str, str]:
    empty = {"direct_answer": "", "explanation": "", "chart_hint": "", "caveats": ""}
    for call in _tool_calls(reply):
        if call["name"] not in ANSWER_TOOLS:
            continue
        args = call["args"]
        return {key: str(args.get(key) or "") for key in empty}
    text = _text_of(reply).strip()
    if text.startswith("{") and text.endswith("}"):
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError:
            loaded = None
        if isinstance(loaded, dict) and "direct_answer" in loaded:
            return {key: str(loaded.get(key) or "") for key in empty}
    empty["direct_answer"] = text
    return empty


def _text_of(reply: Mapping[str, Any]) -> str:
    content = reply.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, Mapping) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
        if parts:
            return "\n".join(parts)
    choices = reply.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], Mapping):
        message = choices[0].get("message")
        if isinstance(message, Mapping) and isinstance(message.get("content"), str):
            return str(message.get("content") or "")
    return ""


def _load_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return {}


def _assistant_message(reply: Mapping[str, Any], calls: list[dict[str, Any]]) -> dict[str, Any]:
    """The assistant turn in OpenAI shape, carrying the calls that get a result."""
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


def _tool_result(call: dict[str, Any], payload: str, is_error: bool) -> dict[str, Any]:
    """One tool message. The payload already carries an ``error`` key on a failure."""
    return {"role": "tool", "tool_call_id": call["id"], "content": payload}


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


def _user_block(question: str, examples: str) -> str:
    example_body = examples.strip() or "none"
    return (
        "<examples>\n"
        + _xml(example_body)
        + "\n</examples>\n<question>\n"
        + _xml(question.strip())
        + "\n</question>"
    )


# ---------------------------------------------------------------- answer
def _envelope(state: _Loop, *, space_id: str | None, session_id: str | None) -> dict[str, Any]:
    from dms_core.ids import mint_id

    from dms_executor.abstain import build_abstain
    from dms_executor.envelope import attach_clarify_block, build_answer_envelope

    if state.ask_back or (state.ungranted and not state.rows):
        table = state.ungranted[0] if state.ungranted else "that table"
        text = f"This question needs the table {table}, which this Space has not granted."
        env = build_abstain(
            reason="plain_ask_back",
            question=state.question,
            stage="plain",
            answer_id=mint_id("ans"),
            text=text,
            values=[],
            rows=[],
            sql_used=None,
            space_id=space_id,
            session_id=session_id,
            ask_mode="live",
            route="needs_clarification",
        )
        attach_clarify_block(
            env,
            question=state.question,
            readings=[{"id": "r1", "text": text, "sql_preview": ""}],
            clarify_id=mint_id("clr"),
        )
        return _stamp(env, state)
    thin = (not state.rows) and state.failed in {
        "empty_result",
        "no_sql",
        "tool_cap",
        "identical_sql",
    }
    if thin:
        from dms_executor.plain_reasons import plain_text

        text = plain_text(
            state.failed or "no_sql",
            "I do not have enough to answer this yet. "
            "Name the tables, filters or grain you mean.",
        )
        env = build_abstain(
            reason=state.failed or "no_sql",
            question=state.question,
            sql=state.sql,
            stage="plain",
            answer_id=mint_id("ans"),
            text=text,
            sql_used=state.sql,
            rows=[],
            assumptions=[state.failed or "no_sql"],
            space_id=space_id,
            session_id=session_id,
            ask_mode="live",
            route="needs_clarification",
        )
        attach_clarify_block(
            env,
            question=state.question,
            readings=[{"id": "r1", "text": text, "sql_preview": ""}],
            clarify_id=mint_id("clr"),
        )
        return _stamp(env, state)
    if state.rows:
        checked = _joined_answer(state).strip()
        if not checked or state.failed in {"figure_not_in_rows", "mask_token_leak"}:
            text = "I can't state a figure that is not in the query result."
            # PLAIN-ABSTAIN-ROWS-01 (#939): an abstain serves no rows. The
            # executed rows are unjudged figures, and E13 requires row_count 0.
            rows: list[dict[str, Any]] = []
            env = build_abstain(
                reason=state.failed or "figure_not_in_rows",
                question=state.question,
                sql=state.sql,
                stage="plain",
                answer_id=mint_id("ans"),
                text=text,
                sql_used=state.sql,
                rows=rows,
                space_id=space_id,
                session_id=session_id,
                ask_mode="live",
                assumptions=[state.failed or "figure_not_in_rows"],
            )
            return _stamp(_restore(env, text=text, rows=rows, served=False), state)
        lead = " ".join(r.line() for r in state.reads)
        text = f"{lead}\n{_served_text(state).strip()}".strip()
        rows = _served_rows(state)
        env = build_answer_envelope(
            answer_id=mint_id("ans"),
            text=text,
            badge=PLAIN_BADGE,
            abstained=False,
            sql_used=state.sql,
            rows=rows,
            assumptions=[r.assumption() for r in state.reads],
            space_id=space_id,
            session_id=session_id,
            question=state.question,
            ask_mode="live",
            route="sql",
        )
        hint = _unmask_granted(state.mapped["masker"], state.chart_src, state.unmask_columns)
        if hint and hint.casefold() != "none":
            env["chart_hint"] = hint
        return _stamp(_restore(env, text=text, rows=rows, served=True), state)
    reason = state.failed or "no_sql"
    return _stamp(
        _abstain_env(
            state.question,
            reason,
            space_id=space_id,
            session_id=session_id,
            ask_back=False,
            sql=state.sql,
        ),
        state,
    )


def _abstain_env(
    question: str,
    reason: str,
    *,
    space_id: str | None,
    session_id: str | None,
    ask_back: bool,
    sql: str | None = None,
) -> dict[str, Any]:
    from dms_core.ids import mint_id

    from dms_executor.abstain import build_abstain
    from dms_executor.plain_reasons import plain_text

    _ = ask_back
    text = "I could not complete a query for this question."
    if reason.startswith("ungranted") or reason == "no_database":
        text = "I could not read a granted table for this question."
    return build_abstain(
        reason=reason,
        question=question,
        sql=sql,
        stage="plain",
        answer_id=mint_id("ans"),
        text=plain_text(reason, text),
        sql_used=sql,
        rows=[],
        assumptions=[reason],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="abstain",
    )


def _restore(
    env: dict[str, Any], *, text: str, rows: list[dict[str, Any]], served: bool
) -> dict[str, Any]:
    """Write the served text and rows after the envelope masker.

    ``text`` and ``rows`` already follow the caller's column grant. Cortex L2
    did not run, so the badge is not ``L2_VALIDATED``. An answer the builder
    withheld (E14, E4, ONTOLOGY-AUDIT or another of its demotes) stays withheld:
    its text, badge and empty rows are what the asker gets (dms#508).
    """
    if served and env.get("abstained") is True:
        env.pop("chart_hint", None)
        return env
    env["text"] = text
    env["rows"] = [dict(row) for row in rows]
    if served:
        env["badge"] = PLAIN_BADGE
        env["abstained"] = False
    receipt = env.get("audit_receipt")
    if isinstance(receipt, dict):
        include = receipt.get("include")
        if isinstance(include, dict):
            include["rows"] = env["rows"]
            include["row_count"] = len(env["rows"])
    return env


def _stamp(env: dict[str, Any], state: _Loop) -> dict[str, Any]:
    env["provenance"] = "ai"
    env["plan_origin"] = "generate_sql"
    env["ladder_rung"] = "generate_sql"
    env["plain_tool_turns"] = state.tool_turns
    env["plain_executes"] = state.executes
    if state.served_model:
        env["served_model"] = state.served_model
    if state.served_provider:
        env["served_provider"] = state.served_provider
    return env


def _finish(
    env: dict[str, Any],
    *,
    started: float,
    cost: float,
    state: _Loop | None = None,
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
        "tool_turns": 0 if state is None else state.tool_turns,
    }


def _joined_answer(state: _Loop) -> str:
    parts = []
    for part in (state.answer, state.explanation, state.caveats):
        text = (part or "").strip()
        if text and text.casefold() != "none":
            parts.append(text)
    return "\n\n".join(parts)


def _numbers_in_rows(text: str, rows: Sequence[Mapping[str, Any]]) -> bool:
    from decimal import Decimal, InvalidOperation

    from dms_core.pii import NUMBER_LITERAL, renders_figure, visible_figures

    figures = list(visible_figures(rows))
    for row in rows:
        for value in row.values():
            if not isinstance(value, str):
                continue
            raw = value.strip().replace(",", "")
            if not raw or (len(raw) > 1 and raw[0] == "0" and raw[1] != "."):
                continue
            try:
                figures.append(Decimal(raw))
            except InvalidOperation:
                continue
    figures.sort()
    for match in NUMBER_LITERAL.finditer(text or ""):
        literal = match.group(0)
        if not renders_figure(literal, figures):
            return False
    return True


def _learned_examples(question: str, *, space_id: str | None, asker: str | None) -> str:
    """Few-shot text from the learned SQL cache. Empty when that cache is off.

    This does not read verified-query seeds or an eval pack.
    """
    from dms_executor.learned_memory import examples_context

    return examples_context(question, space_id=space_id, asker=asker)


def _note_model(state: _Loop, reply: Mapping[str, Any]) -> None:
    for key, attr in (("served_model", "served_model"), ("served_provider", "served_provider")):
        raw = reply.get(key)
        if isinstance(raw, str) and raw.strip():
            setattr(state, attr, raw.strip())


def _cost(reply: Mapping[str, Any]) -> float:
    usage = reply.get("usage") if isinstance(reply.get("usage"), Mapping) else {}
    for source in (reply, usage):
        if not isinstance(source, Mapping):
            continue
        for key in ("cost_usd", "cost", "total_cost"):
            raw = source.get(key)
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                continue
            return float(raw)
    return 0.0


def _is_granted(table: str, grantable: set[str]) -> bool:
    low = table.lower()
    bare = low.split(".")[-1]
    return low in grantable or bare in grantable or f"main.{bare}" in grantable


def _table_info(state: _Loop, table: str) -> dict[str, Any] | None:
    key = table.lower()
    info = state.mapped["tables"].get(key)
    if info is not None:
        return info
    bare = key.split(".")[-1]
    for name, item in state.mapped["tables"].items():
        if name.split(".")[-1] == bare:
            return item
    return None


def _known_ungranted(state: _Loop, table: str) -> str:
    low = table.lower().split(".")[-1]
    for name in state.mapped["ungranted"]:
        if name.lower() == table.lower() or name.lower().split(".")[-1] == low:
            return name
    return ""


def _note_ungranted(state: _Loop, table: str) -> None:
    if table and table not in state.ungranted:
        state.ungranted.append(table)


def _mask_cell(masker: Any, table: str, column: str, value: Any) -> Any:
    from dms_core.pii import classify_column

    if value is None:
        return None
    try:
        kind = classify_column(column, [value], table=table)
    except Exception:
        kind = "unknown"
    if not kind:
        return value
    token = masker.token(kind, value)
    owners = getattr(masker, "token_columns", None)
    if isinstance(owners, dict):
        owners.setdefault(token, set()).add(str(column).casefold())
    return token


def _column_grant(names: Collection[str] | None) -> set[str]:
    if not names:
        return set()
    return {str(name).strip().casefold() for name in names if str(name).strip()}


def _unmask_granted(masker: Any, text: str, allowed: set[str]) -> str:
    """Restore tokens whose every source column is in the caller's grant."""
    if not isinstance(text, str) or "DMSMASK_" not in text or not allowed:
        return text
    raw_by = getattr(masker, "_raw_by_token", None)
    owners = getattr(masker, "token_columns", None)
    if not isinstance(raw_by, dict) or not isinstance(owners, dict):
        return text
    keep = [
        token
        for token, cols in owners.items()
        if isinstance(cols, set) and cols and cols <= allowed and token in raw_by
    ]
    if not keep:
        return text
    ordered = sorted(keep, key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(token) for token in ordered))
    return pattern.sub(lambda match: str(raw_by[match.group(0)]), text)


def _served_text(state: _Loop) -> str:
    parts = []
    for part in (state.answer_src, state.explanation_src, state.caveats_src):
        text = (part or "").strip()
        if text and text.casefold() != "none":
            parts.append(text)
    return _unmask_granted(state.mapped["masker"], "\n\n".join(parts), state.unmask_columns)


def _served_rows(state: _Loop) -> list[dict[str, Any]]:
    raw_rows = state.rows or []
    masked_rows = state.rows_masked or []
    allowed = state.unmask_columns
    served: list[dict[str, Any]] = []
    for index, row in enumerate(raw_rows):
        cover = masked_rows[index] if index < len(masked_rows) else {}
        one: dict[str, Any] = {}
        for key, value in row.items():
            if str(key).casefold() in allowed:
                one[key] = value
            else:
                one[key] = cover.get(key, value)
        served.append(one)
    return served


def _mask_row(masker: Any, row: Mapping[str, Any]) -> dict[str, Any]:
    return {str(key): _mask_cell(masker, "", str(key), value) for key, value in row.items()}


def _cell(value: Any) -> str:
    if value is None:
        return "null"
    text = str(value).replace("\n", " ")
    if text.startswith("DMSMASK_"):
        return text
    return text[:CELL_WIDTH]


def _xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
