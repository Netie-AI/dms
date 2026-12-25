"""Question to a saved modelling run. OpenVault plans and explains.

A run belongs to one Space and one actor. The planner sees only the
Space's granted tables, with PII columns left out. The harness checks the
SQL reads granted tables only, names no PII column, and groups source rows:
the outermost SELECT is run with ``COUNT(*)`` added, and every result row
must cover at least ``MIN_GROUP_ROWS`` source rows. Then it fits in
``ml_fit``. Raw rows are not put in the planner prompt or the insight
prompt, and the card keeps aggregate metrics only. Credentials stay in
OpenVault: the chat call sends a role only.

ponytail: runs are JSON files under DMS_ML_STUDIO_DIR with one process
lock. Swap: the same JSON records in the dms schema once a second API
worker shares runs. Upgrade: a file lock when more than one worker shares
the directory.
ponytail: at most ``MAX_ACTIVE_RUNS`` runs work at once per process. A run
past ``RUN_SECONDS`` reads as failed ``time_budget`` and its late result is
dropped. The thread still holds its slot until it returns: Python cannot
stop it, and the warehouse read has no statement timeout here.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
import uuid
from contextvars import copy_context
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dms_executor.ml_fit import (
    MAX_ROWS,
    TASKS,
    enabled,
    extensions,
    fit_frame,
    register_task,
)

__all__ = [
    "enabled",
    "execute_run",
    "extensions",
    "insight_messages",
    "plan_messages",
    "read_run",
    "RunBusy",
    "register_task",
    "start_run",
]

_LOCK = threading.Lock()
#: Runs working at once in this process. A POST past it is refused, not queued.
MAX_ACTIVE_RUNS = 2
_SLOTS = threading.BoundedSemaphore(MAX_ACTIVE_RUNS)
#: Wall-clock budget for one run: plan, read, fit, and insight.
RUN_SECONDS = 120.0
#: Every result row must aggregate at least this many source rows.
MIN_GROUP_ROWS = 5
GROUP_ROWS_COLUMN = "_ml_group_rows"
_OPEN = {"queued", "running"}
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SCHEMA_SQL = """
SELECT table_schema, table_name, column_name, data_type
FROM information_schema.columns
WHERE table_schema NOT IN ('information_schema', 'pg_catalog')
ORDER BY table_schema, table_name, ordinal_position
"""
_PLAN_SYSTEM = (
    "You plan one modelling job from a question and a schema map. "
    "Reply with one JSON object and nothing else. "
    "Keys: task, target, features, time_column, season, sql, candidates. "
    "task is forecast, classification, regression, or clustering. "
    "sql is one read-only SELECT that aggregates in the database. "
    "It must use SUM, AVG, COUNT, MIN, or MAX. "
    "The outermost SELECT must GROUP BY the source rows, and every group must "
    f"cover at least {MIN_GROUP_ROWS} source rows. Do not group by a key or a "
    "per-person column. "
    "Use only tables and columns from the schema. Do not include cell values. "
    "candidates is a subset of the allowed models. "
    "forecast: seasonal_naive, ets, gboost_lag. "
    "classification: logistic, gboost, rf. "
    "regression: linear, gboost, rf. "
    "clustering: kmeans. "
    "Reinforcement learning is out of scope."
)
_INSIGHT_SYSTEM = (
    "You explain a finished model comparison. Use only the numbers in the JSON. "
    "Do not invent a metric, a row, or a result. Do not say PASS. "
    "If proven_solution is false, say it is not a proven solution. "
    "Write one short paragraph."
)


def default_chat(role: str, messages: list[dict[str, str]], timeout: float) -> dict[str, Any]:
    """OpenVault chat. The body is role and messages. Routing stays in OpenVault."""
    from dms_executor.ai_floor_direct import ov_chat

    return ov_chat(role, messages, timeout=timeout)


def store_dir() -> Path:
    raw = os.environ.get("DMS_ML_STUDIO_DIR")
    path = Path(raw) if raw else Path(tempfile.gettempdir()) / "dms_ml_studio"
    path.mkdir(parents=True, exist_ok=True)
    return path


class RunBusy(RuntimeError):
    """``MAX_ACTIVE_RUNS`` runs are already working. Nothing was queued."""


def start_run(
    *,
    question: str,
    space_id: str,
    actor: str | None = None,
    event_id: str | None = None,
    chat: Any = None,
    inline: bool = False,
) -> dict[str, Any]:
    """Start a run in a free slot and return the record. The fit continues in the background."""
    if not enabled():
        raise PermissionError("flag_off")
    if not _SLOTS.acquire(blocking=False):
        raise RunBusy("ml_studio_busy")
    run_id = uuid.uuid4().hex
    doc = {
        "run_id": run_id,
        "status": "queued",
        "question": question,
        "space_id": space_id,
        "actor": actor or "",
        "card": None,
        "error": None,
        "created": _now(),
        "deadline_epoch": time.time() + RUN_SECONDS,
    }
    try:
        _write(run_id, doc)
    except BaseException:
        _SLOTS.release()
        raise

    def work() -> None:
        try:
            _finish_if_open(run_id, status="running")
            card = execute_run(
                question=question,
                space_id=space_id,
                actor=actor,
                event_id=event_id,
                chat=chat or default_chat,
            )
            status = str(card.get("status") or "failed")
            if status not in {"succeeded", "refused", "failed"}:
                status = "failed"
            _finish_if_open(run_id, status=status, card=card, finished=_now())
        except Exception as exc:  # noqa: BLE001 - store the class, never the text
            _finish_if_open(run_id, status="failed", error=type(exc).__name__, finished=_now())
        finally:
            _SLOTS.release()

    if inline:
        work()
    else:
        try:
            # As the person who started it: the grants are read inside the run.
            threading.Thread(
                target=copy_context().run, args=(work,), name="dms-ml-studio", daemon=True
            ).start()
        except BaseException:
            _SLOTS.release()
            raise
    found = _load(run_id)
    return found or doc


def read_run(run_id: str, *, actor: str | None, space_id: str) -> dict[str, Any] | None:
    """The run, only for the actor and Space that started it. Otherwise None.

    A run still open past its deadline is closed as failed ``time_budget``.
    """
    doc = _load(run_id)
    if doc is None:
        return None
    if str(doc.get("actor") or "") != str(actor or "") or doc.get("space_id") != space_id:
        return None
    if doc.get("status") in _OPEN and time.time() > float(doc.get("deadline_epoch") or 0):
        _finish_if_open(
            run_id,
            status="failed",
            error=None,
            card=_failed("time_budget"),
            finished=_now(),
        )
        doc = _load(run_id) or doc
    return doc


def _load(run_id: str) -> dict[str, Any] | None:
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        return None
    path = store_dir() / f"{run_id}.json"
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


def granted_tables(space_id: str, warehouse: Path) -> set[str]:
    """The Space's grant set, from the ask path's own resolver. Lowercased."""
    from dms_executor import Executor

    found = Executor(cortex=None, warehouse_path=warehouse).grantable_tables(space_id=space_id)
    return {str(name).lower() for name in found}


def execute_run(
    *,
    question: str,
    space_id: str,
    actor: str | None = None,
    event_id: str | None = None,
    chat: Any = None,
) -> dict[str, Any]:
    """Plan, aggregate, fit, and ask for a paragraph. No raw rows leave the process."""
    talk = chat or default_chat
    if not enabled():
        return _refused("flag_off")
    deadline = time.monotonic() + RUN_SECONDS
    from dms_executor.demo_warehouse import warehouse_path

    path = warehouse_path()
    if not path.is_file():
        return _refused("warehouse_missing")
    try:
        granted = granted_tables(space_id, path)
    except Exception:  # noqa: BLE001 - an unread grant grants nothing
        return _refused("grant_unread")
    if not granted:
        return _refused("no_granted_table")
    schema, known, pii, err = describe_schema(path, granted)
    if err:
        return _failed(err)
    if not schema:
        return _refused("no_granted_table")
    plan, why = plan_job(question, schema, talk, deadline=deadline)
    if why or plan is None:
        return _refused(why or "plan_invalid")
    sql = str(plan["sql"])
    checked = check_model_sql(sql, known, pii)
    if checked:
        return _refused(checked)
    counted = grain_sql(sql)
    if counted is None:
        return _refused("row_level_grain")
    if time.monotonic() > deadline:
        return _refused("time_budget")
    from dms_executor.demo_warehouse import SERVING_DIALECT
    from dms_executor.pay_totals import is_withheld, pay_withheld
    from dms_executor.sql_loop import run_readonly

    fetched, sql_err = run_readonly(_cap_sql(counted), path, grants=set(known))
    if sql_err:
        return _failed(_safe_code(sql_err))
    rows = fetched or []
    if len(rows) > MAX_ROWS:
        return _refused("row_budget")
    rows, grain_why = _drop_group_counts(rows)
    if grain_why:
        return _refused(grain_why)
    columns_of: dict[str, list[str]] = {}
    for col in schema:
        names = columns_of.setdefault(col["table_name"], [])
        names.append(col["column_name"])
        columns_of[f"{col['table_schema']}.{col['table_name']}"] = names

    def probe(statement: str) -> list[list[Any]]:
        got, _ = run_readonly(statement, path, grants=set(known))
        return [list(row.values()) for row in got or []]

    names = list(rows[0]) if rows else []
    held = pay_withheld(sql, columns_of, names, probe, dialect=SERVING_DIALECT)
    if any(
        is_withheld(held[m.casefold()], row[m])
        for row in rows
        for m in names
        if m.casefold() in held
    ):
        return _refused("pii_column")
    columns, frame = _frame(rows)
    leaked = _result_pii(columns, frame)
    if leaked:
        return _refused(leaked)
    if time.monotonic() > deadline:
        return _refused("time_budget")
    card = fit_frame(
        task=str(plan["task"]),
        columns=columns,
        rows=frame,
        target=plan.get("target") or None,
        features=list(plan.get("features") or []),
        time_column=plan.get("time_column") or None,
        season=int(plan.get("season") or 12),
    )
    card["planner_candidates"] = list(plan.get("candidates") or [])
    card["audit"] = {
        "action": "studio.ml_run",
        "actor": actor or "",
        "space_id": space_id,
        "question_sha256": hashlib.sha256(question.encode()).hexdigest(),
        "sql_sha256": hashlib.sha256(sql.encode()).hexdigest(),
        "row_count": card.get("row_count"),
        "task": card.get("task"),
        "proven_solution": card.get("proven_solution"),
        "gate_event_id": event_id,
    }
    if time.monotonic() > deadline:
        card["insights"] = None
        card["insights_status"] = "time_budget"
        return card
    return apply_insight(card, talk, timeout=min(20.0, max(1.0, deadline - time.monotonic())))


def describe_schema(
    path: Path, granted: set[str]
) -> tuple[list[dict[str, str]], set[str], set[str], str | None]:
    """Granted columns for the planner, the granted table names, and PII column names.

    A column the PII classifier names is not shown to the planner and is
    refused if the SQL names it. A table outside ``granted`` is not shown.
    """
    from dms_core.pii import classify_column, column_is_pii

    from dms_executor.sql_loop import run_readonly

    rows, err = run_readonly(_SCHEMA_SQL, path)
    if err:
        return [], set(), set(), _safe_code(err)
    allowed = {name.lower() for name in granted}
    compact: list[dict[str, str]] = []
    known: set[str] = set()
    pii: set[str] = set()
    for row in rows or []:
        schema = str(row.get("table_schema") or "")
        table = str(row.get("table_name") or "")
        column = str(row.get("column_name") or "")
        if not table or not column:
            continue
        qualified = f"{schema}.{table}".lower()
        bare_ok = table.lower() in allowed and schema.lower() in {"", "main"}
        if qualified not in allowed and not bare_ok:
            continue
        known.add(qualified)
        if bare_ok:
            known.add(table.lower())
        # A pay column may be planned over: the statement is then held to pay
        # totals over several people, the same rule the ask applies.
        if column_is_pii(column, table=table) and classify_column(column, [], table=table) != "pay":
            pii.add(column.lower())
            continue
        if len(compact) >= 500:
            continue
        compact.append(
            {
                "table_schema": schema,
                "table_name": table,
                "column_name": column,
                "data_type": str(row.get("data_type") or ""),
            }
        )
    return compact, known, pii, None


def plan_messages(question: str, schema: list[dict[str, str]]) -> list[dict[str, str]]:
    lines = [
        f"{row['table_schema']}.{row['table_name']}.{row['column_name']} {row['data_type']}"
        for row in schema[:400]
    ]
    text = "\n".join(lines)
    if len(text) > 16000:
        text = text[:16000]
    if len(schema) > 400:
        text += f"\n({len(schema) - 400} columns omitted)"
    user = f"SCHEMA:\n{text}\n\nQUESTION:\n{question}"
    return [
        {"role": "system", "content": _PLAN_SYSTEM},
        {"role": "user", "content": user},
    ]


def plan_job(
    question: str,
    schema: list[dict[str, str]],
    chat: Any,
    *,
    deadline: float | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Ask the model for a plan. A bad reply is refused. The question is not parsed."""
    messages = plan_messages(question, schema)
    for attempt in range(2):
        timeout = 30.0
        if deadline is not None:
            timeout = min(timeout, deadline - time.monotonic())
            if timeout <= 0:
                return None, "time_budget"
        try:
            reply = chat("reason", messages, timeout=timeout)
        except Exception:  # noqa: BLE001
            return None, "model_unreachable"
        parsed = _parse_json(_content(reply))
        if parsed is None:
            if attempt == 0:
                messages = [
                    {"role": "system", "content": _PLAN_SYSTEM},
                    {
                        "role": "user",
                        "content": (
                            messages[1]["content"]
                            + "\n\nThe last reply was not one JSON object. "
                            + "Reply with the JSON object only."
                        ),
                    },
                ]
                continue
            return None, "plan_invalid"
        why = _validate_plan(parsed)
        if why:
            return None, why
        return parsed, None
    return None, "plan_invalid"


def check_model_sql(sql: str, known: set[str], pii_columns: set[str] | None = None) -> str | None:
    """None when the statement is one aggregated read over granted tables with no PII column.

    ``known`` is the granted set. The source rows behind each result row are
    counted at run time through ``grain_sql``. This refuses only what the
    text shows.
    """
    from dms_executor.ai_floor_direct import check_sql
    from dms_executor.demo_warehouse import SERVING_DIALECT

    why = check_sql(sql, SERVING_DIALECT, {name.lower() for name in known})
    if why:
        if why.startswith("sql_not_analyzable"):
            return "sql_not_analyzable"
        if why.startswith("ungranted"):
            return "unknown_table"
        return why
    import sqlglot
    from sqlglot import exp

    try:
        tree = sqlglot.parse_one(sql, read=SERVING_DIALECT)
    except Exception:  # noqa: BLE001
        return "sql_not_analyzable"
    if tree is None or not any(True for _ in tree.find_all(exp.AggFunc)):
        return "not_aggregated"
    blocked = {name.lower() for name in pii_columns or ()}
    if blocked and any(col.name.lower() in blocked for col in tree.find_all(exp.Column)):
        return "pii_column"
    if not isinstance(tree, exp.Select):
        return "row_level_grain"
    for projection in tree.expressions:
        if projection.alias_or_name.lower() == GROUP_ROWS_COLUMN:
            return "plan_invalid"
        for star in projection.find_all(exp.Star):
            if star.find_ancestor(exp.AggFunc) is None:
                return "row_level_grain"
    return None


def grain_sql(sql: str) -> str | None:
    """The statement with ``COUNT(*) AS _ml_group_rows`` added to the outermost SELECT.

    On a grouped SELECT it counts the source rows in each group. On an
    ungrouped one it turns the read into one aggregate row, or a database
    error. None when the statement is not one SELECT.
    """
    import sqlglot
    from sqlglot import exp

    from dms_executor.demo_warehouse import SERVING_DIALECT

    try:
        tree = sqlglot.parse_one(sql, read=SERVING_DIALECT)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(tree, exp.Select):
        return None
    counted = tree.copy()
    counted.select(exp.alias_(exp.Count(this=exp.Star()), GROUP_ROWS_COLUMN), copy=False)
    return counted.sql(dialect=SERVING_DIALECT)


def _drop_group_counts(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str | None]:
    """Refuse when a result row covers fewer than ``MIN_GROUP_ROWS`` source rows."""
    out: list[dict[str, Any]] = []
    for row in rows:
        raw = row.get(GROUP_ROWS_COLUMN)
        try:
            count = int(raw) if raw is not None else 0
        except (TypeError, ValueError):
            count = 0
        if count < MIN_GROUP_ROWS:
            return [], "row_level_grain"
        out.append({key: value for key, value in row.items() if key != GROUP_ROWS_COLUMN})
    return out, None


def _result_pii(columns: list[str], frame: list[list[Any]]) -> str | None:
    """A result column the PII classifier names, by its name or its text cells."""
    from dms_core.pii import column_is_pii

    for index, column in enumerate(columns):
        texts = [row[index] for row in frame[:200] if isinstance(row[index], str)]
        if column_is_pii(column, texts):
            return "pii_column"
    return None


def insight_messages(card: dict[str, Any]) -> list[dict[str, str]]:
    """Metric JSON only. Rows, SQL, and the question stay out of this prompt."""
    payload = {
        "task": card.get("task"),
        "proven_solution": card.get("proven_solution"),
        "winner": card.get("winner"),
        "baseline": card.get("baseline"),
        "result_metric": card.get("result_metric"),
        "baseline_metric": card.get("baseline_metric"),
        "models": [
            {
                "name": row.get("name"),
                "held_out": row.get("held_out"),
                "selection": row.get("selection"),
            }
            for row in card.get("models") or []
            if isinstance(row, dict)
        ],
        "row_count": card.get("row_count"),
        "leakage": (card.get("eda") or {}).get("leakage"),
        "status": card.get("status"),
        "reason": card.get("reason"),
    }
    return [
        {"role": "system", "content": _INSIGHT_SYSTEM},
        {"role": "user", "content": json.dumps(payload, sort_keys=True, default=str)},
    ]


def apply_insight(card: dict[str, Any], chat: Any, *, timeout: float = 20.0) -> dict[str, Any]:
    if card.get("status") not in {"succeeded", "refused"}:
        card["insights"] = None
        card["insights_status"] = "not_run"
        return card
    try:
        reply = chat("summarize", insight_messages(card), timeout=timeout)
    except Exception:  # noqa: BLE001
        card["insights"] = None
        card["insights_status"] = "model_unreachable"
        return card
    text = _content(reply).strip()
    if not text:
        card["insights"] = None
        card["insights_status"] = "empty_reply"
        return card
    card["insights"] = text[:2000]
    card["insights_status"] = "ok"
    return card


def _validate_plan(obj: dict[str, Any]) -> str | None:
    task = obj.get("task")
    if task == "reinforcement" or task not in TASKS:
        return "task_out_of_scope"
    sql = obj.get("sql")
    if not isinstance(sql, str) or not sql.strip():
        return "plan_invalid"
    target = obj.get("target") or ""
    if target and not _IDENT.fullmatch(str(target)):
        return "plan_invalid"
    time_column = obj.get("time_column") or ""
    if time_column and not _IDENT.fullmatch(str(time_column)):
        return "plan_invalid"
    features = obj.get("features") or []
    if not isinstance(features, list) or any(not _IDENT.fullmatch(str(name)) for name in features):
        return "plan_invalid"
    season = obj.get("season", 12)
    if season is None:
        season = 12
    if isinstance(season, float) and season.is_integer():
        season = int(season)
    if isinstance(season, bool) or not isinstance(season, int) or not 2 <= season <= 52:
        return "plan_invalid"
    obj["season"] = season
    obj["target"] = str(target)
    obj["time_column"] = str(time_column)
    obj["features"] = [str(name) for name in features]
    candidates = obj.get("candidates") or []
    if not isinstance(candidates, list):
        return "plan_invalid"
    obj["candidates"] = [str(name) for name in candidates if isinstance(name, str)]
    if task == "clustering":
        obj["target"] = ""
    elif not obj["target"]:
        return "plan_invalid"
    if task == "forecast" and not obj["time_column"]:
        return "plan_invalid"
    return None


def _parse_json(text: str) -> dict[str, Any] | None:
    raw = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*)```", raw, re.S)
    if fence:
        raw = fence.group(1).strip()
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            obj = json.loads(raw[start : end + 1])
        except json.JSONDecodeError:
            return None
    return obj if isinstance(obj, dict) else None


def _content(reply: Any) -> str:
    if not isinstance(reply, dict):
        return ""
    choices = reply.get("choices") or []
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return ""
    message = choices[0].get("message") or {}
    if not isinstance(message, dict):
        return ""
    return str(message.get("content") or "")


def _cap_sql(sql: str) -> str:
    body = sql.strip().rstrip(";")
    return f"SELECT * FROM ({body}) AS ml_agg LIMIT {MAX_ROWS + 1}"


def _frame(rows: list[dict[str, Any]]) -> tuple[list[str], list[list[Any]]]:
    if not rows:
        return [], []
    columns = [str(key) for key in rows[0].keys()]
    return columns, [[row.get(column) for column in columns] for row in rows]


def _refused(reason: str) -> dict[str, Any]:
    return {"status": "refused", "reason": reason, "proven_solution": False, "models": []}


def _failed(reason: str) -> dict[str, Any]:
    return {"status": "failed", "reason": reason, "proven_solution": False, "models": []}


def _safe_code(err: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_:.+-]{1,80}", err):
        return err
    return "sql_failed"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _path(run_id: str) -> Path:
    return store_dir() / f"{run_id}.json"


def _write(run_id: str, doc: dict[str, Any]) -> None:
    path = _path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with _LOCK:
        tmp.write_text(json.dumps(doc, default=str), encoding="utf-8")
        tmp.replace(path)


def _finish_if_open(run_id: str, **patch: Any) -> None:
    """Apply the patch only while the run is queued or running. A closed run stays closed."""
    with _LOCK:
        current = _load(run_id)
        if current is None or current.get("status") not in _OPEN:
            return
        current.update(patch)
        path = _path(run_id)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(current, default=str), encoding="utf-8")
        tmp.replace(path)
