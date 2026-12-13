"""FORECAST-TOOL-01 (dms#640): a backtested forecast from governed history.

Behind ``DMS_FORECAST_TOOL`` (digit 1 only, default off). It runs only when the
intent verdict (FORECAST-INTENT-01) says forecast or what_if.

1. The history comes from the governed AI SQL lane, asked the verdict's
   history question. No history rows, no forecast.
2. The series is the rows' period column and one numeric column, sorted.
3. Too short to backtest: one ask-back that states how much history there is.
4. The sandbox (``forecast_sandbox.py``, a separate ``python -I`` process with
   no network, a CPU cap and a wall timeout) backtests seasonal naive, drift,
   Holt and Holt-Winters on rolling origins and reports MASE and interval
   coverage.
5. A model that beats seasonal naive is served under the FORECAST badge, with
   80% and 95% intervals. One that does not is said so, and the history is
   served with no forecast.

The model chooses nothing here and no model name is kept. The figures are
computed, never written by a model.
"""

from __future__ import annotations

import calendar
import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

TOOL_ENV = "DMS_FORECAST_TOOL"
FORECAST_BADGE = "FORECAST"
AI_LANE = "generative"
SANDBOX = Path(__file__).with_name("forecast_sandbox.py")
WALL_SECONDS = 120
FOLDS = 3
DEFAULT_HORIZON = 3
MAX_HORIZON = 24
SEASONS = {"hour": 24, "day": 7, "week": 52, "month": 12, "quarter": 4, "year": 1}
NO_HISTORY_CODE = "forecast_no_history"
NO_SERIES_CODE = "forecast_no_series"
SHORT_CODE = "forecast_history_short"
TOOL_FAILED_CODE = "forecast_tool_failed"
NAIVE_WINS_CODE = "forecast_naive_not_beaten"
#: How many sandbox processes may run at once. Default 1, so an SME box never
#: fans out. Swap scenario: a server with spare cores raises it (max 4).
WORKERS_ENV = "DMS_FORECAST_WORKERS"
DEFAULT_WORKERS = 1
MAX_WORKERS = 4
_SLOTS: tuple[int, threading.BoundedSemaphore] | None = None
_SLOTS_LOCK = threading.Lock()


def forecast_tool_enabled() -> bool:
    return os.environ.get(TOOL_ENV, "").strip() == "1"


def sandbox_workers() -> int:
    raw = os.environ.get(WORKERS_ENV, "").strip()
    if not raw.isdigit() or int(raw) < 1:
        return DEFAULT_WORKERS
    return min(int(raw), MAX_WORKERS)


def _slots() -> threading.BoundedSemaphore:
    global _SLOTS
    size = sandbox_workers()
    with _SLOTS_LOCK:
        if _SLOTS is None or _SLOTS[0] != size:
            _SLOTS = (size, threading.BoundedSemaphore(size))
        return _SLOTS[1]


def season_for(grain: Any) -> int:
    return SEASONS.get(str(grain or "").strip().lower(), 1)


def horizon_for(verdict: dict[str, Any]) -> int:
    raw = verdict.get("horizon_steps")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return min(raw, MAX_HORIZON)
    return DEFAULT_HORIZON


def required_points(season: int, horizon: int, folds: int = FOLDS) -> int:
    """Two full seasons (24 points when there is no season) and room to backtest."""
    floor = 2 * season if season > 1 else 24
    return max(floor, folds * horizon + max(3, season + 1))


# --- the series --------------------------------------------------------------------


def _as_period(value: Any) -> tuple[datetime, str] | None:
    """A period cell as (sortable instant, text format). None when it is not one."""
    if isinstance(value, datetime):
        return value, "datetime"
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day), "date"
    if not isinstance(value, str):
        return None
    text = value.strip()
    try:
        if len(text) == 7 and text[4] == "-":
            return datetime(int(text[:4]), int(text[5:]), 1), "month"
        if len(text) == 4 and text.isdigit():
            return datetime(int(text), 1, 1), "year"
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed, ("date" if len(text) == 10 else "datetime")


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return (
            float(value) if isinstance(value, (int, float)) or hasattr(value, "as_tuple") else None
        )
    except (TypeError, ValueError):
        return None


def series_from_rows(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The period column, the first numeric column, and the sorted points."""
    if not rows or not isinstance(rows[0], dict):
        return None
    keys = list(rows[0].keys())
    period_key = next(
        (k for k in keys if all(_as_period(r.get(k)) for r in rows if isinstance(r, dict))),
        None,
    )
    if period_key is None:
        return None
    value_key = next(
        (
            k
            for k in keys
            if k != period_key
            and all(_number(r.get(k)) is not None for r in rows if isinstance(r, dict))
        ),
        None,
    )
    if value_key is None:
        return None
    points: dict[datetime, float] = {}
    fmt = "date"
    for row in rows:
        period = _as_period(row.get(period_key))
        number = _number(row.get(value_key))
        if period is None or number is None:
            return None
        points[period[0]] = points.get(period[0], 0.0) + number
        fmt = period[1]
    ordered = sorted(points)
    return {
        "period_key": period_key,
        "value_key": value_key,
        "format": fmt,
        "periods": ordered,
        "values": [points[p] for p in ordered],
    }


def _add_months(when: datetime, months: int) -> datetime:
    month = when.month - 1 + months
    year = when.year + month // 12
    month = month % 12 + 1
    day = min(when.day, calendar.monthrange(year, month)[1])
    return when.replace(year=year, month=month, day=day)


def next_periods(last: datetime, grain: Any, horizon: int) -> list[datetime]:
    step = str(grain or "").strip().lower()
    out = []
    for k in range(1, horizon + 1):
        if step == "quarter":
            out.append(_add_months(last, 3 * k))
        elif step == "year":
            out.append(_add_months(last, 12 * k))
        elif step == "week":
            out.append(last + timedelta(weeks=k))
        elif step == "day":
            out.append(last + timedelta(days=k))
        elif step == "hour":
            out.append(last + timedelta(hours=k))
        else:
            out.append(_add_months(last, k))
    return out


def period_label(when: datetime, fmt: str) -> str:
    if fmt == "month":
        return when.strftime("%Y-%m")
    if fmt == "year":
        return when.strftime("%Y")
    if fmt == "date":
        return when.date().isoformat()
    return when.isoformat()


# --- the sandbox -------------------------------------------------------------------


def run_sandbox(
    series: list[float], season: int, horizon: int, *, timeout: float = WALL_SECONDS
) -> dict[str, Any]:
    request = {"series": series, "season": season, "horizon": horizon, "folds": FOLDS}
    return _sandbox_call(request, timeout=timeout)


def _sandbox_call(request: dict[str, Any], *, timeout: float = WALL_SECONDS) -> dict[str, Any]:
    """One sandbox process, never more than ``DMS_FORECAST_WORKERS`` at a time."""
    slots = _slots()
    if not slots.acquire(timeout=timeout):
        return {"ok": False, "error": "sandbox_busy"}
    try:
        return _sandbox_run(request, timeout=timeout)
    finally:
        slots.release()


def _sandbox_run(request: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    try:
        done = subprocess.run(  # noqa: S603 -- our own file, fixed argv, no shell
            [sys.executable, "-I", str(SANDBOX)],
            input=json.dumps(request),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "sandbox_timeout"}
    except OSError:
        return {"ok": False, "error": "sandbox_unavailable"}
    lines = [line for line in (done.stdout or "").splitlines() if line.strip()]
    if not lines:
        return {"ok": False, "error": f"sandbox_exit_{done.returncode}"}
    try:
        result = json.loads(lines[-1])
    except json.JSONDecodeError:
        return {"ok": False, "error": "sandbox_unreadable"}
    return result if isinstance(result, dict) else {"ok": False, "error": "sandbox_unreadable"}


# --- the turn ----------------------------------------------------------------------


def _fmt(value: float) -> str:
    return f"{value:,.2f}"


def _executed(env: dict[str, Any]) -> bool:
    from dms_executor.envelope import _executed_query

    return bool(_executed_query(env.get("sql_used")))


def forecast_turn(
    question: str,
    verdict: dict[str, Any],
    live: Callable[..., dict[str, Any]],
    *,
    space_id: str | None,
    session_id: str | None,
    envelope: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """One forecast turn. ``live(lane, ask)`` runs ``ask`` on one lane of the ask path.

    ``envelope`` builds the loop's abstain or ask-back reply (ask_loop._envelope).
    """
    history_q = str(verdict.get("history_question") or "").strip() or question
    measure = str(verdict.get("measure") or "").strip() or "this measure"
    grain = str(verdict.get("grain") or "").strip().lower() or "month"
    season = season_for(grain)
    horizon = horizon_for(verdict)

    def refuse(
        code: str, text: str, fallback: str, *, suggested: str | None = None
    ) -> dict[str, Any]:
        return envelope(
            question,
            reason=code,
            text=text,
            fallback_text=fallback,
            assumptions=[f"intent verdict: {verdict.get('kind')}", "forecast tool is on"],
            space_id=space_id,
            session_id=session_id,
            suggested=suggested,
        )

    from dms_executor.ask_intent import remember_verdict

    remember_verdict(
        history_q,
        {
            **verdict,
            "kind": "history",
            "horizon": None,
            "horizon_steps": None,
            "history_question": None,
            "why": "the history a forecast is fitted on",
        },
    )
    try:
        history = live(AI_LANE, history_q)
    finally:
        remember_verdict(question, verdict)
    rows = history.get("rows") if isinstance(history, dict) else None
    if (
        not isinstance(history, dict)
        or history.get("abstained")
        or not rows
        or not _executed(history)
    ):
        return refuse(
            NO_HISTORY_CODE,
            f"I could not get the history of {measure} to forecast from, so there is no forecast.",
            "I could not get the history to forecast from, so there is no forecast.",
            suggested=history_q,
        )
    series = series_from_rows([dict(r) for r in rows if isinstance(r, dict)])
    if series is None:
        return refuse(
            NO_SERIES_CODE,
            "The history query did not return one value per period, so there is no forecast.",
            "The history query did not return one value per period, so there is no forecast.",
            suggested=history_q,
        )
    have = len(series["values"])
    need = required_points(season, horizon)
    first = period_label(series["periods"][0], series["format"])
    last = period_label(series["periods"][-1], series["format"])
    if have < need:
        return refuse(
            SHORT_CODE,
            (
                f"There are {have} {grain} periods of {measure} history ({first} to {last}). "
                f"A backtested forecast {horizon} {grain}s ahead needs at least {need}. "
                "Do you want that history instead, or a shorter horizon?"
            ),
            "There is not enough history to backtest a forecast. Do you want the history instead?",
            suggested=history_q,
        )
    result = run_sandbox(series["values"], season, horizon)
    if not result.get("ok"):
        return refuse(
            TOOL_FAILED_CODE,
            "The forecast tool did not finish, so there is no forecast.",
            "The forecast tool did not finish, so there is no forecast.",
            suggested=history_q,
        )
    labels = [
        period_label(p, series["format"])
        for p in next_periods(series["periods"][-1], grain, horizon)
    ]
    table = [
        {
            "period": label,
            "point": round(float(band["point"]), 2),
            "lo80": round(float(band["lo80"]), 2),
            "hi80": round(float(band["hi80"]), 2),
            "lo95": round(float(band["lo95"]), 2),
            "hi95": round(float(band["hi95"]), 2),
        }
        for label, band in zip(labels, result.get("forecast") or [], strict=False)
    ]
    winner = str(result.get("winner") or "")
    raw_models = result.get("models")
    models = raw_models if isinstance(raw_models, dict) else {}
    served = str(result.get("served_model") or "")
    raw_score = models.get(served)
    score = raw_score if isinstance(raw_score, dict) else {}
    block = {
        "forecast_model": served,
        "beats_naive": bool(result.get("beats_naive")),
        "baseline": "seasonal_naive",
        "backtest": {
            "folds": FOLDS,
            "horizon": horizon,
            "season": season,
            "mase": score.get("mase"),
            "naive_mase": result.get("naive_mase"),
            "coverage80": score.get("coverage80"),
            "coverage95": score.get("coverage95"),
            "models": models,
        },
        "history": {"points": have, "first": first, "last": last, "question": history_q},
        "sql_used": history.get("sql_used"),
        "intervals": [80, 95],
        "table": table,
    }
    if not result.get("beats_naive"):
        return _naive_wins(history, block, measure, winner)
    return _forecast_envelope(history, block, measure, grain, served)


def _naive_wins(
    history: dict[str, Any], block: dict[str, Any], measure: str, winner: str
) -> dict[str, Any]:
    """No model beat seasonal naive: say so, and serve the history, no forecast."""
    from dms_executor.envelope import assert_envelope_valid

    env = dict(history)
    lead = (
        f"No forecasting model beat the seasonal-naive baseline on the backtest for {measure}, "
        "so I won't give a forecast. Here is the history it was tested on. "
    )
    env["text"] = lead + str(history.get("text") or "")
    env["reason_code"] = NAIVE_WINS_CODE
    env["forecast_v1"] = {**block, "table": [], "best_rival": winner or None}
    try:
        assert_envelope_valid(env)
    except AssertionError:
        env["text"] = str(history.get("text") or "")
        assert_envelope_valid(env)
    return env


def _forecast_envelope(
    history: dict[str, Any],
    block: dict[str, Any],
    measure: str,
    grain: str,
    served: str,
) -> dict[str, Any]:
    """The served forecast. Rows stay the executed history; figures cite the table."""
    from dms_executor.envelope import assert_envelope_valid

    table = block["table"]
    parts = [
        f"{row['period']}: {_fmt(row['point'])} "
        f"(80% range {_fmt(row['lo80'])} to {_fmt(row['hi80'])})"
        for row in table
    ]
    text = (
        f"Forecast of {measure}, {len(table)} {grain}s ahead, from {block['history']['points']} "
        f"periods of history ({block['history']['first']} to {block['history']['last']}). "
        f"The {served.replace('_', '-')} model beat the seasonal-naive baseline on a "
        f"{block['backtest']['folds']}-fold backtest. "
        + "; ".join(parts)
        + ". This is a model estimate, not a recorded figure."
    )
    values: list[dict[str, Any]] = []
    for row in table:
        for key in ("point", "lo80", "hi80"):
            values.append(
                {
                    "label": f"forecast {key} {row['period']}",
                    "value": row[key],
                    "derived": "forecast",
                }
            )
    env = dict(history)
    env.update(
        {
            "badge": FORECAST_BADGE,
            "text": text,
            "values": values,
            "forecast_v1": block,
        }
    )
    env.pop("reason_code", None)
    assert_envelope_valid(env)
    return env


__all__ = [
    "FORECAST_BADGE",
    "TOOL_ENV",
    "forecast_tool_enabled",
    "forecast_turn",
    "next_periods",
    "required_points",
    "run_sandbox",
    "season_for",
    "series_from_rows",
]
