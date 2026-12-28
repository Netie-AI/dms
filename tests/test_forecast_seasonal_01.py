"""Months that are high every year, one very large order, and too few months for a season.

The script on its own (``ml_forecast_script.forecast``) and the sentences the page shows
(``ml_studio``). Invented series only; the draws are seeded, so every run is the same.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from dms_executor import ml_forecast_script, ml_studio


def _label(t: int) -> str:
    return f"{2022 + t // 12:04d}-{t % 12 + 1:02d}"


def _december(t: int) -> float:
    """1% growth a month, and every December twice as high."""
    return 1000 * 1.01**t * (2.0 if t % 12 == 11 else 1.0)


def _drawn(seed: int, months: int = 36, noise: float = 0.03) -> list[dict[str, Any]]:
    rng = np.random.default_rng(seed)
    return [
        {"month": _label(t), "sales": round(_december(t) * (1 + rng.normal(0, noise)), 2)}
        for t in range(months)
    ]


def _amount(i: int) -> float:
    """The chat tests' series: a rising trend, a yearly season and a small wobble."""
    month = i % 12 + 1
    return 1000.0 + 25.0 * i + 180.0 * math.sin(2 * math.pi * month / 12) + 9.0 * math.cos(7 * i)


def _fit(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return ml_forecast_script.forecast(rows, month="month", value="sales", months_ahead=3)


def test_a_december_high_every_year_keeps_the_line() -> None:
    """200 drawn series, 36 months. Before: 190 drew no line, 189 of them for "far" Decembers."""
    good = lines = 0
    for seed in range(200):
        out = _fit(_drawn(seed))
        # Never named as unusual, never the reason a line is gone.
        assert out["far_months"] == [], (seed, out["far_months"])
        assert out["reason"] != "far_month"
        if out["status"] != "forecast":
            continue
        lines += 1
        assert out["yearly_peaks"] == [
            {"month_of_year": 12, "months": ["2022-12", "2023-12", "2024-12"]}
        ]
        truth = [_december(36 + k) for k in range(3)]
        points = out["forecast"]
        if all(p["low"] <= t <= p["high"] for p, t in zip(points, truth, strict=True)) and all(
            abs(p["value"] - t) / t < 0.1 for p, t in zip(points, truth, strict=True)
        ):
            good += 1
    assert lines >= 195, lines
    assert good >= 195, good


def test_a_yearly_peak_is_named_once_in_plain_words() -> None:
    out = _fit(_drawn(0))
    assert out["status"] == "forecast"
    notes = ml_studio.part_month_notes(out)
    peak = (
        "Dec 2022, Dec 2023 and Dec 2024 are high every year, so they are read as a yearly "
        "peak and used as they are."
    )
    assert notes.count(peak) == 1
    assert not [n for n in notes if "far above" in n]


def test_a_month_that_stands_alone_still_removes_the_line() -> None:
    """The Decembers are a yearly peak; one March of 30,000 more stands alone."""
    rows = _drawn(1)
    rows[14] = {**rows[14], "sales": rows[14]["sales"] + 30000}
    out = _fit(rows)
    assert [f["month"] for f in out["far_months"]] == ["2023-03"]
    assert out["yearly_peaks"][0]["month_of_year"] == 12
    assert out["status"] == "refused" and out["reason"] == "far_month"
    assert out["forecast"] == []


def test_a_december_high_in_two_of_three_years_is_not_a_yearly_peak() -> None:
    """High every year means every year: one ordinary December keeps the old treatment."""
    rows = [{"month": _label(t), "sales": round(_amount(t), 2)} for t in range(36)]
    rows[23] = {**rows[23], "sales": rows[23]["sales"] + 30000}
    rows[35] = {**rows[35], "sales": rows[35]["sales"] + 30000}
    out = _fit(rows)
    assert out["yearly_peaks"] == []
    assert {f["month"] for f in out["far_months"]} == {"2023-12", "2024-12"}
    assert out["forecast"] == []


def test_one_order_of_30000_in_a_test_month_draws_no_line() -> None:
    """Before: a line of 4,490.67 for 2025-01, where the series without it gives 1,990.67."""
    clean = [{"month": _label(t), "sales": _amount(t)} for t in range(36)]
    assert [p["value"] for p in _fit(clean)["forecast"]][0] == 1990.67
    for at in (33, 34, 35):
        rows = [dict(r) for r in clean]
        rows[at]["sales"] += 30000
        out = _fit(rows)
        assert out["status"] == "refused" and out["reason"] == "far_month_tested", at
        assert out["forecast"] == []
        assert out["refused_detail"]["far"]["month"] == _label(at)
        rows_shown, _models = ml_studio.forecast_rows(out)
        assert [r for r in rows_shown if r["part"] == "forecast"] == []
    sentence = ml_studio.forecast_sentence(out, "sales")
    assert sentence.startswith("Dec 2024 is far above the other months (")
    assert "it is one of the months used to test the forecast" in sentence
    assert "no forecast line is drawn" in sentence
    assert "4,490" not in sentence


def test_too_few_months_for_the_season_says_how_many() -> None:
    """26 full months: the seasonal model cannot be tried (it needs 24 to learn and 3 to test)."""
    rows = [
        {"month": _label(t), "sales": 1000 + 300 * math.sin(2 * math.pi * (t % 12) / 12)}
        for t in range(26)
    ]
    out = _fit(rows)
    season = next(m for m in out["models"] if m["name"] == "trend_and_season")
    assert season["status"] == "skipped"
    assert out["status"] == "no_better_than_baseline"
    assert out["season_needs"] == 27
    sentence = ml_studio.forecast_sentence(out, "sales")
    assert sentence.endswith(
        "The history has 26 full months. With 27 or more, the model that knows the month "
        "of the year could be tried as well."
    )
    # 27 months: it is tried, and nothing is said about it.
    out = _fit(rows + [{"month": _label(26), "sales": 1000.0}])
    assert next(m for m in out["models"] if m["name"] == "trend_and_season")["status"] == "ran"
    assert "could be tried" not in ml_studio.forecast_sentence(out, "sales")


def test_too_short_also_says_what_the_season_needs() -> None:
    out = _fit([{"month": _label(t), "sales": 100.0 + t} for t in range(10)])
    assert out["reason"] == "too_short"
    assert ml_studio.forecast_sentence(out, "sales") == (
        "There are 10 full months of history and this forecast needs at least 15, so no "
        "forecast line is drawn. With 27 or more, the model that knows the month of the year "
        "could be tried as well."
    )
