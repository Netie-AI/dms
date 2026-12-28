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
    "close_open_runs",
    "enabled",
    "execute_run",
    "extensions",
    "insight_messages",
    "plan_messages",
    "read_run",
    "RunBusy",
    "register_task",
    "start_forecast",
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


#: This server process. A run record keeps the one that started it.
SERVER_BOOT = uuid.uuid4().hex


def close_open_runs() -> int:
    """At start-up: close each run left open by an earlier server process. Returns how many.

    A run is worked by a thread of the process that started it, so one still open
    from an earlier process will never finish. A forecast reads "The server
    restarted during this forecast. Ask again." with its open step marked failed.
    Off, nothing is read. One process shares the directory (see the module note).
    """
    if not enabled():
        return 0
    closed = 0
    for path in sorted(store_dir().glob("*.json")):
        run_id = path.stem
        doc = _load(run_id)
        if doc is None or doc.get("status") not in _OPEN:
            continue
        if doc.get("server_boot") == SERVER_BOOT:
            continue
        if doc.get("kind") == FORECAST_KIND:
            _close_forecast(run_id, "server_restarted")
        else:
            _finish_if_open(
                run_id,
                status="failed",
                error=None,
                card=_failed("server_restarted"),
                finished=_now(),
            )
        closed += 1
    return closed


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
        "server_boot": SERVER_BOOT,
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
    A forecast run's open step is closed as failed with it.
    """
    doc = _load(run_id)
    if doc is None:
        return None
    if str(doc.get("actor") or "") != str(actor or "") or doc.get("space_id") != space_id:
        return None
    if doc.get("status") in _OPEN and time.time() > float(doc.get("deadline_epoch") or 0):
        if doc.get("kind") == FORECAST_KIND:
            _close_forecast(run_id, "time_budget")
        else:
            _finish_if_open(
                run_id,
                status="failed",
                error=None,
                card=_failed("time_budget"),
                finished=_now(),
            )
        doc = _load(run_id) or doc
    return doc


# ---------------------------------------------------------------- chat forecast
#: A forecast run asked from a chat answer. The model wrote the SQL; Netie's
#: script (``ml_forecast_script``) fits it. Steps are written as they happen.
FORECAST_KIND = "forecast"
FORECAST_STEPS = (
    "read_history",
    "read_dates",
    "clean",
    "split",
    "fit:same_month_last_year",
    "fit:trend_line",
    "fit:trend_and_season",
    "test",
    "pick",
    "forecast",
)
#: What the person reads when a forecast is refused or fails: what happened, what to do.
_FORECAST_SAY = {
    "flag_off": "Forecasts are switched off here. Ask an administrator to turn them on.",
    "warehouse_missing": "The data for this Space is not loaded. Load it and ask again.",
    "grant_unread": "I could not read what this Space may see. Try again in a minute.",
    "no_granted_table": "This Space has no table it may read. Ask a steward to grant one.",
    "unknown_table": "The history reads a table this Space may not see. Ask about granted data.",
    "pii_column": "The history reads personal data, so it is not fitted. Ask for totals only.",
    "not_aggregated": "The history is not a monthly total. Ask again for totals per month.",
    "row_level_grain": (
        "Some months cover fewer than 5 records, so they are not fitted. "
        "Ask for a wider total per month."
    ),
    "sql_not_analyzable": "The history query could not be checked. Ask the question again.",
    "sql_failed": "The history query failed when it ran again. Ask the question again.",
    "row_budget": "The history has more rows than one forecast reads. Ask for monthly totals.",
    "column_missing": (
        "The history rows do not hold the month and the value of each month. "
        "Ask the question again."
    ),
    "month_unreadable": "A month in the history could not be read as a month. Ask again.",
    "dates_unread": (
        "The server could not read the dates behind the months, so it cannot tell whether "
        "the first and last months are whole. Ask again for a total per month of the "
        "table's own date."
    ),
    "table_date_unreadable": (
        "The table's first or last date could not be read as a date. Ask again."
    ),
    "dates_disagree": (
        "The history has months outside the table's own dates. Ask again for a total "
        "per month of the table's own date."
    ),
    "server_restarted": "The server restarted during this forecast. Ask again.",
    "value_empty": "A month in the history has no value, so no forecast is drawn.",
    "month_repeated": "A month appears twice in the history. Ask for one total per month.",
    "months_ahead": "A forecast here looks 1 to 12 months ahead. Ask for fewer months.",
    "time_budget": "The forecast ran out of time and was stopped. Ask again.",
    "step_failed": "A forecast step failed. Ask again, and if it fails again, report it.",
}


def start_forecast(
    *,
    question: str,
    space_id: str,
    sql: str,
    month_column: str,
    value_column: str,
    months_ahead: int,
    actor: str | None = None,
    event_id: str | None = None,
    inline: bool = False,
    year_column: str | None = None,
) -> dict[str, Any]:
    """Start a chat forecast in a free slot. The record keeps the SQL, the script and each step."""
    if not enabled():
        raise PermissionError("flag_off")
    if not _SLOTS.acquire(blocking=False):
        raise RunBusy("ml_studio_busy")
    from dms_executor.ml_fit import forecast_script

    run_id = uuid.uuid4().hex
    declared: dict[str, Any] = {
        "month": month_column,
        "value": value_column,
        "months_ahead": int(months_ahead),
    }
    if year_column:
        declared["year"] = year_column
    doc = {
        "run_id": run_id,
        "kind": FORECAST_KIND,
        "status": "queued",
        "question": question,
        "space_id": space_id,
        "actor": actor or "",
        "created": _now(),
        "deadline_epoch": time.time() + RUN_SECONDS,
        # Which server process ran it: a run open under another one is closed at start-up.
        "server_boot": SERVER_BOOT,
        "gate_event_id": event_id,
        # The statement the model wrote, kept whole: the run can be read again from it.
        "sql": sql,
        "sql_author": "model",
        "declared": declared,
        "script": forecast_script(),
        "call": forecast_call(declared, None, None),
        "steps": [],
        "input_rows": [],
        "output": None,
        "sentence": None,
        "range_sentence": None,
        "sure": [],
        "rows": [],
        "model_rows": [],
        "notes": [],
        "score_note": None,
        "error": None,
    }
    try:
        _write(run_id, doc)
    except BaseException:
        _SLOTS.release()
        raise

    def work() -> None:
        try:
            _patch_open(run_id, status="running")
            execute_forecast(run_id, space_id=space_id, sql=sql, declared=declared)
        except Exception as exc:  # noqa: BLE001 - store the class, never the text
            _close_forecast(run_id, "step_failed", error=type(exc).__name__)
        finally:
            _SLOTS.release()

    if inline:
        work()
    else:
        try:
            threading.Thread(
                target=copy_context().run, args=(work,), name="dms-ml-forecast", daemon=True
            ).start()
        except BaseException:
            _SLOTS.release()
            raise
    return _load(run_id) or doc


def forecast_call(declared: dict[str, Any], first_day: str | None, last_day: str | None) -> str:
    """The exact call the run makes, with its real arguments."""
    year = f", year={declared['year']!r}" if declared.get("year") else ""
    return (
        "forecast(rows, "
        f"month={declared['month']!r}, value={declared['value']!r}, "
        f"months_ahead={int(declared['months_ahead'])}, "
        f"first_day={first_day!r}, last_day={last_day!r}{year})"
    )


class _RunLog:
    """Steps written to the run record when they start and when they end."""

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.steps: list[dict[str, Any]] = []
        self._clock: dict[str, float] = {}

    def start(self, name: str) -> None:
        self._clock[name] = time.perf_counter()
        step = {"name": name, "status": "running", "started": _now(), "ended": None, "ms": None}
        self.steps.append(step)
        self._save()

    def end(self, name: str, status: str, result: dict[str, Any]) -> None:
        for step in reversed(self.steps):
            if step["name"] == name and step["status"] == "running":
                began = self._clock.pop(name, time.perf_counter())
                step.update(
                    status=status,
                    ended=_now(),
                    ms=round((time.perf_counter() - began) * 1000, 1),
                    result=json.loads(json.dumps(result, default=str)),
                )
                break
        self._save()

    def _save(self) -> None:
        _patch_open(self.run_id, steps=[dict(step) for step in self.steps])


def execute_forecast(
    run_id: str, *, space_id: str, sql: str, declared: dict[str, Any]
) -> dict[str, Any]:
    """Read the history with the model's SQL, then run Netie's script on those rows."""
    from dms_executor.ml_fit import fit_monthly

    log = _RunLog(run_id)
    log.start("read_history")
    rows, why = read_history(space_id, sql)
    if why:
        log.end("read_history", "refused", {"reason": why})
        return _close_forecast(run_id, why)
    clean_rows = [_json_row(row) for row in rows]
    columns = list(clean_rows[0]) if clean_rows else []
    log.end("read_history", "done", {"rows_read": len(clean_rows), "columns": columns})
    _patch_open(run_id, input_rows=clean_rows)
    log.start("read_dates")
    year = str(declared["year"]) if declared.get("year") else None
    span, why = read_dates(space_id, sql, str(declared["month"]), year_column=year)
    if why:
        log.end("read_dates", "refused", {"reason": why})
        return _close_forecast(run_id, why)
    log.end("read_dates", "done", span)
    first, last = span.get("first_day"), span.get("last_day")
    _patch_open(run_id, dates=span, call=forecast_call(declared, first, last))
    output = fit_monthly(
        clean_rows,
        month=str(declared["month"]),
        value=str(declared["value"]),
        months_ahead=int(declared["months_ahead"]),
        first_day=first,
        last_day=last,
        log=log,
        year=year,
    )
    return _settle_forecast(run_id, output)


def read_history(space_id: str, sql: str) -> tuple[list[dict[str, Any]], str | None]:
    """Every row of the model's statement, checked as a planner statement is. Never cut."""
    from dms_executor.sql_loop import run_readonly

    scope, why = _space_scope(space_id)
    if why:
        return [], why
    path, schema, known, pii = scope
    checked = check_model_sql(sql, known, pii)
    if checked:
        return [], checked
    counted = grain_sql(sql)
    if counted is None:
        return [], "row_level_grain"
    fetched, sql_err = run_readonly(_cap_sql(counted), path, grants=set(known))
    if sql_err:
        return [], "sql_failed"
    got = fetched or []
    if len(got) > MAX_ROWS:
        return [], "row_budget"
    kept, grain_why = _drop_group_counts(got)
    if grain_why:
        return [], grain_why
    if _pay_withheld(sql, schema, kept, path, known):
        return [], "pii_column"
    columns, frame = _frame(kept)
    leaked = _result_pii(columns, frame)
    if leaked:
        return [], leaked
    return kept, None


def _space_scope(space_id: str) -> tuple[Any, str | None]:
    """(lake path, schema, granted tables, PII columns) of the Space, or why there is none."""
    from dms_executor.demo_warehouse import warehouse_path

    path = warehouse_path()
    if not path.is_file():
        return None, "warehouse_missing"
    try:
        granted = granted_tables(space_id, path)
    except Exception:  # noqa: BLE001 - an unread grant grants nothing
        return None, "grant_unread"
    if not granted:
        return None, "no_granted_table"
    schema, known, pii, err = describe_schema(path, granted)
    if err:
        return None, _safe_code(err)
    if not schema:
        return None, "no_granted_table"
    return (path, schema, known, pii), None


def read_dates(
    space_id: str,
    sql: str,
    month_column: str,
    *,
    year_column: str | None = None,
    run: Any = None,
) -> tuple[dict[str, Any], str | None]:
    """The first and last date in the table the history reads, read by the server.

    The date is the column under the history's month, read with the statement's own
    FROM, joins and filters on the date itself (``date_span_sql``), under the same
    grant and PII checks as the history. A column that holds months only (text such
    as ``2026-12``, a number such as ``202612``, or one date per month on the 1st or
    on the last day) gives no days: the span says so and each month is taken as
    given. Never a column the model named as a last day.

    ``run``: how a connected Space runs the span statement, with its own grant
    checks (``inplace_query.execute_space_sql``). None: the Space's lake.
    """
    from dms_executor.sql_loop import run_readonly

    built = date_span_sql(sql, month_column, year_column)
    if built is None:
        return {}, "dates_unread"
    span_sql, column = built
    if run is not None:
        try:
            got: Any = run(span_sql)
        except Exception:  # noqa: BLE001 - an unread span reads as unread, never as dates
            return {}, "dates_unread"
        err = None
    else:
        scope, why = _space_scope(space_id)
        if why:
            return {}, why
        path, _schema, known, pii = scope
        checked = check_model_sql(span_sql, known, pii)
        if checked:
            return {}, checked
        got, err = run_readonly(span_sql, path, grants=set(known))
    if err or not got:
        return {}, "dates_unread"
    row = got[0]
    first, last = row.get("first_day"), row.get("last_day")
    if 0 < int(row.get("dated_rows") or 0) < int(row.get("valued_rows") or 0):
        # Some cells read as dates and some do not: the span would leave rows out.
        return {}, "dates_unread"
    days = [_iso_day(first), _iso_day(last)]
    if None in days:
        # The column holds months only: no day, so no part month can be found.
        days = [None, None]
        first, last = row.get("first_cell"), row.get("last_cell")
    elif _month_stamps(row):
        # One date per month, each on the 1st or each on the last day: the dates
        # stand for months, so they say nothing of the days inside a month.
        days = [None, None]
    return {
        "column": column,
        "sql": span_sql,
        "first_day": days[0],
        "last_day": days[1],
        "first_month": _month_label(first),
        "last_month": _month_label(last),
    }, None


def _month_stamps(row: dict[str, Any]) -> bool:
    """The dated cells hold one date per month, all on the 1st or all on the last day."""
    days, months = int(row.get("dated_days") or 0), int(row.get("dated_months") or 0)
    if not days or days != months:
        return False
    return int(row.get("top_day") or 0) == 1 or row.get("month_ends") is True


def _month_label(value: Any) -> str | None:
    """A date or ``YYYY-MM`` text cell as ``YYYY-MM``, or None when it is neither."""
    from dms_executor.ml_forecast_script import year_month

    ym = year_month(value) if value is not None else None
    return f"{ym[0]:04d}-{ym[1]:02d}" if ym else None


def _iso_day(value: Any) -> str | None:
    """A date cell as ``YYYY-MM-DD``, or None when it is not a date."""
    stamp = getattr(value, "isoformat", None)
    return str(stamp())[:10] if callable(stamp) else None


def _follow(root: Any, ctes: dict[str, Any], output: str) -> tuple[Any, Any] | None:
    """The SELECT that reads ``output`` from a table, and the one column it is built from.

    Follows the projection down through derived tables and CTEs. None when the
    output is not built from exactly one column.
    """
    from sqlglot import exp

    select, target = root, output.lower()
    for _ in range(8):
        projection = next(
            (p for p in select.expressions if p.alias_or_name.lower() == target), None
        )
        if projection is None:
            return None
        inner = projection.this if isinstance(projection, exp.Alias) else projection
        columns = list(inner.find_all(exp.Column))
        if len({col.name.lower() for col in columns}) != 1:
            return None
        column = columns[0]
        source = select.args.get("from")
        below = None
        if source is not None and not select.args.get("joins"):
            node = source.this
            if isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select):
                below = node.this
            elif isinstance(node, exp.Table) and not node.db and node.name.lower() in ctes:
                found = ctes[node.name.lower()]
                below = found if isinstance(found, exp.Select) else None
        if below is None:
            return select, column
        select, target = below, column.name.lower()
    return None


def date_span_sql(
    sql: str, month_column: str, year_column: str | None = None
) -> tuple[str, str] | None:
    """``SELECT MIN, MAX`` of the date under ``month_column``, and that column's name.

    Follows the month's projection down through derived tables and CTEs to the
    SELECT that reads the column from a table, and keeps that SELECT's FROM and
    joins, and the parts of its WHERE that read the date column alone. None when
    the month is not built from exactly one column. It also counts the distinct
    dates and months, so a column of one date per month is read as months.

    ``year_column``: the month is in two output columns. Both built from one date
    column (``EXTRACT(YEAR ...)``, ``EXTRACT(MONTH ...)``): that date is read. Built
    from a year column and a month column of one table: the first and last cell are
    read as ``YYYYMM`` (``year * 100 + month``).
    """
    import sqlglot
    from sqlglot import exp

    from dms_executor.demo_warehouse import SERVING_DIALECT

    try:
        root = sqlglot.parse_one(sql, read=SERVING_DIALECT)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(root, exp.Select):
        return None
    ctes = {cte.alias_or_name.lower(): cte.this for cte in root.ctes}
    found = _follow(root, ctes, month_column)
    if found is None:
        return None
    select, column = found
    names = {column.name.lower()}
    cell: Any = column
    if year_column:
        other = _follow(root, ctes, year_column)
        if other is None or other[0] is not select:
            return None
        year = other[1]
        if year.name.lower() != column.name.lower():
            names.add(year.name.lower())
            cell = sqlglot.parse_one(
                f"CAST({year.sql(dialect=SERVING_DIALECT)} AS BIGINT) * 100 + "
                f"CAST({column.sql(dialect=SERVING_DIALECT)} AS BIGINT)",
                read=SERVING_DIALECT,
            )
    dated = exp.TryCast(this=column.copy(), to=exp.DataType.build("DATE"))
    d = dated.sql(dialect=SERVING_DIALECT)
    span = select.copy()
    span.set(
        "expressions",
        [
            exp.alias_(exp.Min(this=dated.copy()), "first_day"),
            exp.alias_(exp.Max(this=dated.copy()), "last_day"),
            exp.alias_(exp.Count(this=dated.copy()), "dated_rows"),
            exp.alias_(exp.Count(this=column.copy()), "valued_rows"),
            exp.alias_(exp.Min(this=cell.copy()), "first_cell"),
            exp.alias_(exp.Max(this=cell.copy()), "last_cell"),
            *(
                exp.alias_(sqlglot.parse_one(text, read=SERVING_DIALECT), name)
                for text, name in (
                    (f"COUNT(DISTINCT {d})", "dated_days"),
                    (f"COUNT(DISTINCT DATE_TRUNC('month', {d}))", "dated_months"),
                    (f"MAX(EXTRACT(DAY FROM {d}))", "top_day"),
                    (f"BOOL_AND({d} = LAST_DAY({d}))", "month_ends"),
                )
            ),
        ],
    )
    # The table's own first and last date: a filter on other columns (one country,
    # one product) is not the table's span. A filter on the date itself still counts.
    where = span.args.get("where")
    if where is not None:
        parts = list(where.this.flatten()) if isinstance(where.this, exp.And) else [where.this]
        kept = [
            part.copy()
            for part in parts
            if {col.name.lower() for col in part.find_all(exp.Column)} <= names
            and any(True for _ in part.find_all(exp.Column))
        ]
        span.set("where", exp.Where(this=exp.and_(*kept)) if kept else None)
    for key in ("group", "having", "order", "limit", "offset", "qualify", "distinct", "with"):
        span.set(key, None)
    reads = {t.name.lower() for t in span.find_all(exp.Table) if not t.db}
    if root.args.get("with") is not None and reads & set(ctes):
        span.set("with", root.args["with"].copy())
    return span.sql(dialect=SERVING_DIALECT), column.name


def _pay_withheld(
    sql: str,
    schema: list[dict[str, str]],
    rows: list[dict[str, Any]],
    path: Path,
    known: set[str],
) -> bool:
    """True when a pay figure in the rows is one person's: the ask's own pay rule."""
    from dms_executor.demo_warehouse import SERVING_DIALECT
    from dms_executor.pay_totals import is_withheld, pay_withheld
    from dms_executor.sql_loop import run_readonly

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
    return any(
        is_withheld(held[m.casefold()], row[m])
        for row in rows
        for m in names
        if m.casefold() in held
    )


def forecast_sentence(output: dict[str, Any], value_label: str) -> str:
    """One sentence with the figures, written from the script output. No model writes it."""
    from dms_executor.ml_forecast_script import GUESS_SAY

    status = output.get("status")
    reason = str(output.get("reason") or "")
    detail = output.get("refused_detail") or {}
    held = output.get("held_out") or {}
    months = list(held.get("months") or [])
    window = say_span(months[0], months[-1]) if months else ""
    models = {m["name"]: m for m in output.get("models") or []}
    names = list(output.get("baselines") or [output.get("baseline")])
    bases = [
        (
            GUESS_SAY.get(str(name), str(name).replace("_", " ")),
            models[str(name)].get("held_out_miss"),
        )
        for name in names
        if str(name) in models
    ]
    if status == "forecast":
        points = output.get("forecast") or []
        values = _by_month([(_about(p["value"]), p["month"]) for p in points])
        return f"{_subject(value_label)} likely to be about {values}."
    if status == "no_better_than_baseline":
        missed = _join([f"{said} was off by {_fmt(miss)}" for said, miss in bases])
        simple = "simple guesses" if len(bases) > 1 else "simple guess"
        return (
            f"No model was less off than the {simple} on the months used to test it, "
            f"{window} ({missed} on average), so no forecast line is drawn." + season_hint(output)
        )
    if reason == "too_short":
        full = int(detail.get("full_months") or 0)
        return (
            f"There {'is' if full == 1 else 'are'} {_months(full, 'full month')} of history "
            f"and this forecast needs at least {detail.get('needed')}, so no forecast line is "
            f"drawn. With {output.get('season_needs')} or more, the model that knows the month "
            "of the year could be tried as well."
        )
    if reason == "gaps":
        missing = ", ".join(say_month(m) for m in detail.get("missing") or [])
        count = int(detail.get("missing_count") or 0)
        return (
            f"The history has {_months(count, 'missing month')} ({missing}), "
            "so no forecast line is drawn. Ask for history with every month present."
        )
    if reason in {"far_month", "far_month_tested"}:
        item = detail.get("far") or {}
        head = (
            f"{say_month(item.get('month'))} is far above the other months "
            f"({_whole(item.get('value'))} against a usual {_whole(item.get('usual'))})"
        )
        if reason == "far_month_tested":
            return (
                f"{head}, and it is one of the months used to test the forecast, so the test "
                "would be measured against it and no forecast line is drawn. Check that month "
                "in the data, then ask again." + season_hint(output)
            )
        if detail.get("without_it") == "moved":
            return (
                f"{head}, and with it set to the usual level the forecast for "
                f"{say_month(detail.get('moved_month'))} moves by "
                f"{_whole(detail.get('moved_by'))}, more "
                f"than its range of {_whole(detail.get('range'))}, so no forecast line is drawn. "
                "Check that month in the data, then ask again." + season_hint(output)
            )
        return (
            f"{head}, and with it set to the usual level a different model wins or none "
            "does, so no forecast line is drawn. Check that month in the data, then ask again."
            + season_hint(output)
        )
    return _FORECAST_SAY.get(reason, _FORECAST_SAY["step_failed"])


def season_hint(output: dict[str, Any]) -> str:
    """When no line is drawn and the seasonal model could not be tried: how many months would.

    Empty when it was tried, or the history holds enough months for it.
    """
    needs = output.get("season_needs")
    full = int(((output.get("months") or {}).get("count")) or 0)
    if not needs or not full or full >= int(needs):
        return ""
    return (
        f" The history has {_months(full, 'full month')}. With {int(needs)} or more, the model "
        "that knows the month of the year could be tried as well."
    )


def say_month(label: Any, *, year: bool = True) -> str:
    """``2025-01`` as a person reads it: ``Jan 2025``, or ``Jan`` with ``year`` False."""
    from dms_executor import ml_forecast_script

    return ml_forecast_script.say_month(label, year=year)


def say_span(first: Any, last: Any) -> str:
    """Two months as a span: ``Oct to Dec 2024``, or ``Nov 2024 to Jan 2025``."""
    from dms_executor import ml_forecast_script

    return ml_forecast_script.say_span(first, last)


def say_day(day: Any) -> str:
    """``2024-12-29`` as a person reads it: ``29 Dec 2024``."""
    from dms_executor import ml_forecast_script

    return ml_forecast_script.say_day(day)


def _by_month(items: list[tuple[str, Any]]) -> str:
    """``1,991 in Jan 2025, 2,082 in Feb and 2,131 in Mar``: the year once per year."""
    from dms_executor.ml_forecast_script import year_month

    said: list[str] = []
    last_year: int | None = None
    for text, month in items:
        ym = year_month(month)
        same = ym is not None and ym[0] == last_year
        said.append(f"{text} in {say_month(month, year=not same)}")
        last_year = ym[0] if ym is not None else None
    return _join(said)


def _about(value: Any) -> str:
    """A forecast figure as a sentence says it: whole from 100 up, else two decimals."""
    number = float(value)
    return f"{number:,.0f}" if abs(number) >= 100 else f"{number:,.2f}"


def _subject(label: str) -> str:
    """``sales`` is "Sales are", ``net goods revenue`` is "Net goods revenue is"."""
    head = label[:1].upper() + label[1:]
    plural = label.endswith("s") and not label.endswith("ss")
    return f"{head} {'are' if plural else 'is'}"


def range_sentence(output: dict[str, Any]) -> str | None:
    """Under the forecast sentence: the likely range of each forecast month."""
    if output.get("status") != "forecast":
        return None
    points = output.get("forecast") or []
    spans = _by_month([(f"{_about(p['low'])} to {_about(p['high'])}", p["month"]) for p in points])
    return f"The likely range is {spans}." if points else None


def sure_lines(output: dict[str, Any]) -> list[str]:
    """"How sure is this?": how far off the picked model was, and the best simple guess."""
    if output.get("status") != "forecast":
        return []
    months = list((output.get("held_out") or {}).get("months") or [])
    models = {m["name"]: m for m in output.get("models") or []}
    winner = models.get(str(output.get("winner")), {})
    guesses = [
        models[str(name)].get("held_out_miss")
        for name in output.get("baselines") or [output.get("baseline")]
        if str(name) in models and models[str(name)].get("held_out_miss") is not None
    ]
    if not months or winner.get("held_out_miss") is None:
        return []
    lines = [
        f"Tested on {say_span(months[0], months[-1])}: it was off by "
        f"{_fmt(winner.get('held_out_miss'))} on average."
    ]
    if guesses:
        lines.append(f"The best simple guess was off by {_fmt(min(guesses))}.")
    return lines


def value_label(column: str) -> str:
    """A column name as a person reads it: ``net_goods_revenue`` is "net goods revenue"."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(column or ""))
    words = " ".join(spaced.replace("_", " ").split())
    return words.lower() if words else "the value"


def _months(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def part_month_notes(output: dict[str, Any]) -> list[str]:
    """What the clean step found at the edges of the history, one plain sentence each."""
    notes: list[str] = []
    for part in output.get("part_months") or []:
        month, day, short = part.get("month"), part.get("day"), int(part.get("missing_days") or 0)
        days = "1 day" if short == 1 else f"{short} days"
        month, day = say_month(month), say_day(day)
        if part.get("edge") == "end":
            seen = f"its data ends on {day}"
            gap = f"{days} before the month ends"
        else:
            seen = f"its data starts on {day}"
            gap = f"{days} after the month starts"
        if part.get("used"):
            notes.append(
                f"{month} may be a part month: {seen}, {gap}. It was used as a full month."
            )
        else:
            notes.append(f"{month} is left out as a part month: {seen}.")
    if output.get("days_known") is False and output.get("history"):
        notes.append(
            "The table holds months, not days, so the first and last months are "
            "used as whole months."
        )
    for item in output.get("far_months") or []:
        notes.append(
            f"{say_month(item.get('month'))} is far above the other months: "
            f"{_whole(item.get('value'))} "
            f"against a usual {_whole(item.get('usual'))}."
        )
    for peak in output.get("yearly_peaks") or []:
        months = [say_month(m) for m in peak.get("months") or []]
        notes.append(
            f"{_join(months)} are high every year, so they are read as a yearly peak "
            "and used as they are."
        )
    below = [p for p in output.get("forecast") or [] if float(p.get("value") or 0) < 0]
    if output.get("status") == "forecast" and below:
        below_months = _join([f"{say_month(p['month'])} ({_fmt(p['value'])})" for p in below])
        notes.append(
            f"The forecast is below zero for {below_months}. Check whether this measure can be "
            "negative before you use it."
        )
    return notes


def _whole(value: Any) -> str:
    """A figure as a person reads it in a note: thousands marks, no cents."""
    try:
        return f"{float(value):,.0f}"
    except (TypeError, ValueError):
        return ""


def score_note(output: dict[str, Any]) -> str | None:
    """Beside the score: the winner was picked on the months it is scored on."""
    if output.get("status") != "forecast":
        return None
    count = len((output.get("held_out") or {}).get("months") or [])
    return (
        f"The model was picked on these same {_months(count, 'month')}, so it may be further "
        "off than this on new months."
    )


def forecast_rows(output: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The card's table: each month with its part, and each model with its held-out miss."""
    held = output.get("held_out") or {}
    held_months = list(held.get("months") or [])
    winner = output.get("winner")
    predicted: list[float] = []
    for model in output.get("models") or []:
        if model.get("name") == winner:
            predicted = list(model.get("held_out_predicted") or [])
    rows: list[dict[str, Any]] = []
    for point in output.get("history") or []:
        part = "held_out" if point["month"] in held_months else "history"
        row: dict[str, Any] = {
            "month": point["month"],
            "part": part,
            "actual": point["value"],
            "forecast": None,
            "low": None,
            "high": None,
        }
        if part == "held_out" and predicted:
            row["forecast"] = predicted[held_months.index(point["month"])]
        rows.append(row)
    for point in output.get("forecast") or []:
        rows.append(
            {
                "month": point["month"],
                "part": "forecast",
                "actual": None,
                "forecast": point["value"],
                "low": point["low"],
                "high": point["high"],
            }
        )
    models = [
        {
            "model": m.get("label"),
            "name": m.get("name"),
            "role": m.get("role"),
            "status": m.get("status"),
            "held_out_miss": m.get("held_out_miss"),
            "held_out_months": say_span(held_months[0], held_months[-1]) if held_months else "",
            "picked": m.get("name") == winner,
            "skipped_because": m.get("skipped_because"),
        }
        for m in output.get("models") or []
    ]
    return rows, models


def _settle_forecast(run_id: str, output: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        doc = _load(run_id)
    if doc is None:
        return {}
    declared = doc.get("declared") or {}
    rows, model_rows = forecast_rows(output)
    notes = part_month_notes(output)
    status = "succeeded" if output.get("status") in {"forecast", "no_better_than_baseline"} else (
        "refused" if output.get("status") == "refused" else "failed"
    )
    _patch_open(
        run_id,
        status=status,
        output=output,
        sentence=forecast_sentence(output, value_label(str(declared.get("value") or ""))),
        range_sentence=range_sentence(output),
        sure=sure_lines(output),
        rows=rows,
        model_rows=model_rows,
        notes=notes,
        score_note=score_note(output),
        finished=_now(),
    )
    return _load(run_id) or {}


def _close_forecast(run_id: str, reason: str, error: str | None = None) -> dict[str, Any]:
    """Close an open forecast as refused or failed. The step still open is marked failed."""
    with _LOCK:
        doc = _load(run_id)
        if doc is None or doc.get("status") not in _OPEN:
            return doc or {}
        steps = [dict(step) for step in doc.get("steps") or []]
        for step in steps:
            if step.get("status") == "running":
                step.update(status="failed", ended=_now(), result={"reason": reason})
        refused = reason not in {"time_budget", "step_failed", "sql_failed", "server_restarted"}
        doc.update(
            status="refused" if refused else "failed",
            steps=steps,
            output={"status": "refused" if refused else "failed", "reason": reason},
            sentence=_FORECAST_SAY.get(reason, _FORECAST_SAY["step_failed"]),
            error=error,
            finished=_now(),
        )
        _write_locked(run_id, doc)
    return doc


def _patch_open(run_id: str, **patch: Any) -> None:
    """``_finish_if_open`` under its own name: a step write on a closed run is dropped."""
    _finish_if_open(run_id, **patch)


def _json_row(row: dict[str, Any]) -> dict[str, Any]:
    """A row as JSON keeps it: dates as ISO text, decimals as floats. The script reads these."""
    out: dict[str, Any] = {}
    for key, value in row.items():
        if hasattr(value, "isoformat"):
            out[str(key)] = value.isoformat()
        elif isinstance(value, bool) or value is None or isinstance(value, int | float | str):
            out[str(key)] = value
        else:
            try:
                out[str(key)] = float(value)
            except (TypeError, ValueError):
                out[str(key)] = str(value)
    return out


def _fmt(value: Any) -> str:
    if value is None:
        return "no figure"
    return f"{float(value):,.2f}"


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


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
    """The statement with ``COUNT(*) AS _ml_group_rows`` in the SELECT that groups.

    The count goes into the SELECT that holds the GROUP BY, where it counts the
    source rows of each group. When that SELECT sits under plain SELECTs (a CTE
    read by a plain SELECT, a SELECT around a subquery, the last rows taken by a
    LIMIT and put back in order), each of those carries the count out. A plain
    SELECT here has no join, aggregate, window, DISTINCT, GROUP BY or HAVING of
    its own. Anything else gets the count on the outermost SELECT, as before: on
    an ungrouped read that is one aggregate row, or a database error. None when
    the statement is not one SELECT.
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
    count = exp.alias_(exp.Count(this=exp.Star()), GROUP_ROWS_COLUMN)
    counted = tree.copy()
    ctes = {cte.alias_or_name.lower(): cte.this for cte in counted.ctes}
    chain: list[exp.Select] = [counted]
    while not chain[-1].args.get("group") and len(chain) < 8:
        below = _plain_source(chain[-1], ctes)
        if below is None:
            break
        chain.append(below)
    if len(chain) == 1 or not chain[-1].args.get("group"):
        outer = tree.copy()
        outer.select(count, copy=False)
        return outer.sql(dialect=SERVING_DIALECT)
    chain[-1].select(count, copy=False)
    for upper in chain[:-1]:
        if not any(isinstance(p, exp.Star) for p in upper.expressions):
            upper.select(exp.column(GROUP_ROWS_COLUMN), copy=False)
    return counted.sql(dialect=SERVING_DIALECT)


def _plain_source(select: Any, ctes: dict[str, Any]) -> Any:
    """The one SELECT a plain SELECT reads from (a subquery or a CTE), else None."""
    from sqlglot import exp

    for key in ("joins", "group", "having", "distinct", "qualify"):
        if select.args.get(key):
            return None
    for projection in select.expressions:
        if projection.find(exp.AggFunc) is not None or projection.find(exp.Window) is not None:
            return None
    source = select.args.get("from")
    node = source.this if source is not None else None
    if isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select):
        return node.this
    if isinstance(node, exp.Table) and not node.db and node.name.lower() in ctes:
        found = ctes[node.name.lower()]
        return found if isinstance(found, exp.Select) else None
    return None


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


def _write_locked(run_id: str, doc: dict[str, Any]) -> None:
    """``_write`` for a caller that already holds ``_LOCK``."""
    path = _path(run_id)
    tmp = path.with_suffix(".tmp")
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
