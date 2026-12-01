"""FORECAST-TOOL-01 (dms#640) sandbox. Run as a script, never imported by the ask path.

    python -I forecast_sandbox.py   < request.json   > result.json

Standard library only, so it needs nothing from DMS and nothing from the
network. Before any model code runs it removes network access from this
process (socket creation, connection and name lookup raise) and, where the OS
allows it, caps CPU seconds. The parent also caps wall time.

Request: ``{"series": [float, ...], "season": int, "horizon": int, "folds": 3}``.

Models: seasonal naive (the baseline), drift, Holt (additive trend), and
Holt-Winters (additive trend and season, when there are two full seasons).
Each is scored by a rolling-origin backtest at the requested horizon. MASE is
scaled by the in-sample seasonal-naive error. The winner is the lowest MASE
among the non-baseline models; it is served only if it beats seasonal naive.
Intervals come from the one-step residuals, widened with the square root of
the step, and their backtest coverage is reported.
"""

from __future__ import annotations

import json
import math
import sys
from collections.abc import Callable, Sequence

Z80 = 1.2815515655446004
Z95 = 1.959963984540054
CPU_SECONDS = 60
_GRID = (0.1, 0.3, 0.5, 0.7, 0.9)
BASELINE = "seasonal_naive"


def block_network() -> None:
    """Every socket path raises from here on. Nothing in this file needs one."""
    import socket

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError("network is disabled in the forecast sandbox")

    socket.socket = refuse  # type: ignore[assignment,misc]
    socket.create_connection = refuse  # type: ignore[assignment]
    socket.getaddrinfo = refuse  # type: ignore[assignment]
    socket.socketpair = refuse  # type: ignore[assignment]
    socket.fromfd = refuse  # type: ignore[assignment]


def cap_cpu(seconds: int = CPU_SECONDS) -> None:
    try:
        import resource  # POSIX only
    except ImportError:
        return
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds + 1))
    except (ValueError, OSError):
        return


# --- models: fit(train, season, horizon) -> (forecast, one-step residuals) ---------

Fit = Callable[[Sequence[float], int, int], tuple[list[float], list[float]]]


def seasonal_naive(y: Sequence[float], m: int, h: int) -> tuple[list[float], list[float]]:
    m = max(1, min(m, len(y)))
    n = len(y)
    fc = [y[n - m + (k % m)] for k in range(h)]
    resid = [y[t] - y[t - m] for t in range(m, n)]
    return fc, resid


def drift(y: Sequence[float], _m: int, h: int) -> tuple[list[float], list[float]]:
    n = len(y)
    slope = (y[-1] - y[0]) / (n - 1) if n > 1 else 0.0
    fc = [y[-1] + slope * (k + 1) for k in range(h)]
    resid = [y[t] - (y[t - 1] + slope) for t in range(1, n)]
    return fc, resid


def _holt_run(y: Sequence[float], a: float, b: float) -> tuple[float, float, list[float]]:
    level, trend = y[0], (y[1] - y[0]) if len(y) > 1 else 0.0
    resid: list[float] = []
    for t in range(1, len(y)):
        pred = level + trend
        resid.append(y[t] - pred)
        new_level = a * y[t] + (1 - a) * pred
        trend = b * (new_level - level) + (1 - b) * trend
        level = new_level
    return level, trend, resid


def holt(y: Sequence[float], _m: int, h: int) -> tuple[list[float], list[float]]:
    best: tuple[float, float, float, list[float]] | None = None
    for a in _GRID:
        for b in _GRID:
            level, trend, resid = _holt_run(y, a, b)
            sse = sum(e * e for e in resid)
            if best is None or sse < best[0]:
                best = (sse, level, trend, resid)
    assert best is not None
    _sse, level, trend, resid = best
    return [level + trend * (k + 1) for k in range(h)], resid


def _hw_run(
    y: Sequence[float], m: int, a: float, b: float, g: float
) -> tuple[float, float, list[float], list[float]]:
    first = sum(y[:m]) / m
    second = sum(y[m : 2 * m]) / m
    level, trend = first, (second - first) / m
    season = [y[i] - first for i in range(m)]
    resid: list[float] = []
    for t in range(m, len(y)):
        s = season[t % m]
        pred = level + trend + s
        resid.append(y[t] - pred)
        new_level = a * (y[t] - s) + (1 - a) * (level + trend)
        trend = b * (new_level - level) + (1 - b) * trend
        season[t % m] = g * (y[t] - new_level) + (1 - g) * s
        level = new_level
    return level, trend, season, resid


def holt_winters(y: Sequence[float], m: int, h: int) -> tuple[list[float], list[float]]:
    n = len(y)
    if m < 2 or n < 2 * m:
        raise ValueError("holt_winters needs two full seasons")
    best: tuple[float, float, float, list[float], list[float]] | None = None
    for a in _GRID:
        for b in _GRID:
            for g in _GRID:
                level, trend, season, resid = _hw_run(y, m, a, b, g)
                sse = sum(e * e for e in resid)
                if best is None or sse < best[0]:
                    best = (sse, level, trend, season, resid)
    assert best is not None
    _sse, level, trend, season, resid = best
    fc = [level + trend * (k + 1) + season[(n + k) % m] for k in range(h)]
    return fc, resid


MODELS: dict[str, Fit] = {
    BASELINE: seasonal_naive,
    "drift": drift,
    "holt": holt,
    "holt_winters": holt_winters,
}


# --- scoring -----------------------------------------------------------------------


def _sd(resid: Sequence[float]) -> float:
    if len(resid) < 2:
        return 0.0
    mean = sum(resid) / len(resid)
    return math.sqrt(sum((e - mean) ** 2 for e in resid) / (len(resid) - 1))


def intervals(fc: Sequence[float], resid: Sequence[float]) -> list[dict[str, float]]:
    sd = _sd(resid)
    out = []
    for k, point in enumerate(fc):
        width = sd * math.sqrt(k + 1)
        out.append(
            {
                "step": k + 1,
                "point": point,
                "lo80": point - Z80 * width,
                "hi80": point + Z80 * width,
                "lo95": point - Z95 * width,
                "hi95": point + Z95 * width,
            }
        )
    return out


def mase_scale(train: Sequence[float], m: int) -> float:
    lag = m if len(train) > m else 1
    diffs = [abs(train[t] - train[t - lag]) for t in range(lag, len(train))]
    scale = sum(diffs) / len(diffs) if diffs else 0.0
    return scale if scale > 0 else 1e-9


def backtest(y: Sequence[float], m: int, h: int, folds: int) -> dict[str, dict[str, float]]:
    """Rolling origin: fold i trains on y[:n-(folds-i)*h] and tests the next h points."""
    n = len(y)
    scores: dict[str, dict[str, list[float]]] = {
        name: {"mase": [], "in80": [], "in95": []} for name in MODELS
    }
    for i in range(folds):
        cut = n - (folds - i) * h
        train, test = list(y[:cut]), list(y[cut : cut + h])
        if len(train) < 3 or not test:
            continue
        scale = mase_scale(train, m)
        for name, fit in MODELS.items():
            try:
                fc, resid = fit(train, m, len(test))
            except ValueError:
                continue
            bands = intervals(fc, resid)
            errs = [abs(a - f) for a, f in zip(test, fc, strict=True)]
            scores[name]["mase"].append(sum(errs) / len(errs) / scale)
            for actual, band in zip(test, bands, strict=True):
                scores[name]["in80"].append(1.0 if band["lo80"] <= actual <= band["hi80"] else 0.0)
                scores[name]["in95"].append(1.0 if band["lo95"] <= actual <= band["hi95"] else 0.0)
    out: dict[str, dict[str, float]] = {}
    for name, got in scores.items():
        if len(got["mase"]) != folds:
            continue  # a model that could not run every fold is not compared
        out[name] = {
            "mase": sum(got["mase"]) / folds,
            "coverage80": sum(got["in80"]) / len(got["in80"]),
            "coverage95": sum(got["in95"]) / len(got["in95"]),
        }
    return out


def run(request: dict[str, object]) -> dict[str, object]:
    raw = request.get("series")
    if not isinstance(raw, list) or not raw:
        return {"ok": False, "error": "no_series"}
    y = [float(v) for v in raw]  # type: ignore[arg-type]
    m = int(request.get("season") or 1)  # type: ignore[call-overload]
    h = int(request.get("horizon") or 1)  # type: ignore[call-overload]
    folds = int(request.get("folds") or 3)  # type: ignore[call-overload]
    if h < 1 or m < 1 or folds < 1:
        return {"ok": False, "error": "bad_request"}
    if len(y) - folds * h < max(3, m + 1):
        return {"ok": False, "error": "too_short_for_backtest"}
    scored = backtest(y, m, h, folds)
    if BASELINE not in scored:
        return {"ok": False, "error": "baseline_did_not_run"}
    naive = scored[BASELINE]["mase"]
    rivals = {name: s for name, s in scored.items() if name != BASELINE}
    winner = min(rivals, key=lambda name: rivals[name]["mase"]) if rivals else None
    beats = winner is not None and rivals[winner]["mase"] < naive
    chosen = winner if winner is not None and beats else BASELINE
    fc, resid = MODELS[chosen](y, m, h)
    return {
        "ok": True,
        "n": len(y),
        "season": m,
        "horizon": h,
        "folds": folds,
        "models": scored,
        "naive_mase": naive,
        "winner": winner,
        "beats_naive": beats,
        "served_model": chosen,
        "forecast": intervals(fc, resid),
    }


def main() -> int:
    block_network()
    cap_cpu()
    try:
        request = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        print(json.dumps({"ok": False, "error": "bad_json"}))
        return 0
    if request.get("selftest") == "network":
        import socket

        try:
            socket.create_connection(("127.0.0.1", 9), timeout=1)
        except OSError:
            print(json.dumps({"ok": True, "network_blocked": True}))
        else:  # pragma: no cover - the guard failed
            print(json.dumps({"ok": True, "network_blocked": False}))
        return 0
    try:
        result = run(request)
    except Exception as exc:  # noqa: BLE001 -- the parent reads one JSON line
        result = {"ok": False, "error": f"sandbox_error:{type(exc).__name__}"}
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
