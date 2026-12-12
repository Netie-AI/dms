"""EX as x/N (never rounded up), 95 percent interval across runs, latency."""

from __future__ import annotations

import math
from collections.abc import Sequence

# Two-sided 95 percent Student t critical values by degrees of freedom.
# Source: standard t table, df 1 to 30. Larger df uses 1.96.
_T_975 = (
    12.7062047364,
    4.30265272991,
    3.18244630528,
    2.7764451052,
    2.57058183564,
    2.44691185114,
    2.36462425159,
    2.3060041352,
    2.2621571628,
    2.22813885196,
    2.20098516032,
    2.17881282979,
    2.16036865646,
    2.14478668792,
    2.13144954556,
    2.11990529922,
    2.10981557783,
    2.10092204024,
    2.09302405441,
    2.08596344727,
    2.07961384473,
    2.0738730679,
    2.06865761042,
    2.06389856854,
    2.05953855275,
    2.05552943864,
    2.05183051648,
    2.0484071418,
    2.04522964213,
    2.0422724563,
)


def t_crit_975(df: int) -> float:
    """Two-sided 95 percent t critical value. df < 1 has no interval."""
    if df < 1:
        raise ValueError("df")
    if df > len(_T_975):
        return 1.96
    return _T_975[df - 1]


def floor_count(value: float) -> int:
    """Integer count. Never rounded up."""
    if value != value or value < 0:
        return 0
    return int(math.floor(value + 1e-12))


def ex_pair(correct: int, n: int) -> tuple[int, int]:
    """Hits over attempts as integers. ``correct`` is not rounded."""
    if n <= 0:
        return 0, 0
    hits = int(correct)
    if hits < 0:
        hits = 0
    if hits > n:
        hits = n
    return hits, int(n)


def ex_text(correct: int, n: int) -> str:
    hits, denom = ex_pair(correct, n)
    return f"{hits}/{denom}"


def mean_ex_floor(corrects: Sequence[int], n_questions: int) -> tuple[int, int]:
    """Mean correct across runs, floored. A mean of 72.9 of 98 is 72/98."""
    n = int(n_questions)
    if n <= 0 or not corrects:
        return 0, max(n, 0)
    mean = sum(int(v) for v in corrects) / len(corrects)
    return floor_count(mean), n


def mean_rate(corrects: Sequence[int], n_questions: int) -> float | None:
    if n_questions <= 0 or not corrects:
        return None
    return (sum(int(v) for v in corrects) / len(corrects)) / n_questions


def stdev_sample(values: Sequence[float]) -> float | None:
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
    return math.sqrt(var)


def ci95_across_runs(rates: Sequence[float]) -> tuple[float, float] | None:
    """Student t 95 percent interval on the run-level EX rates.

    N=1 has no interval. Zero sample sd is a point interval at the mean.
    Bounds are clipped to [0, 1]. They are not floored.
    """
    n = len(rates)
    if n < 2:
        return None
    mean = sum(rates) / n
    sd = stdev_sample(rates)
    if sd is None:
        return None
    if sd == 0:
        return (mean, mean)
    half = t_crit_975(n - 1) * sd / math.sqrt(n)
    lo = mean - half
    hi = mean + half
    if lo < 0:
        lo = 0.0
    if hi > 1:
        hi = 1.0
    return (lo, hi)


def nearest_rank(values: Sequence[float], pct: float) -> float | None:
    """Nearest-rank percentile. Empty input has no percentile."""
    if not values:
        return None
    ordered = sorted(values)
    rank = math.ceil(pct / 100.0 * len(ordered))
    index = min(len(ordered), max(1, rank)) - 1
    return float(ordered[index])
