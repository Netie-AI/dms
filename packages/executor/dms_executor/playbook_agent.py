"""DMS_PLAYBOOK_AGENT. Default off.

On only when the flag is the digit 1. Off, ``take_playbook`` returns None
without opening the database or calling a model, and the live ask path is
unchanged.

On, one agent loop answers from the Space playbook. The model gets the
question plus a cached system prefix (SQL dialect, playbook, company
documents, schema with samples, ontology) and tools to list tables, describe
a table, sample values, run read-only SQL, and look up a rule or an example.
Schema comes from the Space catalog (in-place sources plus granted lake
tables). SQL and samples run through ``execute_space_sql``. Checks that used
to refuse (fan-out, join, personal data, mixed units, result shape) come
back as tool errors so the model can repair the SQL or ask one specific
question. After a query returns rows, the tool result carries one review
of grain, projection, limits, ties, counts, and units. A simple query may
return the answer in the same turn.

The model writes the SQL and the answer. This module is the harness.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.playbook import enabled, load, lookup_example, lookup_rule, render

logger = logging.getLogger(__name__)

FLAG = "DMS_PLAYBOOK_AGENT"
ROLE = "sql"
MAX_TURNS = 6
SAMPLE_N = 12
REVIEW_ROWS = 20
BADGE = "AI_SQL_RAN"
MODEL_TIMEOUT_ENV = "DMS_PLAYBOOK_MODEL_TIMEOUT_S"
MODEL_TIMEOUT_S = 120.0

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
    asker: str | None = None,
    secret_resolver: Callable[[str], tuple[str, str]] | None = None,
) -> dict[str, Any] | None:
    """The ask envelope when the flag is on. None when it is off, so the old path runs.

    Off does not open the database. On returns None only when there is no
    warehouse or no model, so a deployment without a model still reaches the
    old path. Once the loop starts, every outcome is a playbook envelope.
    """
    from dms_executor.plain_first import enabled as plain_first_enabled

    if not enabled() and not plain_first_enabled():
        return None
    if warehouse is None or not Path(warehouse).exists():
        return None
    if plain_first_enabled():
        from dms_executor.plain_first import run_plain_first

        try:
            return run_plain_first(
                question,
                warehouse=Path(warehouse),
                grantable=grantable,
                dialect=dialect,
                space_id=space_id,
                session_id=session_id,
                chat=chat,
                ontology_items=ontology_items,
                asker=asker,
                secret_resolver=secret_resolver,
            )
        except Exception as exc:
            if _provider_failure(exc):
                return _provider_failed(
                    question,
                    space_id=space_id,
                    session_id=session_id,
                    reason=_provider_reason(exc),
                )
            logger.exception("plain_first_failed")
            return _abstain(
                question,
                "ask_failed",
                "The answer service did not return a result, so no figure was given.",
                space_id=space_id,
                session_id=session_id,
            )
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
            asker=asker,
            secret_resolver=secret_resolver,
        )
    except Exception as exc:
        if _provider_failure(exc):
            logger.exception("playbook_provider_failed")
            return _provider_failed(
                question,
                space_id=space_id,
                session_id=session_id,
                reason=_provider_reason(exc),
            )
        logger.exception("playbook_agent_failed")
        return _abstain(
            question,
            "ask_failed",
            "The answer service did not return a result, so no figure was given.",
            space_id=space_id,
            session_id=session_id,
        )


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
    asker: str | None = None,
    secret_resolver: Callable[[str], tuple[str, str]] | None = None,
) -> dict[str, Any] | None:
    mapped = _mapped_for_space(
        warehouse,
        grantable,
        dialect=dialect,
        space_id=space_id,
        ontology_items=ontology_items,
        asker=asker,
        secret_resolver=secret_resolver,
    )
    schema_text = _schema_from_map(mapped)
    book = load(
        space_id,
        schema_text=schema_text,
        ontology_text=str(mapped.get("onto_text") or ""),
    )
    engine = engine_name(mapped, dialect)
    prefix = _system_prompt() + "\n\n" + dialect_block(engine) + "\n\n" + render(book)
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
    kept: list[dict[str, Any]] = []
    candidates: list[tuple[str, str]] = []
    ask_text = ""
    last_concern = ""
    allow_sql = True
    _SERVED_MODEL.set("")
    _SERVED_PROVIDER.set("")
    turns = 0
    extra_review = False
    review_turn = False
    retried = False
    best: dict[str, Any] | None = None
    last_call_s = 0.0
    budget_stop = False

    def budget_answer() -> dict[str, Any] | None:
        """Serve the best checked result when the time or step budget is spent."""
        if best is None:
            return None
        text = str(best.get("text") or "").strip() or _rows_sentence(
            best["rows"], best["cols"]
        )
        text = _mark_unanswered(question, best["sql"], best["rows"], text)
        return _served(
            question,
            text=text,
            sql=best["sql"],
            rows=best["rows"],
            space_id=space_id,
            session_id=session_id,
            mapped=mapped,
        )

    while turns < MAX_TURNS or (review_turn and not extra_review):
        if best is not None and _budget_exhausted(last_call_s):
            budget_stop = True
            break
        # Every model call spends a turn. A review turn used to be free, and each
        # run_sql asked for another review, so the loop never reached MAX_TURNS.
        if turns >= MAX_TURNS:
            extra_review = True
        turns += 1
        review_turn = False
        call_started = time.monotonic()
        try:
            reply = caller(messages, tools=tools)
        except Exception as exc:
            last_call_s = time.monotonic() - call_started
            logger.exception("playbook_model_failed")
            if best is not None and (_deadline_error(exc) or _budget_exhausted(last_call_s)):
                budget_stop = True
                break
            if not retried:
                retried = True
                turns = max(0, turns - 1)
                continue
            served_best = budget_answer()
            if served_best is not None:
                return served_best
            return _provider_failed(
                question,
                space_id=space_id,
                session_id=session_id,
                reason=_provider_reason(exc),
            )
        last_call_s = time.monotonic() - call_started
        _note_call(reply)
        calls = _tool_calls(reply)
        if not calls:
            text = _text_of(reply).strip()
            if not text and not retried:
                retried = True
                turns = max(0, turns - 1)
                continue
            if last_rows and text:
                concern = (
                    _semantic_concern(question, last_sql, last_rows)
                    or _answer_quality_concern(question, last_sql, last_rows, text)
                    or _dropped_listed_ids(last_sql, last_rows)
                )
                if (
                    not concern or str(concern).startswith("incomplete_result:")
                ) and not _figures_ok(text, last_rows, question):
                    # Serve one earlier result with its own SQL and rows.
                    # Never pool figures from several results.
                    for item in reversed(kept[:-1]):
                        item_sql, item_rows = str(item["sql"]), item["rows"]
                        if (
                            item_rows
                            and _figures_ok(text, item_rows, question)
                            and not _semantic_concern(question, item_sql, item_rows)
                            and not _answer_quality_concern(question, item_sql, item_rows, text)
                            and not _dropped_listed_ids(item_sql, item_rows)
                            and not _missing_question_part(question, item_sql, item_rows, text)
                        ):
                            last_sql, last_rows, last_cols = item_sql, item_rows, item["cols"]
                            concern = None
                            break
                if not concern and _figures_ok(text, last_rows, question):
                    concern = _missing_question_part(question, last_sql, last_rows, text)
                if not concern and _figures_ok(text, last_rows, question):
                    best = {
                        "text": text,
                        "sql": last_sql,
                        "rows": last_rows,
                        "cols": last_cols,
                    }
                    return _served(
                        question,
                        text=text,
                        sql=last_sql,
                        rows=last_rows,
                        space_id=space_id,
                        session_id=session_id,
                        mapped=mapped,
                    )
                if turns < MAX_TURNS:
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "That reply was not served. Every figure must be "
                                "in the executed rows. Call return_answer, or "
                                "repair the SQL."
                            ),
                        }
                    )
                    continue
                break
            if text:
                ask_text = text
            break
        answered_with_sql = any(call["name"] == "return_answer" for call in calls)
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
                if err:
                    messages.append(_tool_result(call, payload, True))
                    allow_sql = True
                    continue
                fingerprint = json.dumps(rows, default=str, sort_keys=True)
                disagreed = bool(candidates and candidates[-1][1] != fingerprint)
                concern = (
                    _semantic_concern(question, ran, rows)
                    or _dropped_listed_ids(ran, rows)
                    or _missing_question_part(
                        question, ran, rows, str(args.get('answer') or '')
                    )
                )
                raw_shown = payload.get("rows")
                shown = (
                    [row for row in raw_shown if isinstance(row, dict)]
                    if isinstance(raw_shown, list)
                    else rows
                )
                try:
                    from dms_executor.lake_registry import serving_time_left_s

                    sec_left = serving_time_left_s()
                except Exception:  # noqa: BLE001
                    sec_left = None
                review = _review_text(
                    shown,
                    cols,
                    book=book,
                    turns_left=max(0, MAX_TURNS - turns),
                    seconds_left=sec_left,
                )
                checked: dict[str, Any] = dict(payload)
                checked["result"] = len(kept)
                checked["review"] = review
                if disagreed:
                    checked["check"] = (
                        "Two SQL results disagree. Write one SQL that matches "
                        "the playbook and the question, or ask_person."
                    )
                if concern:
                    checked["error"] = concern
                    checked["how_to_fix"] = (
                        "Repair the SQL so the result matches the question, "
                        "or return_answer from a retained result that does."
                    )
                    messages.append(_tool_result(call, checked, True))
                    allow_sql = True
                    kept.append({"sql": ran, "rows": rows, "cols": cols})
                    last_sql, last_rows, last_cols = ran, rows, cols
                    continue
                messages.append(_tool_result(call, checked, False))
                allow_sql = True
                candidates.append((ran, fingerprint))
                kept.append({"sql": ran, "rows": rows, "cols": cols})
                last_sql, last_rows, last_cols = ran, rows, cols
                last_concern = ""
                inline = str(args.get("answer") or "").strip()
                if (
                    inline
                    and not _answer_quality_concern(question, ran, rows, inline)
                    and _figures_ok(inline, rows, question)
                ):
                    best = {"text": inline, "sql": ran, "rows": rows, "cols": cols}
                    return _served(
                        question,
                        text=inline,
                        sql=ran,
                        rows=rows,
                        space_id=space_id,
                        session_id=session_id,
                        mapped=mapped,
                    )
                if not inline:
                    fallback = _rows_sentence(rows, cols)
                    if not _answer_quality_concern(question, ran, rows, fallback):
                        best = {"text": "", "sql": ran, "rows": rows, "cols": cols}
                if not answered_with_sql and not inline:
                    review_turn = True
            elif name == "ask_person":
                ask_text = str(args.get("question") or args.get("text") or "").strip()
                stop = True
            elif name == "return_answer":
                text = str(args.get("text") or args.get("answer") or "").strip()
                picked = _pick_result(kept, args, last_sql, last_rows, last_cols)
                if picked is not None:
                    last_sql, last_rows, last_cols = picked
                concern = (
                    (
                        _semantic_concern(question, last_sql, last_rows)
                        or _answer_quality_concern(question, last_sql, last_rows, text)
                        or _dropped_listed_ids(last_sql, last_rows)
                        or _missing_question_part(question, last_sql, last_rows, text)
                    )
                    if last_rows
                    else None
                )
                if concern:
                    last_concern = concern
                    messages.append(
                        _tool_result(
                            call,
                            {
                                "error": concern,
                                "how_to_fix": (
                                    "Repair the SQL so the result matches the question, "
                                    "or return_answer from a retained result that does."
                                ),
                            },
                            True,
                        )
                    )
                    continue
                if last_rows and text and _figures_ok(text, last_rows, question):
                    best = {
                        "text": text,
                        "sql": last_sql,
                        "rows": last_rows,
                        "cols": last_cols,
                    }
                    return _served(
                        question,
                        text=text,
                        sql=last_sql,
                        rows=last_rows,
                        space_id=space_id,
                        session_id=session_id,
                        mapped=mapped,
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
                        text=_mark_unanswered(
                            question, last_sql, last_rows, _rows_sentence(last_rows, last_cols)
                        ),
                        sql=last_sql,
                        rows=last_rows,
                        space_id=space_id,
                        session_id=session_id,
                        mapped=mapped,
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

    if budget_stop:
        served_best = budget_answer()
        if served_best is not None:
            return served_best

    if last_rows and not ask_text:
        fallback_text = _rows_sentence(last_rows, last_cols)
        partial = str(last_concern).startswith(("missing_question_part:", "dropped_listed_ids:"))
        exit_concern = (
            ("" if partial else last_concern)
            or _semantic_concern(question, last_sql, last_rows)
            or _answer_quality_concern(question, last_sql, last_rows, fallback_text)
        )
        if exit_concern:
            return _abstain_incomplete(
                question,
                exit_concern,
                space_id=space_id,
                session_id=session_id,
            )
        fallback_text = _mark_unanswered(question, last_sql, last_rows, fallback_text)
        return _served(
            question,
            text=fallback_text,
            sql=last_sql,
            rows=last_rows,
            space_id=space_id,
            session_id=session_id,
            mapped=mapped,
        )
    if ask_text:
        return _ask_back(question, ask_text, space_id=space_id, session_id=session_id)
    if turns >= MAX_TURNS:
        return _provider_failed(
            question,
            space_id=space_id,
            session_id=session_id,
            reason="turns_exhausted",
        )
    return _provider_failed(
        question,
        space_id=space_id,
        session_id=session_id,
        reason="provider_failed",
    )


def _model_configured() -> bool:
    if os.environ.get("DMS_LLM_DIRECT", "").strip() == "1":
        return True
    return bool(os.environ.get("OPENVAULT_URL", "").strip())


def _model_timeout_s() -> float:
    raw = os.environ.get(MODEL_TIMEOUT_ENV, "").strip()
    timeout = MODEL_TIMEOUT_S
    if raw:
        try:
            parsed = float(raw)
        except ValueError:
            parsed = 0.0
        if parsed > 0:
            timeout = parsed
    left = _time_left_s()
    if left is not None:
        timeout = min(timeout, max(1.0, left - _budget_reserve_s()))
    return timeout


BUDGET_RESERVE_ENV = "DMS_PLAYBOOK_BUDGET_RESERVE_S"
BUDGET_RESERVE_S = 8.0
BUDGET_MIN_CALL_S = 20.0


def _time_left_s() -> float | None:
    try:
        from dms_executor.lake_registry import serving_time_left_s

        return serving_time_left_s()
    except Exception:  # noqa: BLE001
        return None


def _budget_reserve_s() -> float:
    raw = os.environ.get(BUDGET_RESERVE_ENV, "").strip()
    try:
        value = float(raw) if raw else BUDGET_RESERVE_S
    except ValueError:
        value = BUDGET_RESERVE_S
    return max(1.0, value)


def _budget_exhausted(next_call_s: float) -> bool:
    """True when the time left cannot fit the next model call plus a reserve.

    The reserve leaves time to serve the best checked result before the ask
    deadline cancels it. No deadline bound means no budget limit.
    """
    left = _time_left_s()
    if left is None:
        return False
    return left < _budget_reserve_s() + max(BUDGET_MIN_CALL_S, next_call_s)


def _deadline_error(exc: BaseException) -> bool:
    text = (type(exc).__name__ + " " + str(exc)).lower()
    return "deadline" in text or "timed out" in text or "timeout" in text


def _default_chat(
    messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    from dms_executor.plain_path import ov_chat

    return ov_chat(messages, tools=tools, timeout=_model_timeout_s())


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


def _mapped_for_space(
    warehouse: Path,
    grantable: set[str],
    *,
    dialect: str | None,
    space_id: str | None,
    ontology_items: list[Mapping[str, Any]] | None,
    asker: str | None,
    secret_resolver: Callable[[str], tuple[str, str]] | None,
) -> dict[str, Any]:
    """Space catalog when it has tables. Else the warehouse map (mill / sqlite tests)."""
    if space_id:
        try:
            from dms_executor.inplace_query import build_space_catalog
            from dms_executor.plain_path import _ontology_text

            catalog = build_space_catalog(
                space_id=space_id,
                warehouse=warehouse,
                lake_grantable={str(g).casefold() for g in grantable if str(g).strip()},
                caller_person_id=asker,
                secret_resolver=secret_resolver,
            )
            tables = {
                key: info
                for key, info in (catalog.get("tables") or {}).items()
                if isinstance(info, Mapping) and info.get("kind") != "people_map"
            }
            if tables:
                names = [str(info.get("name") or key) for key, info in tables.items()]
                return {
                    "tables": tables,
                    "plausible_links": list(catalog.get("plausible_links") or []),
                    "dialect": SERVING_DIALECT,
                    "path": warehouse,
                    "onto_text": _ontology_text(space_id, names, ontology_items),
                    "catalog": catalog,
                }
        except Exception as exc:
            logger.exception("playbook_catalog_failed")
            raise RuntimeError("playbook_catalog_failed") from exc
    from dms_executor.plain_path import schema_map

    return schema_map(
        warehouse,
        grantable,
        dialect=dialect,
        space_id=space_id,
        ontology_items=ontology_items,
    )


def engine_name(mapped: Mapping[str, Any], dialect: str | None) -> str:
    """The SQL dialect the model must write. Catalog queries run as DuckDB."""
    catalog = mapped.get("catalog") if isinstance(mapped, Mapping) else None
    if isinstance(catalog, Mapping):
        plan = catalog.get("mysql_dialect")
        if isinstance(plan, Mapping) and str(plan.get("read") or "") == "mysql":
            return "mysql"
        return SERVING_DIALECT
    raw = str(dialect or mapped.get("dialect") or SERVING_DIALECT).strip().lower()
    if raw == "postgres":
        return "postgresql"
    return raw or SERVING_DIALECT


def dialect_block(engine: str) -> str:
    """Engine, regex, and date notes. Same text for every Space on that engine."""
    name = (engine or SERVING_DIALECT).strip().lower() or SERVING_DIALECT
    notes = _DIALECT_NOTES.get(name) or _DIALECT_NOTES[SERVING_DIALECT]
    return f'<sql_dialect engine="{name}">\n{notes}\n</sql_dialect>'


_DIALECT_NOTES = {
    SERVING_DIALECT: (
        "Write DuckDB SQL. The operator ~ is a full-string match: "
        "col ~ '^[0-9]{5}' keeps only values that are exactly five digits. "
        "A prefix or a partial match uses regexp_matches(col, '^[0-9]{5}'). "
        "Dates: CAST(col AS DATE), CAST(col AS TIMESTAMP), "
        "strftime(col, '%Y-%m'), date_trunc('month', col), "
        "date_diff('day', start, stop). A half-open range is "
        "col >= TIMESTAMP '2024-01-01' AND col < TIMESTAMP '2024-02-01'."
    ),
    "sqlite": (
        "Write SQLite SQL. There is no ~ operator. A prefix match uses "
        "col LIKE '12345%' or col GLOB '12345*'. Dates stored as text compare "
        "as text: col >= '2024-01-01' AND col < '2024-02-01'. "
        "strftime('%Y-%m', col) formats a date. There is no date_trunc."
    ),
    "mysql": (
        "Write MySQL SQL. REGEXP and col REGEXP '^[0-9]{5}' match anywhere "
        "in the value unless the pattern ends with $. Dates: DATE(col), "
        "DATE_FORMAT(col, '%Y-%m'), YEAR(col), MONTH(col). "
        "Quote identifiers with backticks."
    ),
    "postgresql": (
        "Write PostgreSQL SQL. The operator ~ is a partial match: "
        "col ~ '^[0-9]{5}' keeps values that start with five digits. "
        "A full-string match uses col ~ '^[0-9]{5}$'. "
        "Dates: col::date, date_trunc('month', col), to_char(col, 'YYYY-MM')."
    ),
}


def _review_text(
    rows: list[dict[str, Any]],
    cols: list[str],
    *,
    book: Mapping[str, Any] | None = None,
    turns_left: int | None = None,
    seconds_left: float | None = None,
) -> str:
    budget_parts: list[str] = []
    if turns_left is not None:
        budget_parts.append(f"turns_left={turns_left}")
    if seconds_left is not None:
        budget_parts.append(f"seconds_left={int(max(0.0, seconds_left))}")
    budget = (" Budget: " + ", ".join(budget_parts) + ".") if budget_parts else ""
    lines = [
        "<review>",
        f"Check grain, projection, supporting measure columns, LIMIT, ties, and units "
        f"(row_count: {len(rows)}; columns: {', '.join(cols)}).{budget} "
        "If correct and complete, call return_answer now; otherwise repair the SQL once.",
    ]
    definitions = []
    if isinstance(book, Mapping):
        for item in book.get("definitions") or []:
            if isinstance(item, Mapping) and item.get("name"):
                definitions.append(str(item.get("name")))
    if definitions:
        lines.append("definitions: " + ", ".join(definitions[:12]))
    else:
        lines.append("No playbook definition is named for a count. State the definition used.")
    lines.append("</review>")
    return "\n".join(lines)


def _provider_reason(exc: BaseException) -> str:
    status = getattr(exc, "status", None)
    code = str(getattr(exc, "code", "") or "")
    if status in {402, 429} or code in {
        "ov_busy",
        "ov_ask_budget_exceeded",
        "tenant_budget_denied",
    }:
        return "usage_limited"
    if getattr(exc, "timed_out", False) or code in {"timeout", "model_timeout"}:
        return "model_timeout"
    return "provider_failed"


def _provider_failure(exc: BaseException) -> bool:
    status = getattr(exc, "status", None)
    if isinstance(status, int) and (status in {400, 402, 429} or status >= 500):
        return True
    return type(exc).__name__ in {"OvCallError", "OvBusy"}


def _provider_failed(
    question: str,
    *,
    space_id: str | None,
    session_id: str | None,
    reason: str = "provider_failed",
) -> dict[str, Any]:
    messages = {
        "usage_limited": "The model provider is usage-limited, so no figure was given.",
        "model_timeout": "The AI service did not answer in time, so no figure was given.",
        "turns_exhausted": "The answer used the turns allowed, so no figure was given.",
    }
    text = messages.get(
        reason, "The model provider did not return a reply, so no figure was given."
    )
    env = _abstain(question, reason, text, space_id=space_id, session_id=session_id, route=reason)
    env["status"] = reason
    return env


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
        samples = info.get("samples") if isinstance(info.get("samples"), Mapping) else {}
        bits = []
        for col in cols:
            if not isinstance(col, Mapping):
                continue
            shown = ""
            raw = samples.get(str(col.get("name") or "")) if samples else None
            if isinstance(raw, list) and raw:
                col_name = str(col.get("name") or "")
                kind = _column_kind(col_name, list(raw[:SAMPLE_N]), name)
                vals = [_mask_value(col_name, v, kind=kind) for v in raw[:SAMPLE_N]]
                shown = " samples: " + ", ".join(str(v) for v in vals)
            bits.append(f"{col.get('name')}:{col.get('type')}{shown}")
        lines.append(f"{name} ({', '.join(bits)})")
        for fk in info.get("fks") or []:
            if isinstance(fk, Mapping):
                lines.append(f"  fk {fk.get('column')} -> {fk.get('ref')}({fk.get('ref_column')})")
    return "\n".join(lines)


_SERVED_MODEL: ContextVar[str] = ContextVar("playbook_served_model", default="")
_SERVED_PROVIDER: ContextVar[str] = ContextVar("playbook_served_provider", default="")


def _note_call(reply: Mapping[str, Any]) -> None:
    model = reply.get("served_model") or reply.get("model")
    provider = reply.get("served_provider")
    if isinstance(model, str) and model.strip():
        _SERVED_MODEL.set(model.strip())
    if isinstance(provider, str) and provider.strip():
        _SERVED_PROVIDER.set(provider.strip())
    try:
        from cortex_client.compute import note_model_call

        note_model_call()
    except Exception:  # noqa: BLE001
        return


def _stamp(env: dict[str, Any]) -> dict[str, Any]:
    env["playbook_agent"] = True
    env["plan_origin"] = "playbook_agent"
    model = _SERVED_MODEL.get()
    provider = _SERVED_PROVIDER.get()
    if model:
        env["served_model"] = model
    if provider:
        env["served_provider"] = provider
    try:
        from cortex_client.compute import recorded_model_calls

        env["model_calls"] = recorded_model_calls()
    except Exception:  # noqa: BLE001
        env["model_calls"] = env.get("model_calls") or 0
    return env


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
                "Run one read-only SELECT on granted tables, in the SQL dialect "
                "named in the prefix. Return exactly the columns the question asks "
                "for. A check failure comes back as an error to repair. Personal "
                "columns in the result are masked. Aggregates are allowed."
            ),
            {
                "sql": {"type": "string", "description": "One read-only SELECT."},
                "answer": {
                    "type": "string",
                    "description": (
                        "Optional. When the query is simple, the answer text "
                        "for this result, served in the same turn."
                    ),
                },
            },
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
                "Ask the person one specific question only when the question and "
                "the playbook give no defensible default. Otherwise use the stated "
                "evidence or the most natural reading and say which one you used."
            ),
            {"question": {"type": "string"}},
            ["question"],
        ),
        _tool(
            "return_answer",
            (
                "Serve the answer. Every measured number in text must appear in "
                "the chosen executed rows. The served rows are the answer."
            ),
            {
                "text": {"type": "string"},
                "result": {
                    "type": "integer",
                    "description": "Retained result index. Default is the latest result.",
                },
                "columns": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Output columns to serve from that result.",
                },
            },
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
    ident_t = _quote_table(str(info.get("name") or info.get("table") or table))
    ident_c = _quote_ident(column)
    sql = f"SELECT DISTINCT {ident_c} AS v FROM {ident_t} LIMIT {SAMPLE_N}"
    rows, problem, _cols = _run_rows(sql, warehouse=warehouse, dialect=dialect, mapped=mapped)
    if problem or rows is None:
        return {"error": problem or "sample_failed"}, True
    raw_values = [row.get("v") for row in rows]
    kind = _column_kind(column, raw_values, str(info.get("name") or table))
    values = [_mask_value(column, value, kind=kind) for value in raw_values]
    return {"table": info.get("name"), "column": column, "values": values}, False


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
    from dms_executor.plain_path import _evaluate_join_and_union, join_fanout_reason
    from dms_executor.sql_currency import currency_mismatch_reason

    statement = (sql or "").strip()
    if not statement:
        return {"error": "empty_sql"}, True, [], [], ""
    catalog = mapped.get("catalog") if isinstance(mapped, Mapping) else None
    if catalog is None:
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
    else:
        from dms_executor.inplace_query import InplaceQueryError, validate_space_sql

        try:
            validate_space_sql(statement, catalog)
        except InplaceQueryError as exc:
            return (
                {
                    "error": exc.code,
                    "how_to_fix": "Write one read-only SELECT on granted Space tables only.",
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
    measure = None
    if catalog is not None:
        from dms_executor import join_measured

        if join_measured.enabled():
            measure = join_measured.source_unique(catalog)
    fanout = join_fanout_reason(
        statement,
        warehouse,
        str(mapped.get("dialect") or dialect),
        tables=mapped.get("tables") if isinstance(mapped, Mapping) else None,
        measure=measure,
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
    rows_raw, problem, cols = _run_rows(
        statement, warehouse=warehouse, dialect=dialect, mapped=mapped
    )
    if problem or rows_raw is None:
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
    rows = [row for row in rows_raw if isinstance(row, dict)]
    shown = _mask_rows(rows, cols, mapped=mapped, sql=statement)
    preview = shown[:REVIEW_ROWS]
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


def _source_table(sql: str, mapped: Mapping[str, Any]) -> str | None:
    tables = mapped.get("tables") if isinstance(mapped, Mapping) else None
    if isinstance(tables, Mapping) and len(tables) == 1:
        info = next(iter(tables.values()))
        if isinstance(info, Mapping):
            return str(info.get("name") or "") or None
    try:
        import sqlglot
        from sqlglot import exp

        tree = sqlglot.parse_one(sql, read=SERVING_DIALECT)
        table = tree.find(exp.Table)
        if table is not None:
            return str(table.name or "") or None
    except Exception:  # noqa: BLE001
        return None
    return None


def _mask_rows(
    rows: list[dict[str, Any]],
    cols: list[str],
    *,
    mapped: Mapping[str, Any],
    sql: str,
) -> list[dict[str, Any]]:
    table = _source_table(sql, mapped)
    kinds: dict[str, str | None] = {}
    names = cols or (list(rows[0]) if rows else [])
    for col in names:
        samples = [row.get(col) for row in rows[:SAMPLE_N]]
        kinds[str(col)] = _column_kind(str(col), samples, table)
    return [
        {str(k): _mask_value(str(k), v, kind=kinds.get(str(k))) for k, v in row.items()}
        for row in rows
    ]


def _column_kind(column: str, values: list[Any], table: str | None) -> str | None:
    from dms_core.pii import classify_column

    try:
        return classify_column(column, values, table=table)
    except Exception:
        return "unknown"


def _mask_row(row: Mapping[str, Any]) -> dict[str, Any]:
    return {str(k): _mask_value(str(k), v) for k, v in row.items()}


def _mask_value(column: str, value: Any, kind: str | None = None) -> Any:
    if value is None:
        return None
    from dms_core.pii import Masker, classify_column, is_mask_token

    if is_mask_token(value):
        return value
    if kind is None:
        try:
            kind = classify_column(column, (value,))
        except Exception:
            kind = "unknown"
    if not kind:
        return value
    return Masker().token(kind, value)


def _pick_result(
    kept: list[dict[str, Any]],
    args: Mapping[str, Any],
    last_sql: str,
    last_rows: list[dict[str, Any]],
    last_cols: list[str],
) -> tuple[str, list[dict[str, Any]], list[str]] | None:
    if not kept and not last_rows:
        return None
    chosen = kept[-1] if kept else {"sql": last_sql, "rows": last_rows, "cols": last_cols}
    raw_index = args.get("result")
    if isinstance(raw_index, int) and 0 <= raw_index < len(kept):
        chosen = kept[raw_index]
    raw_rows = chosen.get("rows") or []
    rows = [row for row in raw_rows if isinstance(row, dict)]
    cols = [str(c) for c in (chosen.get("cols") or [])]
    wanted = args.get("columns")
    if isinstance(wanted, list) and wanted:
        present = rows[0] if rows else {}
        names = [str(name) for name in wanted if str(name) in present or str(name) in cols]
        if names:
            rows = [{name: row.get(name) for name in names} for row in rows]
            cols = names
    return str(chosen.get("sql") or last_sql), rows, cols


def _semantic_concern(
    question: str, sql: str, rows: list[dict[str, Any]]
) -> str | None:
    from dms_executor.envelope import (
        _all_time_year_pad,
        _polarity_conflict_label,
        _should_demote_scalar_ask_got_ranking,
        _should_demote_shape_mismatch,
    )

    if _should_demote_shape_mismatch(question=question, sql=sql, rows=rows):
        return "shape_mismatch: the question asks for a breakdown and the SQL has no grouping"
    if _should_demote_scalar_ask_got_ranking(question=question, sql=sql, rows=rows):
        return "shape_mismatch: the question asks for one total and the SQL returns a ranking"
    inverted = _polarity_conflict_label(question=question, sql=sql)
    if inverted:
        return f"polarity_mismatch: the SQL filters for {inverted}"
    year = _all_time_year_pad(question, sql)
    if year:
        return f"year_unfiltered: the question names {year} and the SQL is not bounded to it"
    return None


def _figures_ok(text: str, rows: list[dict[str, Any]], question: str) -> bool:
    from dms_executor.plain_figures import numbers_backed

    return numbers_backed(text, rows, question)


_METRIC_TEXT_RE = re.compile(
    r"(?:[$£€¥]|\b(?:GBP|USD|RM|MYR|EUR)\b)\s*\d[\d,]*(?:\.\d+)?"
    r"|\b\d+(?:\.\d+)?\s*%"
    r"|\b\d{1,3}(?:,\d{3})+(?:\.\d+)?\b"
    r"|\b\d+\.\d{2,}\b",
    re.IGNORECASE,
)
_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")


def _col_tokens(name: str) -> set[str]:
    return {tok for tok in _TOKEN_SPLIT_RE.split(str(name).lower()) if tok}


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "").lstrip("$£€¥").rstrip("%")
        if not cleaned:
            return None
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


_PART_SPLIT_RE = re.compile(
    r"\band\b|\bas well as\b|[?？;；]|以及|还有", re.IGNORECASE
)
_PART_STOP = frozenset(
    """a an the is are was were be been do does did we our us you your they them their it its
    this that these those of for to in on at by with from as and or not no any all each
    which who whom whose what how much many still our me my i show give list please
    last quarter month year months years there here than then so if when also about""".split()
)
_CODE_ID_RE = re.compile(r"\b[A-Z]{2,}[A-Z0-9]*-\d+\b")
_IN_LIST_RE = re.compile(r"\bIN\s*\(([^()]*)\)", re.IGNORECASE)


def _table_evidence(sql: str) -> str:
    """Keep table names when the query returns whole records or counts that table.

    Otherwise remove table references, including comma joins and quoted names.
    """
    import sqlglot
    from sqlglot import exp

    try:
        tree = sqlglot.parse_one(sql) if sql else None
    except sqlglot.errors.SqlglotError:
        tree = None
    if tree is None:
        unparsed = re.sub(r"\border\s+by\b", " ", sql or "", flags=re.I)
        return re.sub(r"\b(?:from|join)\s+\S+", " ", unparsed, flags=re.I)
    whole = False
    counted = False
    if isinstance(tree, exp.Select):
        for projected in tree.expressions:
            if isinstance(projected, exp.Star) or (
                isinstance(projected, exp.Column) and isinstance(projected.this, exp.Star)
            ):
                whole = True
            if any(not isinstance(c.parent, exp.Window) for c in projected.find_all(exp.Count)):
                counted = True
    # Ordering columns do not show that a question part was answered.
    for order in list(tree.find_all(exp.Order)):
        order.pop()
    tables = list(tree.find_all(exp.Table))
    if whole:
        return tree.sql()
    removed: set[str] = set()
    for index, table in enumerate(tables):
        # A count describes only the table it counts, not tables joined to it.
        if counted and index == 0:
            continue
        removed.add(table.alias_or_name.lower())
        removed.add(table.name.lower())
        table.replace(exp.Null())
    kept_names = {
        t.alias_or_name.lower() for t in tree.find_all(exp.Table)
    } | {t.name.lower() for t in tree.find_all(exp.Table)}
    for column in tree.find_all(exp.Column):
        qualifier = column.table.lower()
        if qualifier and qualifier in removed and qualifier not in kept_names:
            column.set("table", None)
    return tree.sql()


def _part_terms(text: str) -> set[str]:
    terms: set[str] = set()
    for tok in _TOKEN_SPLIT_RE.split(text.lower()):
        if len(tok) < 3 or tok in _PART_STOP or tok.isdigit():
            continue
        terms.add(tok[:-1] if tok.endswith("s") and len(tok) > 4 else tok)
    return terms


def _missing_parts(
    question: str, sql: str, rows: list[dict[str, Any]], text: str
) -> list[str]:
    parts = [p for p in _PART_SPLIT_RE.split(question or "") if p and p.strip()]
    if len(parts) < 2:
        return []
    cols = " ".join(str(c) for c in (rows[0].keys() if rows else []))
    hay = " ".join([_table_evidence(sql or ""), cols.replace("_", " "), text or ""]).lower()
    hay_terms = _part_terms(hay)
    missing: list[str] = []
    for part in parts:
        terms = _part_terms(part)
        if len(terms) >= 2 and not (terms & hay_terms):
            missing.append(part.strip()[:80])
    return missing


def _missing_question_part(
    question: str, sql: str, rows: list[dict[str, Any]], text: str
) -> str | None:
    """A question with two parts needs evidence for both parts in the result."""
    missing = _missing_parts(question, sql, rows, text)
    if not missing:
        return None
    return (
        "missing_question_part: the question also asks '"
        + missing[0]
        + "', and the result has nothing for that part"
    )


def _dropped_id_list(sql: str, rows: list[dict[str, Any]]) -> list[str]:
    wanted: list[str] = []
    for m in _IN_LIST_RE.finditer(sql or ""):
        ids = _CODE_ID_RE.findall(m.group(1))
        if len(ids) >= 2:
            wanted.extend(ids)
    if not wanted or not rows:
        return []
    present = json.dumps(rows, default=str, ensure_ascii=False)
    missing = [i for i in dict.fromkeys(wanted) if i not in present]
    if not missing or len(missing) == len(set(wanted)):
        return []
    return missing


def _dropped_listed_ids(sql: str, rows: list[dict[str, Any]]) -> str | None:
    """Ids named in an IN list that do not appear in the result were dropped.

    Typical cause: the query starts from a related table, so an id with no
    matching rows disappears. Keep it with a LEFT JOIN or a UNION of the list.
    """
    missing = _dropped_id_list(sql, rows)
    if not missing:
        return None
    return (
        "dropped_listed_ids: "
        + ", ".join(missing)
        + " are in the SQL IN list but missing from the result; keep every listed id, "
        "with zero or none when it has no matching rows"
    )


def _answer_quality_concern(
    question: str,
    sql: str,
    rows: list[dict[str, Any]],
    text: str,
) -> str | None:
    """Generic completeness and numeric-consistency check before serving rows."""
    _ = (question, sql)
    if not rows:
        return None
    has_numeric = False
    for row in rows:
        for val in row.values():
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                has_numeric = True
                break
        if has_numeric:
            break
    # Completeness: flag entity-only rows only when the answer text itself cites
    # computed numeric figures (currency, percentages, formatted decimals) not in rows.
    if not has_numeric and _METRIC_TEXT_RE.search(text or ""):
        return (
            "incomplete_result: the answer cites numeric figures that are missing from "
            "the final rows; include the supporting numeric columns in the final SQL result"
        )
    # Consistency: only when a row has exactly one total, one count, and one per-unit average.
    for row in rows:
        totals: list[float] = []
        counts: list[float] = []
        avgs: list[float] = []
        for col, val in row.items():
            num = _as_number(val)
            if num is None:
                continue
            toks = _col_tokens(col)
            if toks & {"avg", "average", "mean", "per"}:
                avgs.append(num)
            elif toks & {"count", "cnt", "customers", "orders", "qty", "units"}:
                counts.append(num)
            elif toks & {"total", "revenue", "amount", "sales", "net"}:
                totals.append(num)
        if len(totals) == 1 and len(counts) == 1 and len(avgs) == 1:
            prod = counts[0] * avgs[0]
            denom = max(abs(totals[0]), 1.0)
            if abs(prod - totals[0]) / denom > 0.02:
                return (
                    "inconsistent_figures: count * per-unit average does not match "
                    "the total in the returned row; compute all parts over the same population"
                )
    return None


def _mark_unanswered(
    question: str, sql: str, rows: list[dict[str, Any]], text: str
) -> str:
    """Say openly which named part or listed id the served result does not answer."""
    notes = [part.strip(" ,;") for part in _missing_parts(question, sql, rows, text)]
    dropped = _dropped_id_list(sql, rows)
    if dropped:
        notes.append(", ".join(dropped))
    if not notes:
        return text
    return text.rstrip() + " Not answered: " + "; ".join(notes) + "."


def _abstain_incomplete(
    question: str,
    reason: str,
    *,
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    env = _abstain(
        question,
        "incomplete_or_inconsistent_result",
        "I could not verify a complete and consistent set of supporting figures "
        "for this answer, so I did not return partial figures.",
        space_id=space_id,
        session_id=session_id,
        route="playbook",
        include_reason=True,
    )
    env["assumptions"] = [reason]
    return env


def _rows_sentence(rows: list[dict[str, Any]], cols: list[str]) -> str:
    if not rows:
        return "No rows matched."
    from dms_executor.plain_figures import narrative_from_rows

    text = narrative_from_rows(rows).strip()
    if text:
        return text
    if len(rows) == 1 and len(rows[0]) == 1:
        return str(next(iter(rows[0].values())))
    _ = cols
    return f"{len(rows)} rows."


def _served(
    question: str,
    *,
    text: str,
    sql: str,
    rows: list[dict[str, Any]],
    space_id: str | None,
    session_id: str | None,
    mapped: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    from dms_core.ids import mint_id

    from dms_executor.envelope import build_answer_envelope

    shown = _mask_rows(
        rows,
        list(rows[0]) if rows else [],
        mapped=mapped or {},
        sql=sql,
    )
    answer_id = mint_id("ans")
    env = build_answer_envelope(
        answer_id=answer_id,
        text=text,
        badge=BADGE,
        abstained=False,
        sql_used=sql,
        rows=shown,
        values=shown,
        space_id=space_id,
        session_id=session_id,
        question=question,
        ask_mode="live",
        route="sql",
        audit_id=answer_id,
        judged=True,
    )
    env["provenance"] = "ai"
    return _stamp(env)


def _ask_back(
    question: str,
    text: str,
    *,
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    env = _abstain(question, "playbook_ask_back", text, space_id=space_id, session_id=session_id)
    env["clarify"] = {"question": text, "blocks": False}
    return env


def _abstain(
    question: str,
    reason: str,
    text: str,
    *,
    space_id: str | None,
    session_id: str | None,
    route: str = "abstain",
    include_reason: bool = False,
) -> dict[str, Any]:
    from dms_core.ids import mint_id

    from dms_executor.abstain import build_abstain

    env = build_abstain(
        reason=reason,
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
        route=route,
        abstain_reason=reason if include_reason else None,
    )
    return _stamp(env)


def _run_rows(
    sql: str,
    *,
    warehouse: Path,
    dialect: str,
    mapped: Mapping[str, Any],
) -> tuple[list[dict[str, Any]] | None, str | None, list[str]]:
    catalog = mapped.get("catalog") if isinstance(mapped, Mapping) else None
    if catalog is not None:
        from dms_executor.inplace_query import InplaceQueryError, execute_space_sql

        try:
            result = execute_space_sql(sql, catalog)
        except InplaceQueryError as exc:
            if exc.code == "source_connection_lost":
                try:
                    result = execute_space_sql(sql, catalog)
                except InplaceQueryError as retry_exc:
                    detail = (retry_exc.detail or retry_exc.code).strip()
                    return None, f"{retry_exc.code}: {detail}"[:400], []
            else:
                detail = (exc.detail or exc.code).strip()
                return None, f"{exc.code}: {detail}"[:400], []
        except Exception as exc:
            from dms_executor.plain_path import database_error

            return None, database_error(exc, sql, dialect), []
        rows = [dict(row) for row in result.rows]
        return rows, None, [str(c) for c in result.columns]
    from dms_executor.plain_path import _execute

    executed, problem = _execute(warehouse, dialect, sql, store=False)
    if problem or executed is None:
        return None, problem or "execute_failed", []
    rows = [dict(row) for row in (executed.get("rows") or []) if isinstance(row, Mapping)]
    cols = [str(c) for c in (executed.get("columns") or [])]
    return rows, None, cols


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
