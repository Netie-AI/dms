"""DMS_PLAIN_PATH. Default off.

On only when the raw value is the exact string ``1``. A typed bool is
honoured as given (True on, False off). ``true``, ``yes``, ``on``, ``1``
with spaces or a newline, and an int ``1`` are off.

The model writes the SQL and the answer. This module is the harness:

  a schema map of granted tables, column types, foreign keys and 3 samples,
  built once per database and cached
  that map, the ontology lines and masked sample rows sit in a static
  system prefix with Anthropic ``cache_control``
  few-shot examples come from the learned SQL cache only
  tools list_tables, describe_table, sample_rows, run_sql
  at most 6 tool turns, and a repeated call stops
  execute only a read-only SELECT on granted tables, with a statement
  timeout and a row limit
  a join that is not a verified link does not run (rule 16)
  one retry after a database error or an empty result; the same SQL stops
  ask back when the question needs a table that is not granted
  one composition call on the masked rows
  the served text and rows stay masked unless unmask_columns names the column
  every number in the answer has to appear in the rows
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
PROMPT_VERSION_FILE = "VERSION"
ROW_LIMIT = 200
STATEMENT_TIMEOUT_S = 30.0
MAX_TOOL_TURNS = 6
SAMPLE_VALUES = 3
SAMPLE_ROWS = 3
ONTOLOGY_CAP = 24
CELL_WIDTH = 60
ROLE = "sql"
PLAIN_BADGE = "AI_SQL_RAN"

_MISSING = object()
_LOCK = threading.Lock()
_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_BUILDS = {"n": 0}

Chat = Callable[..., dict[str, Any]]


def enabled(value: Any = _MISSING, *, env: Mapping[str, Any] | None = None) -> bool:
    """On only for the exact raw string ``1``. A bool is used as given."""
    if value is not _MISSING:
        if isinstance(value, bool):
            return value
        raw: Any = value
    else:
        bag = os.environ if env is None else env
        raw = bag.get(FLAG) if isinstance(bag, Mapping) else None
        if isinstance(raw, bool):
            return raw
    if not isinstance(raw, str):
        return False
    return raw == "1"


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
    """The ask envelope when the flag is on. ``None`` when it is off.

    Off does not open the database and does not call the model. On never
    returns ``None``: a failure is an envelope, so the rule lanes do not run.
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
    """Run the plain path. The return always carries ``envelope`` and ``provenance``."""
    started = time.perf_counter()
    caller = chat or ov_chat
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
        cost = _tool_loop(state, caller)
        if state.rows:
            cost += _compose(state, caller)
        elif state.ungranted:
            state.ask_back = True
        else:
            state.failed = state.failed or "no_sql"
    except Exception as exc:  # noqa: BLE001 - the model call failed; do not fall through to rules
        state.failed = type(exc).__name__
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
        body["tool_choice"] = {"type": "auto"}
    reply = post_chat(
        body,
        egress=Egress(
            role=ROLE,
            sends=frozenset({Sends.QUESTION, Sends.SCHEMA, Sends.SAMPLES, Sends.ROWS}),
        ),
        upstream_s=timeout,
    )
    if not isinstance(reply, dict):
        raise ValueError("model_reply_not_an_object")
    return reply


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
        blocks: list[str] = []
        samples: list[str] = []
        for table in names:
            cols = db.columns(table)
            fks = db.foreign_keys(table)
            info_cols = []
            lines = [f"{table}"]
            for name, typ, pk in cols:
                mark = " primary key" if pk else ""
                values = [_mask_cell(masker, table, name, raw) for raw in db.samples(table, name)]
                shown = ", ".join(_cell(value) for value in values) or "-"
                lines.append(f"  {name} {typ}{mark} samples: {shown}")
                info_cols.append({"name": name, "type": typ, "pk": pk})
            for col, ref, ref_col in fks:
                lines.append(f"  fk {col} -> {ref}({ref_col})")
            blocks.append("\n".join(lines))
            row_text, row_count = _sample_block(db, masker, table)
            if row_text:
                samples.append(row_text)
            tables[table.lower()] = {
                "name": table,
                "columns": info_cols,
                "fks": [{"column": c, "ref": r, "ref_column": rc} for c, r, rc in fks],
                "sample_count": row_count,
            }
    finally:
        if db.dialect == "sqlite":
            db.close()
    onto = _ontology_text(space_id, list(tables), ontology_items)
    version = prompt_version()
    prefix = "\n\n".join(
        [
            system_prompt(),
            f"prompt_version: {version}",
            "<schema>\n" + _xml("\n\n".join(blocks)) + "\n</schema>",
            "<ontology>\n" + _xml(onto) + "\n</ontology>",
            "<sample_rows>\n" + _xml("\n\n".join(samples)) + "\n</sample_rows>",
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


def _sample_block(db: Any, masker: Any, table: str) -> tuple[str, int]:
    try:
        cur = db.con.execute(f"select * from {db._ref(table)} limit {SAMPLE_ROWS}")
        rows = cur.fetchall()
        headers = [item[0] for item in (cur.description or [])]
    except Exception:
        return "", 0
    if not rows:
        return "", 0
    body = []
    for row in rows:
        masked = []
        for header, value in zip(headers, row, strict=False):
            masked.append(_cell(_mask_cell(masker, table, header, value)))
        body.append(" | ".join(masked))
    return table + "\n" + " | ".join(headers) + "\n" + "\n".join(body), len(rows)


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
        # Output column -> owning source columns (PLAIN-MASK-ALIAS-01, #917).
        self.owners: dict[str, frozenset[str]] = {}
        self.sql: str | None = None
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
        for call in explore:
            key = call["name"] + "\n" + json.dumps(call["args"], sort_keys=True, default=str)
            if key in state.seen_calls:
                state.failed = "repeated_tool"
                stop = True
                break
            state.seen_calls.add(key)
            payload, is_error, done = _dispatch(state, call)
            state.messages.append(_tool_result(call, payload, is_error))
            if done:
                stop = True
                break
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
    if name == "sample_rows":
        return _sample_tool(state, str(args.get("table") or ""))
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


def _sample_tool(state: _Loop, table: str) -> tuple[str, bool, bool]:
    info = _table_info(state, table)
    if info is None:
        missing = _known_ungranted(state, table)
        if missing:
            _note_ungranted(state, missing)
        return (
            json.dumps({"error": "ungranted" if missing else "not_granted", "table": table}),
            True,
            False,
        )
    rows = _read_samples(state, info["name"])
    return json.dumps({"table": info["name"], "rows": rows}, default=str), False, False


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
    lineage = _output_lineage(state, statement)
    masked = [_mask_row(state.mapped["masker"], row, lineage) for row in rows]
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
    state.owners = {key: _owners(key, lineage) for key in result["columns"]}
    state.failed = ""
    payload = {
        "columns": result["columns"],
        "rows": masked,
        "row_count": len(rows),
        "truncated": result["truncated"],
    }
    return json.dumps(payload, default=str), False, True


def _compose(state: _Loop, chat: Chat) -> float:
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
                "Call return_answer. Every number must appear in these rows. "
                "Copy DMSMASK tokens exactly."
            ),
        }
    )
    reply = chat(state.messages, tools=_answer_tool(), timeout=STATEMENT_TIMEOUT_S)
    _note_model(state, reply)
    _apply_answer(state, reply)
    if _answer_ok(state):
        return _cost(reply)
    state.messages.append(
        {
            "role": "user",
            "content": (
                "<check>\nThe previous answer used a number that is not in the rows, "
                "or left a mask token that could not be restored. "
                "Call return_answer again using only the rows above.\n</check>"
            ),
        }
    )
    repair = chat(state.messages, tools=_answer_tool(), timeout=STATEMENT_TIMEOUT_S)
    _note_model(state, repair)
    _apply_answer(state, repair)
    if not _answer_ok(state):
        state.answer = ""
        state.explanation = ""
        state.chart_hint = ""
        state.caveats = ""
        state.failed = state.failed or "figure_not_in_rows"
    return _cost(reply) + _cost(repair)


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
        columns_of=_columns_of(state.mapped),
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
    columns_of: Mapping[str, set[str]],
    warehouse: Path,
    grantable: set[str],
) -> str | None:
    """Rule 16. No Space id is the bench path and is not a Space join.

    A Space with no stored ontology has no verified link, so two tables refuse.
    A stored ontology is measured with ``check_sql_against_space``, which calls
    ``unverified_join_reason``. A check that cannot finish refuses.
    """
    if not space_id:
        return None
    from dms_executor.space_ontology import (
        Ontology,
        check_sql_against_space,
        load_space_ontology,
        unverified_join_reason,
    )

    try:
        onto = load_space_ontology(space_id)
    except Exception:  # noqa: BLE001 - an unread ontology proves no link
        return "unverified_join:check_unavailable"
    if onto is None:
        return unverified_join_reason(sql, Ontology(), [], columns_of=columns_of)
    return check_sql_against_space(sql, onto, warehouse, sorted(grantable))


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


def _read_samples(state: _Loop, table: str) -> list[dict[str, Any]]:
    result, err = _execute(
        state.mapped["path"],
        state.mapped["dialect"],
        f'select * from "{table}" limit {SAMPLE_ROWS}',
    )
    if err or result is None:
        return []
    return [_mask_row(state.mapped["masker"], row) for row in result["rows"]]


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
            "sample_rows",
            (
                "Return up to 3 rows from one granted table so you can see "
                "how values are stored. Personal values are mask tokens. "
                "Do not use the sample as the answer. A table that is not granted is an error."
            ),
            {"table": {"type": "string", "description": "Granted table name."}},
            ["table"],
        ),
        _tool(
            "run_sql",
            (
                "Run one read-only SELECT on granted tables. "
                "Select only the columns the question asks for. "
                "The harness returns the rows or the database error. "
                "It will not run a second statement, a write, or an ungranted table. "
                "The result is capped and timed out by the harness."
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
                "chart_hint is a chart kind or none. caveats names a limit or none. "
                "Every number must appear in the rows. Copy mask tokens exactly. "
                "Do not call this until run_sql has returned."
            ),
            {
                "direct_answer": {"type": "string"},
                "explanation": {"type": "string"},
                "chart_hint": {"type": "string"},
                "caveats": {"type": "string"},
            },
            ["direct_answer"],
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
    return {"name": name, "description": description, "input_schema": schema}


def _tool_calls(reply: Mapping[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    content = reply.get("content")
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, Mapping) or block.get("type") != "tool_use":
                continue
            name = str(block.get("name") or "")
            raw = block.get("input")
            args = raw if isinstance(raw, dict) else {}
            found.append(
                {"id": str(block.get("id") or f"toolu_{len(found)}"), "name": name, "args": args}
            )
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
                        "id": str(call.get("id") or f"toolu_{len(found)}"),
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
    content = reply.get("content")
    if isinstance(content, list):
        return {"role": "assistant", "content": content}
    blocks = [
        {
            "type": "tool_use",
            "id": call["id"],
            "name": call["name"],
            "input": call["args"],
        }
        for call in calls
    ]
    return {"role": "assistant", "content": blocks}


def _tool_result(call: dict[str, Any], payload: str, is_error: bool) -> dict[str, Any]:
    return {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": call["id"],
                "is_error": is_error,
                "content": payload,
            }
        ],
    }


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
    if state.rows:
        checked = _joined_answer(state).strip()
        if not checked or state.failed in {"figure_not_in_rows", "mask_token_leak"}:
            text = "I can't state a figure that is not in the query result."
            rows = _served_rows(state)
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
            )
            return _stamp(_restore(env, text=text, rows=rows, served=False), state)
        text = _served_text(state).strip()
        rows = _served_rows(state)
        env = build_answer_envelope(
            answer_id=mint_id("ans"),
            text=text,
            badge=PLAIN_BADGE,
            abstained=False,
            sql_used=state.sql,
            rows=rows,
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
        text=text,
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

    ``text`` and ``rows`` already follow the caller's column grant. A served
    answer keeps ``AI_SQL_RAN`` if the builder dropped it while the text held
    mask tokens. Cortex L2 did not run, so the badge is not ``L2_VALIDATED``.
    """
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


def _mask_cell(
    masker: Any,
    table: str,
    column: str,
    value: Any,
    lineage: _Lineage | None = None,
) -> Any:
    """Mask one cell. With ``lineage``, the model's alias does not decide.

    The cell is classified by its output name, then by each source column
    its lineage traces to. An output that cannot be traced, in a statement
    that reads a personal-data column, masks a text value. The token's
    owners are the source columns, so an alias never unlocks an unmask grant.
    """
    from dms_core.pii import classify_column

    if value is None:
        return None
    sources: frozenset[str] = frozenset()
    try:
        kind = classify_column(column, [value], table=table)
        if lineage is not None:
            sources = lineage.sources.get(str(column).casefold(), frozenset())
            for leaf in sorted(sources):
                if kind:
                    break
                src_table, _, src_col = leaf.rpartition(".")
                if not lineage.can_carry(src_col, value):
                    # A number from a text column (a count, a length) is not
                    # that column's value, so it is not its personal data.
                    continue
                kind = classify_column(src_col, [value], table=src_table or None)
            if not kind and not sources and lineage.reads_pii and isinstance(value, str):
                kind = "unknown"
    except Exception:
        kind = "unknown"
    if not kind:
        return value
    token = masker.token(kind, value)
    owners = getattr(masker, "token_columns", None)
    if isinstance(owners, dict):
        owned = _owners(str(column), lineage) if lineage is not None else {column.casefold()}
        owners.setdefault(token, set()).update(owned)
    return token


class _Lineage:
    """Where each output column of one executed statement comes from."""

    def __init__(
        self,
        sources: Mapping[str, frozenset[str]],
        reads_pii: bool,
        text_columns: Collection[str] = (),
    ) -> None:
        self.sources = dict(sources)
        self.reads_pii = reads_pii
        self.text_columns = frozenset(str(name).casefold() for name in text_columns)

    def can_carry(self, source: str, value: Any) -> bool:
        """Whether ``value`` could be a value of the source column.

        Text can carry any column (MIN(email) is an email). A non-text value
        cannot carry a column typed as text in every granted table that has
        it. A column of unknown type is assumed to carry.
        """
        if isinstance(value, str):
            return True
        return str(source).casefold() not in self.text_columns


#: An owner no unmask grant can name: an untraced output never unmasks.
_UNTRACED = "\x00untraced"


def _output_lineage(state: _Loop, sql: str) -> _Lineage:
    """Source columns per output, from ``sql_currency.served_column_sources``."""
    from dms_core.pii import classify_column

    from dms_executor.sql_currency import served_column_sources

    schema: dict[str, dict[str, str]] = {}
    declared: dict[str, set[str]] = {}
    tables = state.mapped.get("tables")
    if isinstance(tables, Mapping):
        for info in tables.values():
            if not isinstance(info, Mapping):
                continue
            cols = {
                str(col.get("name")): str(col.get("type") or "VARCHAR") or "VARCHAR"
                for col in info.get("columns") or []
                if isinstance(col, Mapping) and col.get("name")
            }
            if cols:
                schema[str(info.get("name"))] = cols
            for col in info.get("columns") or []:
                if isinstance(col, Mapping) and col.get("name"):
                    declared.setdefault(str(col["name"]).casefold(), set()).add(
                        str(col.get("type") or "").upper()
                    )
    try:
        sources = served_column_sources(sql, schema=schema or None)
    except Exception:  # noqa: BLE001 - untraced outputs fail closed below
        sources = {}
    reads_pii = True
    try:
        import sqlglot
        from sqlglot import exp

        tree = sqlglot.parse_one(sql, read=state.mapped.get("dialect") or None)
        named = any(
            classify_column(col.name, [], table=col.table or None)
            for col in tree.find_all(exp.Column)
            if col.name
        )
        # A star reads every column of its tables: any personal-data column counts.
        starred = tree.find(exp.Star) is not None and any(
            classify_column(name, [], table=table)
            for table, cols in schema.items()
            for name in cols
        )
        reads_pii = bool(named or starred)
    except Exception:  # noqa: BLE001 - an unread statement is treated as reading PII
        reads_pii = True
    from dms_executor.explain_repair import _text_type

    # A column whose type is unknown or not text in any table stays able to
    # carry a non-text value, so it is still masked (fail closed).
    text_columns = {
        name for name, types in declared.items() if types and all(map(_text_type, types))
    }
    return _Lineage(sources, reads_pii, text_columns)


def _owners(column: str, lineage: _Lineage | None) -> frozenset[str]:
    """The columns an unmask grant must name before this output is shown raw."""
    key = str(column).casefold()
    if lineage is None:
        return frozenset({key})
    sources = lineage.sources.get(key, frozenset())
    if not sources:
        return frozenset({key, _UNTRACED})
    return frozenset(leaf.rpartition(".")[2].casefold() for leaf in sources)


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
            owned = state.owners.get(key) or frozenset({str(key).casefold()})
            if allowed and owned <= allowed:
                one[key] = value
            else:
                one[key] = cover.get(key, value)
        served.append(one)
    return served


def _mask_row(
    masker: Any, row: Mapping[str, Any], lineage: _Lineage | None = None
) -> dict[str, Any]:
    return {
        str(key): _mask_cell(masker, "", str(key), value, lineage) for key, value in row.items()
    }


def _cell(value: Any) -> str:
    if value is None:
        return "null"
    text = str(value).replace("\n", " ")
    if text.startswith("DMSMASK_"):
        return text
    return text[:CELL_WIDTH]


def _xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
