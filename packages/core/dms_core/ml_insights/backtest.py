"""Multi-model rolling-origin backtest. Winner is the holdout metric, never in-sample."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import Any

from dms_core.ml_insights.flag import is_ml_insights_enabled
from dms_core.ml_insights.models import BacktestResult, IntervalPoint, ModelScore, canonical_sha256

MIN_TRAIN = 8
PredictFn = Callable[[list[float], int], list[float]]


def backtest_series(
    series: Sequence[Any],
    *,
    horizon: int = 6,
    season: int | None = None,
    features: Sequence[Sequence[Any]] | None = None,
    sql: str = "",
    data_payload: Any | None = None,
) -> BacktestResult:
    """Rolling-origin cross-validation across naive, seasonal, trend, and optional ridge/GBRT."""
    if not is_ml_insights_enabled():
        return BacktestResult(abstained=True, reason="flag_off")
    cleaned, nan_note = _clean_series(series)
    data_hash = canonical_sha256(data_payload if data_payload is not None else list(series))
    sql_hash = canonical_sha256(sql)
    if cleaned is None:
        return BacktestResult(
            abstained=True,
            reason=nan_note or "series_unusable",
            data_sha256=data_hash,
            sql_sha256=sql_hash,
            horizon=horizon,
        )
    n = len(cleaned)
    horizon = max(1, int(horizon))
    season_n = _pick_season(n, season)
    min_train = max(MIN_TRAIN, season_n, horizon)
    if n < min_train + 1:
        return BacktestResult(
            abstained=True,
            reason="too_few_rows",
            data_sha256=data_hash,
            sql_sha256=sql_hash,
            horizon=horizon,
        )
    if _variance(cleaned) <= 0:
        # Flat series: still forecast with naive; intervals collapse to the level.
        pass

    feat_matrix = _align_features(features, n)
    candidates = _candidate_models(season_n, feat_matrix)

    scores: list[ModelScore] = []
    residual_map: dict[str, list[float]] = {}
    for name, fn in candidates:
        oos = _rolling_origin(cleaned, fn, horizon=horizon, min_train=min_train)
        if oos is None:
            continue
        actual, predicted = oos
        resid = [a - p for a, p in zip(actual, predicted, strict=True)]
        residual_map[name] = resid
        scores.append(
            ModelScore(
                name=name,
                mape=_mape(actual, predicted),
                rmse=_rmse(actual, predicted),
                mae=_mae(actual, predicted),
                smape=_smape(actual, predicted),
                n_holdout=len(actual),
            )
        )
    if not scores:
        return BacktestResult(
            abstained=True,
            reason="no_model_scored",
            data_sha256=data_hash,
            sql_sha256=sql_hash,
            horizon=horizon,
        )

    winner = min(scores, key=_score_key)
    for item in scores:
        item.selected = item.name == winner.name
    point = dict(candidates)[winner.name](cleaned, horizon)
    intervals = _intervals(point, residual_map.get(winner.name) or [])
    return BacktestResult(
        selected_model=winner.name,
        scores=scores,
        intervals=intervals,
        point_forecast=point,
        holdout_residuals=residual_map.get(winner.name) or [],
        data_sha256=data_hash,
        sql_sha256=sql_hash,
        horizon=horizon,
    )


def _candidate_models(
    season: int, feat_matrix: list[list[float]] | None
) -> list[tuple[str, PredictFn]]:
    def damped(history: list[float], horizon: int) -> list[float]:
        return _holt_damped(history, horizon)

    def linear(history: list[float], horizon: int) -> list[float]:
        return _linear_seasonal(history, horizon, season)

    def seasonal(history: list[float], horizon: int) -> list[float]:
        return _seasonal_naive(history, horizon, season)

    models: list[tuple[str, PredictFn]] = [
        ("naive", _naive),
        ("damped_trend", damped),
        ("linear_seasonal", linear),
    ]
    if season >= 2:
        models.insert(1, ("seasonal_naive", seasonal))
    if feat_matrix is not None:
        def ridge(history: list[float], horizon: int) -> list[float]:
            return _ridge(history, horizon, feat_matrix)

        models.append(("ridge", ridge))
        gbrt = _maybe_gbrt(feat_matrix)
        if gbrt is not None:
            models.append(("gbrt", gbrt))
    return models


def _rolling_origin(
    series: list[float],
    predict: PredictFn,
    *,
    horizon: int,
    min_train: int,
) -> tuple[list[float], list[float]] | None:
    actual: list[float] = []
    predicted: list[float] = []
    origin = min_train
    n = len(series)
    while origin < n:
        step = min(horizon, n - origin)
        try:
            yhat = predict(series[:origin], step)
        except Exception:  # noqa: BLE001
            origin += 1
            continue
        if len(yhat) < step:
            origin += 1
            continue
        actual.extend(series[origin : origin + step])
        predicted.extend(float(v) for v in yhat[:step])
        origin += 1
    if len(actual) < 1:
        return None
    return actual, predicted


def _naive(history: list[float], horizon: int) -> list[float]:
    last = history[-1] if history else 0.0
    return [last] * horizon


def _seasonal_naive(history: list[float], horizon: int, season: int) -> list[float]:
    if season < 1 or season > len(history):
        return _naive(history, horizon)
    return [history[-season + ((h - 1) % season)] for h in range(1, horizon + 1)]


def _holt_damped(
    history: list[float], horizon: int, *, phi: float = 0.9, alpha: float = 0.35, beta: float = 0.15
) -> list[float]:
    if len(history) < 2:
        return _naive(history, horizon)
    level = history[0]
    trend = history[1] - history[0]
    for y in history[1:]:
        prev = level
        level = alpha * y + (1.0 - alpha) * (level + phi * trend)
        trend = beta * (level - prev) + (1.0 - beta) * phi * trend
    out: list[float] = []
    for h in range(1, horizon + 1):
        damp = sum(phi**i for i in range(1, h + 1))
        out.append(level + trend * damp)
    return out


def _linear_seasonal(history: list[float], horizon: int, season: int) -> list[float]:
    n = len(history)
    if n < 2:
        return _naive(history, horizon)
    xs = list(range(n))
    xbar = (n - 1) / 2.0
    ybar = sum(history) / n
    varx = sum((x - xbar) ** 2 for x in xs) or 1.0
    slope = sum((x - xbar) * (y - ybar) for x, y in zip(xs, history, strict=True)) / varx
    intercept = ybar - slope * xbar
    fitted = [intercept + slope * x for x in xs]
    resid = [y - f for y, f in zip(history, fitted, strict=True)]
    period = max(2, season)
    buckets = [0.0] * period
    counts = [0] * period
    for i, r in enumerate(resid):
        buckets[i % period] += r
        counts[i % period] += 1
    seas = [b / c if c else 0.0 for b, c in zip(buckets, counts, strict=True)]
    out: list[float] = []
    for h in range(1, horizon + 1):
        t = n + h - 1
        out.append(intercept + slope * t + seas[t % period])
    return out


def _ridge(history: list[float], horizon: int, feat_matrix: list[list[float]]) -> list[float]:
    n = len(history)
    if n < 4:
        return _naive(history, horizon)
    train_x: list[list[float]] = []
    train_y: list[float] = []
    for i in range(1, n):
        row = [1.0, float(i), history[i - 1]]
        if i < len(feat_matrix):
            row.extend(feat_matrix[i])
        train_x.append(row)
        train_y.append(history[i])
    coef = _solve_ridge(train_x, train_y, l2=1.0)
    if coef is None:
        return _naive(history, horizon)
    last = history[-1]
    extra = feat_matrix[n - 1] if feat_matrix and n - 1 < len(feat_matrix) else []
    out: list[float] = []
    for h in range(1, horizon + 1):
        t = n + h - 1
        x = [1.0, float(t), last, *extra]
        yhat = sum(c * xv for c, xv in zip(coef, x, strict=False))
        out.append(yhat)
        last = yhat
    return out


def _maybe_gbrt(feat_matrix: list[list[float]]) -> PredictFn | None:
    try:
        from sklearn.ensemble import GradientBoostingRegressor
    except ImportError:
        return None

    def predict(
        history: list[float], horizon: int, feats: list[list[float]] = feat_matrix
    ) -> list[float]:
        n = len(history)
        if n < 8:
            return _naive(history, horizon)
        xs: list[list[float]] = []
        ys: list[float] = []
        for i in range(1, n):
            row = [float(i), history[i - 1]]
            if i < len(feats):
                row.extend(feats[i])
            xs.append(row)
            ys.append(history[i])
        model = GradientBoostingRegressor(random_state=0, n_estimators=40, max_depth=2)
        model.fit(xs, ys)
        last = history[-1]
        extra = feats[n - 1] if feats and n - 1 < len(feats) else []
        out: list[float] = []
        for h in range(1, horizon + 1):
            t = n + h - 1
            yhat = float(model.predict([[float(t), last, *extra]])[0])
            out.append(yhat)
            last = yhat
        return out

    return predict


def _solve_ridge(x: list[list[float]], y: list[float], *, l2: float) -> list[float] | None:
    try:
        import numpy as np
    except ImportError:
        return _solve_ridge_py(x, y, l2=l2)
    mat = np.asarray(x, dtype=float)
    vec = np.asarray(y, dtype=float)
    n_f = mat.shape[1]
    gram = mat.T @ mat + l2 * np.eye(n_f)
    try:
        coef = np.linalg.solve(gram, mat.T @ vec)
    except np.linalg.LinAlgError:
        return None
    return [float(c) for c in coef]


def _solve_ridge_py(x: list[list[float]], y: list[float], *, l2: float) -> list[float] | None:
    n_f = len(x[0]) if x else 0
    if n_f == 0:
        return None
    gram = [[l2 if i == j else 0.0 for j in range(n_f)] for i in range(n_f)]
    rhs = [0.0] * n_f
    for row, yi in zip(x, y, strict=True):
        for i in range(n_f):
            rhs[i] += row[i] * yi
            for j in range(n_f):
                gram[i][j] += row[i] * row[j]
    return _gauss(gram, rhs)


def _gauss(a: list[list[float]], b: list[float]) -> list[float] | None:
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for i in range(n):
        pivot = max(range(i, n), key=lambda r: abs(m[r][i]))
        if abs(m[pivot][i]) < 1e-12:
            return None
        m[i], m[pivot] = m[pivot], m[i]
        div = m[i][i]
        for j in range(i, n + 1):
            m[i][j] /= div
        for r in range(n):
            if r == i:
                continue
            factor = m[r][i]
            for j in range(i, n + 1):
                m[r][j] -= factor * m[i][j]
    return [m[i][n] for i in range(n)]


def _intervals(point: list[float], residuals: list[float]) -> list[IntervalPoint]:
    q10, q50, q90 = _residual_quantiles(residuals)
    out: list[IntervalPoint] = []
    for yhat in point:
        p50 = float(yhat)
        p10 = p50 + q10
        p90 = p50 + q90
        if p10 > p50:
            p10 = p50
        if p90 < p50:
            p90 = p50
        out.append(IntervalPoint(p10=p10, p50=p50, p90=p90))
    return out


def _residual_quantiles(residuals: list[float]) -> tuple[float, float, float]:
    if len(residuals) >= 5:
        ordered = sorted(residuals)
        return _quantile(ordered, 0.10), _quantile(ordered, 0.50), _quantile(ordered, 0.90)
    if residuals:
        mean = sum(residuals) / len(residuals)
        var = sum((r - mean) ** 2 for r in residuals) / len(residuals)
        s = math.sqrt(var) if var > 0 else 0.0
    else:
        s = 0.0
    return -1.2816 * s, 0.0, 1.2816 * s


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


def _clean_series(series: Sequence[Any]) -> tuple[list[float] | None, str | None]:
    raw: list[float | None] = []
    for item in series:
        if item is None or item == "":
            raw.append(None)
            continue
        try:
            val = float(item)
        except (TypeError, ValueError):
            raw.append(None)
            continue
        raw.append(val if math.isfinite(val) else None)
    if not raw:
        return None, "empty_series"
    idxs: list[int] = []
    vals: list[float] = []
    for i, item in enumerate(raw):
        if item is None:
            continue
        idxs.append(i)
        vals.append(item)
    if len(vals) < MIN_TRAIN:
        return None, "too_few_rows"
    filled = [0.0] * len(raw)
    pos = 0
    for i, item in enumerate(raw):
        if item is not None:
            filled[i] = item
            continue
        while pos + 1 < len(idxs) and idxs[pos + 1] < i:
            pos += 1
        if i < idxs[0]:
            filled[i] = vals[0]
        elif i > idxs[-1]:
            filled[i] = vals[-1]
        else:
            lo = pos
            hi = min(pos + 1, len(idxs) - 1)
            span = idxs[hi] - idxs[lo]
            weight = (i - idxs[lo]) / span if span else 0.0
            filled[i] = vals[lo] * (1.0 - weight) + vals[hi] * weight
    return filled, None


def _align_features(
    features: Sequence[Sequence[Any]] | None, n: int
) -> list[list[float]] | None:
    if not features:
        return None
    out: list[list[float]] = []
    for i in range(n):
        if i >= len(features):
            out.append(out[-1] if out else [])
            continue
        row = []
        for item in features[i]:
            try:
                val = float(item)
            except (TypeError, ValueError):
                val = 0.0
            row.append(val if math.isfinite(val) else 0.0)
        out.append(row)
    if not out or not out[0]:
        return None
    return out


def _pick_season(n: int, season: int | None) -> int:
    if season is not None and 2 <= season <= max(2, n // 2):
        return int(season)
    for candidate in (7, 12, 4, 24):
        if candidate * 2 <= n:
            return candidate
    return 2 if n >= 8 else max(2, n // 2 or 2)


def _variance(series: list[float]) -> float:
    if not series:
        return 0.0
    mean = sum(series) / len(series)
    return sum((x - mean) ** 2 for x in series) / len(series)


def _mape(actual: list[float], predicted: list[float]) -> float | None:
    ratios = [
        abs(a - p) / abs(a)
        for a, p in zip(actual, predicted, strict=True)
        if a != 0
    ]
    if not ratios:
        return None
    return 100.0 * sum(ratios) / len(ratios)


def _smape(actual: list[float], predicted: list[float]) -> float | None:
    ratios = []
    for a, p in zip(actual, predicted, strict=True):
        denom = abs(a) + abs(p)
        if denom == 0:
            continue
        ratios.append(2.0 * abs(a - p) / denom)
    if not ratios:
        return None
    return 100.0 * sum(ratios) / len(ratios)


def _rmse(actual: list[float], predicted: list[float]) -> float:
    err = [(a - p) ** 2 for a, p in zip(actual, predicted, strict=True)]
    return math.sqrt(sum(err) / len(err)) if err else 0.0


def _mae(actual: list[float], predicted: list[float]) -> float:
    err = [abs(a - p) for a, p in zip(actual, predicted, strict=True)]
    return sum(err) / len(err) if err else 0.0


def _score_key(score: ModelScore) -> tuple[float, float, float]:
    mape = score.mape if score.mape is not None else math.inf
    rmse = score.rmse if score.rmse is not None else math.inf
    mae = score.mae if score.mae is not None else math.inf
    return (mape, rmse, mae)
