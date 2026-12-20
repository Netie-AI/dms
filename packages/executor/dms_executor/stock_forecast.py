"""Level forecast for any keyed daily series. Flag ``DMS_FORECAST_PATH``, digit 1 only.

The question asks when each item's level runs out, how much it will use over
the next 4, 8 and 12 weeks, and when and how much to reorder. The provider
reads the granted schema and writes up to four read-only SELECTs, each aliased
to a fixed set of role columns:

- ``usage_sql`` (required): ``item, day, quantity``. One row per item per day
  of usage history. Missing days count as zero.
- ``level_sql``: ``item, quantity``. The level available now.
- ``inbound_sql``: ``item, day, quantity``. Scheduled additions still open.
- ``lead_time_sql``: ``item, days``. Days from order to arrival. A plan may
  give one ``lead_time_days`` number instead.

Nothing here knows a table, a column, a dataset or a question word. The model
maps the dataset onto the roles. DMS checks the SQL (one read-only SELECT over
granted tables, no PII column), runs it with no LIMIT so every row is read,
fits two explainable methods, keeps the one with the lower held-out error, and
projects the level day by day. Every figure carries its formula and inputs.
An item with too little history abstains with the reason and the numbers.

Methods (``MENU``):

- ``moving_average``: the mean of the last ``MA_WINDOW_DAYS`` days, flat.
- ``seasonal_naive``: the last ``SEASON_DAYS`` days, repeated.

Backtest: the last ``HOLDOUT_DAYS`` days are held out. Each method is fitted
on the days before them and scored by MAE on them. The lower MAE wins; a tie
goes to the method listed first. The winner is refitted on the whole history.

Reorder point: usage over the lead time plus ``SERVICE_Z`` times the standard
deviation of the winner's held-out daily errors times the square root of the
lead time. Order-up-to level: the reorder point plus the next 4 weeks of
usage. Suggested quantity: the order-up-to level minus the position (level
plus inbound arriving within the lead time), rounded up, when the position is
at or below the reorder point.

ponytail: one synchronous request runs every SQL and every fit. Upgrade: the
query-jobs queue once a history read outlives an HTTP request.
ponytail: daily grain only. Upgrade: a ``grain`` key with weekly and monthly
seasons once a dataset needs it.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from datetime import date, datetime, timedelta
from typing import Any

FLAG = "DMS_FORECAST_PATH"
METHOD_VERSION = "level-forecast-1"
MENU = ("moving_average", "seasonal_naive")
HORIZON_WEEKS = (4, 8, 12)
SEASON_DAYS = 7
MA_WINDOW_DAYS = 28
HOLDOUT_DAYS = 28
#: The moving average needs its window before the held-out days.
MIN_HISTORY_DAYS = MA_WINDOW_DAYS + HOLDOUT_DAYS
#: One-sided normal quantile for a 95% cycle service level.
SERVICE_Z = 1.65
SERVICE_LEVEL = 0.95
#: Days of usage the order-up-to level covers past the reorder point.
REVIEW_DAYS = 28
RUN_SECONDS = 120.0
ROUND = 6

ROLES: dict[str, tuple[str, ...]] = {
    "usage_sql": ("item", "day", "quantity"),
    "level_sql": ("item", "quantity"),
    "inbound_sql": ("item", "day", "quantity"),
    "lead_time_sql": ("item", "days"),
}
_REQUIRED_ROLE = "usage_sql"

_PLAN_SYSTEM = (
    "You plan the SQL for a per-item usage forecast from a question and a schema map. "
    "Reply with one JSON object and nothing else. "
    "Keys: usage_sql, level_sql, inbound_sql, lead_time_sql, lead_time_days, notes. "
    "Each *_sql is one read-only SELECT over the schema's tables, or null when the "
    "schema has no such data. Alias the output columns exactly as follows. "
    "usage_sql (required): item, day, quantity. One row per item per calendar day, "
    "quantity summed over that day; day is a DATE. "
    "level_sql: item, quantity. The quantity available now, one row per item. "
    "inbound_sql: item, day, quantity. Additions scheduled and not yet received. "
    "lead_time_sql: item, days. Days from placing an order to receiving it. "
    "lead_time_days: one number of days when the schema has no per-item lead time "
    "and the question states one, else null. "
    "item must be the same key in every statement. Do not add LIMIT. "
    "Use only tables and columns from the schema. Do not include cell values. "
    "notes: one sentence on which tables and columns you used."
)


def enabled() -> bool:
    """True only when ``DMS_FORECAST_PATH`` is the digit 1. Unset is off."""
    return os.environ.get(FLAG) == "1"


# --------------------------------------------------------------------------
# Pure forecast: no SQL, no model, no clock.
# --------------------------------------------------------------------------


def daily_series(
    points: list[tuple[date, float]], *, as_of: date
) -> tuple[date | None, list[float]]:
    """Sum points per day from the first day to ``as_of``. Missing days are 0.

    Points after ``as_of`` are dropped. Returns ``(first_day, values)``.
    """
    totals: dict[date, float] = {}
    for day, qty in points:
        if day > as_of:
            continue
        totals[day] = totals.get(day, 0.0) + float(qty)
    if not totals:
        return None, []
    first = min(totals)
    span = (as_of - first).days + 1
    return first, [totals.get(first + timedelta(days=i), 0.0) for i in range(span)]


def method_forecast(name: str, history: list[float], horizon: int) -> list[float]:
    """``horizon`` daily values from ``history`` by the named method."""
    if name == "moving_average":
        window = history[-MA_WINDOW_DAYS:]
        level = sum(window) / len(window)
        return [level] * horizon
    if name == "seasonal_naive":
        season = history[-SEASON_DAYS:]
        return [season[i % SEASON_DAYS] for i in range(horizon)]
    raise ValueError(name)


def backtest(history: list[float]) -> dict[str, Any]:
    """Score each method on the last ``HOLDOUT_DAYS`` days. The lower MAE wins."""
    train = history[:-HOLDOUT_DAYS]
    held = history[-HOLDOUT_DAYS:]
    scores: list[dict[str, Any]] = []
    for name in MENU:
        pred = method_forecast(name, train, HOLDOUT_DAYS)
        errors = [p - a for p, a in zip(pred, held, strict=True)]
        abs_sum = sum(abs(e) for e in errors)
        actual_sum = sum(held)
        mean_err = sum(errors) / len(errors)
        sd = math.sqrt(sum((e - mean_err) ** 2 for e in errors) / len(errors))
        scores.append(
            {
                "method": name,
                "mae": _r(abs_sum / len(errors)),
                "wape": _r(abs_sum / actual_sum) if actual_sum else None,
                "bias": _r(mean_err),
                "error_sd": _r(sd),
            }
        )
    best = min(scores, key=lambda row: (row["mae"], MENU.index(row["method"])))
    return {
        "holdout_days": HOLDOUT_DAYS,
        "train_days": len(train),
        "scores": scores,
        "winner": best["method"],
        "winner_mae": best["mae"],
        "winner_wape": best["wape"],
        "winner_error_sd": best["error_sd"],
    }


def forecast_item(
    *,
    usage: list[tuple[date, float]],
    as_of: date,
    level: float | None = None,
    inbound: list[tuple[date, float]] | None = None,
    lead_time_days: float | None = None,
    lead_time_source: str | None = None,
) -> dict[str, Any]:
    """One item's forecast, stockout and reorder card. Every figure carries inputs."""
    first, series = daily_series(usage, as_of=as_of)
    window = {
        "first_day": first.isoformat() if first else None,
        "last_day": as_of.isoformat(),
        "days": len(series),
        "usage_rows": len(usage),
    }
    if len(series) < MIN_HISTORY_DAYS:
        return {
            "status": "abstained",
            "reason": "history_too_short",
            "explanation": (
                f"{len(series)} days of usage history"
                + (f" from {first.isoformat()} to {as_of.isoformat()}" if first else "")
                + f". A backtest needs at least {MIN_HISTORY_DAYS} days: "
                f"{MA_WINDOW_DAYS} to fit the moving average and {HOLDOUT_DAYS} held out "
                "to measure its error. No figure is given."
            ),
            "input_window": window,
        }
    bt = backtest(series)
    method = str(bt["winner"])
    horizon = HORIZON_WEEKS[-1] * 7
    daily = method_forecast(method, series, horizon)
    method_inputs = _method_inputs(method, series)
    card: dict[str, Any] = {
        "status": "ok",
        "method": method,
        "method_inputs": method_inputs,
        "input_window": window,
        "backtest": bt,
        "daily_forecast": [
            {"day": (as_of + timedelta(days=i + 1)).isoformat(), "quantity": _r(v)}
            for i, v in enumerate(daily)
        ],
        "demand": {},
    }
    for weeks in HORIZON_WEEKS:
        days = weeks * 7
        card["demand"][f"next_{weeks}_weeks"] = _figure(
            sum(daily[:days]),
            formula=f"sum of the {method} daily forecast over days 1..{days} after as_of",
            inputs={
                "method": method,
                **method_inputs,
                "as_of": as_of.isoformat(),
                "from_day": (as_of + timedelta(days=1)).isoformat(),
                "to_day": (as_of + timedelta(days=days)).isoformat(),
            },
        )
    card["stockout"] = _stockout(
        daily=daily,
        as_of=as_of,
        level=level,
        inbound=inbound or [],
        lead_time_days=lead_time_days,
        method=method,
    )
    card["reorder"] = _reorder(
        daily=daily,
        as_of=as_of,
        level=level,
        inbound=inbound or [],
        lead_time_days=lead_time_days,
        lead_time_source=lead_time_source,
        error_sd=float(bt["winner_error_sd"]),
        method=method,
    )
    return card


def _method_inputs(method: str, series: list[float]) -> dict[str, Any]:
    if method == "moving_average":
        window = series[-MA_WINDOW_DAYS:]
        return {
            "window_days": MA_WINDOW_DAYS,
            "window_sum": _r(sum(window)),
            "daily_rate": _r(sum(window) / len(window)),
        }
    return {
        "season_days": SEASON_DAYS,
        "last_season": [_r(v) for v in series[-SEASON_DAYS:]],
    }


def _stockout(
    *,
    daily: list[float],
    as_of: date,
    level: float | None,
    inbound: list[tuple[date, float]],
    lead_time_days: float | None,
    method: str,
) -> dict[str, Any]:
    if level is None:
        return {
            "status": "abstained",
            "reason": "level_missing",
            "explanation": "No current level for this item, so no stockout date is given.",
        }
    horizon_end = as_of + timedelta(days=len(daily))
    arrivals = _arrivals(inbound, as_of)
    stock = float(level)
    out_day: date | None = None
    closing_before = stock
    used = 0.0
    received = 0.0
    for i, qty in enumerate(daily):
        day = as_of + timedelta(days=i + 1)
        got = arrivals.get(day, 0.0)
        received += got
        closing_before = stock
        stock = stock + got - qty
        used += qty
        if stock < 0:
            out_day = day
            break
    inputs = {
        "level": _r(level),
        "as_of": as_of.isoformat(),
        "method": method,
        "inbound_counted": [
            {"day": d.isoformat(), "quantity": _r(q)}
            for d, q in sorted(arrivals.items())
            if d <= horizon_end
        ],
        "forecast_usage_to_date": _r(used),
        "inbound_received_to_date": _r(received),
    }
    rule = (
        "the first day the projected closing level (opening level + inbound that day "
        "- forecast usage that day) falls below zero"
    )
    if out_day is None:
        return {
            "status": "ok",
            "stockout_day": None,
            "within_horizon": False,
            "explanation": (
                f"The projected level stays at or above zero through {horizon_end.isoformat()}."
            ),
            "figure": _figure(None, formula=rule, inputs={**inputs, "closing_level": _r(stock)}),
        }
    result: dict[str, Any] = {
        "status": "ok",
        "stockout_day": out_day.isoformat(),
        "within_horizon": True,
        "days_until_stockout": (out_day - as_of).days,
        "figure": _figure(
            out_day.isoformat(),
            formula=rule,
            inputs={**inputs, "opening_level_that_day": _r(closing_before)},
        ),
    }
    if lead_time_days is not None:
        lead = _lead_days(lead_time_days)
        latest = out_day - timedelta(days=lead)
        arrive_now = as_of + timedelta(days=lead)
        result["latest_order_day"] = _figure(
            latest.isoformat(),
            formula="stockout_day - lead_time_days",
            inputs={"stockout_day": out_day.isoformat(), "lead_time_days": lead},
        )
        result["order_today_arrives"] = arrive_now.isoformat()
        # Inbound counts at the start of its day, so an order landing on the
        # stockout day covers it.
        result["order_today_in_time"] = arrive_now <= out_day
        result["days_short_if_ordered_today"] = max(0, (arrive_now - out_day).days)
    return result


def _reorder(
    *,
    daily: list[float],
    as_of: date,
    level: float | None,
    inbound: list[tuple[date, float]],
    lead_time_days: float | None,
    lead_time_source: str | None,
    error_sd: float,
    method: str,
) -> dict[str, Any]:
    if lead_time_days is None:
        return {
            "status": "abstained",
            "reason": "lead_time_missing",
            "explanation": "No lead time for this item, so no reorder point is given.",
        }
    lead = _lead_days(lead_time_days)
    if lead > len(daily):
        return {
            "status": "abstained",
            "reason": "lead_time_beyond_horizon",
            "explanation": (
                f"The lead time is {lead} days, past the {len(daily)}-day forecast horizon."
            ),
        }
    lead_usage = sum(daily[:lead])
    safety = SERVICE_Z * error_sd * math.sqrt(lead)
    rop = lead_usage + safety
    out: dict[str, Any] = {
        "status": "ok",
        "lead_time_days": lead,
        "lead_time_source": lead_time_source,
        "lead_time_usage": _figure(
            lead_usage,
            formula=f"sum of the {method} daily forecast over days 1..lead_time_days",
            inputs={"method": method, "lead_time_days": lead, "as_of": as_of.isoformat()},
        ),
        "safety_stock": _figure(
            safety,
            formula="service_z * backtest_error_sd * sqrt(lead_time_days)",
            inputs={
                "service_z": SERVICE_Z,
                "service_level": SERVICE_LEVEL,
                "backtest_error_sd": _r(error_sd),
                "lead_time_days": lead,
            },
        ),
    }
    out["reorder_point"] = _figure(
        rop,
        formula="lead_time_usage + safety_stock",
        inputs={"lead_time_usage": _r(lead_usage), "safety_stock": _r(safety)},
    )
    if level is None:
        out["suggestion"] = {
            "status": "abstained",
            "reason": "level_missing",
            "explanation": "No current level for this item, so no order is suggested.",
        }
        return out
    arrive_by = as_of + timedelta(days=lead)
    arrivals = _arrivals(inbound, as_of)
    due = sum(q for d, q in arrivals.items() if d <= arrive_by)
    position = float(level) + due
    review = sum(daily[:REVIEW_DAYS])
    up_to = rop + review
    reorder_now = position <= rop
    qty = max(0, math.ceil(round(up_to - position, ROUND))) if reorder_now else 0
    out["available_position"] = _figure(  # level + inbound due within the lead time
        position,
        formula="level + inbound arriving on or before as_of + lead_time_days",
        inputs={
            "level": _r(level),
            "inbound_within_lead_time": _r(due),
            "arrive_by": arrive_by.isoformat(),
        },
    )
    out["order_up_to"] = _figure(
        up_to,
        formula=f"reorder_point + forecast usage over the next {REVIEW_DAYS} days",
        inputs={"reorder_point": _r(rop), "review_days": REVIEW_DAYS, "review_usage": _r(review)},
    )
    out["suggestion"] = {
        "status": "ok",
        "reorder_now": reorder_now,
        "quantity": _figure(
            qty,
            formula=(
                "ceil(order_up_to - available_position) when available_position <= "
                "reorder_point, else 0"
            ),
            inputs={
                "order_up_to": _r(up_to),
                "available_position": _r(position),
                "reorder_point": _r(rop),
            },
        ),
    }
    return out


def _arrivals(inbound: list[tuple[date, float]], as_of: date) -> dict[date, float]:
    """Open inbound by arrival day. An open receipt dated on or before as_of lands on day 1."""
    first = as_of + timedelta(days=1)
    out: dict[date, float] = {}
    for day, qty in inbound:
        key = day if day > as_of else first
        out[key] = out.get(key, 0.0) + float(qty)
    return out


def _lead_days(value: float) -> int:
    return max(0, math.ceil(round(float(value), ROUND)))


def _figure(value: Any, *, formula: str, inputs: dict[str, Any]) -> dict[str, Any]:
    if isinstance(value, float):
        value = _r(value)
    return {"value": value, "formula": formula, "inputs": inputs}


def _r(value: float) -> float:
    out = round(float(value), ROUND)
    return 0.0 if out == 0 else out


# --------------------------------------------------------------------------
# Governed run: plan, check, read every row, fit.
# --------------------------------------------------------------------------


def default_chat(role: str, messages: list[dict[str, str]], timeout: float) -> dict[str, Any]:
    """OpenVault chat. The body is role and messages. Routing stays in OpenVault."""
    from dms_executor.ai_floor_direct import ov_chat

    return ov_chat(role, messages, timeout=timeout)


def plan_messages(question: str, schema: list[dict[str, str]]) -> list[dict[str, str]]:
    from dms_executor.ml_studio import plan_messages as studio_messages

    user = studio_messages(question, schema)[1]["content"]
    return [
        {"role": "system", "content": _PLAN_SYSTEM},
        {"role": "user", "content": user},
    ]


def validate_plan(obj: Any) -> tuple[dict[str, Any] | None, str | None]:
    """The plan with only known keys, or a refusal code. SQL is checked later."""
    if not isinstance(obj, dict):
        return None, "plan_invalid"
    plan: dict[str, Any] = {}
    for role in ROLES:
        sql = obj.get(role)
        if sql is None or (isinstance(sql, str) and not sql.strip()):
            plan[role] = None
            continue
        if not isinstance(sql, str):
            return None, "plan_invalid"
        plan[role] = sql.strip().rstrip(";").strip()
    if not plan[_REQUIRED_ROLE]:
        return None, "usage_sql_missing"
    lead = obj.get("lead_time_days")
    if lead is not None:
        if isinstance(lead, bool) or not isinstance(lead, (int, float)):
            return None, "plan_invalid"
        if not math.isfinite(float(lead)) or not 0 <= float(lead) <= 365:
            return None, "plan_invalid"
        lead = float(lead)
    plan["lead_time_days"] = lead
    notes = obj.get("notes")
    plan["notes"] = str(notes)[:500] if isinstance(notes, str) else ""
    return plan, None


def plan_forecast(
    question: str,
    schema: list[dict[str, str]],
    chat: Any,
    *,
    deadline: float,
) -> tuple[dict[str, Any] | None, str | None]:
    """Ask the model for the role SQL. One retry on a reply that is not JSON."""
    from dms_executor.ml_studio import _content, _parse_json

    messages = plan_messages(question, schema)
    for attempt in range(2):
        timeout = min(30.0, deadline - time.monotonic())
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
                    messages[0],
                    {
                        "role": "user",
                        "content": messages[1]["content"]
                        + "\n\nThe last reply was not one JSON object. Reply with the JSON only.",
                    },
                ]
                continue
            return None, "plan_invalid"
        return validate_plan(parsed)
    return None, "plan_invalid"


def check_role_sql(sql: str, known: set[str], pii_columns: set[str]) -> str | None:
    """None when the SQL is one read-only SELECT over granted tables naming no PII column."""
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
    blocked = {name.lower() for name in pii_columns}
    if blocked and any(col.name.lower() in blocked for col in tree.find_all(exp.Column)):
        return "pii_column"
    return None


def run_forecast(
    *,
    question: str,
    space_id: str,
    plan: dict[str, Any] | None = None,
    lead_time_days: float | None = None,
    as_of: str | None = None,
    actor: str | None = None,
    event_id: str | None = None,
    chat: Any = None,
) -> dict[str, Any]:
    """Plan (or take the caller's plan), read every row, forecast every item.

    A caller plan passes the same checks as a model plan. ``lead_time_days``
    on the call fills an item with no lead time from the SQL or the plan.
    """
    if not enabled():
        return _refused("flag_off")
    deadline = time.monotonic() + RUN_SECONDS
    from dms_executor.demo_warehouse import warehouse_path
    from dms_executor.ml_studio import describe_schema, granted_tables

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
    source = "caller"
    if plan is None:
        source = "model"
        plan, why = plan_forecast(question, schema, chat or default_chat, deadline=deadline)
    else:
        plan, why = validate_plan(plan)
    if why or plan is None:
        return _refused(why or "plan_invalid")
    as_of_day: date | None = None
    if as_of is not None:
        as_of_day = _as_day(as_of)
        if as_of_day is None:
            return _refused("as_of_invalid")
    for role in ROLES:
        sql = plan.get(role)
        if sql:
            checked = check_role_sql(sql, known, pii)
            if checked:
                return _refused(checked, role=role)
    sql_used: list[dict[str, Any]] = []
    frames: dict[str, list[dict[str, Any]]] = {}
    from dms_executor.sql_loop import run_readonly

    for role, needed in ROLES.items():
        sql = plan.get(role)
        if not sql:
            continue
        if time.monotonic() > deadline:
            return _refused("time_budget")
        rows, sql_err = run_readonly(sql, path, grants=set(known))
        if sql_err:
            return _failed(_safe_code(sql_err), role=role)
        rows = rows or []
        columns = [str(key) for key in rows[0].keys()] if rows else []
        lower = {c.lower(): c for c in columns}
        if rows and any(name not in lower for name in needed):
            return _refused("role_columns_missing", role=role, expected=list(needed))
        if rows and _result_pii(rows, columns):
            return _refused("pii_column", role=role)
        frames[role] = [{name: row[lower[name]] for name in needed} for row in rows]
        sql_used.append(
            {
                "role": role,
                "sql": sql,
                "sql_sha256": hashlib.sha256(sql.encode()).hexdigest(),
                "row_count": len(rows),
                "columns": list(needed),
                "complete": True,
            }
        )
    parsed, skipped = _parse_frames(frames)
    usage = parsed["usage_sql"]
    if not usage:
        return _refused("no_usage_rows", sql_used=sql_used)
    if as_of_day is None:
        as_of_day = max(day for points in usage.values() for day, _ in points)
    levels: dict[str, float] = parsed["level_sql"]
    inbound: dict[str, list[tuple[date, float]]] = parsed["inbound_sql"]
    leads: dict[str, float] = parsed["lead_time_sql"]
    keys: dict[str, Any] = parsed["keys"]
    items: list[dict[str, Any]] = []
    for key in sorted(usage, key=str):
        lead: float | None = None
        lead_src: str | None = None
        if key in leads:
            lead, lead_src = leads[key], "lead_time_sql"
        elif plan.get("lead_time_days") is not None:
            lead, lead_src = float(plan["lead_time_days"]), "plan"
        elif lead_time_days is not None:
            lead, lead_src = float(lead_time_days), "request"
        card = forecast_item(
            usage=usage[key],
            as_of=as_of_day,
            level=levels.get(key),
            inbound=inbound.get(key, []),
            lead_time_days=lead,
            lead_time_source=lead_src,
        )
        items.append({"item": keys[key], **card})
    items.sort(key=_urgency)
    out: dict[str, Any] = {
        "status": "succeeded",
        "flag": FLAG,
        "method_version": METHOD_VERSION,
        "plan_source": source,
        "plan_notes": plan.get("notes") or "",
        "as_of": as_of_day.isoformat(),
        "as_of_source": "request" if as_of is not None else "latest usage day",
        "params": {
            "menu": list(MENU),
            "horizon_weeks": list(HORIZON_WEEKS),
            "season_days": SEASON_DAYS,
            "moving_average_window_days": MA_WINDOW_DAYS,
            "holdout_days": HOLDOUT_DAYS,
            "min_history_days": MIN_HISTORY_DAYS,
            "service_z": SERVICE_Z,
            "service_level": SERVICE_LEVEL,
            "review_days": REVIEW_DAYS,
        },
        "sql_used": sql_used,
        "rows_skipped": skipped,
        "item_count": len(items),
        "abstained_count": sum(1 for row in items if row["status"] != "ok"),
        "stockout_within_horizon": sum(
            1 for row in items if (row.get("stockout") or {}).get("within_horizon")
        ),
        "reorder_now_count": sum(
            1
            for row in items
            if ((row.get("reorder") or {}).get("suggestion") or {}).get("reorder_now")
        ),
        "items": items,
    }
    out["audit"] = {
        "action": "forecast.run",
        "actor": actor or "",
        "space_id": space_id,
        "question_sha256": hashlib.sha256(question.encode()).hexdigest(),
        "sql_sha256": [row["sql_sha256"] for row in sql_used],
        "gate_event_id": event_id,
    }
    return out


def _urgency(row: dict[str, Any]) -> tuple[int, str, str]:
    day = (row.get("stockout") or {}).get("stockout_day")
    if day:
        return (0, str(day), str(row.get("item")))
    if row.get("status") == "ok":
        return (1, "", str(row.get("item")))
    return (2, "", str(row.get("item")))


def _parse_frames(frames: dict[str, list[dict[str, Any]]]) -> tuple[dict[str, Any], dict[str, int]]:
    """Typed role data keyed by the item's text. Unreadable rows are counted, never guessed."""
    keys: dict[str, Any] = {}
    skipped: dict[str, int] = {}

    def key_of(raw: Any) -> str | None:
        if raw is None:
            return None
        text = json.dumps(raw, default=str, sort_keys=True)
        keys.setdefault(text, raw if isinstance(raw, (str, int, float)) else str(raw))
        return text

    usage: dict[str, list[tuple[date, float]]] = {}
    inbound: dict[str, list[tuple[date, float]]] = {}
    for role, target in (("usage_sql", usage), ("inbound_sql", inbound)):
        bad = 0
        for row in frames.get(role, []):
            key, day, qty = key_of(row["item"]), _as_day(row["day"]), _as_float(row["quantity"])
            if key is None or day is None or qty is None:
                bad += 1
                continue
            target.setdefault(key, []).append((day, qty))
        if bad:
            skipped[role] = bad
    levels: dict[str, float] = {}
    leads: dict[str, float] = {}
    # A level split over several rows (places, lots) is summed. Several lead times
    # for one item keep the longest, the cautious reading.
    for role, values, col in (
        ("level_sql", levels, "quantity"),
        ("lead_time_sql", leads, "days"),
    ):
        bad = 0
        for row in frames.get(role, []):
            key, value = key_of(row["item"]), _as_float(row[col])
            if key is None or value is None or (role == "lead_time_sql" and value < 0):
                bad += 1
                continue
            if role == "level_sql":
                values[key] = values.get(key, 0.0) + value
            else:
                values[key] = max(values.get(key, value), value)
        if bad:
            skipped[role] = bad
    return {
        "usage_sql": usage,
        "inbound_sql": inbound,
        "level_sql": levels,
        "lead_time_sql": leads,
        "keys": keys,
    }, skipped


def _as_day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            return datetime.fromisoformat(text).date()
        except ValueError:
            try:
                return date.fromisoformat(text[:10])
            except ValueError:
                return None
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _result_pii(rows: list[dict[str, Any]], columns: list[str]) -> bool:
    from dms_core.pii import column_is_pii

    for column in columns:
        texts = [row[column] for row in rows[:200] if isinstance(row.get(column), str)]
        if column_is_pii(column, texts):
            return True
    return False


def _refused(reason: str, **extra: Any) -> dict[str, Any]:
    return {"status": "refused", "reason": reason, "items": [], **extra}


def _failed(reason: str, **extra: Any) -> dict[str, Any]:
    return {"status": "failed", "reason": reason, "items": [], **extra}


def _safe_code(err: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_:.+-]{1,80}", err):
        return err
    return "sql_failed"


__all__ = [
    "FLAG",
    "backtest",
    "daily_series",
    "enabled",
    "forecast_item",
    "method_forecast",
    "plan_messages",
    "run_forecast",
    "validate_plan",
]
