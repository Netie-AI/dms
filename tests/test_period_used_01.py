"""PERIOD-01: an answer over a period names the dates it used, and its figure reads.

Live 2026-12-25: "What were total sales last month?" answered only
"Total sales rm: 190,922.93." No month, and a column name for a label.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.period_end import set_period_end
from dms_executor.plain_path import reset_cache, run_plain
from test_plain_path_01 import Script, _answer, _quantities, _use

NOVEMBER = (
    "SELECT SUM(total_sales_rm) AS total_sales_rm FROM sales "
    "WHERE sale_date >= DATE '2026-11-01' AND sale_date < DATE '2026-12-01'"
)


@pytest.fixture(autouse=True)
def _lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(tmp_path / "lake.duckdb"))
    reset_cache()


def _shop(path: Path, days: tuple[str, ...]) -> None:
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE sales (sale_date DATE, total_sales_rm DECIMAL(12,2), date_of_birth DATE)"
    )
    for i, day in enumerate(days):
        con.execute("INSERT INTO sales VALUES (?, ?, ?)", [day, 100 + i, f"1990-01-{i + 1:02d}"])
    con.close()


def _run(sql: str, start: str = "", end: str = "", unit: str = "RM") -> dict[str, Any]:
    return _use(
        "run_sql",
        {
            "sql": sql,
            "measures": "total sales",
            "unit": unit,
            "period_from": start,
            "period_to": end,
            "answers_question": True,
            "sentence": "Total sales in November 2026 were RM {f1}.",
        },
    )


def _ask(tmp_path: Path, days: tuple[str, ...], *steps: Any) -> tuple[dict[str, Any], Script]:
    db = tmp_path / "shop.duckdb"
    _shop(db, days)
    script = Script(list(steps))
    env = run_plain(
        "What were total sales last month?",
        warehouse=db,
        grantable={"sales"},
        space_id="sp",
        session_id="s",
        chat=script,
        dialect=None,
    )
    assert env is not None
    assert_envelope_valid(env["envelope"])
    return env, script


DAYS = ("2026-10-30", "2026-11-02", "2026-11-28", "2026-12-03")


def test_the_answer_names_the_dates_and_reads_the_figure(tmp_path: Path) -> None:
    set_period_end(space_id="sp", day="2026-12-25", actor="steward")
    env, _ = _ask(tmp_path, DAYS, _run(NOVEMBER, "2026-11-01", "2026-11-30"))
    assert env["abstained"] is False, env["text"]
    assert [float(v) for v in env["rows"][0].values()] == [203.0]
    assert "Dates used (sale date): 2 November 2026 to 28 November 2026." in env["text"]
    assert "Total sales: RM 203" in env["text"], env["text"]
    assert "sales rm" not in env["text"].lower().replace("sales: rm", "")
    assert "total_sales" not in env["text"]


def test_the_dates_stand_when_the_model_words_the_answer(tmp_path: Path) -> None:
    wrong_year = _answer("Sales came to {f1}.", (203.0,))
    env, _ = _ask(
        tmp_path,
        DAYS,
        _run(
            NOVEMBER.replace(
                "SUM(total_sales_rm) AS total_sales_rm", "sale_date, total_sales_rm"
            ).strip(),
            "2026-11-01",
            "2026-11-30",
        ),
        wrong_year,
        _quantities([]),
    )
    assert "Dates used (sale date): 2 November 2026 to 28 November 2026." in env["text"]
    assert len(env["rows"]) == 2


def test_data_that_ends_before_the_asked_month_is_said(tmp_path: Path) -> None:
    set_period_end(space_id="sp", day="2026-12-25", actor="steward")
    env, _ = _ask(
        tmp_path, ("2026-10-30", "2026-10-31"), _run(NOVEMBER, "2026-11-01", "2026-11-30")
    )
    assert env["abstained"] is True and env["rows"] == []
    assert (
        "The latest sale date on record is 31 October 2026, so there is nothing for "
        "1 November 2026 to 30 November 2026." in env["text"]
    ), env["text"]


def test_a_month_the_data_only_partly_covers_is_said(tmp_path: Path) -> None:
    set_period_end(space_id="sp", day="2026-12-25", actor="steward")
    env, _ = _ask(
        tmp_path, ("2026-11-02", "2026-11-14"), _run(NOVEMBER, "2026-11-01", "2026-11-30")
    )
    assert env["abstained"] is False, env["text"]
    assert "before the period asked ends (30 November 2026)" in env["text"], env["text"]


def test_a_statement_that_drops_its_period_goes_back_once(tmp_path: Path) -> None:
    every = "SELECT SUM(total_sales_rm) AS total_sales_rm FROM sales"
    env, script = _ask(
        tmp_path,
        DAYS,
        _run(every, "2026-11-01", "2026-11-30"),
        _run(NOVEMBER, "2026-11-01", "2026-11-30"),
    )
    assert "period_not_applied" in str(script.calls[1]["messages"])
    assert "Total sales: RM 203" in env["text"], env["text"]


def test_a_personal_date_is_never_read_out(tmp_path: Path) -> None:
    sql = (
        "SELECT SUM(total_sales_rm) AS total_sales_rm FROM sales "
        "WHERE date_of_birth >= DATE '1990-01-01'"
    )
    env, _ = _ask(tmp_path, DAYS, _run(sql))
    assert "1990" not in env["text"], env["text"]


def test_a_currency_nobody_wrote_is_not_stated(tmp_path: Path) -> None:
    env, _ = _ask(tmp_path, DAYS, _run(NOVEMBER, "2026-11-01", "2026-11-30", unit="USD"))
    assert "USD" not in env["text"], env["text"]
