"""Generic variance-bridge attribution and robust anomaly detection."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from dms_core.ml_insights.flag import is_ml_insights_enabled
from dms_core.ml_insights.models import AnomalyRecord, DriverContribution, DriverResult

Z_THRESHOLD = 3.5
IQR_K = 1.5
SEASONAL_Z = 3.0


def attribute_and_detect(
    rows: Sequence[Mapping[str, Any]],
    *,
    measure: str,
    group: str | None = None,
    period: str | None = None,
    volume: str | None = None,
    season: int | None = None,
) -> DriverResult:
    """Period-over-period contributions plus z / IQR / seasonal-residual flags."""
    if not is_ml_insights_enabled():
        return DriverResult(abstained=True, reason="flag_off")
    if not rows:
        return DriverResult(abstained=True, reason="no_rows")
    if measure not in (rows[0].keys() if rows else []):
        # Scan all rows for the measure key; a missing first row is not domain.
        if not any(measure in row for row in rows):
            return DriverResult(abstained=True, reason="measure_missing")

    contributions: list[DriverContribution] = []
    total_delta = 0.0
    if group and period:
        bridge = _variance_bridge(rows, measure=measure, group=group, period=period, volume=volume)
        if bridge is None:
            return DriverResult(abstained=True, reason="too_few_periods")
        contributions, total_delta = bridge

    anomalies = detect_anomalies(
        rows, measure=measure, group=group, period=period, season=season
    )
    return DriverResult(
        total_delta=total_delta,
        contributions=contributions,
        anomalies=anomalies,
    )


def variance_bridge(
    rows: Sequence[Mapping[str, Any]],
    *,
    measure: str,
    group: str,
    period: str,
    volume: str | None = None,
) -> DriverResult:
    """Additive (and optional mix-rate) bridge. Contributions sum to total delta."""
    packed = attribute_and_detect(
        rows, measure=measure, group=group, period=period, volume=volume
    )
    return packed


def detect_anomalies(
    rows: Sequence[Mapping[str, Any]],
    *,
    measure: str,
    group: str | None = None,
    period: str | None = None,
    season: int | None = None,
) -> list[AnomalyRecord]:
    if not is_ml_insights_enabled():
        return []
    series = _measure_series(rows, measure, group=group, period=period)
    if len(series) < 4:
        return []
    values = [item[1] for item in series]
    z_flags = _robust_z(values)
    iqr_flags = _iqr(values)
    seas_flags = _seasonal_residual(values, season)
    out: list[AnomalyRecord] = []
    seen: set[str] = set()
    for idx, (key, value) in enumerate(series):
        hits: list[tuple[str, float]] = []
        if z_flags[idx][0]:
            hits.append(("robust_z", z_flags[idx][1]))
        if iqr_flags[idx][0]:
            hits.append(("iqr", iqr_flags[idx][1]))
        if seas_flags[idx][0]:
            hits.append(("seasonal_residual", seas_flags[idx][1]))
        if not hits:
            continue
        method, score = max(hits, key=lambda h: abs(h[1]))
        rec_key = str(key)
        if rec_key in seen:
            rec_key = f"{rec_key}#{idx}"
        seen.add(rec_key)
        out.append(
            AnomalyRecord(
                key=rec_key,
                value=value,
                score=score,
                method=method,
                is_anomaly=True,
            )
        )
    return out


def _variance_bridge(
    rows: Sequence[Mapping[str, Any]],
    *,
    measure: str,
    group: str,
    period: str,
    volume: str | None,
) -> tuple[list[DriverContribution], float] | None:
    periods = sorted({_key(row.get(period)) for row in rows if period in row})
    periods = [p for p in periods if p != ""]
    if len(periods) < 2:
        return None
    earlier, later = periods[-2], periods[-1]
    by_group: dict[str, dict[str, dict[str, float]]] = defaultdict(
        lambda: {"earlier": {"v": 0.0, "q": 0.0}, "later": {"v": 0.0, "q": 0.0}}
    )
    for row in rows:
        p = _key(row.get(period))
        g = _key(row.get(group))
        val = _num(row.get(measure))
        if val is None:
            continue
        qty = _num(row.get(volume)) if volume else None
        if p == earlier:
            by_group[g]["earlier"]["v"] += val
            by_group[g]["earlier"]["q"] += qty if qty is not None else 0.0
        elif p == later:
            by_group[g]["later"]["v"] += val
            by_group[g]["later"]["q"] += qty if qty is not None else 0.0
    contribs: list[DriverContribution] = []
    total = 0.0
    for g, sides in sorted(by_group.items()):
        v0 = sides["earlier"]["v"]
        v1 = sides["later"]["v"]
        delta = v1 - v0
        total += delta
        mix_effect = rate_effect = None
        if volume:
            q0 = sides["earlier"]["q"]
            q1 = sides["later"]["q"]
            r0 = (v0 / q0) if q0 else 0.0
            r1 = (v1 / q1) if q1 else 0.0
            mix_effect = (q1 - q0) * r0
            rate_effect = q1 * (r1 - r0)
        contribs.append(
            DriverContribution(
                group_key=g,
                contribution=delta,
                mix_effect=mix_effect,
                rate_effect=rate_effect,
            )
        )
    if abs(total) > 1e-15:
        for item in contribs:
            item.share = item.contribution / total
    else:
        for item in contribs:
            item.share = 0.0
    return contribs, total


def _measure_series(
    rows: Sequence[Mapping[str, Any]],
    measure: str,
    *,
    group: str | None,
    period: str | None,
) -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    for i, row in enumerate(rows):
        val = _num(row.get(measure))
        if val is None:
            continue
        parts = []
        if period and period in row:
            parts.append(_key(row.get(period)))
        if group and group in row:
            parts.append(_key(row.get(group)))
        parts.append(str(i))
        out.append(("|".join(parts), val))
    return out


def _robust_z(values: list[float]) -> list[tuple[bool, float]]:
    med = _median(values)
    abs_dev = [abs(v - med) for v in values]
    mad = _median(abs_dev)
    if mad <= 0:
        # Fall back to mean/std when MAD collapses (flat bulk + spikes still score).
        return _std_z(values)
    out: list[tuple[bool, float]] = []
    for v in values:
        score = 0.6745 * (v - med) / mad
        out.append((abs(score) >= Z_THRESHOLD, score))
    return out


def _std_z(values: list[float]) -> list[tuple[bool, float]]:
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / len(values)
    s = math.sqrt(var) if var > 0 else 0.0
    if s <= 0:
        return [(False, 0.0) for _ in values]
    out: list[tuple[bool, float]] = []
    for v in values:
        score = (v - mean) / s
        out.append((abs(score) >= 5.0, score))
    return out


def _iqr(values: list[float]) -> list[tuple[bool, float]]:
    ordered = sorted(values)
    q1 = _quantile(ordered, 0.25)
    q3 = _quantile(ordered, 0.75)
    iqr = q3 - q1
    if iqr <= 0:
        return [(False, 0.0) for _ in values]
    lo = q1 - IQR_K * iqr
    hi = q3 + IQR_K * iqr
    out: list[tuple[bool, float]] = []
    for v in values:
        if v < lo:
            out.append((True, (v - lo) / iqr))
        elif v > hi:
            out.append((True, (v - hi) / iqr))
        else:
            out.append((False, 0.0))
    return out


def _seasonal_residual(values: list[float], season: int | None) -> list[tuple[bool, float]]:
    n = len(values)
    period = season if season and 2 <= season <= n // 2 else _guess_season(n)
    if period < 2 or n < period * 2:
        return [(False, 0.0) for _ in values]
    resid: list[float] = []
    for i, v in enumerate(values):
        resid.append(v - values[i - period] if i >= period else 0.0)
    tail = resid[period:]
    if len(tail) < 2:
        return [(False, 0.0) for _ in values]
    mean = sum(tail) / len(tail)
    var = sum((r - mean) ** 2 for r in tail) / len(tail)
    s = math.sqrt(var) if var > 0 else 0.0
    if s <= 0:
        return [(False, 0.0) for _ in values]
    out: list[tuple[bool, float]] = [(False, 0.0)] * period
    for r in tail:
        score = (r - mean) / s
        out.append((abs(score) >= SEASONAL_Z, score))
    return out


def _guess_season(n: int) -> int:
    for candidate in (7, 12, 4):
        if candidate * 2 <= n:
            return candidate
    return 0


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    m = len(ordered)
    if m == 0:
        return 0.0
    if m % 2:
        return ordered[m // 2]
    return 0.5 * (ordered[m // 2 - 1] + ordered[m // 2])


def _quantile(ordered: list[float], q: float) -> float:
    if not ordered:
        return 0.0
    pos = q * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return ordered[lo]
    w = pos - lo
    return ordered[lo] * (1.0 - w) + ordered[hi] * w


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    try:
        val = float(value)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _key(value: Any) -> str:
    return "" if value is None else str(value)
