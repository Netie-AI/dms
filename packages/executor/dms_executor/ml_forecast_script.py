"""Netie monthly forecast: the fitting code a forecast run executes.

This file ships with the app. The AI does not write or change it while a person
asks; the AI writes only the SQL that reads the history. The "Show the code"
view shows this file byte for byte, with its sha256, and the exact call the run
made.

It needs Python 3.11, numpy and scikit-learn, and nothing from DMS, so it can be
copied out and run again on the same rows:

    python ml_forecast_script.py rows.json --month month --value sales \
        --months-ahead 3 --first-day 2022-01-01 --last-day 2025-01-14

``rows.json`` is a JSON list of objects, one per calendar month, as the SQL
returned them. ``--first-day`` and ``--last-day`` are the first and last dates
in the table the history was read from, as the server read them; leave them out
when the table holds months only. The same input gives the same figures: no
randomness is used.

Steps, in order. Each one is reported to ``log`` as it starts and ends:

1. clean: read each month; check the first and the last month against the
   table's own first and last date (a month that misses more than
   ``PART_DAYS`` days is left out as a part month, one that misses fewer is
   used and called "may be a part month"); refuse gaps, repeats, empty values
   and too little history. A month far above the rest (more than
   ``FAR_SPREADS`` median absolute deviations above the median month) is named.
   When the same month of the year is high in every other year too (more than
   ``YEARLY_SPREADS``), it is a yearly peak (a festival, a year end): it is named
   as one and kept as it is, and the seasonal model is there for it.
2. split: the last ``held_out`` full months are held out for the test. A month
   far above the rest among them stops the run: the test would be measured
   against it, so no line is drawn.
3. fit, one step per model, on the months before the held-out ones.
4. test: each model's average miss (mean absolute error) on the held-out months.
5. pick: the model with the lowest held-out miss, only if it misses less than
   both baselines (the same month last year, and last month's value carried
   forward). Otherwise no forecast is drawn.
6. forecast: the picked model is fitted again on every full month and projects
   ``months_ahead`` months. The range is the forecast plus or minus 1.96 times the
   root mean square of its held-out misses. When a month was named far above the
   rest, every step runs again with that month set to the usual level (the
   median month). If that gives no line, another model, or moves a forecast
   month by more than its range, no line is drawn.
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
#: A first or last month that misses at most this many days at its edge is used and
#: called "may be a part month" (a shop closed on the last weekend). More is left out.
PART_DAYS = 3
#: A month more than this many median absolute deviations above the median month is
#: named far above the rest.
FAR_SPREADS = 10
#: A month far above the rest is a yearly peak, not unusual, when the same month of the
#: year is more than this many median absolute deviations above the median in every
#: other year of the history too.
YEARLY_SPREADS = FAR_SPREADS / 2
BASELINE = "same_month_last_year"
#: The second baseline: the last known month's value, carried forward.
LAST_VALUE = "last_month_value"
#: A model draws a line only if it misses less than every one of these.
BASELINES = (BASELINE, LAST_VALUE)
LABELS = {
    "same_month_last_year": "Simple guess: same month last year",
    "last_month_value": "Simple guess: last month's value",
    "trend_line": "Straight trend line",
    "trend_and_season": "Trend plus month of year",
}
#: How a sentence names each simple guess.
GUESS_SAY = {
    "same_month_last_year": "the same month last year",
    "last_month_value": "last month's value",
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
    months_ahead: int,
    first_day: Any = None,
    last_day: Any = None,
    log: Any = None,
    check_far: bool = True,
    year: str | None = None,
) -> dict[str, Any]:
    """Clean, split, fit, test, pick and forecast. Returns every figure the card shows.

    ``first_day`` and ``last_day`` are the table's own first and last date, read by
    the server; None when the table holds months only. ``check_far`` False is the
    second pass itself, with a far month set to the usual level. ``year`` names the
    year column when the month is in two columns (``month`` then holds 1 to 12).
    """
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
        "baselines": list(BASELINES),
        "winner": None,
        "why": None,
        "forecast": [],
        "part_months": [],
        "days_known": False,
        "far_months": [],
        "yearly_peaks": [],
        "season_needs": None,
        "range_rule": (
            f"forecast plus or minus {RANGE_Z} x the root mean square miss on the test months"
        ),
    }
    if not 1 <= int(months_ahead) <= MAX_MONTHS_AHEAD:
        return _refuse(out, log, "clean", "months_ahead", months_ahead=months_ahead)
    months_ahead = int(months_ahead)

    # 1. clean
    log.start("clean")
    series: list[tuple[int, int, float]] = []
    for row in rows:
        if month not in row or value not in row or (year is not None and year not in row):
            return _refuse(out, log, "clean", "column_missing", columns=sorted(row))
        ym = month_of(row, month, year)
        if ym is None:
            cell = row[month] if year is None else f"{row[year]} {row[month]}"
            return _refuse(out, log, "clean", "month_unreadable", value=str(cell)[:40])
        amount = number(row[value])
        if amount is None:
            return _refuse(out, log, "clean", "value_empty", month=_label(ym))
        series.append((ym[0], ym[1], amount))
    series.sort()
    seen = [(y, m) for y, m, _v in series]
    if len(set(seen)) != len(seen):
        repeated = next(_label(ym) for ym in seen if seen.count(ym) > 1)
        return _refuse(out, log, "clean", "month_repeated", month=repeated)
    first, last = _day(first_day), _day(last_day)
    if (first_day is not None and first is None) or (last_day is not None and last is None):
        return _refuse(out, log, "clean", "table_date_unreadable")
    part_months: list[dict[str, Any]] = []
    if series and (first is not None or last is not None):
        if (first and (first.year, first.month) > seen[0]) or (
            last and (last.year, last.month) < seen[-1]
        ):
            # A month in the rows lies outside the table's own dates.
            return _refuse(out, log, "clean", "dates_disagree")
        if first and (first.year, first.month) == (series[0][0], series[0][1]):
            short = first.day - 1
            if short:
                used = short <= PART_DAYS
                part_months.append(_part("start", series[0], first, short, used))
                if not used:
                    series = series[1:]
        if series and last and (last.year, last.month) == (series[-1][0], series[-1][1]):
            y, m, _v = series[-1]
            short = calendar.monthrange(y, m)[1] - last.day
            if short:
                used = short <= PART_DAYS
                part_months.append(_part("end", series[-1], last, short, used))
                if not used:
                    series = series[:-1]
    days_known = first is not None and last is not None
    missing = []
    for (y0, m0, _a), (y1, m1, _c) in zip(series, series[1:], strict=False):
        step = _index(y0, m0) + 1
        while step < _index(y1, m1):
            missing.append(_label(_from_index(step)))
            step += 1
    out["part_months"] = part_months
    out["days_known"] = days_known
    if missing:
        return _refuse(out, log, "clean", "gaps", missing=missing[:6], missing_count=len(missing))
    held_out = max(MIN_HELD_OUT, months_ahead)
    need = SEASON + held_out
    # The trend plus month of year model learns from two years and is tested on the rest.
    out["season_needs"] = 2 * SEASON + held_out
    if len(series) < need:
        return _refuse(out, log, "clean", "too_short", full_months=len(series), needed=need)
    labels = [_label((y, m)) for y, m, _v in series]
    y_all = np.array([v for _y, _m, v in series], dtype=float)
    slots = np.array([m for _y, m, _v in series], dtype=int)
    out["history"] = [{"month": lab, "value": _r(v)} for lab, v in zip(labels, y_all, strict=True)]
    usual = float(np.median(y_all))
    spread = float(np.median(np.abs(y_all - usual))) or float(np.mean(np.abs(y_all - usual)))
    is_far = (y_all - usual > FAR_SPREADS * spread) if spread > 0 else np.zeros(len(y_all), bool)
    high = (y_all - usual > YEARLY_SPREADS * spread) if spread > 0 else is_far
    # A month far above the rest whose month of the year is high in every other year
    # too (a festival, a year end) is a yearly peak: the seasonal model is for it. It is
    # named, and kept as it is. A month that stands alone stays far above the rest.
    peaks: dict[int, list[str]] = {}
    for i in (int(k) for k in np.flatnonzero(is_far)):
        others = [j for j in range(len(y_all)) if slots[j] == slots[i] and j != i]
        if others and all(high[j] for j in others):
            peaks.setdefault(int(slots[i]), []).append(labels[i])
    for i in range(len(y_all)):
        if int(slots[i]) in peaks:
            is_far[i] = False
    out["yearly_peaks"] = [
        {"month_of_year": slot, "months": [lab for lab, s in zip(labels, slots, strict=True)
                                           if int(s) == slot]}
        for slot in sorted(peaks)
    ]
    # The usual level is the median of the other months, the ones not far above.
    usual = float(np.median(y_all[~is_far])) if (~is_far).any() else usual
    far = [
        {"month": lab, "value": _r(v), "usual": _r(usual)}
        for lab, v, flag in zip(labels, y_all, is_far, strict=True)
        if flag
    ]
    out["far_months"] = far
    out["months"] = {"first": labels[0], "last": labels[-1], "count": len(labels)}
    log.end("clean", "done", {
        "rows_read": len(rows), "full_months": len(labels), "first": labels[0],
        "last": labels[-1], "part_months": part_months, "days_known": days_known,
        "far_months": far, "yearly_peaks": out["yearly_peaks"],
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
    tested = [item for item in far if item["month"] in out["held_out"]["months"]]
    if tested:
        # A month far above the rest is one of the months the models are tested on: every
        # miss, the pick and the range would be measured against it. No line.
        return _refuse(out, log, "test", "far_month_tested", far=tested[0], far_count=len(far))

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
    bases = {name: misses[name] for name in BASELINES}
    rivals = {name: miss for name, miss in misses.items() if name not in BASELINES}
    best = min(rivals, key=lambda name: (rivals[name], name)) if rivals else None
    window = say_span(labels[cut], labels[-1])
    said = " and ".join(
        f"{GUESS_SAY[name]} was off by {_r(miss):,.2f}" for name, miss in bases.items()
    )
    if best is None or not all(rivals[best] < miss for miss in bases.values()):
        out["status"] = "no_better_than_baseline"
        out["reason"] = "no_better_than_baseline"
        out["why"] = (
            f"No model was less off than both simple guesses on the months used to test it, "
            f"{window}: {said} on average"
            + (f", {LABELS[best].lower()} by {_r(rivals[best]):,.2f}." if best else ".")
        )
        log.end("pick", "done", {"winner": None, "why": out["why"]})
        return out
    out["winner"] = best
    out["why"] = (
        f"{LABELS[best]} was off by {_r(rivals[best]):,.2f} on average on the months used to "
        f"test it, {window}, less than the best simple guess's {_r(min(bases.values())):,.2f}."
    )
    log.end("pick", "done", {"winner": best, "why": out["why"]})

    # 6. forecast
    log.start("forecast")
    model, call, _skipped = _fit(best, y_all, slots)
    ahead = _predict(best, model, y_all, slots, len(y_all), months_ahead, project=True)
    rms = float(next(d["held_out_rms_miss"] for d in out["models"] if d["name"] == best))
    end = _index(series[-1][0], series[-1][1])
    for step, point in enumerate(ahead, start=1):
        out["forecast"].append({
            "month": _label(_from_index(end + step)),
            "value": _r(point),
            "low": _r(point - RANGE_Z * rms),
            "high": _r(point + RANGE_Z * rms),
        })
    out["forecast_call"] = call
    if far and check_far:
        moved = _far_moves(
            out, rows, far, month, value, months_ahead, first_day, last_day, year
        )
        if moved:
            out["forecast"] = []
            return _refuse(out, log, "forecast", "far_month", **moved)
    out["status"] = "forecast"
    log.end("forecast", "done", {
        "call": call, "months": [p["month"] for p in out["forecast"]],
    })
    return out


def _far_moves(
    out: dict[str, Any],
    rows: list[dict[str, Any]],
    far: list[dict[str, Any]],
    month: str,
    value: str,
    months_ahead: int,
    first_day: Any,
    last_day: Any,
    year: str | None = None,
) -> dict[str, Any] | None:
    """Run every step again with each far month set to the usual level.

    Returns why no line may be drawn: the second pass draws no line, picks another
    model, or moves a forecast month by more than its range. None when it holds.
    """
    named = {item["month"]: item["usual"] for item in far}
    again_rows = []
    for row in rows:
        ym = month_of(row, month, year)
        label = _label(ym) if ym else ""
        again_rows.append({**row, value: named[label]} if label in named else dict(row))
    again = forecast(
        again_rows,
        month=month,
        value=value,
        months_ahead=months_ahead,
        first_day=first_day,
        last_day=last_day,
        check_far=False,
        year=year,
    )
    detail: dict[str, Any] = {"far": far[0], "far_count": len(far)}
    if again["status"] != "forecast" or again["winner"] != out["winner"]:
        return {**detail, "without_it": again["status"], "winner_without_it": again["winner"]}
    for point, other in zip(out["forecast"], again["forecast"], strict=True):
        width = point["high"] - point["value"]
        shift = abs(point["value"] - other["value"])
        if shift > width:
            return {
                **detail,
                "without_it": "moved",
                "moved_month": point["month"],
                "moved_by": _r(shift),
                "range": _r(width),
            }
    return None


def _fit(name: str, y: Any, slots: Any) -> tuple[Any, str, str | None]:
    """The fitted model, the exact library call with its parameters, and why it was skipped."""
    if name == BASELINE:
        if len(y) < SEASON:
            return None, "", f"needs {SEASON} months to learn from"
        return None, "y[t - 12] (no library call)", None
    if name == LAST_VALUE:
        if len(y) < 1:
            return None, "", "needs 1 month to learn from"
        return None, "y[last known month] (no library call)", None
    if name == "trend_and_season" and len(y) < 2 * SEASON:
        return None, "", f"needs {2 * SEASON} months to learn from"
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
    if name == LAST_VALUE:
        return np.full(len(steps), float(y[start - 1]), dtype=float)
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
        "role": "baseline" if name in BASELINES else "candidate",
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


def year_month(raw: Any) -> tuple[int, int] | None:
    """(year, month) of a month cell; else None.

    A date or a datetime; text that starts ``YYYY-MM`` (or ``YYYY/MM``); or a whole
    number, or text of six digits, written ``YYYYMM`` (``202507`` is July 2025).
    """
    if isinstance(raw, datetime | date):
        return raw.year, raw.month
    if isinstance(raw, bool):
        return None
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    text = str(raw if raw is not None else "").strip()
    if isinstance(raw, int) or (len(text) == 6 and text.isdigit()):
        if len(text) != 6 or not text.isdigit():
            return None
        year, mon = int(text[:4]), int(text[4:])
        # A calendar year only: a count such as 100512 is not a month.
        return (year, mon) if 1 <= mon <= 12 and 1900 <= year <= 2999 else None
    try:
        year, mon = int(text[0:4]), int(text[5:7])
    except ValueError:
        return None
    if len(text) < 7 or text[4] not in "-/" or not 1 <= mon <= 12:
        return None
    return year, mon


def month_of(row: dict[str, Any], month: str, year: str | None = None) -> tuple[int, int] | None:
    """(year, month) of one history row.

    ``year`` None: the ``month`` cell is a month (``year_month``). Else the month is in
    two columns: ``year`` holds the year and ``month`` the month number, 1 to 12.
    """
    if year is None:
        return year_month(row.get(month))
    y, m = number(row.get(year)), number(row.get(month))
    if y is None or m is None or not y.is_integer() or not m.is_integer():
        return None
    if not 1 <= int(m) <= 12 or not 1900 <= int(y) <= 2999:
        return None
    return int(y), int(m)


def _day(raw: Any) -> date | None:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw or "").strip()[:10])
    except ValueError:
        return None


def number(raw: Any) -> float | None:
    """A finite number from a cell, or None."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        got = float(raw)
    except (TypeError, ValueError):
        return None
    return got if math.isfinite(got) else None


def _part(
    edge: str, item: tuple[int, int, float], day: date, short: int, used: bool
) -> dict[str, Any]:
    """A first or last month the table's own dates do not cover to its edge."""
    return {
        "month": _label((item[0], item[1])),
        "edge": edge,
        "day": day.isoformat(),
        "missing_days": short,
        "used": used,
    }


def _index(year: int, mon: int) -> int:
    return year * 12 + mon - 1


def _from_index(index: int) -> tuple[int, int]:
    return index // 12, index % 12 + 1


def _label(ym: tuple[int, int]) -> str:
    return f"{ym[0]:04d}-{ym[1]:02d}"


MONTH_NAMES = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def say_month(raw: Any, *, year: bool = True) -> str:
    """A month as a person reads it: ``2025-01`` is ``Jan 2025`` (``Jan`` with ``year`` False).

    Anything that is not a month is given back as it is.
    """
    ym = year_month(raw)
    if ym is None:
        return str(raw if raw is not None else "")
    return f"{MONTH_NAMES[ym[1] - 1]} {ym[0]}" if year else MONTH_NAMES[ym[1] - 1]


def say_span(first: Any, last: Any) -> str:
    """Two months as a span: ``Oct to Dec 2024``, or ``Nov 2024 to Jan 2025``."""
    a, b = year_month(first), year_month(last)
    if a is None or b is None:
        return " to ".join(x for x in (say_month(first), say_month(last)) if x)
    if a == b:
        return say_month(first)
    if a[0] == b[0]:
        return f"{say_month(first, year=False)} to {say_month(last)}"
    return f"{say_month(first)} to {say_month(last)}"


def say_day(raw: Any) -> str:
    """A day as a person reads it: ``2024-12-29`` is ``29 Dec 2024``. Else as it is."""
    text = str(raw if raw is not None else "")
    try:
        day = date.fromisoformat(text[:10])
    except ValueError:
        return text
    return f"{day.day} {MONTH_NAMES[day.month - 1]} {day.year}"


def _r(value: Any) -> float:
    return round(float(value), 2)


def main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Netie monthly forecast")
    parser.add_argument("rows")
    parser.add_argument("--month", required=True)
    parser.add_argument("--value", required=True)
    parser.add_argument("--months-ahead", type=int, required=True)
    parser.add_argument("--first-day", default=None)
    parser.add_argument("--last-day", default=None)
    parser.add_argument("--year", default=None, help="the year column, when months are 1 to 12")
    args = parser.parse_args(argv)
    with open(args.rows, encoding="utf-8") as handle:
        rows = json.load(handle)
    result = forecast(
        rows,
        month=args.month,
        value=args.value,
        months_ahead=args.months_ahead,
        first_day=args.first_day,
        last_day=args.last_day,
        year=args.year,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
