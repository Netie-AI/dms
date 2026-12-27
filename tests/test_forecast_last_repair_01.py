"""Forecast in the chat, last repair 1 (DMS_ML_STUDIO=1 and DMS_STUDIO_WORKFLOWS=1).

A year after the declared history's last month is the forecast's year, not an all-time
pad: "What will revenue be in January to March 2027?" over a history that ends in
December 2026 is that history, served, with the block below. A year inside the history
that the query leaves out is still refused, and so is every ordinary answer that leaves
out the year it was asked about.

Every case goes through ``POST /v1/chat/ask`` with a scripted model, on the plain path,
on a daily copy and on a live source. Invented data only.
"""

from __future__ import annotations

import calendar
import math
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import test_forecast_connected_01 as connected
from dms_executor import forecast_ask, plain_path
from test_forecast_connected_01 import _Connected, _history_sql
from test_forecast_in_chat_01 import _Desk, _flags, _Forecaster

FIRST_YEAR = 2024
MONTHS = 36  # January 2024 to December 2026, every month whole.
DECLARED = {
    "future_months": True,
    "month_column": "month",
    "value_column": "revenue",
    "months_ahead": 3,
}
HISTORY_SQL = (
    "SELECT DATE_TRUNC('month', CAST(sold_on AS DATE)) AS month, "
    "SUM(CAST(amount AS DOUBLE)) AS revenue "
    "FROM bronze.sales GROUP BY 1 ORDER BY 1"
)
TOTAL_SQL = "SELECT SUM(CAST(amount AS DOUBLE)) AS total_revenue FROM bronze.sales"

AFTER = {
    "en_months": "What will revenue be in January to March 2027?",
    "en_quarter": "Revenue for Q1 2027?",
    "zh": "2027年1月至3月的收入会是多少？",
    "ms": "Berapakah hasil untuk Januari hingga Mac 2027?",
}


def _amount(i: int) -> float:
    """Month ``i`` (0 is January 2024): a rising trend, a season and a small wobble."""
    season = 250.0 * math.sin(2 * math.pi * (i % 12 + 1) / 12)
    return 2000.0 + 30.0 * i + season + 7.0 * math.cos(5 * i)


def _sales() -> list[tuple[str, float]]:
    """Six sales a month, January 2024 to December 2026; each month adds to ``_amount``."""
    out: list[tuple[str, float]] = []
    for i in range(MONTHS):
        year, month = FIRST_YEAR + i // 12, i % 12 + 1
        last = calendar.monthrange(year, month)[1]
        days = (1, 5, 10, 15, 20, last)
        out += [(f"{year:04d}-{month:02d}-{d:02d}", _amount(i) / 6) for d in days]
    return out


def _csv() -> bytes:
    lines = ["sold_on,amount", *(f"{day},{value:.6f}" for day, value in _sales())]
    return ("\n".join(lines) + "\n").encode()


def _sqlite(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE sales (id INTEGER PRIMARY KEY, sold_on TEXT, amount REAL)")
    con.executemany("INSERT INTO sales (sold_on, amount) VALUES (?, ?)", _sales())
    con.commit()
    con.close()


TOTAL = sum(_amount(i) for i in range(MONTHS))


def _year_refused(env: dict[str, Any], year: int) -> None:
    assert env["abstained"] is True, (env["text"], env.get("assumptions"))
    assert env["text"].startswith(
        f"You asked about {year}, but the query I matched is not filtered to that year."
    ), env["text"]
    assert env["rows"] == []
    assert "forecast_request" not in env


def _history_served(env: dict[str, Any], months: int = MONTHS, first: int = 0) -> None:
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["text"] == f"Monthly history, {months} rows. The forecast block is below."
    assert env["badge"] == plain_path.PLAIN_BADGE
    assert len(env["rows"]) == months
    assert env["rows"][0]["revenue"] == pytest.approx(_amount(first))
    assert env["rows"][-1]["revenue"] == pytest.approx(_amount(first + months - 1))
    assert env["forecast_request"]["month_column"] == "month"
    assert env["forecast_request"]["value_column"] == "revenue"


def _desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **kw: Any) -> _Desk:
    return _Desk(tmp_path, monkeypatch, csv=_csv(), **kw)


def _connected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, model: Any
) -> _Connected:
    """A Space whose connected source holds the 2024 to 2026 sales."""
    monkeypatch.setattr(connected, "_sqlite_sales", lambda path: _sqlite(path))
    return _Connected(tmp_path, monkeypatch, mode=mode, model=model)


@pytest.mark.parametrize("asked", list(AFTER.values()), ids=list(AFTER))
def test_a_year_after_the_history_is_the_forecasts_year_on_the_plain_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: str
) -> None:
    _flags(monkeypatch)
    desk = _desk(tmp_path, monkeypatch, declare=DECLARED, sql=HISTORY_SQL)
    env = desk.ask(asked)
    _history_served(env)
    assert desk.model.answer_calls == 0
    # The block below runs from it and reaches into 2027.
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["status"] == "succeeded", (doc.get("sentence"), doc["steps"])
    assert doc["output"]["months"]["last"] == "2026-12"
    assert [p["month"] for p in doc["output"]["forecast"]] == ["2027-01", "2027-02", "2027-03"]


@pytest.mark.parametrize("asked", list(AFTER.values()), ids=list(AFTER))
def test_a_year_after_the_history_is_the_forecasts_year_on_a_daily_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: str
) -> None:
    _flags(monkeypatch)
    model = _Forecaster(DECLARED)
    space = _connected(tmp_path, monkeypatch, "daily", model)
    model.sql = _history_sql(space.table).replace("AS sales", "AS revenue")
    env = space.ask(asked)
    assert space.ran, "the ask did not go the connected way"
    _history_served(env)
    assert env["rows"][0]["month"] == "2024-01" and env["rows"][-1]["month"] == "2026-12"
    assert model.answer_calls == 0


@pytest.mark.parametrize("asked", list(AFTER.values()), ids=list(AFTER))
def test_a_year_after_the_history_on_a_live_source_says_a_daily_copy_is_needed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: str
) -> None:
    """The live refusal is the true reason; the year is not what stops it."""
    _flags(monkeypatch)
    model = _Forecaster(DECLARED)
    space = _connected(tmp_path, monkeypatch, "live", model)
    model.sql = _history_sql(space.table).replace("AS sales", "AS revenue")
    env = space.ask(asked)
    assert space.ran
    assert env["abstained"] is True
    assert env["text"] == forecast_ask.LIVE_TEXT
    assert env["rows"] == [] and env["values"] == []
    assert "forecast_request" not in env


def test_a_year_inside_the_history_the_query_leaves_out_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    desk = _desk(tmp_path, monkeypatch, declare=DECLARED, sql=HISTORY_SQL)
    _year_refused(desk.ask("Forecast revenue for the next 3 months from 2025"), 2025)


def test_a_year_inside_the_history_on_a_daily_copy_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    model = _Forecaster(DECLARED)
    space = _connected(tmp_path, monkeypatch, "daily", model)
    model.sql = _history_sql(space.table).replace("AS sales", "AS revenue")
    env = space.ask("Ramalkan hasil 3 bulan akan datang berdasarkan 2025")
    assert space.ran
    _year_refused(env, 2025)


@pytest.mark.parametrize("year", [2025, 2027])
@pytest.mark.parametrize("where", ["plain", "daily", "live"])
def test_an_ordinary_answer_that_leaves_out_its_year_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, year: int, where: str
) -> None:
    _flags(monkeypatch)
    asked = f"What was total revenue in {year}?"
    if where == "plain":
        desk = _desk(tmp_path, monkeypatch, declare={"future_months": False}, sql=TOTAL_SQL)
        env = desk.ask(asked)
    else:
        model = _Forecaster({"future_months": False})
        space = _connected(tmp_path, monkeypatch, where, model)
        model.sql = f"SELECT SUM(amount) AS total_revenue FROM {space.table}"
        env = space.ask(asked)
        assert space.ran
    _year_refused(env, year)


def test_based_on_2026_the_history_holds_2026_and_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The query keeps to 2026: the history is 2026's twelve months, and is served."""
    _flags(monkeypatch)
    sql = HISTORY_SQL.replace(
        "FROM bronze.sales",
        "FROM bronze.sales WHERE CAST(sold_on AS DATE) >= DATE '2026-01-01'",
    )
    desk = _desk(tmp_path, monkeypatch, declare=DECLARED, sql=sql)
    env = desk.ask("Based on 2026, what comes next?")
    _history_served(env, months=12, first=24)
    assert str(env["rows"][0]["month"]).startswith("2026-01")
    assert str(env["rows"][-1]["month"]).startswith("2026-12")


def test_based_on_2026_a_history_of_every_year_stays_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The query reads 2024 to 2026: 2026 lies inside that history, so the refusal stays."""
    _flags(monkeypatch)
    desk = _desk(tmp_path, monkeypatch, declare=DECLARED, sql=HISTORY_SQL)
    _year_refused(desk.ask("Based on 2026, what comes next?"), 2026)


def test_flags_off_a_year_after_the_data_is_refused_as_on_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch, ml=False, workflows=False)
    desk = _desk(tmp_path, monkeypatch, declare=None, sql=HISTORY_SQL)
    _year_refused(desk.ask(AFTER["en_months"]), 2027)
