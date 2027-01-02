"""Plain-first ask path. On only when DMS_PLAIN_FIRST is the digit 1.

One model call in the shape plain Claude uses: a system instruction to return one
read-only SELECT, and a user message with the schema, the company rules and the
question. The statement runs through the same read-only checks as the playbook
loop. Deterministic checks then look at the result. Only a concrete failure gets
one repair call that carries the check message. If the repair does not pass, the
first result is served with the failed check stated in the answer.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

FLAG = "DMS_PLAIN_FIRST"

SYSTEM = (
    "You are an expert {engine} SQL analyst. Given a {engine} schema, sample rows, "
    "optional company rules/SOPs, and a business question, output ONLY one valid "
    "read-only {engine} SELECT query wrapped in a sql code block that computes the "
    "exact answer following all company rules. Only if the database genuinely does "
    "not contain the required data (for example, asking for product cost/margin when "
    "no cost column exists, or asking for a company rule/threshold/target that is not "
    "provided in the prompt or database), output ONLY: REFUSE: <short reason>. "
    "Otherwise always write the SQL."
)

Chat = Callable[..., dict[str, Any]]

_FENCE = re.compile(r"```(?:sql|duckdb)?\s*(.*?)\s*```", re.S | re.I)
_START = re.compile(r"\b(WITH|SELECT)\b.*", re.S | re.I)


def enabled() -> bool:
    return os.environ.get(FLAG, "").strip() == "1"


def extract_sql(text: str) -> tuple[str | None, str | None]:
    """The SQL in a reply, or the refusal reason."""
    t = (text or "").strip()
    if t.upper().startswith("REFUSE:"):
        return None, t[7:].strip() or "refused"
    m = _FENCE.search(t)
    cand = m.group(1).strip() if m else ""
    if not cand:
        m2 = _START.search(t)
        cand = m2.group(0).strip() if m2 else ""
    if not cand:
        return None, "no_sql_in_reply"
    if cand.upper().startswith("REFUSE:"):
        return None, cand[7:].strip() or "refused"
    return cand.rstrip(";"), None


def _rules_text(book: Mapping[str, Any]) -> str:
    chunks: list[str] = []
    for rule in book.get("all_rules") or book.get("rules") or []:
        if isinstance(rule, Mapping):
            text = str(rule.get("text") or rule.get("quote") or "").strip()
            if text:
                chunks.append(text)
    for doc in book.get("documents") or []:
        if isinstance(doc, Mapping) and str(doc.get("text") or "").strip():
            chunks.append(str(doc["text"]).strip())
    return "\n\n".join(dict.fromkeys(chunks))


def schema_prompt(
    mapped: Mapping[str, Any],
    *,
    warehouse: Path,
    dialect: str,
) -> str:
    """Plain Claude's schema block: columns, row count, and up to three sample rows."""
    from dms_executor.playbook_agent import _column_kind, _mask_value, _run_rows

    tables = mapped.get("tables") or {}
    if not isinstance(tables, Mapping):
        return ""
    blocks: list[str] = []
    for _key, info in sorted(tables.items(), key=lambda item: str(item[0])):
        if not isinstance(info, Mapping):
            continue
        name = str(info.get("name") or "")
        if not name:
            continue
        cols = [c for c in (info.get("columns") or []) if isinstance(c, Mapping)]
        col_lines = ", ".join(f"{c.get('name')} {c.get('type')}" for c in cols)
        quoted = '"' + name.replace('"', '""') + '"'
        count_rows, problem, _cols = _run_rows(
            "SELECT COUNT(*) AS n FROM " + quoted,
            warehouse=warehouse,
            dialect=dialect,
            mapped=mapped,
        )
        count = ""
        if not problem and count_rows:
            count = str(next(iter(count_rows[0].values())))
        sample, problem, sample_cols = _run_rows(
            "SELECT * FROM " + quoted + " LIMIT 3",
            warehouse=warehouse,
            dialect=dialect,
            mapped=mapped,
        )
        lines: list[str] = []
        if not problem and sample:
            names = sample_cols or [str(c.get("name") or "") for c in cols]
            for row in sample[:3]:
                shown = {}
                for col in names:
                    value = row.get(col)
                    kind = _column_kind(str(col), [value], name)
                    masked = _mask_value(str(col), value, kind=kind)
                    shown[str(col)] = None if masked is None else str(masked)[:60]
                lines.append("  " + str(shown))
        head = f"TABLE {name}"
        if count != "":
            head += f" ({count} rows)"
        blocks.append(
            head
            + f": {col_lines}"
            + "\n-- Sample rows (up to 3):\n"
            + "\n".join(lines)
        )
    return "\n\n".join(blocks)


def user_prompt(schema: str, rules: str, question: str, database: str = "") -> str:
    parts = []
    if database:
        parts.append("Database: " + database)
    parts.append("Schema:\n" + schema)
    if rules:
        parts.append("Company Rules / SOPs:\n" + rules)
    parts.append("Question: " + question)
    return "\n\n".join(parts)


def checks(
    question: str, sql: str, rows: list[dict[str, Any]], text: str
) -> list[str]:
    """Concrete failures of a result that ran. Empty when every check passes."""
    from dms_executor.playbook_agent import (
        _dropped_listed_ids,
        _figures_ok,
        _missing_parts,
        _semantic_concern,
    )

    found: list[str] = []
    if not rows:
        return found
    semantic = _semantic_concern(question, sql, rows)
    if semantic:
        found.append(semantic)
    dropped = _dropped_listed_ids(sql, rows)
    if dropped:
        found.append(dropped)
    for part in _missing_parts(question, sql, rows, text):
        found.append("missing_question_part: the result has nothing for '" + part + "'")
    if not _figures_ok(text, rows, question):
        found.append("figure_not_in_rows: the answer states a figure the rows do not contain")
    return found


def run_plain_first(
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
) -> dict[str, Any]:
    from dms_executor import playbook_agent as pa
    from dms_executor.playbook import load

    mapped = pa._mapped_for_space(
        warehouse,
        grantable,
        dialect=dialect,
        space_id=space_id,
        ontology_items=ontology_items,
        asker=asker,
        secret_resolver=secret_resolver,
    )
    schema = schema_prompt(
        mapped, warehouse=warehouse, dialect=dialect or str(mapped.get("dialect") or "")
    )
    book = load(space_id, schema_text="", ontology_text="")
    engine = pa.engine_name(mapped, dialect)
    system = SYSTEM.format(engine=engine or "SQL")
    caller = chat if chat is not None else pa._default_chat
    dialect_name = dialect or str(mapped.get("dialect") or "")

    def ask(messages: list[dict[str, Any]]) -> str:
        reply = caller(messages, tools=None)
        pa._note_call(reply)
        return pa._text_of(reply)

    def attempt(
        sql: str,
    ) -> tuple[str | None, list[dict[str, Any]], list[str], str, str, str]:
        statement = (sql or "").strip()
        if not statement:
            return "sql_failed: empty_sql", [], [], "", "", ""
        catalog = mapped.get("catalog") if isinstance(mapped, Mapping) else None
        if catalog is None:
            from dms_executor.ai_floor_direct import check_sql

            why = check_sql(statement, dialect_name, grantable)
            if why:
                return "sql_failed: " + str(why), [], [], statement, "", ""
        from dms_executor.inplace_query import (
            _plain_first_execute,
            _plain_first_join,
            _plain_first_repeat,
        )

        token = _plain_first_execute.set(True)
        join_token = _plain_first_join.set("")
        repeat_token = _plain_first_repeat.set("")
        try:
            if catalog is not None:
                from dms_executor.inplace_query import InplaceQueryError, validate_space_sql

                try:
                    validate_space_sql(statement, catalog)
                except InplaceQueryError as exc:
                    return "sql_failed: " + str(exc.code), [], [], statement, "", ""
            rows_raw, problem, cols = pa._run_rows(
                statement, warehouse=warehouse, dialect=dialect_name, mapped=mapped
            )
        finally:
            join_why = _plain_first_join.get()
            repeat_why = _plain_first_repeat.get()
            _plain_first_repeat.reset(repeat_token)
            _plain_first_join.reset(join_token)
            _plain_first_execute.reset(token)
        if problem or rows_raw is None:
            return (
                "sql_failed: " + str(problem or "execute_failed"),
                [],
                [],
                statement,
                "",
                "",
            )
        rows = [row for row in rows_raw if isinstance(row, dict)]
        shown = pa._mask_rows(rows, cols, mapped=mapped, sql=statement)
        text = pa._rows_sentence(shown, cols)
        from dms_executor.plain_first_joins import unsupported_join_reason

        catalog_for_join = mapped.get("catalog") if isinstance(mapped, Mapping) else None
        join_why = unsupported_join_reason(
            statement,
            catalog_for_join if isinstance(catalog_for_join, Mapping) else None,
            join_why,
        )
        return None, shown, cols, text, join_why, repeat_why

    base = [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": user_prompt(schema, _rules_text(book), question, space_id or ""),
        },
    ]
    try:
        first = ask(base)
    except Exception as exc:
        if pa._provider_failure(exc):
            return pa._provider_failed(
                question, space_id=space_id, session_id=session_id,
                reason=pa._provider_reason(exc),
            )
        raise

    sql, refusal = extract_sql(first)
    plain: dict[str, Any] | None = None
    failures: list[str] = []
    if refusal and first.strip().upper().startswith("REFUSE:"):
        return pa._abstain(
            question,
            "plain_first_refused",
            refusal,
            space_id=space_id,
            session_id=session_id,
        )
    if refusal:
        failures = ["no_sql: " + refusal]
    else:
        problem, rows, cols, text, join_why, repeat_why = attempt(str(sql))
        if problem:
            failures = [problem]
        else:
            plain = {
                "sql": str(sql),
                "rows": rows,
                "cols": cols,
                "text": text,
                "join": join_why,
                "repeat": repeat_why,
            }
            failures = checks(question, str(sql), rows, text)
            if repeat_why:
                failures.append("repeated_input: " + repeat_why)
    if not failures and plain is not None:
        return _serve(question, plain, space_id, session_id, None)

    repair = (
        "The previous reply did not pass a check.\n"
        + "\n".join(failures)
        + "\nPrevious reply:\n"
        + first[:4000]
        + "\nWrite one corrected read-only SELECT that fixes this, and output ONLY that query "
        "in a sql code block."
    )
    fixed: dict[str, Any] | None = None
    try:
        second = ask(
            base
            + [
                {"role": "assistant", "content": first},
                {"role": "user", "content": repair},
            ]
        )
    except Exception:
        second = ""
    sql2, refusal2 = extract_sql(second) if second else (None, "no_reply")
    if sql2:
        problem2, rows2, cols2, text2, join_why2, repeat_why2 = attempt(sql2)
        if not problem2:
            fixed = {
                "sql": sql2,
                "rows": rows2,
                "cols": cols2,
                "text": text2,
                "join": join_why2,
                "repeat": repeat_why2,
            }
            repair_failures = checks(question, sql2, rows2, text2)
            if repeat_why2:
                repair_failures.append("repeated_input: " + repeat_why2)
            if not repair_failures:
                return _serve(question, fixed, space_id, session_id, None)
            if plain is None:
                failures = repair_failures
    chosen = plain or fixed
    note = "Check not passed: " + "; ".join(failures) + "."
    if chosen is None:
        env = pa._abstain(
            question,
            "plain_first_no_result",
            "No query returned a result. " + note,
            space_id=space_id,
            session_id=session_id,
        )
        failed_sql = str(sql2 or sql or "")
        if failed_sql:
            env["sql_used"] = failed_sql
        env["judged"] = False
        return env
    return _serve(question, chosen, space_id, session_id, note)


def _serve(
    question: str,
    result: Mapping[str, Any],
    space_id: str | None,
    session_id: str | None,
    note: str | None,
) -> dict[str, Any]:
    from dms_executor import playbook_agent as pa

    text = str(result["text"])
    if note:
        text = text.rstrip() + " " + note
    env = pa._served(
        question,
        text=text,
        sql=str(result["sql"]),
        rows=list(result["rows"]),
        space_id=space_id,
        session_id=session_id,
    )
    env["plan_origin"] = "plain_first"
    env["plain_first"] = True
    failed = bool(note)
    if env.get("abstained") and _figure_withheld(env) and result.get("rows"):
        env = _serve_rows_without_withholding(
            question, result, space_id, session_id, note
        )
        env["plan_origin"] = "plain_first"
        env["plain_first"] = True
        failed = True
        env["text"] = str(env.get("text") or "").rstrip() + (
            " Check not passed: a figure derived from the rows was not withheld."
        )
    join_why = str(result.get("join") or "")
    repeat_why = str(result.get("repeat") or "")
    if repeat_why and "repeated_input" not in str(env.get("text") or ""):
        env["text"] = str(env.get("text") or "").rstrip() + (
            " Check not passed: repeated_input: " + repeat_why + "."
        )
        failed = True
    if join_why:
        env["judged"] = False
        env["join_verified"] = False
        env["text"] = str(env.get("text") or "").rstrip() + (
            " Join not verified: " + join_why + "."
        )
        failed = True
    else:
        env["join_verified"] = True
    if failed:
        env["judged"] = False
    return env


def _figure_withheld(env: Mapping[str, Any]) -> bool:
    blob = " ".join(str(a) for a in (env.get("assumptions") or []))
    return any(
        token in blob
        for token in (
            "ONTOLOGY-AUDIT-01",
            "withheld (E4)",
            "withheld (E14",
        )
    )


def _serve_rows_without_withholding(
    question: str,
    result: Mapping[str, Any],
    space_id: str | None,
    session_id: str | None,
    note: str | None,
) -> dict[str, Any]:
    """Serve the executed rows when a derived figure would otherwise be withheld."""
    from dms_executor import playbook_agent as pa

    rows = list(result["rows"])
    text = f"I found {len(rows)} results; the table lists all of them."
    if note:
        text = text.rstrip() + " " + note
    return pa._served(
        question,
        text=text,
        sql=str(result["sql"]),
        rows=rows,
        space_id=space_id,
        session_id=session_id,
    )
