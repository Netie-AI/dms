"""DMS_PLAIN_PATH. Default on.

On unless the raw value is the digit ``0``. A typed bool is honoured as
given (True on, False off). Unset is on. Pytest pins 0: the suite has no
model. The stub 52 pins 0 for the same reason.

The model writes the SQL and the answer. This module is the harness:

  a schema map of granted tables, column types, foreign keys and 3 column
  value samples, built once per database and cached
  that map and the ontology lines sit in a static system prefix with
  ``cache_control``. Raw table rows are not sent. Aggregation stays in SQL.
  tools and replies use the OpenAI wire (OpenVault /v1/chat/completions):
  type function tools, tool_choice auto, choices[0].message.tool_calls, and
  role tool messages carrying tool_call_id
  few-shot examples come from the learned SQL cache only
  an exact known question re-runs its saved SQL live (learned_memory)
  tools list_tables, describe_table, run_sql
  at most 6 tool turns, and a repeated call stops
  execute only a read-only SELECT on granted tables, with a statement
  timeout; every result row is returned in full (no row cap)
  a join that is not a verified link does not run (rule 16). Catalog foreign
  keys and high-confidence key-name matches are measured the same way as
  stored links
  one retry after a database error or an empty result; the same SQL stops
  ask back when the question needs a table that is not granted, or when
  the tool loop ends with no rows (empty result, no SQL, or the turn cap)
  one composition call on the masked rows (full rows plus summary statistics)
  the served text, rows and exports unmask tokens for the user unless
  unmask_columns explicitly restricts columns
  every measured number in the answer has to appear in the rows; a number
  already in the question may be repeated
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
import math
import os
import re
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

FLAG = "DMS_PLAIN_PATH"
SKIP_COMPOSE_ENV = "DMS_PLAIN_SKIP_COMPOSE"
PROMPT_VERSION_FILE = "VERSION"
COMPOSE_ROW_PREVIEW = 500
COMPOSE_HEAD_ROWS = 400
COMPOSE_TAIL_ROWS = 100
UNMASK_ALL = "*"
STATEMENT_TIMEOUT_S = 30.0
#: First OpenVault hop. No key, no URL, or a dead hop must not hold the ask
#: for the serving deadline (the UI then sits on Finding tables). Later hops
#: use STATEMENT_TIMEOUT_S. ``DMS_PLAIN_FIRST_CALL_S`` overrides the number
#: (seconds, finite, greater than 0). Unset or invalid keeps 3.0. Swap: a
#: local CLI shim that needs a longer first hop than a loopback OpenVault.
FIRST_CALL_S = 3.0
FIRST_CALL_S_ENV = "DMS_PLAIN_FIRST_CALL_S"
MAX_TOOL_TURNS = 6
SAMPLE_VALUES = 3
ONTOLOGY_CAP = 24
CELL_WIDTH = 60
ROLE = "sql"
PLAIN_BADGE = "AI_SQL_RAN"

_MISSING = object()
_LOCK = threading.Lock()
_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_BUILDS = {"n": 0}

Chat = Callable[..., dict[str, Any]]


def first_call_s() -> float:
    """Seconds for the first model hop. Default ``FIRST_CALL_S``."""
    raw = os.environ.get(FIRST_CALL_S_ENV, "").strip()
    if not raw:
        return FIRST_CALL_S
    try:
        value = float(raw)
    except ValueError:
        return FIRST_CALL_S
    if not math.isfinite(value) or value <= 0.0:
        return FIRST_CALL_S
    return value


def skip_compose_enabled(value: bool | None = None) -> bool:
    """True when complete deterministic summaries skip the compose model call."""
    if value is not None:
        return bool(value)
    raw = os.environ.get(SKIP_COMPOSE_ENV, "").strip()
    if raw == "0":
        return False
    if raw == "1":
        return True
    from dms_core.ov_chat import direct_enabled

    return direct_enabled()


def enabled(value: Any = _MISSING, *, env: Mapping[str, Any] | None = None) -> bool:
    """On unless the raw value is the digit ``0``. A bool is used as given."""
    if value is not _MISSING:
        if isinstance(value, bool):
            return value
        raw: Any = value
    else:
        bag = os.environ if env is None else env
        raw = bag.get(FLAG) if isinstance(bag, Mapping) else None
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
    skip_compose: bool | None = None,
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
        mapped={**mapped, "masker": _clone_masker(mapped["masker"])},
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
        if state.rows:
            can_skip = (
                skip_compose_enabled(skip_compose)
                and (state.tool_turns > 0 or skip_compose is True)
                and _try_deterministic_compose(state)
            )
            if not can_skip:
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
            default_wait_s=first_call_s() if default_wait_s is None else default_wait_s,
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
    """The first hop uses first_call_s() so a dead OpenVault does not hold the ask."""
    first = {"n": 0}

    def call(
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        timeout: float = STATEMENT_TIMEOUT_S,
    ) -> dict[str, Any]:
        if first["n"] == 0:
            first["n"] = 1
            wait = first_call_s()
            try:
                return ov_chat(
                    messages,
                    tools=tools,
                    timeout=wait,
                    deadline=time.monotonic() + wait,
                    default_wait_s=wait,
                )
            except TypeError:
                return ov_chat(messages, tools=tools, timeout=wait)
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
    try:
        names = [table for table in db.tables() if _is_granted(table, grantable)]
        ungranted = [table for table in db.tables() if not _is_granted(table, grantable)]
        tables: dict[str, dict[str, Any]] = {}
        for table in names:
            cols = db.columns(table)
            fks = db.foreign_keys(table)
            tables[table.lower()] = {
                "name": table,
                "columns": [{"name": name, "type": typ, "pk": pk} for name, typ, pk in cols],
                "fks": [{"column": c, "ref": r, "ref_column": rc} for c, r, rc in fks],
            }
        _attach_inferred_fks(tables)
        blocks: list[str] = []
        for info in tables.values():
            table = str(info["name"])
            lines = [table]
            for col in info["columns"]:
                mark = " primary key" if col.get("pk") else ""
                values = [
                    _mask_cell(masker, table, str(col["name"]), raw)
                    for raw in db.samples(table, str(col["name"]))
                ]
                shown = ", ".join(_cell(value) for value in values) or "-"
                lines.append(f"  {col['name']} {col['type']}{mark} samples: {shown}")
            for fk in info["fks"]:
                lines.append(f"  fk {fk['column']} -> {fk['ref']}({fk['ref_column']})")
            blocks.append("\n".join(lines))
    finally:
        db.close()
    onto = _ontology_text(space_id, list(tables), ontology_items)
    version = prompt_version()
    prefix = "\n\n".join(
        [
            system_prompt(),
            f"prompt_version: {version}",
            "<schema>\n" + _xml("\n\n".join(blocks)) + "\n</schema>",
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
        self.kept_answer = ""
        self.served_model = ""
        self.served_provider = ""
        self.tool_turns = 0
        self.executes = 0
        self.sql_failures = 0
        self.seen_calls: set[str] = set()
        self.seen_sql: set[str] = set()


def _tool_loop(state: _Loop, chat: Chat) -> float:
    cost = 0.0
    tools = _tool_defs()
    while state.tool_turns < MAX_TOOL_TURNS:
        reply = chat(state.messages, tools=tools, timeout=STATEMENT_TIMEOUT_S)
        cost += _cost(reply)
        _note_model(state, reply)
        calls = _tool_calls(reply)
        explore = [call for call in calls if call["name"] != "return_answer"]
        if not explore:
            break
        state.tool_turns += 1
        state.messages.append(_assistant_message(reply, explore))
        stop = False
        answered = 0
        for call in explore:
            key = call["name"] + "\n" + json.dumps(call["args"], sort_keys=True, default=str)
            if key in state.seen_calls:
                if not state.failed:
                    state.failed = "repeated_tool"
                stop = True
                break
            state.seen_calls.add(key)
            payload, is_error, done = _dispatch(state, call)
            state.messages.append(_tool_result(call, payload, is_error))
            answered += 1
            if done:
                stop = True
                break
        # Every tool_call id needs a tool message, or the next request is invalid.
        for call in explore[answered:]:
            skipped = json.dumps({"error": "skipped"})
            state.messages.append(_tool_result(call, skipped, True))
        if stop or state.rows is not None:
            break
    else:
        state.failed = state.failed or "tool_cap"
    return cost


def _dispatch(state: _Loop, call: dict[str, Any]) -> tuple[str, bool, bool]:
    name = call["name"]
    args = call["args"]
    if name == "list_tables":
        names = [info["name"] for info in state.mapped["tables"].values()]
        return json.dumps(sorted(names)), False, False
    if name == "describe_table":
        return _describe(state, str(args.get("table") or ""))
    if name == "run_sql":
        return _run_sql(state, str(args.get("sql") or ""))
    return json.dumps({"error": "unknown_tool", "name": name}), True, False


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
        "rows": _compose_rows_preview(masked),
        "row_count": len(rows),
        "truncated": False,
    }
    return json.dumps(payload, default=str), False, True


def _compose_rows_preview(masked: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if len(masked) <= COMPOSE_ROW_PREVIEW:
        return [dict(row) for row in masked]
    head = [dict(row) for row in masked[:COMPOSE_HEAD_ROWS]]
    tail = [dict(row) for row in masked[-COMPOSE_TAIL_ROWS:]]
    return head + tail


def _try_deterministic_compose(state: _Loop) -> bool:
    from decimal import Decimal

    from dms_executor.plain_figures import (
        _TABLE_SENTENCE,
        _number,
        narrative_from_rows,
        recover,
    )

    rows = state.rows or []
    if len(rows) != 1 or len(rows[0]) != 1:
        return False
    masked = state.rows_masked if state.rows_masked is not None else rows
    key, value = next(iter(rows[0].items()))
    cover = masked[0] if masked else rows[0]
    shown = cover.get(key, value) if isinstance(cover, Mapping) else value
    if isinstance(shown, str) and shown.startswith("DMSMASK_"):
        return False
    number = _number(value)
    if number is None:
        return False
    if Decimal("0") < abs(number) < Decimal("1"):
        return False
    summary = narrative_from_rows(rows, masked, question=state.question)
    if not summary or summary == _TABLE_SENTENCE:
        return False
    return recover(state)


def _compose(state: _Loop, chat: Chat) -> float:
    from dms_executor.plain_figures import (
        CHECK_UNAVAILABLE,
        build_summary_stats,
        settle,
    )

    masked = state.rows_masked if state.rows_masked is not None else []
    preview = _compose_rows_preview(masked)
    stats = build_summary_stats(masked)
    count_tag = (
        f"\n<row_count>{len(masked)}</row_count>\n"
        if len(masked) > len(preview)
        else "\n"
    )
    state.messages.append(
        {
            "role": "user",
            "content": (
                "<summary_stats>\n"
                + _xml(json.dumps(stats, default=str))
                + "\n</summary_stats>\n<rows>\n"
                + _xml(json.dumps(preview, default=str))
                + "\n</rows>"
                + count_tag
                + "<sql>\n"
                + _xml(state.sql or "")
                + "\n</sql>\n"
                "Call return_answer. Write a real 1-3 sentence answer in "
                "direct_answer from <summary_stats> and <rows> that answers "
                "the question directly (naming key entities/rows, counts, or "
                "min/max figures). Never write a placeholder such as 'Here are "
                "the query results'. Every measured number must appear in "
                "<rows> or <summary_stats> (or repeat a number from the "
                "question). List each measured figure in figures and cite it "
                "as {f1}, {f2} (or state exact digits from <rows> or "
                "<summary_stats>). Every row from the query is returned to the "
                "person in full; never say the result or harness capped or "
                "truncated the rows. "
                "If the person asked for a chart, or these rows are a small "
                "grouped table, set chart_hint to JSON "
                '{"type":"bar","x":"<column>","y":["<column>"]} using names '
                "from the rows; otherwise none. Copy DMSMASK tokens exactly."
            ),
        }
    )
    reply = chat(state.messages, tools=_answer_tool(), timeout=STATEMENT_TIMEOUT_S)
    _note_model(state, reply)
    ok, spent = settle(state, reply, chat)
    if ok or state.failed == CHECK_UNAVAILABLE:
        # A check that cannot run fails closed: settle dropped the answer.
        return _cost(reply) + spent
    first_fail = state.failed or "figure_not_in_rows"
    state.messages.append(
        {
            "role": "user",
            "content": (
                f"<check>\nThe previous answer failed ({first_fail}): it wrote "
                "a generic placeholder such as 'Here are the query results', "
                "used a number not in <rows> or <summary_stats>, stated a "
                "quantity not in figures, cited an empty placeholder, or left "
                "an unrestorable mask token. Call return_answer again with a "
                "real 1-3 sentence answer built only from <summary_stats> and "
                "<rows>, naming specific rows/entities and their figures. "
                "Never write 'Here are the query results'.\n</check>"
            ),
        }
    )
    try:
        repair = chat(state.messages, tools=_answer_tool(), timeout=STATEMENT_TIMEOUT_S)
    except Exception:  # noqa: BLE001 - keep first_fail so recover sees what failed
        state.failed = first_fail
        return _cost(reply) + spent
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
        state.failed = state.failed or first_fail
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
    if not _numbers_in_rows(text, state.rows or [], question=state.question):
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
    lookup = _lookup_name_reason(sql, state.mapped)
    if lookup:
        return lookup, []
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

    Catalog foreign keys and high-confidence key-name matches are measured
    the same way as stored links (verify, then the allowlist). Stored links
    are merged in, so a partial ontology cannot hide a catalog FK. A join
    with no declared or name-matched link still refuses. A check that cannot
    finish refuses.
    """
    if not space_id:
        return None
    if _sql_table_count(sql) < 2:
        return None
    from dms_executor.space_ontology import (
        Ontology,
        load_space_ontology,
        unverified_join_reason,
    )

    columns_of = _columns_of(mapped)
    try:
        onto = load_space_ontology(space_id)
    except Exception:  # noqa: BLE001 - an unread ontology proves no link
        return "unverified_join:check_unavailable"
    catalog = _ontology_from_schema(mapped)
    if onto is not None:
        catalog = _absorb_stored(catalog, onto)
    if catalog is None or not catalog.links:
        return unverified_join_reason(
            sql, catalog or onto or Ontology(), [], columns_of=columns_of
        )
    _ = warehouse, grantable
    return _measure_catalog_join(sql, catalog, mapped)


def _sql_table_count(sql: str) -> int:
    """How many distinct relations the statement reads. 2+ is a join."""
    from sqlglot import exp, parse_one

    try:
        tree = parse_one(sql)
    except Exception:  # noqa: BLE001 - unreadable SQL is a join check, fail closed
        return 2
    names: set[str] = set()
    for table in tree.find_all(exp.Table):
        parts = [part for part in (table.db, table.name) if part]
        if parts:
            names.add(".".join(parts).lower())
    return len(names)


_GENERIC_KEYS = frozenset({"id", "pk", "rowid", "key"})
_IRREGULAR = {"people": "person", "children": "child"}


def _bare(name: str) -> str:
    return name.split(".")[-1]


def _alnum(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _singular(bare: str) -> str:
    n = _alnum(bare)
    if n in _IRREGULAR:
        return _IRREGULAR[n]
    if len(n) > 3 and n.endswith("ies"):
        return n[:-3] + "y"
    if len(n) > 1 and n.endswith("s") and not n.endswith("ss"):
        return n[:-1]
    return n


def _table_stems(name: str) -> set[str]:
    bare = _bare(name)
    n = _alnum(bare)
    out = {n, _singular(bare)}
    if n in _IRREGULAR:
        out.add(_IRREGULAR[n])
    return {stem for stem in out if stem}


def _col_stem(col: str) -> str | None:
    n = _alnum(col)
    if n in _GENERIC_KEYS:
        return None
    for suf in ("ids", "id", "keys", "key", "code", "num", "nbr", "no"):
        if n.endswith(suf) and len(n) > len(suf):
            return n[: -len(suf)]
    return None


def _type_family(typ: str) -> str:
    s = (typ or "").lower()
    if not s:
        return ""
    if any(word in s for word in ("int", "dec", "num", "float", "double", "real", "serial")):
        return "num"
    if any(word in s for word in ("char", "text", "clob", "uuid", "string")):
        return "str"
    if any(word in s for word in ("date", "time")):
        return "time"
    return s


def _types_ok(left: str, right: str) -> bool:
    a, b = _type_family(left), _type_family(right)
    return not a or not b or a == b


def _col_by_name(info: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for col in info.get("columns") or []:
        if isinstance(col, Mapping) and str(col.get("name") or "").strip():
            out[str(col["name"])] = col
    return out


def _object_key(info: Mapping[str, Any]) -> list[str]:
    cols = [
        col
        for col in (info.get("columns") or [])
        if isinstance(col, Mapping) and str(col.get("name") or "").strip()
    ]
    pks = [str(col["name"]) for col in cols if col.get("pk")]
    if pks:
        return pks
    stem = _singular(_bare(str(info.get("name") or "")))
    hits = [str(col["name"]) for col in cols if _col_stem(str(col["name"])) == stem]
    if len(hits) == 1:
        return hits
    ids = [str(col["name"]) for col in cols if _alnum(str(col["name"])) == "id"]
    return ids if len(ids) == 1 else []


def _parent_column(parent: Mapping[str, Any], child_col: str) -> str | None:
    cols = _col_by_name(parent)
    lower = {name.lower(): name for name in cols}
    if child_col.lower() in lower:
        return lower[child_col.lower()]
    pks = [str(col["name"]) for col in cols.values() if col.get("pk")]
    if len(pks) == 1:
        return pks[0]
    if "id" in lower:
        return lower["id"]
    stem = _singular(_bare(str(parent.get("name") or "")))
    hits = [name for name in cols if _col_stem(name) == stem]
    return hits[0] if len(hits) == 1 else None


def _name_match_fks(tables: Mapping[str, Any]) -> list[tuple[str, str, str, str]]:
    """High-confidence key-name matches. Generic ``id`` never matches."""
    items = [
        info
        for info in tables.values()
        if isinstance(info, Mapping) and str(info.get("name") or "").strip()
    ]
    stem_to: dict[str, list[str]] = {}
    for info in items:
        name = str(info["name"])
        for stem in _table_stems(name):
            stem_to.setdefault(stem, []).append(name)
    unique = {stem: names[0] for stem, names in stem_to.items() if len(set(names)) == 1}
    by_name = {str(info["name"]).lower(): info for info in items}
    out: list[tuple[str, str, str, str]] = []
    for info in items:
        child = str(info["name"])
        for col in info.get("columns") or []:
            if not isinstance(col, Mapping):
                continue
            cname = str(col.get("name") or "").strip()
            key_stem = _col_stem(cname)
            if not key_stem:
                continue
            parent = unique.get(key_stem)
            if not parent or parent.lower() == child.lower():
                continue
            parent_info = by_name.get(parent.lower())
            if parent_info is None:
                continue
            ref = _parent_column(parent_info, cname)
            if not ref:
                continue
            pcol = _col_by_name(parent_info).get(ref) or {}
            if not _types_ok(str(col.get("type") or ""), str(pcol.get("type") or "")):
                continue
            out.append((child, cname, parent, ref))
    return out


def _attach_inferred_fks(tables: dict[str, dict[str, Any]]) -> None:
    for child, col, parent, ref_col in _name_match_fks(tables):
        info = tables.get(child.lower())
        if info is None:
            continue
        fks = info.setdefault("fks", [])
        if any(
            isinstance(item, Mapping)
            and str(item.get("column") or "") == col
            and str(item.get("ref") or "").lower().split(".")[-1]
            == parent.lower().split(".")[-1]
            for item in fks
        ):
            continue
        fks.append({"column": col, "ref": parent, "ref_column": ref_col})


def _lookup_text_column(info: Mapping[str, Any]) -> str | None:
    for col in info.get("columns") or []:
        if not isinstance(col, Mapping):
            continue
        name = str(col.get("name") or "").strip()
        if not name:
            continue
        n = _alnum(name)
        fam = _type_family(str(col.get("type") or ""))
        if fam and fam != "str":
            continue
        if n.endswith("name") or n in {"title", "label", "description"}:
            return name
    return None


def _lookup_name_reason(sql: str, mapped: Mapping[str, Any]) -> str | None:
    """When grouping by an id that has a sibling name table, require that join."""
    from sqlglot import exp, parse_one

    tables = mapped.get("tables")
    if not isinstance(tables, Mapping):
        return None
    try:
        tree = parse_one(sql)
    except Exception:  # noqa: BLE001 - unreadable SQL is refused elsewhere
        return None
    group = tree.args.get("group") if isinstance(tree, exp.Expression) else None
    if group is None:
        return None
    present: set[str] = set()
    for table in tree.find_all(exp.Table):
        parts = [part for part in (table.db, table.name) if part]
        present.add(".".join(parts).lower())
        present.add(str(table.name).lower())
    stem_to: dict[str, list[str]] = {}
    by_name = {
        str(info["name"]).lower(): info
        for info in tables.values()
        if isinstance(info, Mapping) and str(info.get("name") or "").strip()
    }
    for info in by_name.values():
        name = str(info["name"])
        for stem in _table_stems(name):
            stem_to.setdefault(stem, []).append(name)
    unique = {stem: names[0] for stem, names in stem_to.items() if len(set(names)) == 1}
    for node in group.expressions:
        col = node
        if isinstance(node, exp.Alias):
            col = node.this
        if not isinstance(col, exp.Column):
            continue
        key_stem = _col_stem(col.name)
        if not key_stem:
            continue
        parent = unique.get(key_stem)
        if not parent:
            continue
        if parent.lower() in present or _bare(parent).lower() in present:
            continue
        parent_info = by_name.get(parent.lower())
        if parent_info is None or _lookup_text_column(parent_info) is None:
            continue
        return f"lookup_name_missing: join {parent} for {col.name} names"
    return None


def _resolve_object(onto: Any, name: str) -> str | None:
    if name in onto.objects:
        return name
    low = name.lower()
    if low in onto.objects:
        return low
    bare = _bare(low)
    for obj_name in onto.objects:
        if obj_name.lower() == low or _bare(obj_name).lower() == bare:
            return obj_name
    return None


def _absorb_stored(catalog: Any, stored: Any) -> Any:
    """Copy stored objects and links onto the catalog under catalog names."""
    for name, obj in stored.objects.items():
        if _resolve_object(catalog, name) is not None:
            continue
        try:
            catalog.add_object(name, obj.relation, obj.key)
        except (KeyError, ValueError, TypeError):
            continue
    n = len(catalog.links)
    for link in stored.links.values():
        child = _resolve_object(catalog, link.from_object)
        parent = _resolve_object(catalog, link.to_object)
        if not child or not parent:
            continue
        n += 1
        try:
            catalog.add_link(
                f"stored_{n}",
                child,
                list(link.from_columns),
                parent,
                list(link.to_columns),
            )
        except (KeyError, ValueError):
            continue
    return catalog


def _ontology_from_schema(mapped: Mapping[str, Any]) -> Any:
    """Objects from PKs or name keys, links from declared and inferred FKs."""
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
        onto.add_object(name, name, _object_key(info))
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
    with Db(path, dialect) as db:
        try:
            violations = onto.verify(_SqliteDescribe(db.con))
        except Exception:  # noqa: BLE001 - an unfinished check proves no link
            return "unverified_join:check_unavailable"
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
        raw = cur.fetchall()
    except Exception as exc:
        if fired["hit"] or "interrupt" in type(exc).__name__.lower():
            return None, "statement_timeout"
        return None, f"{type(exc).__name__}: {str(exc)[:400]}"
    finally:
        timer.cancel()
        db.close()
    rows = [dict(zip(cols, row, strict=False)) for row in raw]
    return {"columns": cols, "rows": rows, "truncated": False}, None


# ---------------------------------------------------------------- tools
def _tool_defs() -> list[dict[str, Any]]:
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
        _tool(
            "describe_table",
            (
                "Describe one granted table: column names, types, primary keys "
                "and foreign keys. Use it before writing SQL when the schema "
                "block does not show the column you need. "
                "It does not return rows. A table that is not granted comes back as an error."
            ),
            {"table": {"type": "string", "description": "Granted table name."}},
            ["table"],
        ),
        _tool(
            "run_sql",
            (
                "Run one read-only SELECT on granted tables. "
                "Select only the columns the question asks for. "
                "Let the database do every count, sum, average and grouping. "
                "When grouping by an id, join the lookup table that holds that "
                "id's name (locations.name for location_id) so the answer can "
                "name the rows. "
                "The harness returns every row or the database error. "
                "It will not run a second statement, a write, or an ungranted table. "
                "Every row is returned in full; only runaway statements time out."
            ),
            {"sql": {"type": "string", "description": "One read-only SELECT."}},
            ["sql"],
        ),
    ]


def _answer_tool() -> list[dict[str, Any]]:
    return [
        _tool(
            "return_answer",
            (
                "Organise the final answer from the rows just returned. "
                "direct_answer states the result. explanation is one or two sentences. "
                "chart_hint is JSON {type, x, y} using result column names, or none. "
                "type is bar, line, area, stacked, scatter, or pie. x and y are "
                "column names from the rows. caveats names a data caveat or none; "
                "never say the harness capped or truncated the result, because all "
                "rows are returned. "
                "Every measured number must appear in the rows. A number already "
                "in the question may be repeated. Copy mask tokens exactly. "
                "Write a sentence that names the rows and the top figures; do not "
                "write 'Here are the query results'. Return every row. "
                "figures lists every measured quantity the answer states, "
                "as numbers from the rows. "
                "Write each one in the text as {f1} for the first figure, {f2} for the "
                "second; DMS checks each figure against the rows and writes grouped "
                "digits (110,277.31) in. Prefer a name column over an id for chart_hint.x. "
                "A quantity already in the rows may be written as digits. A quantity "
                "that is not in the rows stops the answer. "
                "Do not call this until run_sql has returned."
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
        if call["name"] != "return_answer":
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
        from dms_executor.plain_figures import (
            CHECK_UNAVAILABLE,
            NOT_IN_ROWS,
            PLACEHOLDER_ANSWER,
            recover,
            refusal_text,
        )

        checked = _joined_answer(state).strip()
        figure_fail = (
            state.failed in {NOT_IN_ROWS, CHECK_UNAVAILABLE, PLACEHOLDER_ANSWER}
            or not checked
        )
        if figure_fail and state.failed != "mask_token_leak" and recover(state):
            checked = _joined_answer(state).strip()
        if not checked or state.failed in {NOT_IN_ROWS, CHECK_UNAVAILABLE, "mask_token_leak"}:
            reason = state.failed or NOT_IN_ROWS
            text = refusal_text(reason)
            # PLAIN-ABSTAIN-ROWS-01 (#939): an abstain serves no rows. The
            # executed rows are unjudged figures, and E13 requires row_count 0.
            rows: list[dict[str, Any]] = []
            env = build_abstain(
                reason=reason,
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
                assumptions=[reason],
            )
            return _stamp(_restore(env, text=text, rows=rows, served=False), state)
        lead = " ".join(r.line() for r in state.reads)
        text = f"{lead}\n{_served_text(state).strip()}".strip()
        rows = _served_rows(state)
        hint = _unmask_granted(state.mapped["masker"], state.chart_src, state.unmask_columns)
        from dms_executor.chart_spec import grouped_chart

        chart = grouped_chart(rows, hint, result_id="", title="")
        env = build_answer_envelope(
            answer_id=mint_id("ans"),
            text=text,
            badge=PLAIN_BADGE,
            abstained=False,
            sql_used=state.sql,
            rows=rows,
            chart=chart,
            assumptions=[r.assumption() for r in state.reads],
            space_id=space_id,
            session_id=session_id,
            question=state.question,
            ask_mode="live",
            route="sql",
        )
        env = _stamp(
            _restore(
                env,
                text=text,
                rows=rows,
                served=True,
                sql_used=state.sql if UNMASK_ALL in state.unmask_columns else None,
            ),
            state,
        )
        if env.get("abstained") is True:
            env.pop("chart_hint", None)
            env.pop("chart_spec", None)
            return env
        if hint and hint.casefold() != "none":
            env["chart_hint"] = hint
        if chart:
            chart["result_id"] = env.get("answer_id") or chart.get("result_id")
            env["chart"] = chart
            env["chart_spec"] = {
                "type": chart.get("type") or chart.get("kind"),
                "x": chart.get("x"),
                "y": chart.get("y"),
                "series": chart.get("series"),
                "aggregations": chart.get("aggregations") or {},
                "sort": chart.get("sort"),
                "labels": chart.get("labels") or {},
                "title": chart.get("title"),
                "result_id": chart.get("result_id"),
                "kpis": chart.get("kpis") or [],
                "insights": chart.get("insights") or [],
            }
        return env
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
    env: dict[str, Any],
    *,
    text: str,
    rows: list[dict[str, Any]],
    served: bool,
    sql_used: str | None = None,
) -> dict[str, Any]:
    """Write the served text and rows after the envelope masker.

    ``text`` and ``rows`` already follow the caller's column grant. Cortex L2
    did not run, so the badge is not ``L2_VALIDATED``. An answer the builder
    withheld (E14, E4, ONTOLOGY-AUDIT or another of its demotes) stays withheld:
    its text, badge and empty rows are what the asker gets (dms#508).
    """
    if served and env.get("abstained") is True:
        env.pop("chart_hint", None)
        env.pop("chart_spec", None)
        return env
    env["text"] = text
    env["rows"] = [dict(row) for row in rows]
    if served:
        env["badge"] = PLAIN_BADGE
        env["abstained"] = False
        if sql_used:
            env["sql_used"] = sql_used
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
    try:
        from cortex_client.compute import recorded_model_calls

        env["model_calls"] = recorded_model_calls()
    except Exception:  # noqa: BLE001 - Studio still shows served_* without a count
        pass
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


def _numbers_in_rows(
    text: str, rows: Sequence[Mapping[str, Any]], question: str = ""
) -> bool:
    from dms_executor.plain_figures import numbers_backed

    return numbers_backed(text, rows, question=question)


def _learned_examples(question: str, *, space_id: str | None, asker: str | None) -> str:
    """Few-shot text from the learned SQL cache. Empty when that cache is off.

    This does not read verified-query seeds or an eval pack.
    """
    from dms_executor.learned_memory import examples_context

    return examples_context(question, space_id=space_id, asker=asker)


def _note_model(state: _Loop, reply: Mapping[str, Any]) -> None:
    provider = reply.get("served_provider")
    model = reply.get("served_model") or reply.get("model")
    if isinstance(provider, str) and provider.strip():
        state.served_provider = provider.strip()
    if isinstance(model, str) and model.strip():
        state.served_model = model.strip()
    try:
        from cortex_client.compute import note_model_call

        note_model_call()
    except Exception:  # noqa: BLE001 - attribution still stamps served_*
        return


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


def _clone_masker(base: Any) -> Any:
    from dms_core.pii import Masker

    fresh = Masker()
    fresh._seen = dict(getattr(base, "_seen", {}))
    fresh._n = dict(getattr(base, "_n", {}))
    fresh._raw_by_token = dict(getattr(base, "_raw_by_token", {}))
    base_cols = getattr(base, "token_columns", {})
    fresh.token_columns = {  # type: ignore[attr-defined]
        str(tok): set(cols)
        for tok, cols in (base_cols.items() if isinstance(base_cols, Mapping) else ())
    }
    return fresh


def _column_grant(names: Collection[str] | None) -> set[str]:
    if names is None:
        return {UNMASK_ALL}
    if not names:
        return set()
    return {str(name).strip().casefold() for name in names if str(name).strip()}


def _unmask_granted(masker: Any, text: str, allowed: set[str]) -> str:
    """Restore tokens whose every source column is in the caller's grant."""
    if not isinstance(text, str) or "DMSMASK_" not in text or not allowed:
        return text
    if UNMASK_ALL in allowed:
        return str(masker.unmask(text))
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
    masker = state.mapped["masker"]
    if UNMASK_ALL in allowed:
        return [
            {
                str(key): str(masker.unmask(value))
                if isinstance(value, str) and "DMSMASK_" in value
                else value
                for key, value in row.items()
            }
            for row in raw_rows
        ]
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
