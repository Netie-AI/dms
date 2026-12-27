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
  tools list_tables, describe_table, run_sql, peek_sql (a lookup that is
  never the answer)
  at most 6 tool turns, and a repeated call stops
  execute only a read-only SELECT on granted tables, with a statement
  timeout; every result row is returned in full and stored (no row cap,
  LIMIT is never injected). The model sees a labelled preview plus the
  exact row_count and schema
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
  DMS_SCHEMA_LINK=hybrid (default off) swaps the whole-schema block for a
  per-question selection in M-Schema form plus a <schema_left_out> block that
  names every table and column it did not send (schema_link.py)

Provenance of a plain-path envelope is ``ai``. No provider and no model id
are named here. No per-run dollar cap.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

from dms_core.model_pin import says_fallback
from dms_core.request_owner import sign_in_on

from dms_executor import (
    answer_check,
    answer_declared,
    onto_struct,
    parse_coverage,
    personal_output,
    row_state,
)
from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.lake_registry import serving_deadline_missed
from dms_executor.onto_struct import STRUCT_KINDS
from dms_executor.parse_coverage import Finding, lake_finding
from dms_executor.pay_totals import Withheld, is_withheld, pay_withheld
from dms_executor.period_end import counted_from, period_end, prompt_block, reads_clock
from dms_executor.plain_askback import join_help, suggest_question
from dms_executor.row_notices import Behind, Notice, unstored_currency

logger = logging.getLogger(__name__)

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
#: peek_sql runs per question, and the rows one peek shows the model.
MAX_PEEKS = 3
PEEK_ROWS = 50
SAMPLE_VALUES = 3
#: A text column with at most this many stored values shows all of them, not samples:
#: a filter written from three samples misses the spellings it was not shown.
LISTED_VALUES = 24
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


def model_call_s() -> float:
    """Per-leg model timeout. Matches ``STATEMENT_TIMEOUT_S`` unless ``first_call_s`` is higher."""
    return max(STATEMENT_TIMEOUT_S, first_call_s())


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
    _EARLIER.clear()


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
    return f"{text}-row-state" if row_state.enabled() else text


def system_prompt() -> str:
    path = prompt_dir() / ("system_row_state.md" if row_state.enabled() else "system.md")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise FileNotFoundError("plain system prompt is empty")
    return text


@says_fallback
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
        # No model configured is a deployment choice, not a failure of this ask.
        if result.get("miss") != "openvault_url_missing":
            _MISSED.set(True)
        return None
    env = result.get("envelope")
    return env if isinstance(env, dict) else None


#: The reading a person picked on this ask, and the statement checked for it.
_PICKED: ContextVar[tuple[str, str] | None] = ContextVar("plain_picked", default=None)
#: The card this reading came from named the cells its figure leaves out (dms#947).
_LEAVES_OUT: ContextVar[bool] = ContextVar("plain_leaves_out", default=False)


#: The other readings of the card a reading was picked from: (text, statement, second line).
_OTHERS: ContextVar[tuple[tuple[str, str, str], ...]] = ContextVar("plain_others", default=())


@contextmanager
def picked_reading(
    reading: str,
    sql: str,
    leaves_out: bool = False,
    others: Sequence[tuple[str, str, str]] = (),
) -> Iterator[None]:
    """Ask the question again as the picked reading, running its statement first.

    The question keeps its own words, so no check reads the reading's text as a
    new question. The statement goes through every run_sql check like any other.
    ``leaves_out``: the person was told which cells it leaves out and chose that.
    """
    token = _PICKED.set((reading, sql))
    told = _LEAVES_OUT.set(leaves_out)
    rest = _OTHERS.set(tuple(others))
    try:
        yield
    finally:
        _OTHERS.reset(rest)
        _LEAVES_OUT.reset(told)
        _PICKED.reset(token)


def picked() -> tuple[str, str] | None:
    return _PICKED.get()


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
    caller = _after_first(_once_more(_guarded_ov() if chat is None else chat), hopped)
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
    prefix = mapped["prefix"]
    link_meta: dict[str, Any] | None = None
    if schema_link_enabled():
        prefix, link_meta = _linked_prefix(
            question,
            mapped,
            grants=grants,
            space_id=space_id,
            ontology_items=ontology_items,
        )
    day = period_end(space_id)
    if day:
        mapped = {**mapped, "period_end": day}
        prefix = f"{prefix}\n\n{prompt_block(day)}"
    examples = _learned_examples(question, space_id=space_id, asker=asker or session_id)
    from dms_executor.plain_levers import user_content

    # DMS_PLAIN_VQ / DMS_PLAIN_VALUE_LINK. Both off: _user_block, unchanged.
    content = user_content(
        question,
        examples,
        warehouse=Path(warehouse),
        grants=grants,
        space_id=space_id,
        mapped=mapped,
    )
    content = _with_earlier(content, question, grants, session_id, space_id)
    chosen = _PICKED.get()
    if chosen:
        content = (
            f"{content}\n<picked_reading>\n{_xml(chosen[0])}\n</picked_reading>\n"
            "The person was asked which reading they meant and picked this one. "
            "Answer that reading and do not ask which reading again."
        )
    messages: list[dict[str, Any]] = [
        _system_message(prefix),
        {"role": "user", "content": content},
    ]
    state = _Loop(
        question=question,
        mapped={**mapped, "masker": _clone_masker(mapped["masker"])},
        grants=grants,
        messages=messages,
        space_id=space_id,
        unmask_columns=_column_grant(unmask_columns),
    )
    state.judge_chat = caller
    state.picked = chosen[0] if chosen else ""
    state.may_leave_out = bool(chosen) and _LEAVES_OUT.get()
    cost = 0.0
    try:
        from dms_executor.learned_memory import exact_action

        action, remembered = exact_action(
            question, space_id=space_id, asker=asker or session_id
        )
        if chosen:
            # The picked statement, never one remembered for the bare question.
            action, remembered = "run", chosen[1]
        remembered_rows = False
        if action == "run" and remembered:
            payload, is_error, _done = _run_sql(state, remembered)
            remembered_rows = bool(state.rows)
            if chosen:
                # Shown to the model as its own call: it words these rows, or
                # reads why the statement was refused and writes another.
                call = {"id": "picked", "name": "run_sql", "args": {"sql": remembered}}
                state.messages.append(_assistant_message({}, [call]))
                state.messages.append(_tool_result(call, payload, is_error))
                if is_error:
                    _note_refusal(state, payload)
        if chosen and remembered and not remembered_rows and not state.stopped_ungranted:
            # NO-DEAD-END-01 point 4: no other statement is ever served as the picked
            # choice, and the model is not asked again. No rows is an answer; a refusal
            # shows the other choices again.
            state.pick_outcome = "refused" if _is_refusal(payload) else "empty"
        elif not remembered_rows and not state.stopped_ungranted:
            # Stored SQL that did not return rows is not replayed. The model
            # writes a new statement. identical_sql still stops a repeat.
            state.failed = ""
            state.sql_failures = 0
            state.lookalike_told = state.shared_told = state.repeat_ok = False
            state.notice_told = False
            if not chosen:
                # The model has not seen what the remembered statement was refused for.
                state.unread = state.unread_told = None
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
        elif not state.about:
            if str(state.failed).startswith("projection:"):
                state.failed = "no_sql"
            else:
                state.failed = state.failed or "no_sql"
    except Exception as exc:  # noqa: BLE001 - miss falls through; a later hop stays an envelope
        if _is_model_miss(exc) and not hopped["ok"]:
            _note_plain_stage("find", "failed")
            return _fall_through(started, getattr(exc, "code", type(exc).__name__))
        state.failed = type(exc).__name__
        state.model_error = f"{type(exc).__name__} {getattr(exc, 'code', '')}".strip()
        state.pin_code = pin_code(exc)
        state.stop_code = _stop_code(exc)
        _note_plain_stage("find", "failed")
    else:
        _note_plain_stage("find", "done")
    cost += state.judge_cost
    env = say_model_pin(_envelope(state, space_id=space_id, session_id=session_id), state)
    _say_why(env, state)
    suggest_question(
        env, question=question, system=messages[0], chat=caller, text_of=_text_of
    )
    if ledger_append is not None and state.sql and state.rows:
        try:
            ledger_append({"sql": state.sql, "run_id": str(env.get("answer_id") or "")})
        except Exception:
            assumptions = env.get("assumptions")
            if isinstance(assumptions, list):
                assumptions.append("ledger_append_failed")
    result = _finish(env, started=started, cost=cost, state=state)
    if link_meta is not None:
        result["schema_link"] = link_meta
    return result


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
        _stored_links_key(space_id),
        _onto_struct_on(),
        sign_in_on(),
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
        "max_tokens": 4096,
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


#: The said-once sentence for a model that did not answer (NO-AI-MESSAGE-01).
MODEL_SILENT = (
    "The AI model did not answer, so no figure was worked out and none was made up. "
    "Ask again in a minute, and if it keeps happening, tell your administrator."
)
#: Said instead when OpenVault reports its vault sealed, for example after a restart.
VAULT_LOCKED = (
    "The vault is locked, so no AI model can be called and no figure was worked out. "
    "Ask your administrator to unlock it."
)
#: Reasons that are a model or a time failure. A Yes/No cannot settle any of them.
MODEL_FAILURES = frozenset(
    {
        "OvCallError",
        "OvBusy",
        "OvBudgetStop",
        "OvModelPin",
        "TenantBudgetDenied",
        "model_unreachable",
        "tenant_budget_denied",
        "serving_deadline_exceeded",
        "serving_deadline_reserve",
    }
)
#: Set when this ask's model call was missing and the ask fell through to other paths.
_MISSED: ContextVar[bool] = ContextVar("dms_plain_model_missed", default=False)


def pin_code(exc: BaseException) -> str:
    from dms_core.ov_chat import OvModelPin

    return exc.code if isinstance(exc, OvModelPin) else ""


def say_model_pin(env: dict[str, Any], state: Any) -> dict[str, Any]:
    """MODEL-PIN-01: a refusal by the pin is said on the answer."""
    from dms_core.ov_chat import MODEL_PIN_TEXT

    code = getattr(state, "pin_code", "")
    if not code or env.get("abstained") is not True:
        return env
    said = env.get("assumptions")
    if not isinstance(said, list):
        said = env["assumptions"] = []
    said.append(f"model_error: {code}")
    for key in ("text", "answer"):
        if key in env:
            env[key] = MODEL_PIN_TEXT[code]
    return env


def begin_model_miss() -> None:
    _MISSED.set(False)


def model_silent_answer(
    env: dict[str, Any], *, question: str, space_id: str | None, session_id: str | None
) -> dict[str, Any]:
    """Say the model did not answer, when it did not and no other path answered.

    A served answer, a card, a permission refusal and a pii or destructive-SQL
    refusal stand as they are: none of them needed the model to be true.
    """
    if not _MISSED.get() or env.get("abstained") is not True or env.get("rows"):
        return env
    if env.get("clarify") or env.get("permission_denied"):
        return env
    from dms_executor.reconfirm import direct_abstain_reason

    if direct_abstain_reason(env, question) is not None:
        return env
    out = _abstain_env(
        question, "OvCallError", space_id=space_id, session_id=session_id, ask_back=False
    )
    for key in ("model_calls", "served_attribution", "lane", "timings", "deadline_s"):
        if key in env:
            out[key] = env[key]
    return out


def _is_model_miss(exc: BaseException) -> bool:
    from dms_core.ov_chat import OvCallError

    if not isinstance(exc, OvCallError):
        return False
    return exc.timed_out or exc.code in _miss_codes()


def _stop_code(exc: BaseException) -> str:
    """The ``plain_reasons`` code of a model call that raised."""
    from dms_core.ov_chat import CODE_DEADLINE, OvBusy, OvCallError, busy_reason

    if isinstance(exc, OvBusy):
        return busy_reason(exc.retry_after_s)
    if isinstance(exc, OvCallError) and (exc.timed_out or exc.code == CODE_DEADLINE):
        return "model_timeout"
    return reason_code(type(exc).__name__)


def _once_more(inner: Chat) -> Chat:
    """Send a model call again, once, when the hop failed with a server error.

    An empty or 5xx reply is transient and costs the person their answer. A
    timeout is not retried: it has already used the time.
    """
    from dms_core.ov_chat import CODE_UNREADABLE, OvCallError

    def call(
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        timeout: float = STATEMENT_TIMEOUT_S,
    ) -> dict[str, Any]:
        try:
            return inner(messages, tools=tools, timeout=timeout)
        except OvCallError as exc:
            server = exc.status is not None and exc.status >= 500
            if exc.timed_out or not (server or exc.code == CODE_UNREADABLE):
                raise
            logger.info("plain_model_retry status=%s", exc.status)
            return inner(messages, tools=tools, timeout=timeout)

    return call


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
_INTERNAL_BRONZE_COLS = frozenset({"_src", "_ingest_id"})
_PROVENANCE_COLS = frozenset({"_src", "_ingest_id", "_source_file", "_lineage"})
_SHEET_TAIL_RE = re.compile(r"_(?:sheet|tab|data|page|table)\d*$", re.IGNORECASE)
#: Cheap skip for the sqlglot join/union walks. Not an intent rule: when the
#: keywords are present the AST still decides. A COUNT over one table must not
#: pay two parses on the 10-ask shim p50 path.
_LEFT_JOIN_RE = re.compile(r"\bleft\s+join\b", re.IGNORECASE)


def _grouped_info_from_con(
    db: Any, space_id: str | None
) -> tuple[set[str], dict[str, list[str]], dict[str, str]]:
    """Read grouped upload metadata from ``db.con`` without opening a second lease."""
    if db.dialect == "sqlite":
        return set(), {}, {}
    try:
        cols = {
            str(r[0])
            for r in db.con.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'bronze' AND table_name = '_ingest_registry'"
            ).fetchall()
        }
        if "group_table" not in cols:
            return set(), {}, {}
        if space_id:
            from dms_executor.demo_grants import canonical_space_id

            canon = canonical_space_id(space_id)
            rows = db.con.execute(
                "SELECT table_name, filename, group_table FROM bronze._ingest_registry "
                "WHERE space_id = ? AND group_table IS NOT NULL "
                "ORDER BY filename, table_name",
                [canon],
            ).fetchall()
        else:
            rows = db.con.execute(
                "SELECT table_name, filename, group_table FROM bronze._ingest_registry "
                "WHERE group_table IS NOT NULL ORDER BY filename, table_name"
            ).fetchall()
    except Exception:  # noqa: BLE001
        return set(), {}, {}
    members: set[str] = set()
    files_by_group: dict[str, list[str]] = {}
    member_to_group: dict[str, str] = {}
    for tname, fname, gname in rows:
        m_low = f"bronze.{str(tname).lower()}"
        g_low = f"bronze.{str(gname).lower()}"
        members.add(m_low)
        member_to_group[m_low] = g_low
        files_by_group.setdefault(g_low, []).append(str(fname or tname))
    return members, files_by_group, member_to_group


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
        all_tables = [
            table
            for table in db.tables()
            if not table.split(".")[-1].startswith("_")
        ]
        names = [table for table in all_tables if _is_granted(table, grantable, db.dialect)]
        # SPACE-ACCESS-02 (dms#268): the lake holds every Space's tables. With sign-in on,
        # the prompt, the refusal and the trace name none that this Space does not hold.
        ungranted = [
            table
            for table in all_tables
            if not sign_in_on() and not _is_granted(table, grantable, db.dialect)
        ]
        raw_members, group_files, member_to_group = _grouped_info_from_con(db, space_id)
        tables: dict[str, dict[str, Any]] = {}
        for table in names:
            cols = db.columns(table)
            fks = db.foreign_keys(table)
            tables[table.lower()] = {
                "name": table,
                "columns": [{"name": name, "type": typ, "pk": pk} for name, typ, pk in cols],
                "fks": [{"column": c, "ref": r, "ref_column": rc} for c, r, rc in fks],
            }
        active_members = {
            m for m in raw_members if m in tables and member_to_group.get(m, "") in tables
        }
        plausible_links = _build_draft_links(
            db,
            tables,
            space_id=space_id,
            active_members=active_members,
            member_to_group=member_to_group,
        )
        composite_links = _composite_links(db, tables, space_id=space_id)
        struct_block = _struct_block(
            db, masker, token_columns, space_id, list(tables), ontology_items
        )
        blocks: list[str] = []
        # The same tables, columns and masked samples, kept for DMS_SCHEMA_LINK.
        # Collected while the blocks are built, so the flag-off text is unchanged.
        link_tables: dict[str, Any] = {}
        for tkey, info in tables.items():
            if tkey in active_members:
                continue
            table = str(info["name"])
            lines = [table]
            g_files = group_files.get(tkey)
            note = ""
            if g_files:
                preview = (
                    f"{g_files[0]} .. {g_files[-1]} ({len(g_files)} files)"
                    if len(g_files) > 2
                    else ", ".join(g_files)
                )
                lines.append(f"  grouped_files: {preview}")
                note = f"grouped_files: {preview}"
            is_bronze = table.lower().startswith("bronze.")
            link_cols: list[Any] = []
            for col in info["columns"]:
                cname = str(col["name"])
                if is_bronze and cname in _INTERNAL_BRONZE_COLS:
                    continue
                mark = " primary key" if col.get("pk") else ""
                raws, label = _column_values(db, table, cname, str(col["type"]))
                values = [_mask_cell(masker, table, cname, raw) for raw in raws]
                shown = ", ".join(_cell(value) for value in values) or "-"
                lines.append(f"  {cname} {col['type']}{mark} {label}: {shown}")
                written = _written_note(db, table, cname, str(col["type"]), raws)
                if written:
                    lines.append(f"    {written}")
                link_cols.append(
                    (cname, str(col["type"]), bool(col.get("pk")), [_cell(v) for v in values])
                )
            link_tables[tkey] = (table, note, link_cols)
            for fk in info["fks"]:
                lines.append(f"  fk {fk['column']} -> {fk['ref']}({fk['ref_column']})")
            blocks.append("\n".join(lines))
    finally:
        db.close()
    onto = _ontology_text(
        space_id, list(tables), ontology_items, skip_kinds=STRUCT_KINDS if struct_block else ()
    )
    if struct_block:
        onto = (struct_block + "\n" + onto) if onto else struct_block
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
        "plausible_links": plausible_links,
        "composite_links": composite_links,
        "active_members": active_members,
        "link_tables": link_tables,
        "onto_text": onto,
    }


def schema_link_enabled() -> bool:
    """``DMS_SCHEMA_LINK=hybrid``. Off keeps the whole-schema prefix byte for byte."""
    from dms_executor.schema_link import enabled as _on

    return _on()


def link_selection(
    question: str,
    mapped: Mapping[str, Any],
    *,
    grants: set[str],
    space_id: str | None,
    ontology_items: Sequence[Mapping[str, Any]] | None,
) -> tuple[Any, dict[str, Any], dict[tuple[str, str], list[str]]]:
    """The hybrid selection over the granted map: selection, link tables, column notes."""
    from dms_executor import schema_link as sl
    from dms_executor.value_link import column_hits
    from dms_executor.value_link import enabled as value_link_enabled

    raw = mapped.get("link_tables") or {}
    tables: dict[str, Any] = {}
    for tkey, (name, note, cols) in raw.items():
        tables[tkey] = sl.Table(
            key=tkey,
            name=name,
            note=note,
            columns=tuple(
                sl.Column(cname, ctype, pk, tuple(v for v in shown if v))
                for cname, ctype, pk, shown in cols
            ),
        )
    rows: Sequence[Mapping[str, Any]]
    if ontology_items is not None:
        rows = ontology_items
    else:
        try:
            from dms_core.control_plane.onto_data import approved_items

            rows = approved_items(space_id)
        except Exception:
            rows = []
    onto_tables, onto_cols = sl.ontology_text_by_target(rows, tables)
    info = mapped.get("tables") or {}
    edges = sl.edges_from(
        tables,
        {key: (info.get(key) or {}).get("fks") or [] for key in tables},
        mapped.get("plausible_links") or (),
    )
    # The value profile reads every cleared column once per file: minutes on a
    # wide schema. The linker uses it only when DMS_VALUE_LINK already pays it.
    hits = (
        column_hits(
            question,
            warehouse=mapped.get("path"),
            grantable=grants,
            dialect=str(mapped.get("dialect") or ""),
        )
        if value_link_enabled()
        else set()
    )
    selection = sl.select(
        question,
        tables,
        edges,
        onto_tables=onto_tables,
        onto_cols=onto_cols,
        value_hits=hits,
    )
    return selection, tables, onto_cols


def _linked_prefix(
    question: str,
    mapped: Mapping[str, Any],
    *,
    grants: set[str],
    space_id: str | None,
    ontology_items: Sequence[Mapping[str, Any]] | None,
) -> tuple[str, dict[str, Any]]:
    """Per-question prefix: the selected schema in M-Schema form, and what was left out.

    A selector failure sends the whole-schema prefix and says so in the meta.
    """
    from dms_executor import schema_link as sl

    try:
        selection, tables, onto_cols = link_selection(
            question,
            mapped,
            grants=grants,
            space_id=space_id,
            ontology_items=ontology_items,
        )
    except Exception as exc:  # noqa: BLE001 - the whole schema is the safe prompt
        logger.warning("schema_link_failed %s", type(exc).__name__)
        return str(mapped["prefix"]), {"mode": sl.MODE, "failed": type(exc).__name__}
    schema = sl.render_mschema(selection, tables, onto_cols=onto_cols)
    left = sl.render_left_out(selection, tables)
    parts = [
        system_prompt(),
        f"prompt_version: {prompt_version()}",
        "<schema>\n" + _xml(schema) + "\n</schema>",
    ]
    if left:
        parts.append("<schema_left_out>\n" + _xml(left) + "\n</schema_left_out>")
    parts.extend(
        [
            "<ontology>\n" + _xml(str(mapped.get("onto_text") or "")) + "\n</ontology>",
            "<ungranted_tables>\n"
            + _xml("\n".join(mapped.get("ungranted") or []))
            + "\n</ungranted_tables>",
        ]
    )
    meta = selection.meta(tables)
    logger.info(
        "schema_link_picked tables=%s columns_sent=%s columns_total=%s left_tables=%s",
        ",".join(meta["tables"]),
        meta["columns_sent"],
        meta["columns_total"],
        len(meta["left_tables"]),
    )
    return "\n\n".join(parts), meta


def _written_note(db: Any, table: str, column: str, kind: str, seen: Sequence[str]) -> str:
    """How a text column that holds numbers writes them, for its schema line (dms#947)."""
    if not parse_coverage.enabled() or not any(
        t in kind.upper() for t in ("CHAR", "TEXT", "STRING")
    ):
        return ""
    return parse_coverage.written_note(
        lambda q: db.con.execute(q).fetchall(),
        db._ref(table),
        relation=table,
        column=column,
        seen=seen,
        dialect=db.dialect,
    )


def _column_values(db: Any, table: str, column: str, kind: str) -> tuple[list[str], str]:
    """(values, label) for one schema line: every value of a short text column, else samples.

    ``Db.samples`` cuts a value at 40 characters. A cut value would be filtered on as
    written, so a column holding one keeps the ``samples`` label.
    """
    if not any(t in kind.upper() for t in ("CHAR", "TEXT", "STRING", "ENUM")):
        return db.samples(table, column), "samples"
    found = db.samples(table, column, LISTED_VALUES + 1)
    if SAMPLE_VALUES < len(found) <= LISTED_VALUES and all(len(v) < 40 for v in found):
        return sorted(found), "all values"
    return found[:SAMPLE_VALUES], "samples"


def _onto_rows(
    space_id: str | None, items: Sequence[Mapping[str, Any]] | None
) -> Sequence[Mapping[str, Any]]:
    if items is not None:
        return items
    try:
        from dms_core.control_plane.onto_data import approved_items

        return approved_items(space_id)
    except Exception:
        return []


def _onto_struct_on() -> bool:
    return onto_struct.enabled()


def _struct_block(
    db: Any,
    masker: Any,
    token_columns: dict[str, set[str]],
    space_id: str | None,
    tables: Sequence[str],
    items: Sequence[Mapping[str, Any]] | None,
) -> str:
    """DMS_ONTO_STRUCT: structured ontology block. Empty when off."""
    if not onto_struct.enabled():
        return ""
    from dms_core.pii import classify_column

    def values(table: str, column: str) -> list[str]:
        try:
            ref = db._ref(table)
            got = db.con.execute(
                f'select cast("{column}" as text) v from {ref} where "{column}" is not null '
                f'group by 1 order by count(*) desc, 1 limit {onto_struct.VALUE_CAP}'
            ).fetchall()
            return [str(r[0]) for r in got]
        except Exception:
            return []

    def personal(table: str, column: str, sample: Sequence[str]) -> bool:
        try:
            return bool(classify_column(column, list(sample), table=table))
        except Exception:
            return True

    del masker, token_columns
    return onto_struct.render_onto_struct(
        _onto_rows(space_id, items), tables, values=values, is_personal=personal
    )


#: Kind order in the prompt: what changes the SQL most comes first, so a long
#: ontology loses object notes before it loses a formula or a join.
_ONTO_ORDER = {"measure": 0, "grain": 1, "link": 2, "object": 3, "pii": 5}


def _onto_line(kind: str, payload: Mapping[str, Any], at: Callable[[str], str]) -> str:
    """One approved item with the structure the model needs to use it."""

    def said(*keys: str) -> str:
        for key in keys:
            if text := " ".join(str(payload.get(key) or "").split()):
                return text
        return ""

    def listed(key: str) -> list[str]:
        raw = payload.get(key)
        return [str(v) for v in raw] if isinstance(raw, (list, tuple)) else []

    name = said("name")
    desc = said("description", "definition")[:240]
    if kind == "link":
        left = ",".join(f"{at(said('from_object'))}.{c}" for c in listed("from_columns"))
        right = ",".join(f"{at(said('to_object'))}.{c}" for c in listed("to_columns"))
        if left and right:
            many = "one-to-one" if payload.get("one_to_one") else "many-to-one"
            return f"link: {left} -> {right} ({many})" + (f"; {desc}" if desc else "")
    if kind == "grain" and name and said("object"):
        return f"{name}: another name for {at(said('object'))}"
    if kind == "pii" and said("table", "relation") and said("column"):
        return f"personal data: {at(said('table', 'relation'))}.{said('column')}"
    line = f"{name or kind}: {desc}" if desc else name or kind
    if kind == "measure":
        parts = [line]
        if formula := said("expression", "expr"):
            parts.append(f"formula {formula}")
        if table := said("grain", "table"):
            parts.append(f"on {at(table)}")
        if unit := said("unit"):
            parts.append(f"unit {unit}")
        if where := said("unit_column"):
            table, _, column = where.rpartition(".")
            parts.append(
                f"unit is stored per row in {at(table)}.{column}: "
                "group by it, never add across units"
            )
        if payload.get("additive") is False:
            parts.append("not additive: never SUM it")
        line = "; ".join(parts)
    elif kind == "object" and said("relation"):
        keys = ", ".join(listed("key"))
        line = f"{said('relation')}" + (f" (key {keys})" if keys else "") + f": {desc or name}"
    if synonyms := listed("synonyms"):
        line += f"; also called {', '.join(synonyms[:6])}"
    return line if name or desc else ""


def _ontology_text(
    space_id: str | None,
    tables: Sequence[str],
    items: Sequence[Mapping[str, Any]] | None,
    *,
    skip_kinds: Collection[str] = (),
) -> str:
    rows = [r for r in _onto_rows(space_id, items) if isinstance(r, Mapping)]
    granted = {table.lower() for table in tables}
    granted |= {table.split(".")[-1] for table in granted}
    relations: dict[str, str] = {}
    for item in rows:
        payload = item.get("payload")
        if item.get("kind") == "object" and isinstance(payload, Mapping):
            if payload.get("name") and payload.get("relation"):
                relations[str(payload["name"]).lower()] = str(payload["relation"])

    def at(label: str) -> str:
        return relations.get(label.lower(), label)

    lines: list[tuple[int, int, str]] = []
    for position, item in enumerate(rows):
        kind = str(item.get("kind") or "")
        if kind in skip_kinds:
            continue
        payload = item.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        named: list[str] = []
        for key in ("table", "tables", "grain", "relation", "object", "from_object", "to_object"):
            value = payload.get(key)
            values = value if isinstance(value, (list, tuple)) else str(value or "").split(",")
            named.extend(at(str(v).strip()).lower() for v in values if str(v).strip())
        # A link needs both of its ends; anything else needs one of its tables.
        need = all if kind == "link" else any
        if granted and named and not need(n in granted for n in named):
            continue
        if line := _onto_line(kind, payload, at):
            lines.append((_ONTO_ORDER.get(kind, 4), position, line))
    out: list[str] = []
    used = cut = 0
    for _, _, line in sorted(lines):
        if used + len(line) + 1 > onto_struct.budget():
            cut += 1
            continue
        out.append(line)
        used += len(line) + 1
    if cut:
        out.append(f"({cut} more approved items left out for length)")
    return "\n".join(out)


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
        self.result: dict[str, Any] | None = None
        self.sql: str | None = None
        self.reads: tuple[Any, ...] = ()
        self.ungranted: list[str] = []
        self.ask_back = False
        self.asked: dict[str, Any] | None = None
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
        self.peeks = 0
        self.looked_up: list[dict[str, Any]] = []
        self.lookalikes: list[Any] = []
        self.lookalike_told = False
        self.shared_names: list[Any] = []
        self.shared_told = False
        #: ROW-NOTICE-01: currencies added together, a last day cut at midnight
        self.notices: list[Notice] = []
        self.notice_told = False
        self.stored_codes: frozenset[str] = frozenset()
        self.repeat_ok = False
        self.sql_failures = 0
        # DMS_JUDGE_GATES: the check over question, SQL and rows (answer_check).
        self.judge_chat: Chat | None = None
        self.judged = False
        self.judge_refusals = 0
        self.judge_cost = 0.0
        self.seen_calls: set[str] = set()
        self.seen_sql: set[str] = set()
        self.join_basis: list[str] = []
        #: the last "these two tables have no link" refusal, while nothing has answered
        self.unlinked: str = ""
        #: PARSE-COVERAGE-02 (dms#947): why the last figure over cast text was refused, the
        #: statement, the first such finding, and the cells a served figure leaves out
        self.unread: Finding | None = None
        self.unread_sql = ""
        self.unread_told: Finding | None = None
        self.left_out: Finding | None = None
        self.undecided_told = False
        self.may_leave_out = False
        self._pending_basis: list[str] = []
        self.sql_nudge_asked = False
        self.about = False
        #: the reading a person picked, and why a question ended without an answer
        self.picked = ""
        self.reading_sql_told = False
        #: told once that fewer than two readings were left to offer
        self.readings_told = False
        #: "empty" or "refused" when the picked statement gave no rows
        self.pick_outcome = ""
        #: the card made before that one extra call, and whether the call was spent
        self.card_before: dict[str, Any] | None = None
        self.extra_spent = False
        self.last_gate = ""
        self.model_error = ""
        # What the model declared about its result (answer_declared).
        self.measures = ""
        self.sentence = ""
        #: what the last query marked as not answering would have measured
        self.not_held: str | None = None
        self.declared_no_sql: set[str] = set()
        #: MODEL-PIN-01: why the pin refused.
        self.pin_code = ""
        #: the plain reason of the exception that ended the ask, and of a repeated statement
        self.stop_code = ""
        self.repeated = ""
        self.spelled: tuple[str, str, str, list[dict[str, Any]], bool] | None = None
        self.fanout_asked = False
        if personal_output.enabled():
            # DMS_PII_BY_DATA: the prompt's sample tokens are never turned back into values.
            # ``withhold`` gives back the ones in an output this asker may see.
            getattr(mapped.get("masker"), "_raw_by_token", {}).clear()


def _nudge_run_sql(state: _Loop, reply: Mapping[str, Any]) -> None:
    """One hop: the model must write SQL from the schema, not ask the person."""
    content = None
    choices = reply.get("choices") if isinstance(reply, Mapping) else None
    if isinstance(choices, list) and choices:
        message = choices[0].get("message") if isinstance(choices[0], Mapping) else None
        if isinstance(message, Mapping):
            raw = message.get("content")
            if isinstance(raw, str) and raw.strip():
                content = raw
    state.messages.append({"role": "assistant", "content": content})
    state.messages.append(
        {
            "role": "user",
            "content": (
                "Call run_sql with one read-only SELECT from the schema block. "
                "If the question has more than one honest reading, or the granted data "
                "cannot answer it, call ask_person instead. Do not ask the person to "
                "name tables or columns."
            ),
        }
    )


def _note_refusal(state: _Loop, payload: str) -> None:
    """Keep what the last refused statement was told, for the envelope."""
    try:
        said = json.loads(payload).get("error") or "no rows"
    except (ValueError, AttributeError):
        said = payload
    state.last_gate = " ".join(str(said).split())[:200]


def _say_why(env: dict[str, Any], state: _Loop) -> None:
    """Name what was picked, and why a question ended without an answer."""
    said = env.get("assumptions")
    if not isinstance(said, list):
        said = []
        env["assumptions"] = said
    if state.picked:
        said.append(f"reading_picked: {state.picked}")
    if env.get("abstained") is not True or state.asked:
        return
    if state.last_gate:
        said.append(f"last_gate: {state.last_gate}")
    if state.model_error:
        said.append(f"model_error: {state.model_error}")
    if serving_deadline_missed():
        said.append("deadline: the ask ran out of time")


def _tool_loop(state: _Loop, chat: Chat) -> float:
    cost = 0.0
    tools = [*answer_declared.run_sql_tool(_tool_defs()), _about_tool(), _spellings_tool()]
    while state.tool_turns < MAX_TOOL_TURNS:
        before = state.card_before
        if before is not None and state.extra_spent:
            state.asked = state.asked or before
            break
        if before is not None:
            state.extra_spent = True
            # NO-DEAD-END-01 point 5: one call that may only improve the card. Failed, late,
            # or anything but a question back: the card already made is shown.
            left = _turn_left_s()
            wait = model_call_s() if left is None else max(1.0, min(model_call_s(), left - 2))
            try:
                reply = chat(state.messages, tools=tools, timeout=wait)
            except Exception:  # noqa: BLE001 - the card already made stands
                state.asked = before
                break
            calls = _tool_calls(reply)
            late = (_turn_left_s() or 1.0) <= 0
            if late or not any(call["name"] == "ask_person" for call in calls):
                state.asked = before
                break
        else:
            reply = chat(state.messages, tools=tools, timeout=model_call_s())
        cost += _cost(reply)
        _note_model(state, reply)
        calls = _tool_calls(reply)
        explore = [call for call in calls if call["name"] != "return_answer"]
        if not explore:
            if (
                not getattr(state, "sql_nudge_asked", False)
                and state.rows is None
                and not state.stopped_ungranted
            ):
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
                if not state.failed:
                    state.failed = "repeated_tool"
                stop = True
                break
            state.seen_calls.add(key)
            payload, is_error, done = _dispatch(state, call)
            if is_error and call["name"] in {"run_sql", "peek_sql"}:
                _note_refusal(state, payload)
            if state.repeat_ok:
                state.seen_calls.discard(key)
                state.repeat_ok = False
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
    answer_declared.close(state)
    return cost


#: The extra call for a card is never made with less of the turn left than this.
EXTRA_CALL_MIN_LEFT_S = 20.0


def _turn_left_s() -> float | None:
    """Seconds left on this turn, from the serving deadline or the ask clock. None: no clock."""
    from cortex_client.ask_clock import current_clock

    from dms_executor.lake_registry import serving_time_left_s

    lefts = [serving_time_left_s()]
    clock = current_clock()
    if clock is not None and clock.deadline is not None:
        lefts.append(clock.deadline - time.monotonic())
    known = [left for left in lefts if left is not None]
    return min(known) if known else None


def _time_for_one_more() -> bool:
    left = _turn_left_s()
    return left is None or left >= EXTRA_CALL_MIN_LEFT_S


def _dispatch(state: _Loop, call: dict[str, Any]) -> tuple[str, bool, bool]:
    name = call["name"]
    args = call["args"]
    if name == "list_tables":
        active_members = state.mapped.get("active_members") or set()
        names = [
            info["name"]
            for key, info in state.mapped["tables"].items()
            if key not in active_members
        ]
        if not names:
            names = [info["name"] for info in state.mapped["tables"].values()]
        return json.dumps(sorted(names)), False, False
    if name == "describe_table":
        return _describe(state, str(args.get("table") or ""))
    if name == "run_sql":
        declined = answer_declared.on_run_sql(state, args)
        if declined:
            return declined
        return _run_sql(state, str(args.get("sql") or ""))
    if name == "peek_sql":
        return _peek_sql(state, str(args.get("sql") or ""))
    if name == "ask_person":
        asked = _asked(state, args)
        if state.picked and asked["why"] == "several_readings":
            return (
                json.dumps({"error": "already_picked: answer the reading the person picked"}),
                True,
                False,
            )
        several = asked["why"] == "several_readings"
        if (
            several
            and asked["dropped"]
            and len(asked["readings"]) < 2
            and not state.readings_told
            and state.tool_turns < MAX_TOOL_TURNS
            and _time_for_one_more()
        ):
            # A reading fell away for its number: the model hears once which one. Its answer
            # may only improve this card, so the card stays ready (NO-DEAD-END-01 point 5).
            state.readings_told = state.repeat_ok = True
            state.card_before = asked
            body = {
                "error": "readings_fell_away",
                "readings": asked["dropped"],
                "next": "Offer two or more readings, each with its statement. A reading may "
                "name a number only when the question or its own statement holds it. Call "
                "ask_person again, or run_sql when only one reading is honest.",
            }
            state.last_gate = "readings_fell_away"
            return json.dumps(body), True, False
        refused = _check_readings(state, asked)
        before = state.card_before
        if before is not None:
            # The one extra call is spent: its card is shown only when it offers more.
            if len(asked["readings"]) <= len(before["readings"]):
                asked = before
            state.asked = asked
            return json.dumps({"asked": True}), False, True
        if refused and not state.reading_sql_told and state.tool_turns < MAX_TOOL_TURNS:
            state.reading_sql_told = state.repeat_ok = True
            body = {
                "error": "reading_sql_refused",
                "readings": refused,
                "next": "Fix each refused statement and call ask_person again.",
            }
            state.last_gate = f"reading_sql_refused: {refused[0]['error']}"[:200]
            return json.dumps(body), True, False
        if refused:
            state.last_gate = f"reading_sql_refused: {refused[0]['error']}"[:200]
        state.asked = asked
        return json.dumps({"asked": True}), False, True
    if name == "about_this_service":
        state.about = True
        return json.dumps({"ok": True}), False, True
    if name == "list_spellings":
        return _list_spellings(state, args)
    return json.dumps({"error": "unknown_tool", "name": name}), True, False


_UNSTATED = {
    "not_in_data": "The granted data does not hold what this question asks for.",
    "several_readings": "This question can be read more than one way. Which do you mean?",
}


#: A figure written out. "one" and "zero" stay: "one total" states no amount.
_FIGURE_WORDS = re.compile(
    r"\d+"
    r"|\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|(?:thir|four|fif|six|seven"
    r"|eigh|nine)teen|(?:twen|thir|for|fif|six|seven|eigh|nine)ty|hundreds?|thousands?|millions?"
    r"|billions?|trillions?|lakhs?|crores?|dozens?|half|juta|ribu|ratus|bilion|puluh|belas)\b"
    r"|[百千万亿兆]|[二两三四五六七八九十]+(?=[元个笔名家张])",
    re.IGNORECASE,
)


def _figures_said(text: str) -> set[str]:
    return {f.lower() for f in _FIGURE_WORDS.findall(text)}


#: A number as written: a currency sign before it, and a percent sign or a unit after it.
_AMOUNT = re.compile(r"(?<![A-Za-z0-9_.])([$€£¥]?)(\d+(?:[.,]\d+)*)(\s*%|[^\W\d_]+)?")
#: Chinese in a choice, picked as dms_core.deck_design picks the language of a deck.
_CJK = re.compile(r"[㐀-鿿]")


def _amount(digits: str) -> Decimal | None:
    """The value of a number as written. One with two dots (28.12.2026) has none."""
    try:
        return Decimal(digits.replace(",", ""))
    except ArithmeticError:
        return None


@dataclass(frozen=True)
class _Compared:
    """A number a statement compares the data with.

    ``share``: a factor of the data side (``scrap > 0.05 * pieces``), held only as a percent.
    ``limit``: the model chose it as a limit (above, below, between, an interval, the first N
    rows of an order), not as a value to match. ``unit``: an interval, so the word after
    the number in the choice is its unit.
    """

    value: Decimal
    share: bool = False
    limit: bool = False
    unit: bool = False


@dataclass
class _Holds:
    """What a statement vouches for: the numbers it compares the data with, and the whole
    text values (a code, a date) it compares the data with."""

    compared: list[_Compared] = field(default_factory=list)
    names: set[str] = field(default_factory=set)

    def add(self, other: _Holds) -> None:
        self.compared += other.compared
        self.names |= other.names


def _from_data(node: Any) -> bool:
    """The side of a comparison is a column, or worked out from columns or rows."""
    from sqlglot import exp

    return node is not None and node.find(exp.Column, exp.AggFunc) is not None


def _in_condition(node: Any) -> bool:
    """The comparison decides which rows count: WHERE, HAVING, ON, QUALIFY or a CASE condition."""
    from sqlglot import exp

    child, parent = node, node.parent
    while parent is not None:
        if isinstance(parent, (exp.Where, exp.Having, exp.Qualify)):
            return True
        if isinstance(parent, exp.Join):
            return child is parent.args.get("on")
        if isinstance(parent, exp.If):
            return child is parent.this
        if isinstance(parent, (exp.Select, exp.Subquery, exp.Union)):
            return False
        child, parent = parent, parent.parent
    return False


def _date_side(state: _Loop, side: Any) -> bool:
    """The data side is a date, a part of one, or a yes/no column: no limit was chosen there."""
    from sqlglot import exp

    parts = (exp.Extract, exp.Year, exp.Month, exp.Day, exp.Quarter, exp.Week, exp.DateTrunc)
    if side.find(*parts) is not None:
        return True
    kinds: dict[str, str] = {}
    for info in (state.mapped.get("tables") or {}).values():
        for col in info.get("columns") or []:
            kinds[str(col.get("name") or "").lower()] = str(col.get("type") or "").upper()
    for col in side.find_all(exp.Column):
        kind = kinds.get(col.name.lower(), "")
        if any(word in kind for word in ("DATE", "TIME", "BOOL")):
            return True
    return False


def _fixed(side: Any, holds: _Holds, *, limit: bool) -> None:
    """Read the fixed side of a comparison with the data."""
    from sqlglot import exp

    for text in side.find_all(exp.Literal):
        if text.is_string and not isinstance(text.parent, exp.Interval):
            holds.names.add(str(text.this).strip().lower())
    for interval in side.find_all(exp.Interval):
        value = _amount(str(interval.this.name if interval.this else ""))
        if value is not None:
            holds.compared.append(_Compared(value, limit=True, unit=True))
    node, sign = side, ""
    while isinstance(node, (exp.Paren, exp.Cast, exp.Neg)):
        if isinstance(node, exp.Neg):
            sign = "" if sign else "-"
        node = node.this
    if isinstance(node, exp.Literal) and not node.is_string:
        value = _amount(sign + str(node.this))
        if value is not None:
            holds.compared.append(_Compared(value, limit=limit))


def _shares(side: Any, holds: _Holds) -> None:
    """``0.05 * pieces`` on a side that is worked out from the data: 0.05 is a share."""
    from sqlglot import exp

    for product in side.find_all(exp.Mul):
        up, inside = product.parent, False
        while up is not None and up is not side.parent:
            # ROUND(0.05 * x, 2) and the like: a factor inside a function is not a share.
            inside = inside or (isinstance(up, exp.Func) and not isinstance(up, exp.AggFunc))
            up = up.parent
        if inside:
            continue
        pairs = ((product.this, product.expression), (product.expression, product.this))
        for factor, other in pairs:
            if isinstance(factor, exp.Literal) and not factor.is_string and _from_data(other):
                value = _amount(str(factor.this))
                if value is not None:
                    holds.compared.append(_Compared(value, share=True, limit=True))


def _statement_holds(state: _Loop, sql: str) -> _Holds:
    """What a reading's statement compares the data with (sqlglot). A statement that does
    not parse holds nothing."""
    from sqlglot import exp, parse_one

    holds = _Holds()
    if not sql:
        return holds
    try:
        mapped = getattr(state, "mapped", None) or {}
        tree = parse_one(sql, read=str(mapped.get("dialect") or "") or None)
    except Exception:  # noqa: BLE001 - an unreadable statement allows no number
        return holds
    if tree is None:
        return holds
    limits = (exp.GT, exp.GTE, exp.LT, exp.LTE)
    for node in tree.find_all(*limits, exp.EQ, exp.NEQ, exp.Between, exp.In):
        if not _in_condition(node):
            continue
        if isinstance(node, exp.Between):
            if _from_data(node.this):
                limit = not _date_side(state, node.this)
                for side in (node.args.get("low"), node.args.get("high")):
                    if side is not None and not _from_data(side):
                        _fixed(side, holds, limit=limit)
            continue
        if isinstance(node, exp.In):
            if _from_data(node.this):
                for side in node.expressions:
                    if not _from_data(side):
                        _fixed(side, holds, limit=False)
            continue
        left, right = node.this, node.expression
        for data, side in ((left, right), (right, left)):
            if _from_data(data) and not _from_data(side):
                chosen = isinstance(node, limits) and not _date_side(state, data)
                _fixed(side, holds, limit=chosen)
        if _from_data(left) and _from_data(right) and isinstance(node, limits):
            _shares(left, holds)
            _shares(right, holds)
    for select in tree.find_all(exp.Select):
        limit = select.args.get("limit")
        if limit is not None and select.args.get("order") is not None:
            count = limit.expression
            if isinstance(count, exp.Literal) and not count.is_string:
                value = _amount(str(count.this))
                if value is not None:
                    holds.compared.append(_Compared(value, limit=True))
    return holds


def _vouched(m: re.Match[str], holds: _Holds) -> _Compared | None:
    """The comparison that holds one number of a choice, if one does."""
    value = _amount(m.group(2))
    if value is None:
        return None
    percent = (m.group(3) or "").strip() == "%"
    for said in holds.compared:
        if (said.value == value and not said.share) or (percent and said.value == value / 100):
            return said
    return None


def _named_away(text: str, holds: _Holds) -> str:
    """The choice with every whole code or date its statement compares with taken out."""
    rest = text
    for name in sorted(holds.names, key=len, reverse=True):
        if name:
            pattern = rf"(?<![\w.-]){re.escape(name)}(?![\w-])"
            rest = re.sub(pattern, lambda m: " " * len(m.group(0)), rest, flags=re.I)
    return rest


def _held(text: str, given: set[str], holds: _Holds) -> bool:
    """Every figure in ``text`` is in the question, or compared with the data by the statement.

    A number that cannot be read is held only when the question holds its figures.
    """
    rest = _named_away(text, holds)
    for m in reversed(list(_AMOUNT.finditer(rest))):
        if _vouched(m, holds) is not None:
            rest = f"{rest[: m.start()]} {rest[m.end() :]}"
    return _figures_said(rest) <= given


#: The second line under a choice whose limit the model chose (NO-DEAD-END-01).
_CHOSE = {
    "en": ("The AI chose this limit: {}. Your data sets none.",
           "The AI chose these limits: {}. Your data sets none.", ", ", " and "),
    "zh": ("这个界限是 AI 选的：{}。你的数据没有设定界限。",
           "这些界限是 AI 选的：{}。你的数据没有设定界限。", "、", "、"),
    "ms": ("AI memilih had ini: {}. Data anda tidak menetapkan had.",
           "AI memilih had-had ini: {}. Data anda tidak menetapkan had.", ", ", " dan "),
}


def _language(text: str, declared: str) -> str:
    """zh when Chinese is a share of the choice (as dms_core.deck_design picks it), else the
    language the model declared for its question back, else en."""
    if len(_CJK.findall(text)) > len(text) * 0.15:
        return "zh"
    return declared if declared in _CHOSE else "en"


def _suggested(text: str, question: str, holds: _Holds, declared: str = "") -> str:
    """The limits the model chose for this choice, as the choice writes them."""
    asked: set[Decimal] = set()
    for m in _AMOUNT.finditer(question):
        value = _amount(m.group(2))
        if value is not None:
            asked |= {value, value / 100} if (m.group(3) or "").strip() == "%" else {value}
    said: list[str] = []
    for m in _AMOUNT.finditer(_named_away(text, holds)):
        found = _vouched(m, holds)
        if found is None or not found.limit or found.value == 0 or found.value in asked:
            continue
        unit = m.group(3) or ""
        if found.unit and not unit:
            # An interval: the word after the number is its unit (30 days, 30 hari).
            after = re.match(r"\s[^\W\d_]+", text[m.end() :])
            unit = after.group(0) if after else ""
        shown = f"{m.group(1)}{m.group(2)}{unit}"
        if shown not in said:
            said.append(shown)
    if not said:
        return ""
    one, many, comma, last = _CHOSE[_language(text, declared)]
    if len(said) == 1:
        return one.format(said[0])
    return many.format(comma.join(said[:-1]) + last + said[-1])


def _refused(state: _Loop, sql: str, seen: dict[str, tuple[str, bool]]) -> bool:
    """The statement is refused or not allowed by the run_sql checks. No rows is not a refusal."""
    if sql not in seen:
        seen[sql] = _dry_run(state, sql)
    payload, is_error = seen[sql]
    if not is_error:
        return False
    try:
        return "error" in json.loads(payload)
    except ValueError:
        return True


def _asked(state: _Loop, args: Mapping[str, Any]) -> dict[str, Any]:
    """The model's question back. No query ran, so it may state no figure (E9).

    A choice may name a number its own statement compares the data with (NO-DEAD-END-01).
    A limit the model chose gets a second line that says so. The message may name a number
    only the question or a shown choice holds; for "not in the data" only the question.
    """
    why = "not_in_data" if str(args.get("why")) == "not_in_data" else "several_readings"
    given = _figures_said(state.question)
    declared = str(args.get("language") or "").strip().lower()

    def said(text: Any) -> str:
        return " ".join(str(text or "").split())[:300]

    def clean(text: Any, holds: _Holds | None = None) -> str:
        line = said(text)
        return line if _held(line, given, holds or _Holds()) else ""

    readings = args.get("readings") if why == "several_readings" else None
    kept: list[tuple[str, str, _Holds]] = []
    dropped: list[dict[str, str]] = []
    checked: dict[str, tuple[str, bool]] = {}
    for item in readings if isinstance(readings, list) else []:
        given_as = item if isinstance(item, Mapping) else {"text": item}
        text = said(given_as.get("text"))
        sql = str(given_as.get("sql") or "").strip()
        if not text:
            continue
        if _figures_said(text) <= given:
            # No number of its own: nothing to vouch for, as on main.
            kept.append((text, sql, _Holds()))
            continue
        holds = _statement_holds(state, sql)
        if (holds.compared or holds.names) and _refused(state, sql, checked):
            holds = _Holds()
        if _held(text, given, holds):
            kept.append((text, sql, holds))
        else:
            dropped.append(
                {
                    "reading": text,
                    "error": "it states a number its own statement does not compare the data "
                    "with; no query has run, so it may state no result",
                }
            )
    kept = kept[:3]
    shown_holds = _Holds()
    for _text, _sql, holds in kept:
        shown_holds.add(holds)
    return {
        "why": why,
        "message": clean(args.get("message"), shown_holds) or _UNSTATED[why],
        "readings": [text for text, _sql, _holds in kept],
        "statements": [sql for _text, sql, _holds in kept],
        "uses": [_suggested(text, state.question, holds, declared) for text, _sql, holds in kept],
        "dropped": dropped,
        "checked": checked,
        "closest": clean(args.get("closest_question")) if why == "not_in_data" else "",
    }


def _check_readings(state: _Loop, asked: dict[str, Any]) -> list[dict[str, str]]:
    """Run each reading's statement through every run_sql check, answering nothing.

    A refused statement stays with its reading: a pick runs it again, is refused
    the same way, and the model is told why and writes another.
    """
    refused: list[dict[str, str]] = []
    if asked["why"] != "several_readings":
        return refused
    checked = asked.get("checked") or {}
    for at, sql in enumerate(asked["statements"]):
        if not sql:
            continue
        # A statement already checked for its numbers is not run a second time.
        payload, is_error = checked[sql] if sql in checked else _dry_run(state, sql)
        if is_error:
            _note_refusal(state, payload)
            refused.append({"reading": asked["readings"][at], "error": state.last_gate})
    return refused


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


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _quote_table(name: str) -> str:
    return ".".join(_quote_ident(part) for part in str(name).split(".") if part)


def _select_has_aggregate(select: Any) -> bool:
    from sqlglot import exp

    return select.find(exp.AggFunc) is not None


def _join_keys_unique_in_subquery(source: Any, keys: set[str]) -> bool:
    """True when a subquery/CTE is unique on ``keys`` (GROUP BY or DISTINCT)."""
    from sqlglot import exp

    from dms_executor.total_guard import one_row_select

    cur = source
    if isinstance(cur, exp.Alias):
        cur = cur.this
    while isinstance(cur, (exp.Paren, exp.Subquery)):
        cur = cur.this
    if isinstance(cur, exp.Select):
        if one_row_select(cur):
            return True
        group = cur.args.get("group")
        if group is not None:
            grouped = {
                str(item.name if hasattr(item, "name") else item).lower()
                for item in group.expressions
            }
            # GROUP BY G is unique on K only when K contains G (G is a superkey).
            return bool(keys) and keys >= {g for g in grouped if g}
        if cur.args.get("distinct"):
            distinct_cols = {
                str(item.alias_or_name or "").lower()
                for item in cur.expressions
                if not isinstance(item, exp.Star)
            }
            if any(isinstance(item, exp.Star) for item in cur.expressions):
                return False
            return bool(keys) and keys >= {c for c in distinct_cols if c}
    return False


def _dim_keys_unique_in_catalog(info: Mapping[str, Any] | None, keys: set[str]) -> bool:
    if not isinstance(info, Mapping) or not keys:
        return False
    pks = {
        str(col["name"]).lower()
        for col in (info.get("columns") or [])
        if isinstance(col, Mapping) and col.get("pk") and col.get("name")
    }
    return bool(pks) and keys >= pks


def _probe_key_duplicates(
    warehouse: Path, dialect: str, table: str, keys: Sequence[str]
) -> bool | None:
    """True when ``table`` has two rows for one key. None if the probe cannot run."""
    if not table or not keys:
        return None
    cols = ", ".join(_quote_ident(k) for k in keys)
    probe = (
        f"SELECT 1 AS n FROM {_quote_table(table)} "
        f"GROUP BY {cols} HAVING COUNT(*) > 1 LIMIT 1"
    )
    try:
        result, err = _execute(warehouse, dialect, probe)
    except Exception:  # noqa: BLE001
        return None
    if err or result is None:
        return None
    return bool(result.get("rows"))


def _unique_among_keys(warehouse: Path, dialect: str, table: str, keys: Sequence[str]) -> bool:
    """True when no two rows of ``table`` share a non-NULL key: a NULL key joins nothing."""
    cols = ", ".join(_quote_ident(k) for k in keys)
    held = " AND ".join(f"{_quote_ident(k)} IS NOT NULL" for k in keys)
    probe = (
        f"SELECT 1 AS n FROM {_quote_table(table)} WHERE {held} "
        f"GROUP BY {cols} HAVING COUNT(*) > 1 LIMIT 1"
    )
    try:
        result, err = _execute(warehouse, dialect, probe)
    except Exception:  # noqa: BLE001
        return False
    return not err and result is not None and not result.get("rows")


def join_fanout_reason(
    sql: str,
    warehouse: Path | None,
    dialect: str,
    tables: Mapping[str, Any] | None = None,
    measure: Callable[[Mapping[str, Any], frozenset[str]], bool] | None = None,
) -> str | None:
    """Why a total over a join can count one row twice, or None (``join_grain``).

    ``measure`` asks the database that holds the table, for one that is not in ``warehouse``.

    Live 2026-12-17 pharmacy q03 summed stock after joining a two-row-per-branch
    map: the 2x class.
    """
    from sqlglot import exp

    from dms_executor.demo_warehouse import SERVING_DIALECT
    from dms_executor.join_grain import Fanout, Grain
    from dms_executor.space_ontology import row_source_why
    from dms_executor.sql_parse import parse_one_cached
    from dms_executor.total_guard import one_row_select

    read_dialect = "sqlite" if str(dialect) == "sqlite" else SERVING_DIALECT
    try:
        tree = parse_one_cached(sql, read_dialect)
    except Exception:  # noqa: BLE001
        return None
    # UNNEST in a listing has no aggregate, so the grain check below never
    # ran: a joined listing served 6 for a true 3 (JOIN-HOLE-01 verifier).
    gen = row_source_why(tree)
    if gen:
        return f"unverified_join:{gen}"
    if warehouse is None or not Path(warehouse).is_file():
        return None
    totals = any(not isinstance(a, (exp.Min, exp.Max)) for a in tree.find_all(exp.AggFunc))
    if not totals or (len(list(tree.find_all(exp.Table))) < 2 and not tree.find(exp.Join)):
        return None
    catalog = tables if isinstance(tables, Mapping) else {}

    def _table(tbl: exp.Table) -> tuple[str, list[str], Callable[[frozenset[str]], bool]]:
        joined = ".".join(p for p in (tbl.db, tbl.name) if p).lower()
        bare = str(tbl.name or "").lower()
        base = joined if joined in catalog else next(
            (str(k) for k in catalog if k == bare or _bare(k) == bare), joined or bare
        )
        info = catalog.get(base)
        columns = [
            str(c.get("name") or "").lower()
            for c in (info.get("columns") or [] if isinstance(info, Mapping) else [])
            if isinstance(c, Mapping)
        ]

        def unique(keys: frozenset[str]) -> bool:
            if not keys:
                return False
            if _dim_keys_unique_in_catalog(info, set(keys)):
                return True
            if measure is not None and isinstance(info, Mapping) and info.get("in_place"):
                return measure(info, keys)
            return _unique_among_keys(Path(warehouse), dialect, base, sorted(keys))

        return base, columns, unique

    try:
        Grain(tree, _table, lambda sel: one_row_select(sel) is True).query(tree)
    except Fanout as fan:
        return (
            f"fanout_refused: {fan.table}.{fan.keys or '(no key)'} is not unique, so a total "
            "after this join counts rows more than once. Total first, then join: add up in a "
            "subquery grouped by the join key, then join that one-row-per-key result."
        )
    except Exception:  # noqa: BLE001 - a grain that cannot be worked out proves nothing
        return "fanout_refused: this join could not be checked for repeated rows. Total first."
    return None


def _run_sql(state: _Loop, sql: str, *, peek: bool = False) -> tuple[str, bool, bool]:
    statement = sql.strip()
    key = " ".join(statement.split()).casefold()
    if not statement:
        return json.dumps({"error": "empty_sql"}), True, False
    if key in state.seen_sql:
        # What the first run was refused for is the reason. That it was sent twice is not.
        state.repeated = state.failed
        state.failed = "identical_sql"
        return json.dumps({"error": "identical_sql"}), True, True
    state.seen_sql.add(key)
    by_data = personal_output.enabled()
    if by_data:
        probe = personal_output.refuse_probe(state, statement, peek=peek)
        if probe:
            return probe[0], True, probe[1]
    statement, why, cited = _clear(state, statement)
    if why and why.startswith("ungranted"):
        table = why.split(":", 1)[-1].strip() or (cited[0] if cited else "")
        actual_ungranted = _known_ungranted(state, table)
        if actual_ungranted or not state.mapped["tables"]:
            target_tbl = actual_ungranted or table
            _note_ungranted(state, target_tbl)
            state.stopped_ungranted = True
            return json.dumps({"error": "ungranted", "table": target_tbl}), True, True
        active_members = state.mapped.get("active_members") or set()
        visible = sorted(
            info["name"]
            for key, info in state.mapped["tables"].items()
            if key not in active_members
        ) or sorted(info["name"] for info in state.mapped["tables"].values())
        why = f"table_not_found: {table}; granted tables: {', '.join(visible)}"
    if not why:
        fanout = join_fanout_reason(
            statement,
            state.mapped.get("path"),
            str(state.mapped.get("dialect") or ""),
            tables=state.mapped.get("tables"),
        )
        if fanout:
            if not getattr(state, "fanout_asked", False):
                state.fanout_asked = True
                state.failed = fanout
                return json.dumps({"error": fanout}), True, False
            state.failed = fanout
            return json.dumps({"error": fanout}), True, True
    if not why and state.mapped.get("period_end"):
        if reads_clock(statement, str(state.mapped.get("dialect") or "")):
            why = f"use_the_space_date: write DATE '{state.mapped['period_end']}' for today"
    if why:
        if why.startswith("unverified_join:no_plausible_key:"):
            state.unlinked = why
        state.sql_failures += 1
        state.failed = why
        fix = join_help(why)
        if fix:
            # One more turn: the refusal is about the statement's shape.
            return json.dumps({"error": why, "how_to_fix": fix}), True, state.sql_failures > 2
        return json.dumps({"error": why}), True, state.sql_failures > 1
    refused = _unread_cells(
        state,
        peek=peek,
        find=lambda told: lake_finding(
            statement,
            Path(state.mapped["path"]),
            grantable=state.grants,
            dialect=state.mapped["dialect"],
            told=told,
        ),
        sql=statement,
        key=key,
    )
    if refused:
        return refused
    if not peek:
        from dms_executor.value_lookalikes import left_out

        state.lookalikes = left_out(
            statement,
            state.mapped["path"],
            grantable=state.grants,
            dialect=state.mapped["dialect"],
        )
        if state.lookalikes and not state.lookalike_told:
            # Told once, before the figure exists. The same SQL again is the
            # writer's decision, so it is not a repeat and not a failure.
            state.lookalike_told = True
            state.repeat_ok = True
            state.seen_sql.discard(key)
            state.failed = "value_lookalike"
            hint = " ".join(item.hint() for item in state.lookalikes)
            return json.dumps({"error": hint}), True, False
        from dms_executor.shared_names import split_names

        state.shared_names = split_names(
            statement,
            state.mapped["path"],
            grantable=state.grants,
            dialect=state.mapped["dialect"],
        )
        if state.shared_names and not state.shared_told:
            state.shared_told = True
            state.repeat_ok = True
            state.seen_sql.discard(key)
            state.failed = "shared_name"
            hint = " ".join(item.hint() for item in state.shared_names)
            return json.dumps({"error": hint}), True, False
        from dms_executor.row_notices import lake_notices

        told = _tell_once(
            state,
            key,
            lake_notices(
                statement,
                Path(state.mapped["path"]),
                grantable=state.grants,
                dialect=state.mapped["dialect"],
            ),
        )
        if told:
            return told, True, False
    try:
        # A peek's rows are never served, so nothing could ever fetch a stored copy.
        result, err = _execute(
            state.mapped["path"],
            state.mapped["dialect"],
            statement,
            # DMS_PII_BY_DATA stores the rows after the personal outputs are withheld.
            store=not peek and not by_data,
        )
    except Exception as exc:  # noqa: BLE001
        err = database_error(exc, statement, state.mapped["dialect"])
        result = None
    state.executes += 1
    if err or result is None:
        state.sql_failures += 1
        state.failed = personal_output.error_text(state, statement, err or "execute_failed")
        stop = state.sql_failures > 1
        return json.dumps({"error": state.failed}), True, stop
    rows = result["rows"]
    if not peek and _no_data_total(statement, state.mapped["dialect"], rows):
        # SUM over no rows is one row holding NULL. The filters were checked, so
        # there is nothing to retry: this is "no data", never a blank answer.
        state.sql = statement
        state.failed = "empty_result"
        empty = {"columns": result["columns"], "rows": [], "row_count": 0}
        return json.dumps(empty), True, True
    rows, masked, lineage = mask_result(state, statement, rows)
    if not rows:
        state.sql_failures += 1
        state.sql = statement
        stop = state.sql_failures > 1
        state.failed = "empty_result"
        # Leave rows unset so the model gets the one retry. The same SQL
        # already sits in seen_sql, so a repeat stops without a second execute.
        return (
            json.dumps(
                {
                    "columns": result["columns"],
                    "rows": [],
                    "row_count": 0,
                    "preview_rows": 0,
                    "truncated": False,
                }
            ),
            True,
            stop,
        )
    if by_data and not peek:
        nothing = personal_output.nothing_left(state)
        if nothing:
            return nothing, True, True
        from dms_executor.result_store import store_rows

        kept = store_rows(list(result["columns"]), rows, sql=statement)
        result = {**result, "result": kept.public()}
    elif UNMASK_ALL in state.unmask_columns and result.get("result") and rows != result["rows"]:
        # The result handle must not give back what the answer withheld.
        from dms_executor.result_store import store_rows

        again = store_rows(list(result["columns"]), rows, sql=statement)
        result = {**result, "result": again.public()}
    state.sql = statement
    state.rows = rows
    state.rows_masked = masked
    state.owners = {key: _owners(key, lineage) for key in result["columns"]}
    state.result = result.get("result")
    state.join_basis = list(state._pending_basis)
    state.unlinked = ""
    state.failed = ""
    preview_rows = _compose_rows_preview(masked)
    payload = {
        "columns": result["columns"],
        "dtypes": result.get("dtypes") or [],
        "rows": preview_rows,
        "row_count": len(rows),
        "preview_rows": len(preview_rows),
        "result_id": (result.get("result") or {}).get("id"),
        "truncated": False,
    }
    if not peek:
        refused = answer_check.apply(
            state, statement, result["columns"], preview_rows, len(rows)
        )
        if refused:
            return refused
    return json.dumps(payload, default=str), False, True


def _tell_once(state: _Loop, key: str, behind: Behind) -> str:
    """ROW-NOTICE-01: tell the writer what the rows hold, once. Empty: go on.

    The same SQL again is the writer's decision, and the notice goes beside the answer.
    """
    state.notices = list(behind.notices)
    state.stored_codes = behind.codes
    if not state.notices or state.notice_told:
        return ""
    state.notice_told = True
    state.repeat_ok = True
    state.seen_sql.discard(key)
    state.failed = state.notices[0].name
    return json.dumps({"error": " ".join(item.hint() for item in state.notices)})


def _unread_cells(
    state: _Loop,
    *,
    peek: bool,
    find: Callable[[Finding | None], Finding | None],
    sql: str,
    key: str,
) -> tuple[str, bool, bool] | None:
    """PARSE-COVERAGE-02 (dms#947): refuse a figure that leaves a filled cell out.

    The writer is told once which cells, and writes again. A second refusal ends the ask,
    and the person gets the count, the examples and the choices (``_unread_envelope``).
    """
    if not parse_coverage.enabled():
        return None
    state.left_out = None
    try:
        found = find(state.unread_told)
    except parse_coverage.Unchecked as exc:
        state.sql_failures += 1
        state.failed = parse_coverage.unchecked_reason(exc.output)
        return json.dumps({"error": state.failed}), True, state.sql_failures > 1
    if found is None:
        if not peek:
            state.unread = None
        return None
    if state.may_leave_out and found.can_leave_out:
        state.left_out = found
        return None
    if found.kind == "undecided":
        # Every cell was read. The writer hears once that M may be a size, and whatever it
        # then sends is served with a line that says how M was read.
        if not peek and not (found.as_size or state.undecided_told or state.picked):
            state.undecided_told = state.repeat_ok = True
            state.seen_sql.discard(key)
            state.failed = parse_coverage.REASON_NO_PARSEABLE_VALUE
            return json.dumps({"error": found.hint()}), True, False
        if not peek:
            state.unread, state.left_out = None, found
        return None
    state.failed = parse_coverage.REASON_NO_PARSEABLE_VALUE
    told = json.dumps({"error": found.hint()})
    if peek:
        return told, True, False
    again = state.unread_told is not None
    state.unread, state.unread_sql = found, sql
    state.unread_told = state.unread_told or found
    return told, True, again


def _no_data_total(sql: str, dialect: str | None, rows: Sequence[Mapping[str, Any]]) -> bool:
    """One row of NULLs from an ungrouped aggregate: nothing matched."""
    if len(rows) != 1 or not rows[0] or any(v is not None for v in rows[0].values()):
        return False
    import sqlglot
    from sqlglot import exp

    from dms_executor.demo_warehouse import SERVING_DIALECT

    try:
        root = sqlglot.parse_one(sql, read=dialect or SERVING_DIALECT)
    except Exception:  # noqa: BLE001 - a shape we cannot read keeps the ordinary path
        return False
    if not isinstance(root, exp.Select) or root.args.get("group"):
        return False
    return any(item.find(exp.AggFunc) for item in root.expressions)


def _dry_run(state: _Loop, sql: str) -> tuple[str, bool]:
    """``run_sql`` with every check, leaving the answer state as it was.

    A statement that reaches an ungranted table stays noted on the state.
    """
    failures = state.sql_failures
    payload, is_error, _done = _run_sql(state, sql, peek=True)
    if state.stopped_ungranted:
        return payload, is_error
    state.rows = state.rows_masked = state.result = state.sql = None
    state.reads = ()
    state.join_basis, state._pending_basis = [], []
    state.unlinked = ""
    state.failed = ""
    state.sql_failures = failures
    # A checked statement may still be sent to run_sql as the answer.
    state.seen_sql.discard(" ".join(sql.split()).casefold())
    return payload, is_error


def _peek_sql(state: _Loop, sql: str) -> tuple[str, bool, bool]:
    """Run a lookup through every ``run_sql`` check without making it the answer.

    ``run_sql`` ends the loop on its first rows, so a definition or a spelling
    read there was composed as the answer. A peek returns masked rows to the
    model and leaves the answer state as it was, so no figure can rest on it.
    """
    if state.peeks >= MAX_PEEKS:
        return json.dumps({"error": "peek_cap: call run_sql for the answer"}), True, False
    state.peeks += 1
    payload, is_error = _dry_run(state, sql)
    if state.stopped_ungranted:
        return payload, is_error, True
    if not is_error:
        body = json.loads(payload)
        body["rows"] = body["rows"][:PEEK_ROWS]
        body["preview_rows"] = len(body["rows"])
        body.pop("result_id", None)
        state.looked_up.append({"sql": sql.strip(), "row_count": body["row_count"]})
        payload = json.dumps(body)
    return payload, is_error, False


def _compose_rows_preview(masked: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if len(masked) <= COMPOSE_ROW_PREVIEW:
        return [dict(row) for row in masked]
    head = [dict(row) for row in masked[:COMPOSE_HEAD_ROWS]]
    tail = [dict(row) for row in masked[-COMPOSE_TAIL_ROWS:]]
    return head + tail


def _try_deterministic_compose(state: _Loop) -> bool:
    from decimal import Decimal

    from dms_executor.plain_figures import _number, recover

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
    if not answer_declared.scalar_sentence(state, number):
        # Nothing says in words what this figure is, so the model words it next.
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
    # A preview is display-only and says so: the stored result keeps every row.
    count_tag = (
        f"\n<row_count>{len(masked)}</row_count>\n"
        f"<rows> is a preview of {len(preview)} of the {len(masked)} stored "
        "rows, not a cut of the computation.\n"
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
    reply = chat(state.messages, tools=_answer_tool(), timeout=model_call_s())
    _note_model(state, reply)
    if answer_declared.on_answer(state, reply):
        return _cost(reply)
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
        repair = chat(state.messages, tools=_answer_tool(), timeout=model_call_s())
    except Exception:  # noqa: BLE001 - keep first_fail so recover sees what failed
        state.failed = first_fail
        return _cost(reply) + spent
    _note_model(state, repair)
    if answer_declared.on_answer(state, repair):
        return _cost(reply) + _cost(repair) + spent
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
def _clear(state: _Loop, sql: str) -> tuple[str, str | None, list[str]]:
    """Every check a statement passes before it runs: (statement to run, refusal, cited)."""
    statement, lj_bases = _normalize_left_join_sql(sql, state.mapped)
    why, cited = _check(state, statement)
    if why:
        return statement, why, cited
    from dms_executor.plain_guards import vet

    # The checks every other model-SQL door runs (plain_guards).
    vetted = vet(
        statement,
        state.mapped["path"],
        state.grants,
        state.mapped["dialect"],
        recheck=lambda sql: _check(state, sql)[0],
        # Only the confirmed-ontology lane sets this; its join gate proved them.
        once=state.mapped.get("once") or frozenset(),
    )
    state.reads = vetted.reads
    for b in lj_bases:
        if b not in state._pending_basis:
            state._pending_basis.append(b)
    return vetted.sql, vetted.refusal, cited


def clear_kept_sql(
    sql: str, *, warehouse: Path, grantable: set[str], dialect: str | None, space_id: str | None
) -> tuple[str, str | None]:
    """(statement to run, refusal) for SQL kept from an earlier run.

    The same ``_clear`` a freshly written statement passes, on the grants, links and data
    of now. Kept SQL is a file on disk: that it was checked once proves nothing today.
    """
    mapped = schema_map(
        warehouse, grantable, dialect=dialect, space_id=space_id, ontology_items=None
    )
    state = _Loop(
        question="",
        mapped=mapped,
        grants=grantable,
        messages=[],
        space_id=space_id,
        unmask_columns=set(),
    )
    statement, why, _cited = _clear(state, sql.strip())
    if not why:
        why = join_fanout_reason(
            statement, warehouse, str(mapped.get("dialect") or ""), tables=mapped.get("tables")
        )
    if not why and parse_coverage.enabled():
        # New rows may hold a cell the kept cast cannot read (dms#947).
        why = parse_coverage.no_parseable_value_reason(
            statement, warehouse, grantable=grantable, dialect=str(mapped.get("dialect") or "")
        )
    return statement, why


def _check(state: _Loop, sql: str) -> tuple[str | None, list[str]]:
    from dms_executor.ai_floor_direct import check_sql

    state._pending_basis = []
    why = check_sql(sql, state.mapped["dialect"], state.grants)
    cited: list[str] = []
    if why and why.startswith("ungranted"):
        cited = [why.split(":", 1)[-1].strip()]
        return why, cited
    if why:
        return why, cited
    join, bases = _evaluate_join_and_union(
        sql,
        space_id=state.space_id,
        mapped=state.mapped,
    )
    if join:
        return join, []
    state._pending_basis = bases
    lookup = _lookup_name_reason(sql, state.mapped)
    if lookup:
        return lookup, []
    return None, []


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
    bare = _SHEET_TAIL_RE.sub("", _bare(name))
    n = _alnum(bare)
    out = {n, _singular(bare)}
    if n in _IRREGULAR:
        out.add(_IRREGULAR[n])
    tokens = [t for t in re.split(r"[^A-Za-z0-9]+", bare) if t]
    if len(tokens) >= 2:
        last = tokens[-1]
        ln = _alnum(last)
        out.add(ln)
        out.add(_singular(last))
        if ln in _IRREGULAR:
            out.add(_IRREGULAR[ln])
    return {stem for stem in out if stem}


def _primary_table_stems(name: str) -> set[str]:
    bare = _SHEET_TAIL_RE.sub("", _bare(name))
    n = _alnum(bare)
    out = {n, _singular(bare)}
    if n in _IRREGULAR:
        out.add(_IRREGULAR[n])
    return {stem for stem in out if stem}


def _is_key_col_name(col: str) -> bool:
    n = _alnum(col)
    if n in _GENERIC_KEYS or n in {"sku", "code"}:
        return True
    return _col_stem(col) is not None


def _q_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _resolve_table_name(tables: Mapping[str, Any], raw: str) -> str | None:
    low = raw.strip().lower()
    if low in tables:
        return str(tables[low]["name"])
    bare = _bare(low)
    for key, info in tables.items():
        if key == bare or _bare(key) == bare:
            return str(info["name"])
    return None


#: (name, child, columns, parent, parent columns, per-column transform).
_Declared = tuple[str, str, list[str], str, list[str], list[str]]


def _declared_links(space_id: str) -> list[_Declared]:
    """Stored ontology links and approved ones.

    Raises when the stored ontology cannot be read and nothing is approved.
    """
    from dms_executor.link_propose import approved_links
    from dms_executor.space_ontology import load_space_ontology

    approved = approved_links(space_id)
    try:
        stored = load_space_ontology(space_id)
    except Exception:
        if not approved:
            raise
        stored = None
    found: list[_Declared] = [
        (name, k.from_object, list(k.from_columns), k.to_object, list(k.to_columns), [])
        for name, k in (stored.links.items() if stored is not None else ())
    ]
    seen = {(c, tuple(a), p, tuple(b)) for _n, c, a, p, b, _t in found}
    for lk in approved:
        row = (
            str(lk.get("name") or ""),
            str(lk.get("from_object") or ""),
            [str(c) for c in lk.get("from_columns") or []],
            str(lk.get("to_object") or ""),
            [str(c) for c in lk.get("to_columns") or []],
            [str(t or "") for t in lk.get("from_transforms") or []],
        )
        if any(row[5]) or (row[1], tuple(row[2]), row[3], tuple(row[4])) not in seen:
            found.append(row)
    return found


def _stored_links_key(space_id: str | None) -> str:
    """The Space's verified links as they are now, so a revoked link drops the cached map."""
    if not space_id:
        return ""
    try:
        return repr(sorted(_declared_links(space_id)))
    except Exception as exc:  # noqa: BLE001 - _build_draft_links reads it again and copes
        return type(exc).__name__


def _unique_now(db: Any, table: str, columns: Sequence[str]) -> bool:
    """True when ``columns`` name one row each in ``table`` as it is now. Doubt: False.

    A row with a NULL in the key matches no equality join, so it repeats nothing:
    a salesman code that most staff leave empty is still a key to the salesmen.
    """
    names = ['"' + str(c).replace('"', '""') + '"' for c in columns]
    quoted = ", ".join(names)
    filled = " AND ".join(f"{name} IS NOT NULL" for name in names)
    ref = db._ref(table)
    try:
        total = db.con.execute(f"SELECT COUNT(*) FROM {ref} WHERE {filled}").fetchone()[0]
        distinct = db.con.execute(
            f"SELECT COUNT(*) FROM (SELECT DISTINCT {quoted} FROM {ref} WHERE {filled}) AS k"
        ).fetchone()[0]
    except Exception:  # noqa: BLE001 - a key that cannot be measured is not used
        return False
    return int(total) == int(distinct)


#: A virtual column: the month of ``column``, written the way ``form`` says.
_MONTH = "@month"


def _month_of(node: Any) -> tuple[Any, str] | None:
    """(column, form) when ``node`` is the month of one column, else None.

    ``text`` is 'YYYY-MM'. ``date`` is the first day of the month. No other
    format or length is read as a month.
    """
    from sqlglot import exp

    def _plain(cur: Any, *also: type) -> Any:
        # A cast to DATE or to text keeps the month; no other cast is read through.
        plain: tuple[Any, ...] = (exp.Paren, *also)
        while isinstance(cur, plain) or (
            isinstance(cur, (exp.Cast, exp.TryCast))
            and cur.args["to"].is_type("date", *exp.DataType.TEXT_TYPES)
        ):
            cur = cur.this
        return cur

    node = _plain(node)
    form = "text"
    inner: Any = None
    if isinstance(node, exp.TimeToStr):
        inner, fmt = node.this, node.args.get("format")
        if isinstance(inner, exp.Literal):  # strftime(format, column)
            inner, fmt = fmt, inner
        if not isinstance(fmt, exp.Literal) or fmt.name != "%Y-%m":
            return None
    elif isinstance(node, exp.Substring):
        start, length = node.args.get("start"), node.args.get("length")
        if (
            not isinstance(start, exp.Literal)
            or not isinstance(length, exp.Literal)
            or (start.name, length.name) != ("1", "7")
        ):
            return None
        inner = node.this
    elif isinstance(node, exp.Left):
        length = node.expression
        if not isinstance(length, exp.Literal) or length.name != "7":
            return None
        inner = node.this
    elif isinstance(node, (exp.DateTrunc, exp.TimestampTrunc)):
        unit = node.args.get("unit")
        if unit is None or str(unit.name).upper() != "MONTH":
            return None
        inner, form = node.this, "date"
    else:
        return None
    inner = _plain(inner, exp.TsOrDsToTimestamp)
    return (inner, form) if isinstance(inner, exp.Column) else None


def _quoted(column: str) -> str:
    return '"' + str(column).replace('"', '""') + '"'


def _month_text(dialect: str, column: str) -> str | None:
    """SQL giving 'YYYY-MM' of ``column`` on this engine, or None when unknown."""
    from dms_executor.demo_warehouse import SERVING_DIALECT

    if dialect == "sqlite":
        return f"strftime('%Y-%m', {column})"
    if dialect == "postgres":
        return f"to_char({column}, 'YYYY-MM')"
    if dialect == SERVING_DIALECT:
        return f"strftime(CAST({column} AS DATE), '%Y-%m')"
    return None


def _month_key(
    db: Any,
    tables: dict[str, dict[str, Any]],
    child: str,
    ccols: Sequence[str],
    transforms: Sequence[str],
    parent: str,
    pcols: Sequence[str],
) -> tuple[list[tuple[str, str]], int, int] | None:
    """(column pairs, rows with a parent row, rows) for a link with month parts.

    None when it cannot be used: a transform we do not read, a child column that
    is no date, a parent month not written as a month, or a query that fails.
    """
    kinds = {
        t: {str(c["name"]).lower(): str(c["type"]).upper() for c in info["columns"]}
        for t, info in ((child, tables[child.lower()]), (parent, tables[parent.lower()]))
    }
    pairs: list[tuple[str, str]] = []
    on: list[str] = []
    cref, pref = db._ref(child), db._ref(parent)
    try:
        for ccol, how, pcol in zip(ccols, transforms, pcols, strict=True):
            c, p = f"c.{_quoted(ccol)}", f"p.{_quoted(pcol)}"
            if not how:
                pairs.append((ccol.lower(), pcol.lower()))
                on.append(f"{c} = {p}")
                continue
            ctype = kinds[child].get(ccol.lower(), "")
            ptype = kinds[parent].get(pcol.lower(), "")
            # A time zone would move rows across a month end.
            if how != "month" or not ctype.startswith(("DATE", "TIMESTAMP")) or "ZONE" in ctype:
                return None
            month = _month_text(db.dialect, c)
            if month is None:
                return None
            if ptype.startswith("DATE"):
                bad = db.con.execute(
                    f"SELECT COUNT(*) FROM {pref} AS p WHERE {p} IS NOT NULL "
                    f"AND CAST({p} AS VARCHAR) NOT LIKE '%-01'"
                ).fetchone()[0]
                form, other = "date", _month_text(db.dialect, p)
            else:
                shape = "[0-9]" * 4 + "-" + "[0-9]" * 2
                match = {
                    "sqlite": f"{p} GLOB '{shape}'",
                    "postgres": f"{p} ~ '^{shape}$'",
                }.get(db.dialect, f"regexp_full_match({p}, '{shape}')")
                bad = db.con.execute(
                    f"SELECT COUNT(*) FROM {pref} AS p WHERE {p} IS NOT NULL AND NOT ({match})"
                ).fetchone()[0]
                form, other = "text", p
            if int(bad):
                return None
            pairs.append((f"{_MONTH}:{form}:{ccol.lower()}", pcol.lower()))
            on.append(f"{month} = {other}")
        total = int(db.con.execute(f"SELECT COUNT(*) FROM {cref}").fetchone()[0])
        matched = int(
            db.con.execute(
                f"SELECT COUNT(*) FROM {cref} AS c WHERE EXISTS "
                f"(SELECT 1 FROM {pref} AS p WHERE {' AND '.join(on)})"
            ).fetchone()[0]
        )
    except Exception:  # noqa: BLE001 - a key that cannot be measured is not used
        return None
    return pairs, matched, total


def _key_words(child: str, parent: str, pairs: Iterable[tuple[str, str]]) -> str:
    said = []
    for a, b in pairs:
        left = f"month({child}.{a.split(':', 2)[2]})" if a.startswith(_MONTH) else f"{child}.{a}"
        said.append(f"{left} = {parent}.{b}")
    return " AND ".join(said)


def _composite_links(
    db: Any, tables: dict[str, dict[str, Any]], *, space_id: str | None
) -> list[dict[str, Any]]:
    """Declared links on several columns, or on the month of one.

    ``usable`` when the parent key is unique now and, for a month key, every child
    row has its parent row (a row without one would drop out of a total). A join
    is allowed on a usable key only when it equates every part of it. ``partial``
    names the parent columns that do not identify a row alone.
    """
    if not space_id or len(tables) < 2:
        return []
    try:
        declared = _declared_links(space_id)
    except Exception:  # noqa: BLE001 - no stored ontology, no composite key
        return []
    out: list[dict[str, Any]] = []
    for name, from_object, ccols, to_object, pcols, transforms in declared:
        child = _resolve_table_name(tables, from_object)
        parent = _resolve_table_name(tables, to_object)
        derived = any(transforms)
        if not child or not parent or len(ccols) != len(pcols) or (len(ccols) < 2 and not derived):
            continue
        partial = [c.lower() for c in pcols if not _unique_now(db, parent, [c])]
        entry: dict[str, Any] = {
            "child": child,
            "parent": parent,
            "partial": partial,
            "usable": False,
            "note": "",
        }
        unique = _unique_now(db, parent, pcols)
        if derived:
            kinds = [*transforms, *([""] * (len(ccols) - len(transforms)))]
            found = _month_key(db, tables, child, ccols, kinds, parent, pcols)
            if found is None:
                pairs: list[tuple[str, str]] = []
            else:
                pairs, matched, total = found
                covered = f"{matched} of {total} rows of {child} have a row in {parent}"
                entry["usable"] = unique and matched == total
                if unique and matched != total:
                    entry["note"] = f"The declared key is not used: only {covered}."
        else:
            pairs = [(a.lower(), b.lower()) for a, b in zip(ccols, pcols, strict=True)]
            entry["usable"] = unique
        if entry["usable"]:
            said = _key_words(child, parent, pairs)
            entry["columns"] = [a for a, _b in pairs]
            entry["ref_columns"] = [b for _a, b in pairs]
            entry["basis"] = f"stored_ontology({name}: {said}{'; ' + covered if derived else ''})"
        out.append(entry)
    return out


def _required_equalities(root: Any) -> Iterator[Any]:
    """The ``=`` nodes that must hold for ``root`` to hold: reached through AND only.

    One inside OR, NOT or CASE need not be true of a joined row, so it is no join key.
    """
    from sqlglot import exp

    stack = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, (exp.And, exp.Paren)):
            stack.extend(c for c in (node.args.get("expression"), node.this) if c is not None)
        elif isinstance(node, exp.EQ):
            yield node


def _build_draft_links(
    db: Any,
    tables: dict[str, dict[str, Any]],
    *,
    space_id: str | None,
    active_members: set[str],
    member_to_group: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Build plausible join links from declared FKs, ontology, names, uniqueness, and overlap."""
    from dms_core.pii import classify_column

    links: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str, str, str]] = set()

    def _add(
        child: str,
        ccol: str,
        parent: str,
        pcol: str,
        basis: str,
        *,
        show_in_schema: bool = True,
    ) -> None:
        key = (child.lower(), ccol.lower(), parent.lower(), pcol.lower())
        if key in seen_pairs:
            return
        # A table points at itself only where someone declared it (a credit note
        # naming its invoice). A name or value overlap inside one table is not a key.
        if child.lower() == parent.lower() and (
            ccol.lower() == pcol.lower() or not basis.startswith(("declared_fk", "stored_ontology"))
        ):
            return
        seen_pairs.add(key)
        links.append(
            {
                "child": child,
                "column": ccol,
                "parent": parent,
                "ref_column": pcol,
                "basis": basis,
            }
        )
        info = tables.get(child.lower())
        if show_in_schema and info is not None:
            fks = info.setdefault("fks", [])
            if not any(
                isinstance(item, Mapping)
                and str(item.get("column") or "").lower() == ccol.lower()
                and _bare(str(item.get("ref") or "")).lower() == _bare(parent).lower()
                for item in fks
            ):
                fks.append({"column": ccol, "ref": parent, "ref_column": pcol})

    # 1. Declared foreign keys
    for info in tables.values():
        child = str(info["name"])
        for fk in list(info.get("fks") or []):
            if not isinstance(fk, Mapping):
                continue
            parent = _resolve_table_name(tables, str(fk.get("ref") or ""))
            ccol = str(fk.get("column") or "").strip()
            pcol = str(fk.get("ref_column") or "").strip()
            if parent and ccol and pcol:
                _add(child, ccol, parent, pcol, f"declared_fk({child}.{ccol} -> {parent}.{pcol})")

    if len(tables) < 2:
        return links

    # 2. Stored Space ontology links, and the ones a steward approved
    if space_id:
        try:
            declared = _declared_links(space_id)
        except Exception:  # noqa: BLE001
            declared = []
        for lname, from_object, from_columns, to_object, to_columns, transforms in declared:
            if any(transforms):
                continue
            r_child = _resolve_table_name(tables, from_object)
            r_parent = _resolve_table_name(tables, to_object)
            if not r_child or not r_parent or len(from_columns) != 1 or len(to_columns) != 1:
                continue
            ccol, pcol = from_columns[0], to_columns[0]
            # A link the data no longer bears out would repeat rows. Measured each build.
            if not _unique_now(db, r_parent, [pcol]):
                continue
            _add(
                r_child,
                ccol,
                r_parent,
                pcol,
                f"stored_ontology({lname}: {r_child}.{ccol} -> {r_parent}.{pcol})",
            )

    # 3. Profile primary/grouped tables for uniqueness and value overlap
    primary_items = [
        info for k, info in tables.items() if k not in active_members
    ] or list(tables.values())

    stats: dict[str, dict[str, Any]] = {}
    for info in primary_items:
        tname = str(info["name"])
        tlow = tname.lower()
        ref = db._ref(tname)
        try:
            total_rows = int(db.con.execute(f"SELECT COUNT(*) FROM {ref}").fetchone()[0])
        except Exception:  # noqa: BLE001
            continue
        col_stats: dict[str, dict[str, Any]] = {}
        declared_pks = [str(c["name"]) for c in info["columns"] if c.get("pk")]
        for col in info["columns"]:
            cname = str(col.get("name") or "").strip()
            ctype = str(col.get("type") or "")
            if not cname or cname in _PROVENANCE_COLS or cname.startswith("_"):
                continue
            fam = _type_family(ctype)
            if fam not in {"num", "str", ""}:
                continue
            if any(w in ctype.lower() for w in ("float", "double", "real", "bool")):
                continue
            samples = db.samples(tname, cname)
            try:
                pii_kind = classify_column(cname, samples, table=tname)
            except Exception:  # noqa: BLE001
                pii_kind = None
            if pii_kind and not _is_key_col_name(cname):
                continue
            qc = _q_ident(cname)
            try:
                nulls, distinct = db.con.execute(
                    f"SELECT COUNT(*) - COUNT({qc}), COUNT(DISTINCT {qc}) FROM {ref}"
                ).fetchone()
            except Exception:  # noqa: BLE001
                continue
            unique = bool(col.get("pk")) or (
                total_rows > 0 and int(nulls) == 0 and int(distinct) == total_rows
            )
            col_stats[cname] = {
                "type": ctype,
                "fam": fam,
                "nulls": int(nulls),
                "distinct": int(distinct),
                "unique": unique,
            }
        if not declared_pks:
            p_stems = _primary_table_stems(tname)
            all_stems = _table_stems(tname)
            uniq_keys = [
                cname
                for cname, st in col_stats.items()
                if st["unique"] and _is_key_col_name(cname)
            ]
            if uniq_keys:
                uniq_keys.sort(
                    key=lambda c: (
                        0
                        if (_col_stem(c) in p_stems)
                        else (1 if (_col_stem(c) in all_stems) else 2),
                        0 if _col_stem(c) is not None else 1,
                    )
                )
                chosen_pk = uniq_keys[0]
                for col in info["columns"]:
                    if str(col.get("name") or "") == chosen_pk:
                        col["pk"] = True
                        break
        stats[tlow] = {"name": tname, "rows": total_rows, "cols": col_stats}

    stem_to: dict[str, list[str]] = {}
    for info in primary_items:
        tname = str(info["name"])
        for st in _table_stems(tname):
            stem_to.setdefault(st, []).append(tname)
    unique_stem_owner = {st: names[0] for st, names in stem_to.items() if len(set(names)) == 1}

    for c_info in primary_items:
        child = str(c_info["name"])
        clow = child.lower()
        cst_table = stats.get(clow)
        if cst_table is None:
            continue
        child_pks = [str(c["name"]) for c in c_info["columns"] if c.get("pk")]
        for ccol, cst in cst_table["cols"].items():
            c_distinct = cst["distinct"]
            c_stem = _col_stem(ccol)
            non_generic = _alnum(ccol) not in _GENERIC_KEYS and _is_key_col_name(ccol)
            candidates: list[tuple[tuple[int, int, float], str, str, str]] = []
            for p_info in primary_items:
                parent = str(p_info["name"])
                plow = parent.lower()
                if plow == clow:
                    continue
                pst_table = stats.get(plow)
                if pst_table is None:
                    continue
                parent_pks = [str(c["name"]) for c in p_info["columns"] if c.get("pk")]
                for pcol, pst in pst_table["cols"].items():
                    if not _types_ok(cst["type"], pst["type"]):
                        continue
                    if _alnum(ccol) in _GENERIC_KEYS and _alnum(pcol) in _GENERIC_KEYS:
                        continue
                    p_stem = _col_stem(pcol)
                    same_key = non_generic and (
                        ccol.lower() == pcol.lower()
                        or (c_stem is not None and c_stem == p_stem)
                    )
                    stem_hit = bool(
                        c_stem
                        and unique_stem_owner.get(c_stem, "").lower() == plow
                        and (
                            pcol in parent_pks
                            or _alnum(pcol) == "id"
                            or pcol.lower() == ccol.lower()
                            or _col_stem(pcol) == c_stem
                        )
                    )
                    named = same_key or stem_hit
                    p_unique = bool(pst["unique"] or pcol in parent_pks)
                    if named and child_pks == [ccol] and not p_unique:
                        continue
                    if not named:
                        if c_stem is None or not p_unique or child_pks == [ccol]:
                            continue
                        if pcol not in parent_pks and len(parent_pks) == 1:
                            continue
                        p_rows = pst_table["rows"]
                        if c_distinct < 2 or p_rows < 2 or c_distinct > p_rows:
                            continue
                        if cst["fam"] == "num" and c_distinct < 0.2 * p_rows:
                            continue

                    if cst_table["rows"] == 0 or pst_table["rows"] == 0:
                        if named and (p_unique or stem_hit):
                            basis = (
                                f"inferred_key(name+schema_key): {child}.{ccol} -> {parent}.{pcol}"
                            )
                            candidates.append(((1, 1 if p_unique else 0, 1.0), parent, pcol, basis))
                        continue

                    if c_distinct < 1:
                        continue
                    ref_c = db._ref(child)
                    ref_p = db._ref(parent)
                    qc, qp = _q_ident(ccol), _q_ident(pcol)
                    try:
                        matched = int(
                            db.con.execute(
                                f"SELECT COUNT(*) FROM (SELECT DISTINCT {qc} AS v "
                                f"FROM {ref_c} WHERE {qc} IS NOT NULL) c "
                                f"WHERE c.v IN (SELECT {qp} FROM {ref_p} WHERE {qp} IS NOT NULL)"
                            ).fetchone()[0]
                        )
                    except Exception:  # noqa: BLE001
                        continue
                    if matched <= 0:
                        continue
                    ratio = matched / max(c_distinct, 1)
                    if not named and ratio < 0.8:
                        continue
                    if named and p_unique:
                        kind = "inclusion" if matched == c_distinct else "overlap"
                        basis = (
                            f"inferred_key(name+unique+{kind} {matched}/{c_distinct}): "
                            f"{child}.{ccol} -> {parent}.{pcol}"
                        )
                    elif named:
                        basis = (
                            f"inferred_key(shared_key+overlap {matched}/{c_distinct}): "
                            f"{child}.{ccol} = {parent}.{pcol}"
                        )
                    else:
                        basis = (
                            f"inferred_key(uniqueness+inclusion {matched}/{c_distinct}): "
                            f"{child}.{ccol} -> {parent}.{pcol}"
                        )
                    cov = round(c_distinct / max(pst_table["rows"], 1), 4)
                    score = (1 if named else 0, 1 if p_unique else 0, cov)
                    candidates.append((score, parent, pcol, basis))

            if not candidates:
                continue
            has_named = any(sc[0] == 1 for sc, _, _, _ in candidates)
            kept = [item for item in candidates if (not has_named or item[0][0] == 1)]
            # Keep every named+unique target; for pure inclusion keep the top score.
            best = max(sc for sc, _, _, _ in kept)
            for sc, parent, pcol, basis in kept:
                if (sc[0] == 1 and sc[1] == 1) or sc == best:
                    _add(child, ccol, parent, pcol, basis)

    # 4. Propagate logical group table links onto partition member tables
    if active_members:
        by_child: dict[str, list[dict[str, Any]]] = {}
        by_parent: dict[str, list[dict[str, Any]]] = {}
        for lk in list(links):
            by_child.setdefault(lk["child"].lower(), []).append(lk)
            by_parent.setdefault(lk["parent"].lower(), []).append(lk)
        for mlow in sorted(active_members):
            glow = member_to_group.get(mlow, "")
            minfo = tables.get(mlow)
            if not glow or minfo is None:
                continue
            mname = str(minfo["name"])
            mcols = {str(c["name"]).lower(): str(c["name"]) for c in minfo["columns"]}
            for lk in by_child.get(glow, ()):
                mc = mcols.get(lk["column"].lower())
                if mc:
                    p_ref = f"{lk['parent']}.{lk['ref_column']}"
                    _add(
                        mname,
                        mc,
                        lk["parent"],
                        lk["ref_column"],
                        f"partition_group({glow}): {mname}.{mc} -> {p_ref}",
                    )
            for lk in by_parent.get(glow, ()):
                mp = mcols.get(lk["ref_column"].lower())
                if mp:
                    _add(
                        lk["child"],
                        lk["column"],
                        mname,
                        mp,
                        f"partition_group({glow}): {lk['child']}.{lk['column']} -> {mname}.{mp}",
                        show_in_schema=False,
                    )
    return links


def _unwrap_col_expr(node: Any) -> Any:
    from sqlglot import exp

    cur = node
    while isinstance(cur, (exp.Paren, exp.Cast, exp.TryCast, exp.Lower, exp.Upper, exp.Trim)) or (
        # A fallback to another column is a different value on the rows with none.
        isinstance(cur, exp.Coalesce)
        and all(isinstance(e, exp.Literal) for e in cur.expressions)
    ):
        cur = cur.this
    return cur


_Origin = tuple[str, str]


class _Source(NamedTuple):
    """One thing a SELECT reads from, and the base column behind each of its names."""

    alias: str
    tables: set[str]
    cols: dict[str, _Origin | None]
    open: bool
    single: bool
    #: Origins of GROUP BY columns. Join keys on this source must cover them.
    group_keys: frozenset[_Origin] | None = None


def _is_outer_join(join: Any) -> bool:
    side = str(join.args.get("side") or "").upper()
    kind = str(join.args.get("kind") or "").upper()
    method = str(join.args.get("method") or "").upper()
    # SEMI, ANTI, ASOF and the like are held to the stricter rule too.
    return bool(side or method) or kind not in ("", "INNER", "CROSS")


def _evaluate_join_and_union(
    sql: str,
    *,
    space_id: str | None,
    mapped: Mapping[str, Any],
) -> tuple[str | None, list[str]]:
    """Allow joins and UNION ALL when backed by a plausible key/shape, recording basis.

    A join key is an allowlist: a bare column equal to a bare column, in a condition
    that must hold. The one other shape is a CAST between a number and text that is
    one-to-one on the data now. A comma join and a subquery are checked the same way.
    """
    from sqlglot import exp

    from dms_executor.demo_warehouse import SERVING_DIALECT
    from dms_executor.space_ontology import _in_query, _times_outer_count
    from dms_executor.sql_loop import align_star_union_sql
    from dms_executor.sql_parse import parse_one_cached
    from dms_executor.total_guard import one_row_select

    dialect_raw = str(mapped.get("dialect") or "")
    read_dialect = "sqlite" if dialect_raw == "sqlite" else SERVING_DIALECT
    sql = align_star_union_sql(sql, read_dialect)
    try:
        tree = parse_one_cached(sql, read_dialect)
    except Exception:  # noqa: BLE001
        return ("unverified_join:parse" if space_id else None), []

    raw_tables = mapped.get("tables")
    tables: Mapping[str, Any] = raw_tables if isinstance(raw_tables, Mapping) else {}
    plausible = list(mapped.get("plausible_links") or [])

    def _canon_table(tbl: exp.Table) -> str | None:
        parts = [p for p in (tbl.db, tbl.name) if p]
        if not parts:
            return None
        joined = ".".join(parts).lower()
        if joined in tables:
            return joined
        bare = str(tbl.name).lower()
        for k in tables:
            if k == bare or _bare(k) == bare:
                return k
        return joined

    ctes: dict[str, exp.Expression] = {}
    for cte in tree.find_all(exp.CTE):
        cname = str(cte.alias_or_name or "").lower()
        if cname and isinstance(cte.this, exp.Expression):
            ctes[cname] = cte.this

    bases: list[str] = []

    def _record_basis(b: str) -> None:
        if b and b not in bases:
            bases.append(b)

    # Record UNION ALL / UNION bases
    for unode in tree.find_all(exp.Union):
        if isinstance(unode.parent, exp.Union):
            continue
        leaves: list[exp.Select] = []

        def _walk_u(cur: exp.Expression) -> None:
            while isinstance(cur, (exp.Paren, exp.Subquery)):
                cur = cur.this
            if isinstance(cur, exp.Union):
                _walk_u(cur.this)
                _walk_u(cur.expression)
            elif isinstance(cur, exp.Select):
                leaves.append(cur)

        _walk_u(unode)
        utables: list[str] = []
        for leaf in leaves:
            for t in leaf.find_all(exp.Table):
                if not t.db and str(t.name).lower() in ctes:
                    continue
                ct = _canon_table(t)
                if ct:
                    tinfo = tables.get(ct)
                    utables.append(str(tinfo["name"]) if isinstance(tinfo, Mapping) else ct)
        if len(utables) >= 2:
            op = "union" if unode.args.get("distinct") else "union_all"
            _record_basis(f"{op}({', '.join(dict.fromkeys(utables))})")

    # Count distinct physical base tables
    phys_tables: set[str] = set()
    for t in tree.find_all(exp.Table):
        if not isinstance(t.this, exp.Identifier):
            return ("unverified_join:table_function" if space_id else None), []
        if not t.db and not t.catalog and str(t.name).lower() in ctes:
            continue
        ct = _canon_table(t)
        if ct:
            phys_tables.add(ct)

    if _times_outer_count(tree):
        return ("unverified_join:scalar_times_count" if space_id else None), []

    has_join = any(isinstance(j, exp.Join) for j in tree.find_all(exp.Join))
    # One physical table is not "no join": an uncorrelated EXISTS on that
    # table (or a scalar SELECT EXISTS over another) is still a constant
    # TRUE/FALSE that filters nothing. A one-table IN subquery is still a
    # key comparison (location_id vs cctv_camera_id served 0 for a true 5).
    has_exists = tree.find(exp.Exists) is not None
    has_in_sub = any(_in_query(n) is not None for n in tree.find_all(exp.In))
    if len(phys_tables) < 2 and not has_join and not has_exists and not has_in_sub:
        return None, bases

    # Build lookup index of plausible links
    direct_basis: dict[tuple[str, str, str, str], str] = {}
    pairs_with_any_link: dict[frozenset[str], list[str]] = {}
    parent_target_of: dict[tuple[str, str], set[tuple[str, str]]] = {}

    for lk in plausible:
        c_low = str(lk["child"]).lower()
        cc_low = str(lk["column"]).lower()
        p_low = str(lk["parent"]).lower()
        pc_low = str(lk["ref_column"]).lower()
        b_str = str(lk["basis"])
        direct_basis[(c_low, cc_low, p_low, pc_low)] = b_str
        direct_basis[(p_low, pc_low, c_low, cc_low)] = b_str
        pair_key = frozenset({c_low, p_low})
        pairs_with_any_link.setdefault(pair_key, []).append(
            f"{lk['child']}.{lk['column']} = {lk['parent']}.{lk['ref_column']}"
        )
        parent_target_of.setdefault((c_low, cc_low), set()).add((p_low, pc_low))
        parent_target_of.setdefault((p_low, pc_low), set()).add((p_low, pc_low))

    composite: list[tuple[str, str, frozenset[tuple[str, str]], str]] = []
    #: (table, other table) -> columns of the other that do not name a row alone.
    partial: dict[tuple[str, str], set[str]] = {}
    for lk in mapped.get("composite_links") or ():
        c_low, p_low = str(lk["child"]).lower(), str(lk["parent"]).lower()
        partial.setdefault((c_low, p_low), set()).update(lk.get("partial") or ())
        if not lk.get("usable", True):
            continue
        cols = frozenset(
            (str(a).lower(), str(b).lower())
            for a, b in zip(lk["columns"], lk["ref_columns"], strict=True)
        )
        composite.append((c_low, p_low, cols, str(lk["basis"])))
        pairs_with_any_link.setdefault(frozenset({c_low, p_low}), []).append(
            _key_words(str(lk["child"]), str(lk["parent"]), sorted(cols))
        )

    def _match_col_pair(t1: str, c1: str, t2: str, c2: str) -> str | None:
        # Two rows of one month are not the same row: a month is only ever matched
        # against the parent column a declared key names (below).
        if c1.startswith(_MONTH) or c2.startswith(_MONTH):
            return None
        if t1 == t2 and c1 == c2:
            return f"self_key({t1}.{c1})"
        # One part of a longer declared key: rows would repeat, whatever a name match says.
        if c2 in partial.get((t1, t2), ()) or c1 in partial.get((t2, t1), ()):
            return None
        hit = direct_basis.get((t1, c1, t2, c2))
        if hit:
            return hit
        shared = parent_target_of.get((t1, c1), set()) & parent_target_of.get((t2, c2), set())
        if shared:
            pt, pc = sorted(shared)[0]
            return f"shared_parent_key({t1}.{c1} = {t2}.{c2} via {pt}.{pc})"
        return None

    def _column_type(table: str, column: str) -> str:
        info = tables.get(table)
        for col in (info.get("columns") or []) if isinstance(info, Mapping) else []:
            if isinstance(col, Mapping) and str(col.get("name") or "").lower() == column:
                return str(col.get("type") or "")
        return ""

    proofs: dict[tuple[str, str, str], bool] = {}

    def _one_to_one(table: str, column: str, target: str) -> bool:
        """Every stored value comes back unchanged from a cast to ``target``."""
        key = (table, column, target)
        if key not in proofs:
            info = tables.get(table)
            name = str(info["name"]) if isinstance(info, Mapping) else table
            col = _quote_ident(column)
            probe = (
                f"SELECT 1 AS n FROM {_quote_table(name)} WHERE {col} IS NOT NULL AND "
                f"TRY_CAST(TRY_CAST({col} AS {target}) AS VARCHAR) "
                f"IS DISTINCT FROM CAST({col} AS VARCHAR) LIMIT 1"
            )
            path = mapped.get("path")
            proofs[key] = False
            if path is not None:
                try:
                    result, err = _execute(Path(path), dialect_raw, probe)
                    proofs[key] = not err and result is not None and not result.get("rows")
                except Exception:  # noqa: BLE001 - a cast that cannot be measured is no key
                    pass
        return proofs[key]

    def _key_parts(node: exp.Expression) -> tuple[exp.Column | None, str]:
        """``(column, cast target)`` when ``node`` may be a join key, else ``(None, "")``."""
        while isinstance(node, exp.Paren):
            node = node.this
        target = ""
        if isinstance(node, (exp.Cast, exp.TryCast)):
            to = node.args.get("to")
            if not isinstance(to, exp.DataType):
                return None, ""
            if to.is_type(*exp.DataType.TEXT_TYPES):
                target = "VARCHAR"
            elif to.is_type(*exp.DataType.INTEGER_TYPES):
                target = to.sql(dialect=SERVING_DIALECT)
            else:
                return None, ""
            node = node.this
            while isinstance(node, exp.Paren):
                node = node.this
        return (node, target) if isinstance(node, exp.Column) else (None, "")

    # A column resolves to exactly one base column or to None, which is never a key.
    # A source is ``open`` when the names it offers cannot all be known.
    def _lookup(col: exp.Column, sources: Sequence[_Source]) -> tuple[int, _Origin] | None:
        qual, name = str(col.table or "").lower(), col.name.lower()
        if qual:
            named = [i for i, src in enumerate(sources) if src.alias == qual]
            if len(named) != 1:
                return None
            origin = sources[named[0]].cols.get(name)
        else:
            if any(src.open for src in sources):
                return None
            named = [i for i, src in enumerate(sources) if name in src.cols]
            if len(named) != 1:
                return None
            origin = sources[named[0]].cols[name]
        return None if origin is None else (named[0], origin)

    def _side_of(
        node: exp.Expression, sources: Sequence[_Source]
    ) -> tuple[int, _Origin, str] | None:
        """``(source, base column, cast)`` for one side of a key, else None."""
        month = _month_of(node)
        if month is not None:
            found = _lookup(month[0], sources)
            if found is None or found[1][1].startswith("@"):
                return None
            table, column = found[1]
            return found[0], (table, f"{_MONTH}:{month[1]}:{column}"), ""
        col, target = _key_parts(node)
        found = _lookup(col, sources) if col is not None else None
        return None if found is None else (found[0], found[1], target)

    def _resolve_source(item: exp.Expression, depth: int = 0) -> _Source:
        cur = item
        while isinstance(cur, (exp.Alias, exp.Paren)):
            cur = cur.this
        alias = str(item.alias_or_name or "").lower()
        unknown = _Source(alias, set(), {}, True, False)
        if depth > 8 or cur.args.get("joins") or cur.args.get("pivots"):
            return unknown
        given = cur.args.get("alias")
        renamed = isinstance(given, exp.TableAlias) and bool(given.columns)
        if isinstance(cur, exp.Table):
            name = str(cur.name).lower()
            if not cur.db and not cur.catalog and name in ctes:
                declared = ctes[name].parent
                columns = declared.args.get("alias") if declared is not None else None
                renamed = renamed or (
                    isinstance(columns, exp.TableAlias) and bool(columns.columns)
                )
                out = _resolve_query(ctes[name], depth + 1)
            else:
                ct = _canon_table(cur)
                info = tables.get(ct) if ct else None
                if not ct or not isinstance(info, Mapping):
                    return _Source(alias, {ct} if ct else set(), {}, True, False)
                cols: dict[str, _Origin | None] = {
                    str(c["name"]).lower(): (ct, str(c["name"]).lower())
                    for c in info.get("columns") or []
                    if isinstance(c, Mapping) and c.get("name")
                }
                out = _Source(alias, {ct}, cols, False, False)
        elif isinstance(cur, exp.Subquery):
            if cur.this.args.get("pivots"):
                return unknown
            out = _resolve_query(cur.this, depth + 1)
        elif isinstance(cur, (exp.Select, exp.Union)):
            out = _resolve_query(cur, depth + 1)
        else:
            return unknown
        if renamed:
            # A column list renames by position, so no name says which column it is.
            return _Source(alias, out.tables, {}, True, out.single, out.group_keys)
        return _Source(alias, out.tables, out.cols, out.open, out.single, out.group_keys)

    def _sources(select: exp.Select, depth: int) -> list[_Source]:
        frm = select.args.get("from") or select.args.get("from_")
        items: list[exp.Expression] = []
        if isinstance(frm, exp.From) and frm.this is not None:
            items = [frm.this, *frm.expressions]
        items += [j.this for j in select.args.get("joins") or [] if j.this is not None]
        return [_resolve_source(item, depth) for item in items]

    def _resolve_query(q: exp.Expression, depth: int) -> _Source:
        while isinstance(q, (exp.Paren, exp.Subquery)):
            q = q.this
        if depth > 8 or q.args.get("pivots"):
            return _Source("", set(), {}, True, False)
        if isinstance(q, exp.Union):
            left, right = _resolve_query(q.this, depth + 1), _resolve_query(q.expression, depth + 1)
            lnames = [str(p.alias_or_name or "").lower() for p in getattr(q.this, "selects", [])]
            rnames = [
                str(p.alias_or_name or "").lower() for p in getattr(q.expression, "selects", [])
            ]
            both = left.tables | right.tables
            if "*" in lnames + rnames or q.args.get("by_name") or len(lnames) != len(rnames):
                return _Source("", both, {}, True, False)
            # Arms line up by position. A key only when both are the same base column.
            cols: dict[str, _Origin | None] = {}
            for ln, rn in zip(lnames, rnames, strict=True):
                same = left.cols.get(ln) == right.cols.get(rn)
                cols[ln] = left.cols.get(ln) if same and ln not in cols else None
            return _Source("", both, cols, False, False)
        if not isinstance(q, exp.Select):
            return _Source("", set(), {}, True, False)
        sources = _sources(q, depth + 1)
        used = {t for src in sources for t in src.tables}
        if not sources:
            return _Source("", set(), {}, True, True)
        out: dict[str, _Origin | None] = {}
        opened = False

        def _add(name: str, origin: _Origin | None) -> None:
            out[name] = None if name in out else origin

        for proj in q.expressions:
            star = proj if isinstance(proj, exp.Star) else None
            qual = ""
            if isinstance(proj, exp.Column) and isinstance(proj.this, exp.Star):
                star, qual = proj.this, str(proj.table or "").lower()
            if star is not None:
                picked = [src for src in sources if not qual or src.alias == qual]
                # EXCLUDE only removes names. REPLACE and RENAME change what a name
                # holds, which is not tracked.
                changed = any(v for k, v in star.args.items() if k != "except")
                if changed or not picked or any(src.open for src in picked):
                    opened = True
                    continue
                dropped = {c.name.lower() for c in star.args.get("except") or []}
                for src in picked:
                    for name, origin in src.cols.items():
                        if name not in dropped:
                            _add(name, origin)
                continue
            _i, origin, target = _side_of(
                proj.this if isinstance(proj, exp.Alias) else proj, sources
            ) or (0, None, "")
            if origin and target and not _one_to_one(*origin, target):
                origin = None
            _add(str(proj.alias_or_name or "").lower(), origin)
        grouped: frozenset[_Origin] | None = None
        group = q.args.get("group")
        if group is not None:
            origins: set[_Origin] = set()
            complete = True
            exprs: list[Any] = list(group.expressions)
            if group.args.get("all"):
                exprs = list(q.expressions)
            for item in exprs:
                inner = item.this if isinstance(item, exp.Alias) else item
                key_origin: _Origin | None = None
                if isinstance(inner, exp.Literal) and inner.is_int:
                    at = int(inner.name) - 1
                    if 0 <= at < len(q.expressions):
                        name = str(q.expressions[at].alias_or_name or "").lower()
                        key_origin = out.get(name)
                elif isinstance(inner, exp.Expression):
                    found = _side_of(inner, sources)
                    if found is not None:
                        key_origin = found[1]
                    else:
                        name = str(getattr(inner, "name", "") or "").lower()
                        key_origin = out.get(name)
                if key_origin:
                    origins.add(key_origin)
                else:
                    complete = False
            # Empty keys: grouped, but uniqueness is unproven, so a join must refuse.
            grouped = frozenset(origins) if complete and origins else frozenset()
        if opened:
            # Only a qualified, explicitly named column can still be trusted: none here.
            return _Source("", used, {}, True, bool(one_row_select(q)), grouped)
        return _Source("", used, out, False, bool(one_row_select(q)), grouped)

    def _not_a_key(ta: str, tb: str) -> str:
        return (
            f"unverified_join:{ta} x {tb} key_not_bare: join them as bare column = bare column "
            "on a known key, with no function, CAST, COALESCE or arithmetic on either side. "
            "A CAST between a number id and a text id is allowed only when no value changes."
        )

    def _sides_hold(a: _Origin, ato: str, b: _Origin, bto: str) -> bool:
        if (ato and not _one_to_one(*a, ato)) or (bto and not _one_to_one(*b, bto)):
            return False
        at, bt = _column_type(*a), _column_type(*b)
        if not _types_ok(ato or at, bto or bt):
            # Number against text with no cast is compared by casting the text.
            if "str" not in (_type_family(at), _type_family(bt)):
                return False
        if _types_ok(at, bt):
            return True
        # One side is stored as text: every value of it must be the number's one spelling.
        if _type_family(at) == "str":
            return _one_to_one(*a, bt)
        return _type_family(bt) == "str" and _one_to_one(*b, at)

    def _unwrap_expr(node: exp.Expression) -> exp.Expression:
        while isinstance(node, (exp.Paren, exp.Subquery, exp.Alias)):
            nxt = node.this
            if nxt is None:
                break
            node = nxt
        return node

    def _held_in_exists(node: exp.Expression, stop: exp.Expression) -> bool:
        cur = node.parent
        while cur is not None and cur is not stop:
            if isinstance(cur, exp.Exists):
                return True
            cur = cur.parent
        return False

    def _exists_from(sub: exp.Select) -> exp.Select:
        """The FROM-bearing SELECT of the first EXISTS anywhere under ``sub``."""
        found = next(iter(sub.find_all(exp.Exists)), None)
        if found is None:
            return sub
        inner = _unwrap_expr(found.this)
        return inner if isinstance(inner, exp.Select) else sub

    def _correlated(
        sub: exp.Select,
        outer: list[_Source],
        outer_tables: set[str],
        *,
        exists: bool = False,
    ) -> tuple[str, str] | str | None:
        """The table pair a correlated subquery relates without a key, else None.

        Uncorrelated ``EXISTS`` (same table, a second table, or FROM-less
        ``SELECT 1``) is ``uncorrelated_subquery``: it is one constant TRUE
        or FALSE and filters nothing.
        """
        inner = _sources(sub, 1)
        inner_tables = {t for src in inner for t in src.tables}

        def _side(col: exp.Column) -> tuple[bool, _Origin | None] | None:
            qual, name = str(col.table or "").lower(), col.name.lower()
            for is_outer, entries in ((False, inner), (True, outer)):
                if any(src.alias == qual if qual else name in src.cols for src in entries):
                    found = _lookup(col, entries)
                    return is_outer, found[1] if found else None
            return None

        outward = [c for c in sub.find_all(exp.Column) if (_side(c) or (False, None))[0]]
        if exists and outer_tables and not inner:
            return None if outward else "uncorrelated_subquery"
        if not inner:
            return None
        if not outward:
            if exists and outer_tables and inner_tables:
                return "uncorrelated_subquery"
            return None
        if len(outer_tables) == 1 and inner_tables == outer_tables:
            return None
        where = sub.args.get("where")
        for eq in _required_equalities(where.this) if isinstance(where, exp.Where) else ():
            (lcol, lto), (rcol, rto) = _key_parts(eq.this), _key_parts(eq.expression)
            if lcol is None or rcol is None or lto or rto:
                continue
            left, right = _side(lcol), _side(rcol)
            if left and right and left[0] != right[0] and left[1] and right[1]:
                if _match_col_pair(*left[1], *right[1]):
                    return None
        ta = sorted(outer_tables)[0]
        return ta, sorted(inner_tables - outer_tables or inner_tables or outer_tables)[0]

    declared_ctes = [str(c.alias_or_name or "").lower() for c in tree.find_all(exp.CTE)]
    if space_id and (
        len(declared_ctes) != len(set(declared_ctes)) or any(n in tables for n in declared_ctes)
    ):
        # One name for two things: which one a column comes from is not knowable here.
        return "unverified_join:a WITH name repeats or hides a table; rename it", []

    # Inspect every SELECT scope for multi-source joins and IN/EXISTS subqueries
    for sel in tree.find_all(exp.Select):
        frm = sel.args.get("from") or sel.args.get("from_")
        if not isinstance(frm, exp.From) or frm.this is None:
            continue
        src_entries = _sources(sel, 0)
        join_nodes: list[tuple[int, exp.Join]] = []
        first = 1 + len(frm.expressions)
        for offset, j in enumerate(j for j in sel.args.get("joins") or [] if j.this is not None):
            join_nodes.append((first + offset, j))

        multi_indices = [
            idx for idx, src in enumerate(src_entries) if src.tables and not src.single
        ]
        if len(multi_indices) >= 2:
            # (join that holds it or None for WHERE, source, column, source, column)
            eq_pairs: list[tuple[int | None, int, _Origin, int, _Origin]] = []
            not_a_key: list[tuple[str, str]] = []
            merged_by_using: dict[str, set[int]] = {}
            for j_idx, j_node in join_nodes:
                for uexpr in j_node.args.get("using") or []:
                    uname = str(getattr(uexpr, "name", uexpr)).strip('"').lower()
                    right = src_entries[j_idx].cols.get(uname)
                    before = src_entries[:j_idx]
                    holders = [i for i, src in enumerate(before) if uname in src.cols]
                    if right is None or not holders or any(src.open for src in before):
                        continue
                    merged = merged_by_using.setdefault(uname, set())
                    if len(holders) > 1 and not set(holders) <= merged:
                        continue
                    left = src_entries[holders[0]].cols[uname]
                    if left is not None and _sides_hold(left, "", right, ""):
                        eq_pairs.append((j_idx, holders[0], left, j_idx, right))
                        if not _is_outer_join(j_node):
                            merged.update((holders[0], j_idx))
            conds: list[tuple[int | None, exp.Expression]] = [
                (j_idx, j_node.args["on"])
                for j_idx, j_node in join_nodes
                if isinstance(j_node.args.get("on"), exp.Expression)
            ]
            where_node = sel.args.get("where")
            if isinstance(where_node, exp.Where) and isinstance(where_node.this, exp.Expression):
                conds.append((None, where_node.this))
            for held_in, croot in conds:
                for eq in _required_equalities(croot):
                    lf = _side_of(eq.this, src_entries)
                    rf = _side_of(eq.expression, src_entries)
                    if lf and rf and _sides_hold(lf[1], lf[2], rf[1], rf[2]):
                        if lf[0] != rf[0]:
                            eq_pairs.append((held_in, lf[0], lf[1], rf[0], rf[1]))
                        continue
                    touched: dict[int, str] = {}
                    for c in eq.find_all(exp.Column):
                        qual, name = str(c.table or "").lower(), c.name.lower()
                        for i, src in enumerate(src_entries):
                            if src.tables and (src.alias == qual if qual else name in src.cols):
                                touched.setdefault(i, sorted(src.tables)[0])
                                break
                    if len(touched) >= 2:
                        ta, tb = list(touched.values())[:2]
                        not_a_key.append((ta, tb))

            parent_uf = {idx: idx for idx in multi_indices}

            def _find(x: int) -> int:
                while parent_uf[x] != x:
                    x = parent_uf[x]
                return x

            outer_joins = {j_idx for j_idx, j_node in join_nodes if _is_outer_join(j_node)}
            attempted_unmatched: list[tuple[str, str]] = []
            on_outer: list[tuple[int, int, int, str]] = []
            for held_in, i1, o1, i2, o2 in eq_pairs:
                if i1 not in parent_uf or i2 not in parent_uf:
                    continue
                matched_basis = _match_col_pair(*o1, *o2)
                if not matched_basis:
                    attempted_unmatched.append((o1[0], o2[0]))
                elif (
                    src_entries[i1].group_keys is not None or src_entries[i2].group_keys is not None
                ):
                    # A grouped subquery is unique only on every grouping key.
                    pass
                elif held_in in outer_joins:
                    # An outer join's ON only says which rows of the new side attach.
                    if held_in in (i1, i2):
                        on_outer.append((held_in, i1, i2, matched_basis))
                elif held_in is None or max(i1, i2) <= held_in:
                    _record_basis(matched_basis)
                    parent_uf[_find(i1)] = _find(i2)
            # A two-column key joins two sources only when every column is equated, in
            # WHERE and inner ONs together, or in the one outer ON that attaches a side.
            equated: dict[tuple[int | None, int, str, int, str], set[tuple[str, str]]] = {}
            for held_in, i1, o1, i2, o2 in eq_pairs:
                if i1 not in parent_uf or i2 not in parent_uf:
                    continue
                if held_in in outer_joins:
                    if held_in not in (i1, i2):
                        continue
                    where_held: int | None = held_in
                else:
                    if held_in is not None and max(i1, i2) > held_in:
                        continue
                    where_held = None
                equated.setdefault((where_held, i1, o1[0], i2, o2[0]), set()).add((o1[1], o2[1]))
                equated.setdefault((where_held, i2, o2[0], i1, o1[0]), set()).add((o2[1], o1[1]))
            for (where_held, i1, t1, i2, t2), have in equated.items():
                for child, parent, cols, basis in composite:
                    if t1 == child and t2 == parent and cols <= have:
                        if where_held is None:
                            _record_basis(basis)
                            parent_uf[_find(i1)] = _find(i2)
                        else:
                            on_outer.append((where_held, i1, i2, basis))

            grouped_eq: dict[tuple[int | None, int, int], dict[int, set[_Origin]]] = {}
            grouped_basis: dict[tuple[int | None, int, int], str] = {}
            for held_in, i1, o1, i2, o2 in eq_pairs:
                if src_entries[i1].group_keys is None and src_entries[i2].group_keys is None:
                    continue
                if i1 not in parent_uf or i2 not in parent_uf:
                    continue
                matched_basis = _match_col_pair(*o1, *o2)
                if not matched_basis:
                    continue
                if held_in in outer_joins:
                    if held_in not in (i1, i2):
                        continue
                    held: int | None = held_in
                else:
                    if held_in is not None and max(i1, i2) > held_in:
                        continue
                    held = None
                key = (held, min(i1, i2), max(i1, i2))
                slot = grouped_eq.setdefault(key, {i1: set(), i2: set()})
                slot.setdefault(i1, set()).add(o1)
                slot.setdefault(i2, set()).add(o2)
                grouped_basis[key] = matched_basis

            def _origins_unique(origins: set[_Origin]) -> bool:
                by: dict[str, set[str]] = {}
                for table, col in origins:
                    by.setdefault(table, set()).add(col)
                if len(by) != 1:
                    return False
                table, cols = next(iter(by.items()))
                if not cols:
                    return False
                info = tables.get(table)
                if _dim_keys_unique_in_catalog(
                    info if isinstance(info, Mapping) else None, cols
                ):
                    return True
                path = mapped.get("path")
                if path is None:
                    return False
                name = str(info["name"]) if isinstance(info, Mapping) else table
                return _unique_among_keys(Path(path), dialect_raw, name, sorted(cols))

            for key, got_by in grouped_eq.items():
                held_at, a, b = key
                ok = True
                for idx in (a, b):
                    needed = src_entries[idx].group_keys
                    if needed is None:
                        continue
                    got = got_by.get(idx, set())
                    if needed and needed <= got:
                        continue
                    if got and _origins_unique(got):
                        continue
                    ok = False
                if not ok:
                    ta = sorted(src_entries[a].tables)[0] if src_entries[a].tables else "?"
                    tb = sorted(src_entries[b].tables)[0] if src_entries[b].tables else "?"
                    attempted_unmatched.append((ta, tb))
                    continue
                basis = grouped_basis[key]
                if held_at is None:
                    _record_basis(basis)
                    parent_uf[_find(a)] = _find(b)
                else:
                    on_outer.append((held_at, a, b, basis))

            # It attaches the side it introduces, once: it never links two earlier sources.
            attached: set[int] = set()
            for j_idx, i1, i2, matched_basis in sorted(on_outer):
                if j_idx not in attached and _find(i1) != _find(i2):
                    attached.add(j_idx)
                    _record_basis(matched_basis)
                    parent_uf[_find(i1)] = _find(i2)

            roots = {_find(idx) for idx in multi_indices}
            if len(roots) > 1 and space_id and not_a_key:
                return _not_a_key(*not_a_key[0]), []
            if len(roots) > 1 and space_id:
                if any(
                    isinstance(j.args.get("on"), exp.Expression) and j.args["on"].find(exp.Exists)
                    for _i, j in join_nodes
                ):
                    return (
                        "unverified_join:EXISTS is not a join key; join on bare column = bare "
                        "column in ON and put the EXISTS in WHERE",
                        [],
                    )
                if attempted_unmatched:
                    ta, tb = attempted_unmatched[0]
                else:
                    r_list = sorted(roots)
                    ta = sorted(src_entries[r_list[0]].tables)[0]
                    tb = sorted(src_entries[r_list[1]].tables)[0]
                known = pairs_with_any_link.get(frozenset({ta, tb}))
                if known:
                    return (
                        f"unverified_join:{ta} x {tb} joined without its key; "
                        f"plausible key: {known[0]}",
                        [],
                    )
                return f"unverified_join:no_plausible_key:{ta} x {tb}", []

        # A subquery that filters or totals by another table joins to it too.
        if not src_entries:
            continue
        outer_tables = {t for src in src_entries for t in src.tables}
        where_node = sel.args.get("where")
        if space_id and isinstance(where_node, exp.Where) and where_node.this is not None:
            # Every EXISTS in WHERE, whatever scalar expression wraps it
            # (CASE, AND, OR, IS, COALESCE, nested FROM-less SELECT).
            for ex in where_node.this.find_all(exp.Exists):
                inner_q: exp.Expression | None = ex.this
                while isinstance(inner_q, (exp.Paren, exp.Subquery)):
                    inner_q = inner_q.this
                if not isinstance(inner_q, exp.Select):
                    return "unverified_join:uncorrelated_subquery", []
                why = _correlated(inner_q, src_entries, outer_tables, exists=True)
                if why == "uncorrelated_subquery":
                    return "unverified_join:uncorrelated_subquery", []
                if why:
                    return _not_a_key(*why), []
        for semi in sel.find_all(exp.In, exp.Any):
            if semi.find_ancestor(exp.Select) is not sel:
                continue
            node = semi if isinstance(semi, exp.In) else semi.parent
            q_arg = _in_query(semi) if isinstance(semi, exp.In) else semi.this
            if not isinstance(q_arg, exp.Expression) or node is None:
                continue
            sub = _resolve_query(q_arg, 1)
            if not sub.tables:
                continue
            probe = node.this if isinstance(node, (exp.In, exp.EQ, exp.NEQ)) else None
            lhs, lto = _key_parts(probe) if probe is not None else (None, "")
            found = _lookup(lhs, src_entries) if lhs is not None else None
            inner_q = q_arg
            while isinstance(inner_q, (exp.Paren, exp.Subquery)):
                inner_q = inner_q.this
            selects = list(getattr(inner_q, "selects", []))
            if found and len(selects) == 1:
                one = selects[0].this if isinstance(selects[0], exp.Alias) else selects[0]
                # The newest (or oldest) value of the very same column is a filter.
                if (
                    isinstance(one, (exp.Max, exp.Min))
                    and isinstance(one.this, exp.Column)
                    and sub.tables == {found[1][0]}
                    and one.this.name.lower() == found[1][1]
                ):
                    continue
            names = [str(p.alias_or_name or "").lower() for p in selects]
            rhs = sub.cols.get(names[0]) if len(names) == 1 else None
            semi_basis = (
                _match_col_pair(*found[1], *rhs)
                if found and rhs and _sides_hold(found[1], lto, rhs, "")
                else None
            )
            if semi_basis:
                _record_basis(semi_basis)
            elif space_id:
                ta = sorted(outer_tables)[0]
                tb = sorted(sub.tables - outer_tables or sub.tables)[0]
                return _not_a_key(ta, tb), []

        for sub_select in sel.find_all(exp.Select):
            if sub_select is sel or sub_select.parent_select is not sel:
                continue
            holder = sub_select.parent
            while holder is not None and holder is not sel:
                if isinstance(holder, (exp.From, exp.Join, exp.CTE)):
                    break
                holder = holder.parent
            if holder is not sel:
                continue
            exists = _held_in_exists(sub_select, sel)
            target = _exists_from(sub_select)
            if target is not sub_select:
                exists = True
            why = _correlated(target, src_entries, outer_tables, exists=exists)
            if why == "uncorrelated_subquery" and space_id:
                return "unverified_join:uncorrelated_subquery", []
            if why and space_id:
                return _not_a_key(*why), []

    return None, bases


def _col_stem(col: str) -> str | None:
    n = _alnum(col)
    if n in _GENERIC_KEYS:
        return None
    if n in {"sku", "skus"}:
        return "sku"
    for suf in ("ids", "id", "keys", "key", "codes", "code", "skus", "sku", "num", "nbr", "no"):
        if n.endswith(suf) and len(n) > len(suf):
            return n[: -len(suf)]
    return None


def _normalize_left_join_sql(
    sql: str, mapped: Mapping[str, Any]
) -> tuple[str, list[str]]:
    """Allow LEFT JOIN with filters by keeping preserved-side filters in WHERE
    and hoisting nullable right-side filters into ON (preserving unmatched left rows).
    """
    if not _LEFT_JOIN_RE.search(sql):
        return sql, []
    from functools import reduce

    from sqlglot import exp

    from dms_executor.demo_warehouse import SERVING_DIALECT
    from dms_executor.sql_parse import parse_one_cached

    dialect_raw = str(mapped.get("dialect") or "")
    read_dialect = "sqlite" if dialect_raw == "sqlite" else SERVING_DIALECT
    try:
        tree = parse_one_cached(sql, read_dialect)
    except Exception:  # noqa: BLE001
        return sql, []
    if not isinstance(tree, exp.Expression):
        return sql, []

    raw_tables = mapped.get("tables")
    tables: Mapping[str, Any] = raw_tables if isinstance(raw_tables, Mapping) else {}
    cte_cols: dict[str, set[str]] = {}
    for cte in tree.find_all(exp.CTE):
        cname = str(cte.alias_or_name or "").lower()
        if cname and isinstance(cte.this, exp.Select):
            cte_cols[cname] = {
                str(p.alias_or_name or "").lower()
                for p in cte.this.expressions
                if not isinstance(p, exp.Star) and str(p.alias_or_name or "")
            }

    def _cols_for_item(item: exp.Expression) -> tuple[str, set[str], exp.Table | None]:
        al = str(item.alias_or_name or "").lower()
        cur = item.this if isinstance(item, exp.Alias) else item
        if isinstance(cur, exp.Subquery) and isinstance(cur.this, exp.Select):
            cols = {
                str(p.alias_or_name or "").lower()
                for p in cur.this.expressions
                if not isinstance(p, exp.Star) and str(p.alias_or_name or "")
            }
            return al, cols, None
        if isinstance(cur, exp.Table):
            if not cur.db and not cur.catalog and str(cur.name).lower() in cte_cols:
                return al, set(cte_cols[str(cur.name).lower()]), None
            parts = [p for p in (cur.db, cur.name) if p]
            key = ".".join(parts).lower()
            info = tables.get(key)
            if info is None:
                bare = str(cur.name).lower()
                for k, cand in tables.items():
                    if k == bare or _bare(k) == bare:
                        info = cand
                        break
            cols = set()
            if isinstance(info, Mapping):
                cols = {
                    str(c.get("name") or "").lower()
                    for c in (info.get("columns") or [])
                    if isinstance(c, Mapping) and c.get("name")
                }
            return al, cols, cur
        return al, set(), None

    def _split_and(node: exp.Expression | None) -> list[exp.Expression]:
        if node is None:
            return []
        cur = node
        while isinstance(cur, exp.Paren):
            cur = cur.this
        if isinstance(cur, exp.And):
            return _split_and(cur.this) + _split_and(cur.expression)
        return [node]

    filter_bases: list[str] = []
    mutated = False

    def _note_fb(b: str) -> None:
        if b and b not in filter_bases:
            filter_bases.append(b)

    # Only the answer's own SELECT. Inside a CTE or subquery the rows are read by
    # something this cannot see, so adding or keeping rows there can change a total.
    for sel in [tree] if isinstance(tree, exp.Select) else []:
        joins = list(sel.args.get("joins") or [])
        if not any(
            isinstance(j, exp.Join) and str(j.args.get("side") or "").upper() == "LEFT"
            for j in joins
        ):
            continue
        frm = sel.args.get("from") or sel.args.get("from_")
        if not isinstance(frm, exp.From) or frm.this is None:
            continue

        alias_cols: dict[str, set[str]] = {}
        alias_tables: dict[str, exp.Table | None] = {}
        f_al, f_cols, f_tbl = _cols_for_item(frm.this)
        if not f_al:
            continue
        alias_cols[f_al] = f_cols
        alias_tables[f_al] = f_tbl
        preserved: set[str] = {f_al}
        left_joins: dict[str, exp.Join] = {}
        chained_parent: dict[str, tuple[str, str, str, exp.Table]] = {}

        def _adds_nothing(optional: set[str], picked: Any = sel) -> bool:
            """A listing whose every total reads only ``optional`` sources."""
            listed = any(
                col.find_ancestor(exp.AggFunc) is None
                for expr in picked.expressions
                for col in expr.find_all(exp.Column)
            )
            totals = [a for a in picked.find_all(exp.AggFunc) if a.find_ancestor(exp.Select) is sel]
            return listed and all(
                not isinstance(agg.this, exp.Star)
                and all(
                    str(col.table or "").lower() in optional for col in agg.find_all(exp.Column)
                )
                for agg in totals
            )

        def _col_owner(col: exp.Column) -> str | None:
            qual = str(col.table or "").lower()
            cname = col.name.lower()
            if qual:
                if qual in alias_cols:
                    return qual
                for a_k, tbl_node in alias_tables.items():
                    if tbl_node is not None and str(tbl_node.name).lower() == qual:
                        return a_k
                return None
            owners = [a_k for a_k, cset in alias_cols.items() if cname in cset]
            return owners[0] if len(owners) == 1 else None

        for j in joins:
            if not isinstance(j, exp.Join) or j.this is None:
                continue
            j_al, j_cols, j_tbl = _cols_for_item(j.this)
            if not j_al:
                continue
            alias_cols[j_al] = j_cols
            alias_tables[j_al] = j_tbl
            side = str(j.args.get("side") or "").upper()
            on_expr = j.args.get("on")
            if side == "LEFT":
                left_joins[j_al] = j
                for oc in _split_and(on_expr):
                    is_eq_cols = (
                        isinstance(oc, exp.EQ)
                        and isinstance(_unwrap_col_expr(oc.this), exp.Column)
                        and isinstance(_unwrap_col_expr(oc.expression), exp.Column)
                        and len({_col_owner(x) for x in oc.find_all(exp.Column)} - {None}) >= 2
                    )
                    if not is_eq_cols:
                        _note_fb(f"left_join_filter(on:{j_al})")
            elif side == "" and on_expr is not None and j_tbl is not None:
                # Check if an INNER JOIN chains solely off an already LEFT JOINed alias
                eq_links: list[tuple[str, str, str]] = []
                touches_preserved = False
                for oc in _split_and(on_expr):
                    if isinstance(oc, exp.EQ):
                        lc = _unwrap_col_expr(oc.this)
                        rc = _unwrap_col_expr(oc.expression)
                        if isinstance(lc, exp.Column) and isinstance(rc, exp.Column):
                            lo, ro = _col_owner(lc), _col_owner(rc)
                            if lo in preserved or ro in preserved:
                                touches_preserved = True
                            elif lo in left_joins and ro == j_al:
                                eq_links.append((lo, lc.name, rc.name))
                            elif ro in left_joins and lo == j_al:
                                eq_links.append((ro, rc.name, lc.name))
                # Only a per-row or per-group listing, and only when every total reads
                # the optional side: the rows this adds or keeps then add nothing to it.
                # Elsewhere the join is a filter, and LEFT would count what it removes.
                if eq_links and not touches_preserved and _adds_nothing({*left_joins, j_al}):
                    j.set("side", "LEFT")
                    left_joins[j_al] = j
                    p_al, p_col, o_col = eq_links[0]
                    chained_parent[j_al] = (p_al, p_col, o_col, j_tbl)
                    mutated = True
                else:
                    preserved.add(j_al)
            else:
                preserved.add(j_al)
            if (
                side == "LEFT"
                and on_expr is not None
                and j_tbl is not None
                and j_al not in chained_parent
            ):
                for oc in _split_and(on_expr):
                    if isinstance(oc, exp.EQ):
                        lc = _unwrap_col_expr(oc.this)
                        rc = _unwrap_col_expr(oc.expression)
                        if isinstance(lc, exp.Column) and isinstance(rc, exp.Column):
                            lo, ro = _col_owner(lc), _col_owner(rc)
                            if lo in left_joins and lo != j_al and ro == j_al:
                                chained_parent[j_al] = (lo, lc.name, rc.name, j_tbl)
                            elif ro in left_joins and ro != j_al and lo == j_al:
                                chained_parent[j_al] = (ro, rc.name, lc.name, j_tbl)

        # LEFT-ZERO-01: "COALESCE(SUM(s.qty), 0)" says the rows without a match are wanted, so
        # a filter on s belongs in ON. Without it the statement means what it says: moving the
        # filter listed every order, blank, for "orders of customers in the north".
        shown_left = [
            (own_a, col.find_ancestor(exp.Coalesce, exp.Select))
            for expr in sel.expressions
            for col in expr.find_all(exp.Column)
            if (own_a := _col_owner(col)) in left_joins
        ]
        projected_left = {
            own_a
            for own_a, _under in shown_left
            if all(isinstance(u, exp.Coalesce) for o, u in shown_left if o == own_a)
        }

        where_node = sel.args.get("where")
        if not isinstance(where_node, exp.Where) or where_node.this is None:
            continue
        conjuncts = _split_and(where_node.this)
        kept_where: list[exp.Expression] = []
        where_changed = False
        for conj in conjuncts:
            has_sub = any(isinstance(q, exp.Select) for q in conj.find_all(exp.Select))
            if has_sub or conj.find(exp.Null) is not None:
                kept_where.append(conj)
                continue
            cols_in_c = list(conj.find_all(exp.Column))
            owners_in_c = {_col_owner(c) for c in cols_in_c}
            if not cols_in_c or None in owners_in_c:
                kept_where.append(conj)
                continue
            if len(owners_in_c) == 1:
                target = str(next(iter(owners_in_c)))
                if target in left_joins and _adds_nothing(set(left_joins)) and (
                    target in projected_left
                    or (
                        target in chained_parent
                        and chained_parent[target][0] in projected_left
                    )
                ):
                    target_join = left_joins[target]
                    cur_on = target_join.args.get("on")
                    moved = conj.copy()
                    target_join.set(
                        "on", exp.and_(cur_on, moved) if cur_on is not None else moved
                    )
                    if target in chained_parent:
                        p_al, p_col, o_col, o_tbl = chained_parent[target]
                        sub_alias = f"_lj_{target}"
                        sub_pred = conj.copy().transform(
                            lambda n, sa=sub_alias: (
                                exp.Column(
                                    this=n.this,
                                    table=exp.to_identifier(sa),
                                )
                                if isinstance(n, exp.Column)
                                else n
                            )
                        )
                        db_arg = o_tbl.args.get("db")
                        sub_tbl = exp.Table(
                            this=o_tbl.this.copy(),
                            db=db_arg.copy() if isinstance(db_arg, exp.Expression) else None,
                            alias=exp.TableAlias(this=exp.to_identifier(sub_alias)),
                        )
                        sub_sel = (
                            exp.select(
                                exp.Column(
                                    this=exp.to_identifier(o_col),
                                    table=exp.to_identifier(sub_alias),
                                )
                            )
                            .from_(sub_tbl)
                            .where(sub_pred)
                        )
                        in_pred = exp.In(
                            this=exp.Column(
                                this=exp.to_identifier(p_col),
                                table=exp.to_identifier(p_al),
                            ),
                            query=exp.Subquery(this=sub_sel),
                        )
                        p_join = left_joins[p_al]
                        p_on = p_join.args.get("on")
                        p_join.set("on", exp.and_(p_on, in_pred) if p_on is not None else in_pred)
                    where_changed = True
                    mutated = True
                    _note_fb(f"left_join_filter(on:{target})")
                    continue
                if target in preserved:
                    _note_fb(f"left_join_filter(preserved:{target})")
            kept_where.append(conj)

        if where_changed:
            if kept_where:
                sel.set("where", exp.Where(this=reduce(exp.and_, kept_where)))
            else:
                sel.set("where", None)

    if mutated:
        return tree.sql(dialect=read_dialect), filter_bases
    return sql, filter_bases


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
    stem = _singular(_SHEET_TAIL_RE.sub("", _bare(str(info.get("name") or ""))))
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
    stem = _singular(_SHEET_TAIL_RE.sub("", _bare(str(parent.get("name") or ""))))
    hits = [name for name in cols if _col_stem(name) == stem]
    return hits[0] if len(hits) == 1 else None


def _name_match_fks(tables: Mapping[str, Any]) -> list[tuple[str, str, str, str]]:
    """High-confidence key-name matches (compatibility helper for in-place catalogs)."""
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


#: Errors in which the engine copies the cell it could not read. DuckDB, Postgres, MySQL.
_ECHOES_A_CELL = frozenset(
    {
        "ConversionException",
        "InvalidInputException",
        "OutOfRangeException",
        "DataError",
        "InvalidTextRepresentation",
        "InvalidDatetimeFormat",
        "DatetimeFieldOverflow",
        "NumericValueOutOfRange",
    }
)


def database_error(exc: BaseException, sql: str, dialect: str | None, *, width: int = 400) -> str:
    """What the database said, for the writer and the notes, without a stored cell.

    ``Could not convert string 'RS622XK' to INT32`` names the column instead, which the
    writer needs and the asker may read (C-LOOP's rule, ``sql_loop.typed_db_error``).
    """
    name = type(exc).__name__
    if name not in _ECHOES_A_CELL:
        return f"{name}: {str(exc)[:width]}"
    import sqlglot
    from sqlglot import exp

    from dms_executor.sql_loop import typed_db_error

    try:
        tree = sqlglot.parse_one(sql, read=dialect or SERVING_DIALECT)
        columns = {c.name for c in tree.find_all(exp.Column) if c.name}
    except Exception:  # noqa: BLE001 - no name is the safe answer
        columns = set()
    column = typed_db_error(exc, columns).partition(":")[2]
    where = f" in {column}" if column else ""
    return (
        f"{name}: a stored value{where} does not convert to the type this statement casts it "
        "to. TRY_CAST reads it as NULL instead of stopping."
    )


def _execute(
    path: Path, dialect: str, sql: str, *, store: bool = True
) -> tuple[dict[str, Any] | None, str | None]:
    """Run ``sql``. ``store=False`` when no caller hands out the result id: the copy on
    disk could never be fetched, and nothing prunes it."""
    from dms_executor.ai_floor_direct import Db
    from dms_executor.sql_loop import align_star_union_sql

    sql = align_star_union_sql(sql, dialect)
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
        return None, database_error(exc, sql, dialect)
    finally:
        timer.cancel()
        db.close()
    rows = [dict(zip(cols, row, strict=False)) for row in raw]
    from dms_executor.result_store import _infer_types, store_rows

    if not store:
        dtypes = list(_infer_types(cols, rows))
        return {"columns": cols, "rows": rows, "truncated": False, "dtypes": dtypes}, None
    stored = store_rows(cols, rows, sql=sql)
    return {
        "columns": cols,
        "rows": rows,
        "truncated": False,
        "result": stored.public(),
        "dtypes": list(stored.dtypes),
    }, None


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
                "Return exactly the columns the question asks for, in that "
                "order. Do not add a helper column, an extra id, or a name "
                "unless the question asks for it. An aggregate question "
                "returns the aggregate only. "
                "Let the database do every count, sum, average and grouping. "
                "When the question asks for a name and you group by an id, "
                "join the lookup table that holds that id's name. "
                "The harness stores every row and returns the exact row_count, "
                "the schema and the rows (a preview of the first 400 and last "
                "100 when there are more than 500), or the database error. "
                "It will not run a second statement, a write, or an ungranted table. "
                "Before filtering a text column on a value the schema block does not "
                "show, read its distinct values with peek_sql and filter on exactly "
                "those; never guess a spelling. "
                "When the person asks for one total in one currency and the amounts are "
                "in several: with a granted exchange rate table, return one row per "
                "currency (its own total, its converted total) plus the overall "
                "converted total, and name the rate table and month rule; without one, "
                "return the total of each currency, say that no exchange rate is held "
                "and that a table of currency, month and rate is needed. Never assume "
                "a rate. "
                "Every row is returned in full; only runaway statements time out. "
                "The harness does not inject LIMIT."
            ),
            {"sql": {"type": "string", "description": "One read-only SELECT."}},
            ["sql"],
        ),
        _tool(
            "peek_sql",
            (
                "Look something up before you write the answer query: a table of "
                "definitions or notes, or the distinct spellings of a value you "
                "are about to filter on. Same rules as run_sql. You see up to "
                f"{PEEK_ROWS} rows and the person sees none of them, so a figure "
                "from a peek cannot be used in the answer. At most "
                f"{MAX_PEEKS} per question. Then call run_sql, whose first rows "
                "are the answer and end the lookup."
            ),
            {"sql": {"type": "string", "description": "One read-only SELECT."}},
            ["sql"],
        ),
        _tool(
            "ask_person",
            (
                "Answer the person with a question or a refusal instead of figures. "
                "Use it when the question has two or more honest readings that would give "
                "materially different results and nothing in the ontology settles which "
                "is meant, or when the granted data does not hold what is asked, so any "
                "query would answer a different question. It ends the turn: no query runs "
                "after it. A request to change, add or delete records is refused this way "
                "(why not_in_data): DMS only reads, so say that nothing was changed and "
                "run no query in its place. Do not use it to ask for table or column names, "
                "or for a detail "
                "you can state as a plain assumption without changing the figures."
            ),
            {
                "why": {"type": "string", "enum": ["several_readings", "not_in_data"]},
                "message": {
                    "type": "string",
                    "description": "One or two plain sentences to the person, with no figures.",
                },
                "readings": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "text": {
                                "type": "string",
                                "description": "The reading, in plain words.",
                            },
                            "sql": {
                                "type": "string",
                                "description": (
                                    "The one read-only SELECT that answers this reading. "
                                    "It is checked now and run if the person picks it."
                                ),
                            },
                        },
                        "required": ["text", "sql"],
                    },
                    "description": "Up to three readings to pick from; empty when not_in_data.",
                },
                "closest_question": {
                    "type": "string",
                    "description": (
                        "When not_in_data: the closest question the granted data can answer, "
                        "in the person's language, with no figures. Empty when nothing is "
                        "close, or when several_readings."
                    ),
                },
                "language": {
                    "type": "string",
                    "enum": ["en", "zh", "ms"],
                    "description": "The language the message and readings are written in.",
                },
            },
            ["why", "message", "readings", "closest_question"],
        ),
    ]


#: What DMS says about itself. Fixed here so no model can invent a promise.
ABOUT_SERVICE = (
    "Your data is held by this DMS installation and the sources connected to it, and "
    "queries run read-only. To answer a question, DMS sends your question, the names of "
    "the tables and columns this Space is granted, definitions, sample values and query "
    "results to the AI model service your administrator set up; in samples and results, "
    "values DMS recognises as personal data are masked first. Your administrator can tell "
    "you which provider that is and where it runs."
)
ABOUT_REASON = "about_service"


#: A column with more values than this is not a column with spellings.
SPELLINGS_MAX = 200
NOT_SHOWN = "(not shown)"
NO_VALUE = "(empty)"


def _spellings_tool() -> dict[str, Any]:
    return _tool(
        "list_spellings",
        (
            "Every way one column's value is written in the stored data, with the number "
            "of rows using each spelling. Use it when the person asks how something is "
            "written or spelled, or which variants exist. Its list is the whole answer: "
            "to look at values before writing a filter or a count, use peek_sql. "
            "It is not a count per thing: two "
            "spellings of one thing stay two lines. DMS writes the answer from the rows."
        ),
        {"table": {"type": "string"}, "column": {"type": "string"}},
        ["table", "column"],
    )


def _space_tags(space_id: str | None) -> list[Mapping[str, Any]]:
    """This Space's approved ``non_personal`` tags. No Space, or doubt: none."""
    if not space_id:
        return []
    try:
        return [
            row["payload"]
            for row in _onto_rows(space_id, None)
            if row.get("kind") == "non_personal" and isinstance(row.get("payload"), Mapping)
        ]
    except Exception:  # noqa: BLE001 - doubt: no column is tagged
        return []


def _list_spellings(state: _Loop, args: Mapping[str, Any]) -> tuple[str, bool, bool]:
    """(tool result, failed, stop). Values pass the same clearance a refusal listing does."""
    from dms_executor.ai_floor_direct import Db
    from dms_executor.stated_values import (
        _listable,
        bind_ask_values,
        bind_value_groups,
        column_classed_personal,
        people_in,
        reset_ask_values,
    )

    def told(why: str) -> tuple[str, bool, bool]:
        return json.dumps({"error": why}), True, False

    tables = state.mapped.get("tables") or {}
    name = _resolve_table_name(tables, str(args.get("table") or ""))
    if not name:
        return told("table_not_granted_or_unknown")
    info = tables[name.lower()]
    wanted = str(args.get("column") or "").strip().lower()
    column = next((str(c["name"]) for c in info["columns"] if str(c["name"]).lower() == wanted), "")
    if not column:
        return told("unknown_column")
    db = Db(state.mapped["path"], state.mapped["dialect"])
    quoted = _quoted(column)
    sql = (
        f"SELECT CAST({quoted} AS VARCHAR) AS spelling, COUNT(*) AS n FROM {db._ref(name)} "
        f"GROUP BY 1 ORDER BY 1 LIMIT {SPELLINGS_MAX + 1}"
    )
    try:
        found = db.con.execute(sql).fetchall()
    except Exception:  # noqa: BLE001 - a column that cannot be read lists nothing
        return told("column_not_readable")
    finally:
        db.close()
    if len(found) > SPELLINGS_MAX:
        return told("too_many_distinct_values")
    values = [str(v) for v, _n in found if v is not None]
    if column_classed_personal(name, column, values):
        return told("personal_data_not_listed")
    tagged = _space_tags(state.space_id)
    tokens = bind_ask_values()
    try:
        bind_value_groups(SimpleNamespace(non_personal=tagged, measures={}))
        shown, _hidden = _listable(name, column, values)
    finally:
        reset_ask_values(tokens)
    kept = set(shown)
    if not any(
        str(t.get("table", "")).lower() == name.lower()
        and str(t.get("column", "")).lower() == column.lower()
        for t in tagged
    ):
        # Decided for the column, not value by value.
        whole, people = people_in(values)
        if whole:
            return told("personal_data_not_listed")
        kept -= people
    rows: list[dict[str, Any]] = [
        {column: str(v), "rows": int(n)} for v, n in found if v is not None and str(v) in kept
    ]
    withheld = sum(int(n) for v, n in found if v is not None and str(v) not in kept)
    empty = sum(int(n) for v, n in found if v is None)
    if empty:
        rows.append({column: NO_VALUE, "rows": empty})
    if withheld:
        rows.append({column: NOT_SHOWN, "rows": withheld})
    state.spelled = (name, column, sql, rows, bool(withheld))
    return json.dumps({"ok": True}), False, True


def _spellings_envelope(
    state: _Loop, *, space_id: str | None, session_id: str | None
) -> dict[str, Any]:
    from dms_core.ids import mint_id

    from dms_executor.envelope import build_answer_envelope

    name, column, sql, rows, withheld = state.spelled or ("", "", "", [], False)
    text = (
        f"These are the ways {column} in {name} is written in the stored data. Each line is "
        "one spelling with the rows that use it; spellings of one thing are not added together."
    )
    if withheld:
        text += (
            f" Some spellings are not shown because they may be personal data; their rows are "
            f"the {NOT_SHOWN} line. A data steward can mark the column as not personal."
        )
    env = build_answer_envelope(
        answer_id=mint_id("ans"),
        text=text,
        badge=PLAIN_BADGE,
        abstained=False,
        sql_used=sql,
        rows=rows,
        assumptions=["stored_spellings_as_written"],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="sql",
    )
    return _stamp(env, state)


def _about_tool() -> dict[str, Any]:
    return _tool(
        "about_this_service",
        (
            "Call this, and no other tool, when the person asks about this service "
            "itself rather than about what is in their data: where their data goes, who "
            "can see it, whether it is sent anywhere, what this is. DMS replies with its "
            "own product facts; you write nothing."
        ),
        {},
        [],
    )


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
                "Do not call this until run_sql has returned. "
                "When answers_question is false, direct_answer says in plain words what "
                "the data does not hold, with no figures."
            ),
            {
                "answers_question": answer_declared.answer_field(),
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
            ["answers_question", "direct_answer", "figures"],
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


#: Questions already asked, per (session, Space, person). Questions only: no SQL, no
#: figure. In this process, so a restart forgets them and a follow-up asks back.
_EARLIER: OrderedDict[tuple[str, str, str], list[tuple[str, frozenset[str]]]] = OrderedDict()
_EARLIER_LOCK = threading.Lock()
EARLIER_TURNS = 6
EARLIER_SESSIONS = 256


def _turn_owner(session_id: str | None, space_id: str | None) -> tuple[str, str, str] | None:
    from dms_core.people_map import current_caller

    session = (session_id or "").strip()
    if not session:
        return None
    return (session, (space_id or "").strip(), str(current_caller() or ""))


def _with_earlier(
    content: Any, question: str, grants: set[str], session_id: str | None, space_id: str | None
) -> Any:
    """``content`` with the earlier questions of this conversation before the question.

    Only to the person who asked them, and only while they may still read every table
    they could then. A first question is sent unchanged.
    """
    key = _turn_owner(session_id, space_id)
    if key is None:
        return content
    held = frozenset(g.lower() for g in grants)
    with _EARLIER_LOCK:
        # The same words asked again carry no context, so they are not repeated.
        turns = [
            q for q, then in _EARLIER.get(key, []) if then <= held and q != question.strip()
        ]
        # Asked again (a retry after a failed call) it moves to the end. Kept twice it
        # would push the question the follow-ups hang on out of the window.
        again = [(q, then) for q, then in _EARLIER.get(key, []) if q != question.strip()]
        _EARLIER[key] = [*again, (question.strip(), held)][-EARLIER_TURNS:]
        _EARLIER.move_to_end(key)
        while len(_EARLIER) > EARLIER_SESSIONS:
            _EARLIER.popitem(last=False)
    if not turns or not isinstance(content, str):
        return content
    block = (
        "<earlier_questions>\n"
        "Asked before in this conversation, oldest first. Use them only to read what the "
        "question below leaves out. Every figure comes from a query you run now.\n"
        + _xml("\n".join(turns))
        + "\n</earlier_questions>\n"
    )
    before, tag, after = content.partition("<question>")
    return before + block + tag + after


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
_E4_HARD = ("unverified_join", "ungranted", "ONTOLOGY-AUDIT", "invented", "grant")


def _retry_e4_from_rows(
    state: _Loop,
    env: dict[str, Any],
    *,
    space_id: str | None,
    session_id: str | None,
    lead: str,
    chart: Any,
    trace_assumptions: list[str],
) -> dict[str, Any]:
    """One recover-from-rows hop when E4 withheld a prose figure. WRONG gates stay."""
    from dms_core.ids import mint_id

    from dms_executor.envelope import build_answer_envelope
    from dms_executor.plain_figures import recover

    notes = " ".join(str(a) for a in (env.get("assumptions") or []))
    if "prose figure" not in notes:
        return env
    if any(tag in notes for tag in _E4_HARD):
        return env
    if not recover(state):
        return env
    text = f"{lead}\n{_served_text(state).strip()}".strip()
    text = personal_output.say_withheld(state, text)
    rows = _served_rows(state)
    rebuilt = build_answer_envelope(
        answer_id=mint_id("ans"),
        text=text,
        badge=PLAIN_BADGE,
        abstained=False,
        sql_used=state.sql,
        rows=rows,
        chart=chart,
        assumptions=trace_assumptions,
        space_id=space_id,
        session_id=session_id,
        question=state.question,
        ask_mode="live",
        route="sql",
        judged=state.judged,
    )
    return _stamp(
        _restore(
            rebuilt,
            text=text,
            rows=rows,
            served=True,
            sql_used=state.sql if UNMASK_ALL in state.unmask_columns else None,
        ),
        state,
    )


def ungranted_text(table: str) -> str:
    """What the person reads. An ungranted table's name is not theirs to read, so the plain
    sentence says who grants it and leaves the name out, as every other door does."""
    from dms_executor.plain_reasons import plain_text

    return plain_text(
        "plain_ask_back",
        f"This question needs the table {table}, which this Space has not granted, so no "
        "figure was worked out. Ask your administrator to grant it, then ask again.",
    )


def _unlinked_text(reason: str, mapped: Mapping[str, Any]) -> str:
    """Name the two tables of an ``unverified_join:no_plausible_key:a x b`` refusal."""
    info = mapped.get("tables") if isinstance(mapped, Mapping) else None
    names = []
    for key in reason.split(":", 2)[-1].split(" x ", 1):
        entry = info.get(key) if isinstance(info, Mapping) else None
        names.append(str(entry["name"]) if isinstance(entry, Mapping) else key)
    wanted = {n.lower() for n in names}
    notes = [
        str(lk["note"])
        for lk in mapped.get("composite_links") or ()
        if lk.get("note") and {str(lk["child"]).lower(), str(lk["parent"]).lower()} == wanted
    ]
    said = (
        f"This question needs {' and '.join(names)} combined, and there is no confirmed link "
        "between them in this Space, so no figure was worked out. A data steward can confirm "
        "the link in Studio, then ask again."
    )
    return " ".join([said, *notes])


#: More distinct cells than this are not listed in one statement.
_CELLS_SHOWN = 50


def _unread_envelope(
    state: _Loop,
    found: Finding,
    *,
    space_id: str | None,
    session_id: str | None,
    offer: bool = True,
) -> dict[str, Any]:
    """PARSE-COVERAGE-02 (dms#947): no figure, how many cells of how many, and the choices.

    The first choice runs the refused statement as it stands, with the cells it leaves out
    said beside the figure. It is offered only when each of them came out as nothing: a
    cell read as another number is not one a person can choose to leave out.
    """
    from dms_core.ids import mint_id

    from dms_executor.abstain import build_abstain
    from dms_executor.clarify import save_question_readings
    from dms_executor.envelope import attach_clarify_block

    env = build_abstain(
        reason=parse_coverage.REASON_NO_PARSEABLE_VALUE,
        question=state.question,
        stage="plain",
        answer_id=mint_id("ans"),
        text=found.text(),
        values=[],
        rows=[],
        sql_used=None,
        assumptions=[found.reason()],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="abstain",
    )
    readings: list[dict[str, Any]] = []
    if offer and found.can_leave_out:
        cells = "cell" if found.unread == 1 else "cells"
        readings.append(
            {
                "text": f"Give the figure without the {found.unread} {cells} in {found.name} "
                "that could not be read",
                "sql": state.unread_sql,
                "leaves_out": True,
            }
        )
    if (
        offer
        and found.kind != "mixed"
        and found.examples()
        and len(found.cells) <= _CELLS_SHOWN
        and state.mapped.get("dialect") == SERVING_DIALECT
    ):
        ref = ".".join(_quote_ident(part) for part in str(found.relation).split("."))
        cast = f"TRIM(CAST({_quote_ident(str(found.column))} AS VARCHAR))"
        listed = ", ".join("'" + c.replace("'", "''") + "'" for c in found.cells)
        readings.append(
            {
                "text": f"Show me the rows where {found.name} could not be read",
                "sql": f"SELECT * FROM {ref} WHERE {cast} IN ({listed})",
            }
        )
    if not readings:
        return env
    clarify_id = mint_id("clr")
    for n, item in enumerate(readings, 1):
        item.update(
            id=f"r{n}",
            sql_preview="",
            ask_question=f"{state.question} ({item['text']})",
            plain=True,
        )
    attach_clarify_block(env, question=state.question, readings=readings, clarify_id=clarify_id)
    save_question_readings(
        clarify_id,
        question=state.question,
        readings=readings,
        space_id=space_id,
        session_id=session_id,
        tables=None,
    )
    return env


def _is_refusal(payload: str) -> bool:
    """A run_sql error payload that refuses the statement. No rows is not a refusal."""
    try:
        body = json.loads(payload)
    except ValueError:
        return True
    return not isinstance(body, dict) or "error" in body


def _pick_envelope(
    state: _Loop, *, space_id: str | None, session_id: str | None
) -> dict[str, Any]:
    """The picked statement gave no rows, or was refused. Nothing else ran in its place."""
    from dms_core.ids import mint_id

    from dms_executor.abstain import build_abstain

    reading = state.picked.rstrip(" .。")
    if state.pick_outcome == "empty":
        env = build_abstain(
            reason="empty_result",
            question=state.question,
            sql=state.sql,
            stage="plain",
            answer_id=mint_id("ans"),
            text=f"No rows pass this: {reading}.",
            values=[],
            rows=[],
            sql_used=state.sql,
            assumptions=["empty_result"],
            space_id=space_id,
            session_id=session_id,
            ask_mode="live",
            route="abstain",
        )
        return env
    said = f"This choice did not work out: {reading}."
    others = [item for item in _OTHERS.get() if item[0] and item[1]]
    gate = [f"last_gate: {state.last_gate}"] if state.last_gate else []
    if others:
        state.asked = {
            "why": "several_readings",
            "message": said,
            "readings": [text for text, _sql, _uses in others],
            "statements": [sql for _text, sql, _uses in others],
            "uses": [uses for _text, _sql, uses in others],
            "dropped": [],
            "closest": "",
        }
        env = _asked_envelope(state, space_id=space_id, session_id=session_id)
        env["assumptions"] = [*(env.get("assumptions") or []), "pick_refused", *gate]
        return env
    return build_abstain(
        reason="pick_refused",
        question=state.question,
        stage="plain",
        answer_id=mint_id("ans"),
        text=said,
        values=[],
        rows=[],
        sql_used=None,
        assumptions=["pick_refused"],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="abstain",
    )


def _asked_envelope(
    state: _Loop, *, space_id: str | None, session_id: str | None
) -> dict[str, Any]:
    """The model's question back, or its word that the data does not hold the answer."""
    from dms_core.ids import mint_id

    from dms_executor.abstain import build_abstain

    asked = state.asked or {}
    closest = str(asked.get("closest") or "")
    several = asked["why"] == "several_readings"
    reason = "two_readings" if several else "plain_not_in_data"
    # As on main: a question back is a card. One choice left is a card of one, whose
    # sentence fits one choice (NO-DEAD-END-01 point 8).
    card = several
    env = build_abstain(
        reason=reason,
        question=state.question,
        stage="plain",
        answer_id=mint_id("ans"),
        text="\n".join(part for part in (asked["message"], closest) if part),
        values=[],
        rows=[],
        sql_used=None,
        assumptions=[reason],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="needs_clarification" if card else "abstain",
    )
    if card:
        texts = asked["readings"] or [asked["message"]]
        statements = asked.get("statements") or [""] * len(texts)
        uses = asked.get("uses") or [""] * len(texts)
        from dms_executor.clarify import save_question_readings
        from dms_executor.envelope import attach_clarify_block

        clarify_id = mint_id("clr")
        # A pick re-asks the question with the reading, not the reading alone.
        readings = [
            {
                "id": f"r{n}",
                "text": text,
                "sql_preview": "",
                "ask_question": f"{state.question} ({text})",
                # Server side only: a pick asks the same question as this
                # reading and runs this statement first.
                "plain": True,
                "sql": sql,
                # The limit the choice would use, when the model chose it.
                "uses": said,
            }
            for n, (text, sql, said) in enumerate(zip(texts, statements, uses, strict=True), 1)
        ]
        attach_clarify_block(
            env, question=state.question, readings=readings, clarify_id=clarify_id
        )
        # A pick answers this card; an unstored card returned 404.
        save_question_readings(
            clarify_id,
            question=state.question,
            readings=readings,
            space_id=space_id,
            session_id=session_id,
            tables=None,
        )
    if closest:
        # The reconfirm step mints the Yes token; Yes runs it through the normal ask.
        env["reconfirm"] = {"suggested_question": closest}
    return env


def _envelope(state: _Loop, *, space_id: str | None, session_id: str | None) -> dict[str, Any]:
    from dms_core.ids import mint_id

    from dms_executor.abstain import build_abstain
    from dms_executor.envelope import build_answer_envelope, say_each_currency, say_one_total

    private = personal_output.refusal(state, session_id=session_id)
    if private is not None:
        return _stamp(private, state)
    if state.spelled and not state.rows:
        return _spellings_envelope(state, space_id=space_id, session_id=session_id)
    if state.about and not state.rows:
        env = build_abstain(
            reason=ABOUT_REASON,
            question=state.question,
            stage="plain",
            answer_id=mint_id("ans"),
            text=ABOUT_SERVICE,
            values=[],
            rows=[],
            sql_used=None,
            assumptions=[ABOUT_REASON],
            space_id=space_id,
            session_id=session_id,
            ask_mode="live",
            route="abstain",
            log_ticket=False,
        )
        return _stamp(env, state)
    if state.pick_outcome and not state.rows:
        return _stamp(_pick_envelope(state, space_id=space_id, session_id=session_id), state)
    if state.asked and not state.rows:
        return _stamp(_asked_envelope(state, space_id=space_id, session_id=session_id), state)
    if state.ask_back or (state.ungranted and not state.rows):
        table = state.ungranted[0] if state.ungranted else "that table"
        text = ungranted_text(table)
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
            route="abstain",
        )
        return _stamp(env, state)
    if (not state.rows) and state.unlinked:
        env = _abstain_env(
            state.question,
            state.unlinked,
            space_id=space_id,
            session_id=session_id,
            ask_back=False,
            sql=state.sql,
            text=_unlinked_text(state.unlinked, state.mapped),
        )
        return _stamp(env, state)
    if (not state.rows) and state.unread is not None:
        return _stamp(
            _unread_envelope(state, state.unread, space_id=space_id, session_id=session_id),
            state,
        )
    thin = (not state.rows) and state.failed in {
        "empty_result",
        "no_sql",
        "tool_cap",
        "identical_sql",
    }
    if thin:
        from dms_executor.plain_reasons import plain_text

        # The schema is already in the prompt. Do not ask the person to name
        # tables (live 2026-12-17: Straits Farah reconcile over-abstained).
        fallback = (
            "The query ran, but no records matched what you asked for."
            if state.failed in {"empty_result", "identical_sql"}
            else "I could not complete a query for this question."
        )
        said = state.repeated if state.failed == "identical_sql" else ""
        text = plain_text(reason_code(said or state.failed or "no_sql"), fallback)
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
            route="abstain",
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
            state.failed
            in {NOT_IN_ROWS, CHECK_UNAVAILABLE, PLACEHOLDER_ANSWER, "mask_token_leak"}
            or not checked
        )
        if figure_fail and recover(state):
            checked = _joined_answer(state).strip()
        unstored = unstored_currency(checked, state.stored_codes)
        if (
            unstored
            or not checked
            or state.failed in {NOT_IN_ROWS, CHECK_UNAVAILABLE, "mask_token_leak"}
        ):
            reason = "currency_mismatch" if unstored else state.failed or NOT_IN_ROWS
            text = unstored or personal_output.only_pay(state) or refusal_text(reason)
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
        as_of = counted_from(
            str(state.sql or ""),
            str(state.mapped.get("dialect") or ""),
            state.mapped.get("period_end"),
        )
        lead = f"{lead} {as_of}".strip()
        beside = " ".join(
            item.line() for item in [*state.lookalikes, *state.shared_names, *state.notices]
        )
        if state.left_out is not None:
            beside = f"{beside} {state.left_out.left_out_line()}".strip()
        rows = _served_rows(state)
        said = say_each_currency(_served_text(state).strip(), rows, str(state.sql or ""))
        said = say_one_total(said, state.question, rows, str(state.sql or ""))
        text = f"{lead}\n{said}\n{beside}".strip()
        text = personal_output.say_withheld(state, text)
        hint = _unmask_granted(state.mapped["masker"], state.chart_src, state.unmask_columns)
        from dms_executor.chart_spec import grouped_chart

        chart = grouped_chart(rows, hint, result_id="", title="")
        bases = None
        if row_state.enabled():
            dialect = str(state.mapped.get("dialect") or "")
            bases = row_state.read(str(state.sql or ""), dialect, rows)
        if bases is not None and bases.refuse:
            env = _abstain_env(
                state.question,
                "row_state_unlabelled",
                space_id=space_id,
                session_id=session_id,
                ask_back=False,
                sql=state.sql,
                text="The query counts the same figure two ways and I cannot label them "
                "safely, so I am not showing either. Ask for one total at a time.",
            )
            return _stamp(env, state)
        if bases is not None:
            # The labels come from the SQL, not the model; no chart picks a basis.
            text = f"{lead}\n{bases.text}\n{beside}".strip()
            hint, chart = "", None
        trace_assumptions = [r.assumption() for r in state.reads]
        trace_assumptions += [f"value_lookalike: {item.line()}" for item in state.lookalikes]
        trace_assumptions += [f"shared_name: {item.line()}" for item in state.shared_names]
        trace_assumptions += [f"{item.name}: {item.line()}" for item in state.notices]
        if state.left_out is not None:
            trace_assumptions.append(f"left_out: {state.left_out.left_out_line()}")
        for basis in state.join_basis:
            trace_assumptions.append(f"join_basis: {basis}")
        make = partial(
            build_answer_envelope,
            answer_id=mint_id("ans"),
            text=text,
            badge=PLAIN_BADGE,
            abstained=False,
            sql_used=state.sql,
            rows=rows,
            chart=chart,
            assumptions=trace_assumptions,
            space_id=space_id,
            session_id=session_id,
            question=state.question,
            ask_mode="live",
            route="sql",
        )
        env = answer_check.second_look(
            state, str(state.sql or ""), lambda judged: make(judged=judged)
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
        if env.get("abstained") is True and bases is None:
            env = _retry_e4_from_rows(
                state,
                env,
                space_id=space_id,
                session_id=session_id,
                lead=lead,
                chart=chart,
                trace_assumptions=trace_assumptions,
            )
            if env.get("abstained") is True:
                env.pop("chart_hint", None)
                env.pop("chart_spec", None)
                env.pop("join_basis", None)
                return env
        personal_output.mark(env, state)
        if state.join_basis:
            env["join_basis"] = list(state.join_basis)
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
            code=state.stop_code,
        ),
        state,
    )


#: The exception that ended the ask, as the reason a person can act on (``plain_reasons``).
_STOPPED_BY = {
    "OvBusy": "ov_busy",
    "OvBudgetStop": "ov_ask_budget_exceeded",
    "OvCallError": "model_unreachable",
    "TenantBudgetDenied": "tenant_budget_denied",
    "CallCountUnwritable": "call_count_unwritable",
    "TimeoutError": "model_timeout",
    "ConnectionError": "model_unreachable",
    "ValueError": "ask_failed",
}
#: ``<ExceptionName>: <engine text>``, what ``_execute`` keeps when the database refuses.
_DB_ERROR = re.compile(r"[A-Z]\w*(?:Exception|Error):")
_DB_NAMES = re.compile(r"(?:Binder|Catalog)Exception:")


def reason_code(reason: str) -> str:
    """The ``plain_reasons`` code of a stop that kept an exception's name or text."""
    if reason in _STOPPED_BY:
        return _STOPPED_BY[reason]
    if _DB_ERROR.match(reason):
        return "explain_binder_error" if _DB_NAMES.match(reason) else "execute_failed"
    return reason


ANSWER_CHECK_TEXT = (
    "I ran a query, but a check found that its result does not answer your question, "
    "so I'm not showing it. Say which figure, grouping or period you want."
)


def _abstain_env(
    question: str,
    reason: str,
    *,
    space_id: str | None,
    session_id: str | None,
    ask_back: bool,
    sql: str | None = None,
    text: str | None = None,
    code: str = "",
) -> dict[str, Any]:
    from dms_core.ids import mint_id
    from dms_core.ov_chat import vault_locked

    from dms_executor.abstain import build_abstain
    from dms_executor.plain_reasons import plain_text

    _ = ask_back
    stated = text  # a sentence that names tables; the reason table has none
    text = "I could not complete a query for this question."
    code = code or reason_code(reason)
    if reason in ("OvCallError", "model_unreachable") and vault_locked():
        code = "vault_locked"
        text = VAULT_LOCKED
    elif reason == "OvCallError":
        # The model call failed. Say that, not that the question failed.
        text = MODEL_SILENT
    elif reason == "CallCountUnwritable":
        code = "call_count_unwritable"
        text = (
            "This server cannot write to its disk, so no figure was worked out and none "
            "was made up. Ask your administrator to free disk space."
        )
    elif reason == "TenantBudgetDenied":
        # DMS_HARNESS_SEC: the daily call limit refused the model call (HARNESS-BUDGET-01).
        text = (
            "Today's limit of AI calls is used up, so no figure was worked out and none "
            "was made up. It resets at 00:00 UTC, and your administrator can raise the limit."
        )
    elif reason.startswith("ungranted") or reason == "no_database":
        text = "I could not read a granted table for this question."
    elif str(reason).startswith("fanout_refused"):
        text = "That join would count the same records more than once."
    elif reason == "answer_check":
        text = ANSWER_CHECK_TEXT
    return build_abstain(
        reason=reason,
        question=question,
        sql=sql,
        stage="plain",
        answer_id=mint_id("ans"),
        text=stated or plain_text(code, text),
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
    if state.looked_up:
        env["looked_up"] = list(state.looked_up)
    if state.served_model:
        env["served_model"] = state.served_model
    if state.served_provider:
        env["served_provider"] = state.served_provider
    if state.result:
        env["result"] = dict(state.result)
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


def _is_granted(table: str, grantable: set[str], dialect: str | None) -> bool:
    """The grant key ``serve_gap`` uses (PLAIN-GRANT-02, #926).

    A bare grant covers the default schema only, so ``people`` does not
    grant ``hr.people``. A check that cannot settle the name refuses.
    """
    from dms_executor.grant_struct import relation_gap

    try:
        return relation_gap(table, grantable=set(grantable), dialect=dialect) is None
    except Exception:  # noqa: BLE001 - an unsettled name is not granted
        return False


def _table_info(state: _Loop, table: str) -> dict[str, Any] | None:
    # Exact name, or the default-schema spelling of it. ``hr.people`` never
    # resolves to a granted ``people`` (PLAIN-GRANT-02, #926).
    key = table.strip().lower()
    info = state.mapped["tables"].get(key)
    if info is None and key.startswith("main."):
        info = state.mapped["tables"].get(key[len("main.") :])
    return info if isinstance(info, dict) else None


def _known_ungranted(state: _Loop, table: str) -> str:
    low = table.lower().split(".")[-1]
    for name in state.mapped["ungranted"]:
        if name.lower() == table.lower() or name.lower().split(".")[-1] == low:
            return name
    return ""


def _note_ungranted(state: _Loop, table: str) -> None:
    if table and table not in state.ungranted:
        state.ungranted.append(table)


def mask_result(
    state: _Loop,
    sql: str,
    rows: list[dict[str, Any]],
    run: Callable[[str], list[list[Any]]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], _Lineage]:
    """The one door an executed result passes, on an upload or a connected database.

    Returns the rows the answer may be built from, the rows the model may see,
    and the lineage. ``run`` executes a counting probe where the data is.
    """
    lineage = _output_lineage(state, sql, run, list(rows[0]) if rows else [])
    masked = [_mask_row(state.mapped["masker"], row, lineage) for row in rows]
    if UNMASK_ALL in state.unmask_columns:
        # Nothing later may write one person's pay: not the recovery sentence,
        # not the row narrative, not the served rows.
        rows = [
            {
                key: cover[key] if str(cover.get(key, "")).startswith(_PAY_TOKEN) else value
                for key, value in row.items()
            }
            for row, cover in zip(rows, masked, strict=True)
        ]
    if personal_output.enabled():
        rows, masked = personal_output.withhold(state, sql, rows, masked, lineage.sources, run)
    return rows, masked, lineage


def _mask_cell(
    masker: Any,
    table: str,
    column: str,
    value: Any,
    lineage: _Lineage | None = None,
    *,
    output: str = "",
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
        name = (output or str(column)).casefold()
        kind = classify_column(column, [value], table=table)
        if lineage is not None:
            sources = lineage.sources.get(
                (output or str(column)).casefold(), frozenset()
            ) or lineage.sources.get(str(column).casefold(), frozenset())
            for leaf in sorted(sources):
                if kind:
                    break
                src_table, _, src_col = leaf.rpartition(".")
                if not lineage.can_carry(src_col, value):
                    # A number from a text column (a count, a length) is not
                    # that column's value, so it is not its personal data.
                    continue
                kind = classify_column(src_col, [value], table=src_table or None)
                if kind == "pay" and name in lineage.pay:
                    kind = None  # decided below, from the traced columns and the data
            if name in lineage.pay and is_withheld(lineage.pay[name], value):
                kind = "pay"
            if not kind and not sources and lineage.reads_pii and isinstance(value, str):
                kind = "unknown"
    except Exception:
        kind = "unknown"
    if not kind:
        return value
    token = masker.token(kind, value)
    owners = getattr(masker, "token_columns", None)
    if isinstance(owners, dict):
        owned = (
            _owners(output or str(column), lineage)
            if lineage is not None
            else {column.casefold()}
        )
        owners.setdefault(token, set()).update(owned)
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


class _Lineage:
    """Where each output column of one executed statement comes from."""

    def __init__(
        self,
        sources: Mapping[str, frozenset[str]],
        reads_pii: bool,
        text_columns: Collection[str] = (),
        pay: Withheld | None = None,
    ) -> None:
        self.sources = dict(sources)
        self.reads_pii = reads_pii
        self.text_columns = frozenset(str(name).casefold() for name in text_columns)
        #: What each output may not show of pay (``pay_withheld``).
        self.pay = dict(pay or {})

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


def _without_exists_columns(sql: str, dialect: str | None) -> str:
    """``EXISTS(SELECT * ...)`` never reads its own columns: trace it as ``SELECT 1``."""
    import sqlglot
    from sqlglot import exp

    tree = sqlglot.parse_one(sql, read=dialect)
    found = [e.this for e in tree.find_all(exp.Exists) if isinstance(e.this, exp.Select)]
    if not found:
        return sql
    for inner in found:
        inner.set("expressions", [exp.Literal.number(1)])
    return str(tree.sql(dialect=dialect))


def _output_lineage(
    state: _Loop,
    sql: str,
    run: Callable[[str], list[list[Any]]] | None = None,
    outputs: Sequence[str] = (),
) -> _Lineage:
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
        traced = _without_exists_columns(sql, state.mapped.get("dialect") or None)
        sources = served_column_sources(traced, schema=schema or None)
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
    path, dialect = state.mapped.get("path"), str(state.mapped.get("dialect") or "")

    def run_here(probe: str) -> list[list[Any]]:
        result, _ = _execute(Path(str(path)), dialect, probe, store=False)
        return [list(dict(row).values()) for row in (result or {}).get("rows") or []]

    held = pay_withheld(
        sql,
        {t: list(c) for t, c in schema.items()},
        outputs,
        run or (run_here if path else None),
        dialect=dialect,
    )
    return _Lineage(sources, reads_pii, text_columns, held)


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
        return _unmask_all_but_pay(masker, text)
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


#: One person's pay is shown only under a grant that names its column.
_PAY_TOKEN = "DMSMASK_pay_"


def _unmask_all_but_pay(masker: Any, text: str) -> str:
    """No column grant is configured: the asker reads every value but a person's pay."""
    raw_by = getattr(masker, "_raw_by_token", None)
    if not isinstance(raw_by, dict):
        return text
    keep = sorted((t for t in raw_by if not t.startswith(_PAY_TOKEN)), key=len, reverse=True)
    if not keep:
        return text
    pattern = re.compile("|".join(re.escape(token) for token in keep))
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
                str(key): _unmask_all_but_pay(masker, value)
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
    out: dict[str, Any] = {}
    for key, value in row.items():
        raw = str(key)
        table, col = "", raw
        if "." in raw:
            table, col = raw.rsplit(".", 1)
        out[raw] = _mask_cell(masker, table, col, value, lineage, output=raw)
    return out


def _cell(value: Any) -> str:
    if value is None:
        return "null"
    text = str(value).replace("\n", " ")
    if text.startswith("DMSMASK_"):
        return text
    return text[:CELL_WIDTH]


def _xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
