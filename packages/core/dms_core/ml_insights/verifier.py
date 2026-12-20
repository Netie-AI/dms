"""Cross-check every numeric claim in a narrative against executed rows and backtests."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from dms_core.ml_insights.flag import is_ml_insights_enabled
from dms_core.ml_insights.models import (
    AnomalyRecord,
    BacktestResult,
    DriverContribution,
    FigureCheckResult,
    VerifierResult,
)

DEFAULT_REL = 1e-6
DEFAULT_ABS = 1e-6
_NUMBER = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"\(?-?(?:"
    r"\d{1,3}(?:,\d{3})+(?:\.\d+)?"
    r"|\d+\.\d+"
    r"|\d+"
    r")(?:[eE][+-]?\d+)?\)?%?"
)


def verify_narrative(
    narrative: str,
    rows: Sequence[Mapping[str, Any]] | Sequence[Sequence[Any]],
    *,
    backtest: BacktestResult | None = None,
    contributions: Sequence[DriverContribution] | None = None,
    anomalies: Sequence[AnomalyRecord] | None = None,
    extra_values: Sequence[float] | None = None,
    rel: float = DEFAULT_REL,
    abs_tol: float = DEFAULT_ABS,
    strict: bool = True,
) -> VerifierResult:
    """Flag and strip figures that are not in the executed numbers.

    Matching is numeric with relative/absolute tolerance. A percent is tried
    as both the written percent and the 0-1 fraction. Unverified spans are
    stripped from ``verified_narrative``. Strict mode abstains when any
    figure fails.
    """
    if not is_ml_insights_enabled():
        return VerifierResult(
            abstained=True, reason="flag_off", verified_narrative="", unverified_count=0
        )
    allowed = _collect_allowed(rows, backtest, contributions, anomalies, extra_values)
    checks: list[FigureCheckResult] = []
    verified_text = narrative
    # Walk from the end so replacements keep earlier spans stable.
    spans = list(_NUMBER.finditer(narrative))
    for match in reversed(spans):
        raw = match.group(0)
        value = _parse_number(raw)
        if value is None:
            continue
        candidates = [value]
        if raw.endswith("%"):
            candidates.append(value / 100.0 if abs(value) > 1.0 + 1e-12 else value * 100.0)
        hit = _best_match(candidates, allowed, rel, abs_tol)
        if hit is None:
            checks.append(FigureCheckResult(raw=raw, value=value, verified=False))
            verified_text = verified_text[: match.start()] + verified_text[match.end() :]
            continue
        source, allowed_val = hit
        checks.append(
            FigureCheckResult(
                raw=raw,
                value=value,
                verified=True,
                source=source,
                delta=abs(value - allowed_val),
            )
        )
    checks.reverse()
    unverified = sum(1 for c in checks if not c.verified)
    collapsed = re.sub(r"[ \t]{2,}", " ", verified_text)
    collapsed = re.sub(r" ?\n ?", "\n", collapsed).strip()
    abstained = bool(strict and unverified)
    return VerifierResult(
        abstained=abstained,
        reason="unverified_figures" if abstained else None,
        verified_narrative=collapsed,
        checks=checks,
        unverified_count=unverified,
    )


def _collect_allowed(
    rows: Sequence[Mapping[str, Any]] | Sequence[Sequence[Any]],
    backtest: BacktestResult | None,
    contributions: Sequence[DriverContribution] | None,
    anomalies: Sequence[AnomalyRecord] | None,
    extra_values: Sequence[float] | None,
) -> list[tuple[str, float]]:
    allowed: list[tuple[str, float]] = []
    for row in rows:
        items: Sequence[Any] = list(row.values()) if isinstance(row, Mapping) else list(row)
        for item in items:
            num = _try_float(item)
            if num is not None:
                allowed.append(("row", num))
    if backtest is not None:
        for score in backtest.scores:
            for label, val in (
                ("mape", score.mape),
                ("rmse", score.rmse),
                ("mae", score.mae),
                ("smape", score.smape),
            ):
                if val is not None:
                    allowed.append((f"backtest.{score.name}.{label}", val))
            allowed.append((f"backtest.{score.name}.n_holdout", float(score.n_holdout)))
        for i, point in enumerate(backtest.intervals):
            allowed.append((f"interval.{i}.p10", point.p10))
            allowed.append((f"interval.{i}.p50", point.p50))
            allowed.append((f"interval.{i}.p90", point.p90))
        for i, yhat in enumerate(backtest.point_forecast):
            allowed.append((f"forecast.{i}", yhat))
        for i, resid in enumerate(backtest.holdout_residuals):
            allowed.append((f"residual.{i}", resid))
        if backtest.horizon:
            allowed.append(("horizon", float(backtest.horizon)))
    if contributions:
        for item in contributions:
            allowed.append((f"driver.{item.group_key}", item.contribution))
            allowed.append((f"driver.{item.group_key}.share", item.share))
            if item.mix_effect is not None:
                allowed.append((f"driver.{item.group_key}.mix", item.mix_effect))
            if item.rate_effect is not None:
                allowed.append((f"driver.{item.group_key}.rate", item.rate_effect))
        total = sum(item.contribution for item in contributions)
        allowed.append(("driver.total_delta", total))
    if anomalies:
        for item in anomalies:
            allowed.append((f"anomaly.{item.key}", item.value))
            allowed.append((f"anomaly.{item.key}.score", item.score))
    if extra_values:
        for i, val in enumerate(extra_values):
            allowed.append((f"extra.{i}", float(val)))
    return allowed


def _best_match(
    candidates: Sequence[float],
    allowed: Sequence[tuple[str, float]],
    rel: float,
    abs_tol: float,
) -> tuple[str, float] | None:
    best: tuple[str, float, float] | None = None
    for cand in candidates:
        for source, val in allowed:
            if _close(cand, val, rel, abs_tol):
                delta = abs(cand - val)
                if best is None or delta < best[2]:
                    best = (source, val, delta)
    if best is None:
        return None
    return best[0], best[1]


def _close(left: float, right: float, rel: float, abs_tol: float) -> bool:
    if not math.isfinite(left) or not math.isfinite(right):
        return False
    if abs(left - right) <= abs_tol:
        return True
    scale = max(abs(left), abs(right))
    if scale == 0:
        return True
    if abs(left - right) <= rel * scale:
        return True
    # Two-decimal rounding (common in narratives that print money-like figures).
    return round(left, 2) == round(right, 2) and abs(left - right) < 0.01 + abs_tol


def _parse_number(raw: str) -> float | None:
    text = raw.strip()
    pct = text.endswith("%")
    if pct:
        text = text[:-1]
    text = text.replace(",", "").replace("(", "").replace(")", "")
    try:
        val = float(text)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _try_float(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        val = float(value)
        return val if math.isfinite(val) else None
    try:
        val = float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None
