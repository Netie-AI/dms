"""Netie monthly forecast. This file is the fitting code a forecast run executes.

It is Netie's own code, written by people and kept in the DMS repository. No AI
writes or edits it at run time. The AI model writes only the SQL that reads the
history. The Studio "Show the code" view shows this file byte for byte, with
its sha256, and the exact call the run made.

It needs Python 3.11, numpy and scikit-learn, and nothing from DMS, so it can be
copied out and run again on the same rows:

    python ml_forecast_script.py rows.json --month month --value sales \
        --last-day last_day --months-ahead 3

``rows.json`` is a JSON list of objects, one per calendar month, as the SQL
returned them. The same rows give the same figures: no randomness is used.

Steps, in order. Each one is reported to ``log`` as it starts and ends:

1. clean: read each month, drop a part month at the end, refuse gaps,
   repeats, empty values and too little history.
2. split: the last ``held_out`` full months are held out for the test.
3. fit, one step per model, on the months before the held-out ones.
4. test: each model's average miss (mean absolute error) on the held-out months.
5. pick: the model with the lowest held-out miss, only if it misses less than the
   baseline. Otherwise no forecast is drawn.
6. forecast: the picked model is fitted again on every full month and projects
   ``months_ahead`` months. The range is the forecast plus or minus 1.96 times the
   root mean square of its held-out misses.
"""

from __future__ import annotations

import calendar
import json
import math
import sys
import time
from datetime import date, datetime
from typing import Any

import numpy as np
from sklearn.linear_model import LinearRegression

#: A seasonal model compares each month with the same month a year before.
SEASON = 12
#: The fewest months held out for the test, whatever the horizon.
MIN_HELD_OUT = 3
#: The most months a run projects.
MAX_MONTHS_AHEAD = 12
#: Range width in held-out root mean square misses.
RANGE_Z = 1.96
BASELINE = "same_month_last_year"
LABELS = {
    "same_month_last_year": "Same month last year (baseline)",
    "trend_line": "Straight trend line",
    "trend_and_season": "Trend plus month of year",
}


class Log:
    """Step record. A run passes its own; this one keeps the steps in a list."""

    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []

    def start(self, name: str) -> None:
        self.steps.append({"name": name, "status": "running", "started": time.time()})

    def end(self, name: str, status: str, result: dict[str, Any]) -> None:
        for step in reversed(self.steps):
            if step["name"] == name and step["status"] == "running":
                step.update(status=status, ended=time.time(), result=result)
                return


def forecast(
    rows: list[dict[str, Any]],
    *,
    month: str,
    value: str,
    last_day: str,
    months_ahead: int,
    log: Any = None,
) -> dict[str, Any]:
    """Clean, split, fit, test, pick and forecast. Returns every figure the card shows."""
    log = log if log is not None else Log()
    out: dict[str, Any] = {
        "status": "refused",
        "reason": None,
        "rows_read": len(rows),
        "months": None,
        "history": [],
        "held_out": None,
        "models": [],
        "baseline": BASELINE,
        "winner": None,
        "why": None,
        "forecast": [],
        "range_rule": f"forecast plus or minus {RANGE_Z} x held-out root mean square miss",
    }
    if not 1 <= int(months_ahead) <= MAX_MONTHS_AHEAD:
        return _refuse(out, log, "clean", "months_ahead", months_ahead=months_ahead)
    months_ahead = int(months_ahead)

    # 1. clean
    log.start("clean")
    series: list[tuple[int, int, float, date]] = []
    for row in rows:
        if month not in row or value not in row or last_day not in row:
            return _refuse(out, log, "clean", "column_missing", columns=sorted(row))
        ym = _year_month(row[month])
        day = _day(row[last_day])
        if ym is None or day is None:
            return _refuse(out, log, "clean", "month_unreadable", value=str(row[month])[:40])
        if (day.year, day.month) != ym:
            return _refuse(out, log, "clean", "last_day_outside_month", month=_label(ym))
        number = _number(row[value])
        if number is None:
            return _refuse(out, log, "clean", "value_empty", month=_label(ym))
        series.append((ym[0], ym[1], number, day))
    series.sort()
    seen = [(y, m) for y, m, _v, _d in series]
    if len(set(seen)) != len(seen):
        repeated = next(_label(ym) for ym in seen if seen.count(ym) > 1)
        return _refuse(out, log, "clean", "month_repeated", month=repeated)
    part_month = None
    if series:
        y, m, _v, day = series[-1]
        month_end = date(y, m, calendar.monthrange(y, m)[1])
        if day < month_end:
            part_month = {"month": _label((y, m)), "last_day": day.isoformat()}
            series = series[:-1]
    missing = []
    for (y0, m0, _a, _b), (y1, m1, _c, _d) in zip(series, series[1:], strict=False):
        step = _index(y0, m0) + 1
        while step < _index(y1, m1):
            missing.append(_label(_from_index(step)))
            step += 1
    if missing:
        return _refuse(out, log, "clean", "gaps", missing=missing[:6], missing_count=len(missing))
    held_out = max(MIN_HELD_OUT, months_ahead)
    need = SEASON + held_out
    if len(series) < need:
        return _refuse(
            out, log, "clean", "too_short", full_months=len(series), needed=need,
            part_month=part_month,
        )
    labels = [_label((y, m)) for y, m, _v, _d in series]
    y_all = np.array([v for _y, _m, v, _d in series], dtype=float)
    slots = np.array([m for _y, m, _v, _d in series], dtype=int)
    out["history"] = [{"month": lab, "value": _r(v)} for lab, v in zip(labels, y_all, strict=True)]
    out["months"] = {
        "first": labels[0],
        "last": labels[-1],
        "count": len(labels),
        "part_month_left_out": part_month,
    }
    log.end("clean", "done", {
        "rows_read": len(rows), "full_months": len(labels), "first": labels[0],
        "last": labels[-1], "part_month_left_out": part_month,
    })

    # 2. split
    log.start("split")
    cut = len(labels) - held_out
    out["held_out"] = {
        "months": labels[cut:],
        "actual": [_r(v) for v in y_all[cut:]],
    }
    log.end("split", "done", {
        "training_months": cut, "training_first": labels[0], "training_last": labels[cut - 1],
        "held_out_months": held_out, "held_out_first": labels[cut], "held_out_last": labels[-1],
    })

    # 3. fit each model on the training months, 4. test on the held-out months
    fits: dict[str, Any] = {}
    for name in LABELS:
        log.start(f"fit:{name}")
        model, call, skipped = _fit(name, y_all[:cut], slots[:cut])
        if skipped:
            log.end(f"fit:{name}", "skipped", {"why": skipped})
            out["models"].append(_model_doc(name, "skipped", call, skipped))
            continue
        fits[name] = model
        log.end(f"fit:{name}", "done", {"call": call, "training_months": cut})
        out["models"].append(_model_doc(name, "ran", call, None))
    log.start("test")
    misses: dict[str, float] = {}
    for doc in out["models"]:
        name = doc["name"]
        if name not in fits:
            continue
        pred = _predict(name, fits[name], y_all, slots, cut, held_out)
        miss = float(np.mean(np.abs(pred - y_all[cut:])))
        rms = float(math.sqrt(np.mean((pred - y_all[cut:]) ** 2)))
        misses[name] = miss
        doc["held_out_miss"] = _r(miss)
        doc["held_out_rms_miss"] = _r(rms)
        doc["held_out_predicted"] = [_r(v) for v in pred]
    log.end("test", "done", {
        "held_out": f"{labels[cut]} to {labels[-1]}",
        "average_miss": {name: _r(v) for name, v in misses.items()},
    })

    # 5. pick
    log.start("pick")
    base = misses[BASELINE]
    rivals = {name: miss for name, miss in misses.items() if name != BASELINE}
    best = min(rivals, key=lambda name: (rivals[name], name)) if rivals else None
    window = f"{labels[cut]} to {labels[-1]}"
    if best is None or not rivals[best] < base:
        out["status"] = "no_better_than_baseline"
        out["reason"] = "no_better_than_baseline"
        out["why"] = (
            f"No model missed less than the baseline on the held-out months {window}: "
            f"{LABELS[BASELINE]} missed {_r(base)} on average"
            + (f", {LABELS[best]} missed {_r(rivals[best])}." if best else ".")
        )
        log.end("pick", "done", {"winner": None, "why": out["why"]})
        return out
    out["winner"] = best
    out["why"] = (
        f"{LABELS[best]} missed {_r(rivals[best])} on average on the held-out months {window}, "
        f"less than the baseline's {_r(base)}."
    )
    log.end("pick", "done", {"winner": best, "why": out["why"]})

    # 6. forecast
    log.start("forecast")
    model, call, _skipped = _fit(best, y_all, slots)
    ahead = _predict(best, model, y_all, slots, len(y_all), months_ahead, project=True)
    rms = float(next(d["held_out_rms_miss"] for d in out["models"] if d["name"] == best))
    last = _index(series[-1][0], series[-1][1])
    for step, point in enumerate(ahead, start=1):
        out["forecast"].append({
            "month": _label(_from_index(last + step)),
            "value": _r(point),
            "low": _r(point - RANGE_Z * rms),
            "high": _r(point + RANGE_Z * rms),
        })
    out["forecast_call"] = call
    out["status"] = "forecast"
    log.end("forecast", "done", {
        "call": call, "months": [p["month"] for p in out["forecast"]],
    })
    return out


def _fit(name: str, y: Any, slots: Any) -> tuple[Any, str, str | None]:
    """The fitted model, the exact library call with its parameters, and why it was skipped."""
    if name == BASELINE:
        if len(y) < SEASON:
            return None, "", f"needs {SEASON} training months"
        return None, "y[t - 12] (no library call)", None
    if name == "trend_and_season" and len(y) < 2 * SEASON:
        return None, "", f"needs {2 * SEASON} training months"
    model = LinearRegression()
    x = _design(name, np.arange(len(y)), slots)
    model.fit(x, y)
    params = ", ".join(f"{k}={v!r}" for k, v in sorted(model.get_params().items()))
    columns = "month number" if name == "trend_line" else "month number + 11 month-of-year flags"
    call = f"sklearn.linear_model.LinearRegression({params}).fit(X[{columns}], y)"
    return model, call, None


def _predict(
    name: str, model: Any, y: Any, slots: Any, start: int, count: int, project: bool = False
) -> Any:
    """Predictions for positions ``start`` up to ``start + count``. Inputs come from before."""
    steps = np.arange(start, start + count)
    if name == BASELINE:
        history = list(y[:start])
        preds = []
        for _ in steps:
            preds.append(history[-SEASON])
            history.append(history[-SEASON])
        return np.array(preds, dtype=float)
    if project:
        month_slots = np.array([(int(slots[-1]) - 1 + k) % 12 + 1 for k in range(1, count + 1)])
    else:
        month_slots = slots[start : start + count]
    return model.predict(_design(name, steps, month_slots))


def _design(name: str, steps: Any, slots: Any) -> Any:
    columns = [np.asarray(steps, dtype=float)]
    if name == "trend_and_season":
        columns += [(np.asarray(slots) == m).astype(float) for m in range(2, 13)]
    return np.column_stack(columns)


def _model_doc(name: str, status: str, call: str, skipped: str | None) -> dict[str, Any]:
    return {
        "name": name,
        "label": LABELS[name],
        "role": "baseline" if name == BASELINE else "candidate",
        "status": status,
        "call": call,
        "skipped_because": skipped,
        "held_out_miss": None,
        "held_out_rms_miss": None,
        "held_out_predicted": [],
    }


def _refuse(out: dict[str, Any], log: Any, step: str, reason: str, **detail: Any) -> dict[str, Any]:
    out["status"] = "refused"
    out["reason"] = reason
    out["refused_detail"] = detail
    if not any(s["name"] == step and s["status"] == "running" for s in getattr(log, "steps", [])):
        log.start(step)
    log.end(step, "refused", {"reason": reason, **detail})
    return out


def _year_month(raw: Any) -> tuple[int, int] | None:
    if isinstance(raw, datetime | date):
        return raw.year, raw.month
    text = str(raw or "").strip()
    try:
        year, mon = int(text[0:4]), int(text[5:7])
    except ValueError:
        return None
    if len(text) < 7 or text[4] not in "-/" or not 1 <= mon <= 12:
        return None
    return year, mon


def _day(raw: Any) -> date | None:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw or "").strip()[:10])
    except ValueError:
        return None


def _number(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _index(year: int, mon: int) -> int:
    return year * 12 + mon - 1


def _from_index(index: int) -> tuple[int, int]:
    return index // 12, index % 12 + 1


def _label(ym: tuple[int, int]) -> str:
    return f"{ym[0]:04d}-{ym[1]:02d}"


def _r(value: Any) -> float:
    return round(float(value), 2)


def main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Netie monthly forecast")
    parser.add_argument("rows")
    parser.add_argument("--month", required=True)
    parser.add_argument("--value", required=True)
    parser.add_argument("--last-day", required=True)
    parser.add_argument("--months-ahead", type=int, required=True)
    args = parser.parse_args(argv)
    with open(args.rows, encoding="utf-8") as handle:
        rows = json.load(handle)
    result = forecast(
        rows,
        month=args.month,
        value=args.value,
        last_day=args.last_day,
        months_ahead=args.months_ahead,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
