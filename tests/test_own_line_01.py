"""OWN-LINE-01: the sentence DMS writes itself never takes a right answer's rows away.

When the check refuses the model's sentence, DMS writes one from the rows. It wrote a month as
"2026-05-01 00:00:00", its own check refused that, and the person got no rows.
The model is scripted; no provider is called.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import plain_figures
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import run_plain
from test_plain_figure_words_01 import _quantities
from test_plain_path_01 import Script, _answer, _use

FACTS = """
CREATE SCHEMA bronze;
CREATE TABLE bronze.sales (sold_on DATE, eur INTEGER);
INSERT INTO bronze.sales VALUES ('2026-05-04', 100), ('2026-05-20', 50), ('2026-06-02', 70);
CREATE TABLE bronze.buys (bought_at TIMESTAMP, eur INTEGER);
INSERT INTO bronze.buys VALUES ('2026-05-08 09:30', 40), ('2026-07-01 10:00', 30);
CREATE TABLE bronze.plans (plan VARCHAR, seats INTEGER);
INSERT INTO bronze.plans VALUES ('RM 5,000 plan', 3), ('Route 66', 4);
"""
SIDE_BY_SIDE = (
    "WITH s AS (SELECT DATE_TRUNC('month', sold_on) AS month, SUM(eur) AS sales "
    "FROM bronze.sales GROUP BY 1), b AS (SELECT DATE_TRUNC('month', bought_at) AS month, "
    "SUM(eur) AS purchases FROM bronze.buys GROUP BY 1) "
    "SELECT COALESCE(s.month, b.month) AS month, s.sales, b.purchases "
    "FROM s FULL JOIN b ON b.month = s.month ORDER BY 1"
)


def _ask(tmp_path: Path, sql: str, said: str, stated: list[float]) -> dict[str, Any]:
    db = tmp_path / "own.duckdb"
    con = duckdb.connect(str(db))
    con.execute(FACTS)
    con.close()

    def step(messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities(stated)
        if tools == ["return_answer"]:
            return _answer(said, ())
        return _use("run_sql", {"sql": sql}, "1")

    script = Script([step])
    out = run_plain(
        "Show it", warehouse=db, grantable={"bronze.sales", "bronze.buys", "bronze.plans"},
        dialect="duckdb", chat=script,
    )
    assert out["abstained"] is False, out["text"]
    assert_envelope_valid(out["envelope"])
    return out


def _said(out: dict[str, Any]) -> str:
    return str(out["text"]).strip().split("\n")[0]


def test_sales_and_purchases_side_by_side_keep_their_rows(tmp_path: Path) -> None:
    """999 is made up. It is not shown, and the three months are."""
    out = _ask(tmp_path, SIDE_BY_SIDE, "Sales were 999 in all.", [999])
    assert [(str(r["month"])[:7], r["sales"], r["purchases"]) for r in out["rows"]] == [
        ("2026-05", 150, 40), ("2026-06", 70, None), ("2026-07", None, 30)]
    assert _said(out) == (
        "I found 3 results; the table lists all of them. "
        "The first is May 2026 (sales: 150, purchases: 40)."
    )
    assert "999" not in out["text"] and "00:00" not in out["text"]


DATES = {
    "a_day": ("SELECT sold_on, eur FROM bronze.sales ORDER BY 1", "4 May 2026 (eur: 100)"),
    "a_day_at_midnight": (
        "SELECT CAST(sold_on AS TIMESTAMP) AS sold_on, eur FROM bronze.sales ORDER BY 1",
        "4 May 2026 (eur: 100)"),
    "quarters": (
        "SELECT DATE_TRUNC('quarter', bought_at) AS quarter, SUM(eur) AS eur FROM bronze.buys "
        "GROUP BY 1 ORDER BY 1", "1 April 2026 (eur: 40)"),
}


@pytest.mark.parametrize("name", DATES)
def test_a_date_is_written_as_in_the_other_lines(tmp_path: Path, name: str) -> None:
    sql, first = DATES[name]
    out = _ask(tmp_path, sql, "It was 999.", [999])
    assert f"The first is {first}." in _said(out)
    assert len(out["rows"]) >= 2 and "999" not in out["text"] and "00:00" not in out["text"]


def test_a_time_of_day_and_a_label_with_a_number_keep_the_rows(tmp_path: Path) -> None:
    out = _ask(tmp_path, "SELECT bought_at, eur FROM bronze.buys ORDER BY 1", "It was 999.", [999])
    assert [r["eur"] for r in out["rows"]] == [40, 30]
    assert _said(out).startswith("I found 2 results; the table lists all of them.")
    (tmp_path / "own.duckdb").unlink()
    out = _ask(tmp_path, "SELECT plan, seats FROM bronze.plans ORDER BY 1", "It was 999.", [999])
    assert [(r["plan"], r["seats"]) for r in out["rows"]] == [("RM 5,000 plan", 3), ("Route 66", 4)]
    assert _said(out).startswith("I found 2 results; the table lists all of them.")
    assert "999" not in out["text"]


@pytest.mark.parametrize("sql, line", [
    (SIDE_BY_SIDE, "I found 3 results; the table lists all of them."),
    ("SELECT plan, seats FROM bronze.plans WHERE seats = 4",
     "I found 1 result; the table shows it."),
], ids=["three", "one"])
def test_a_line_that_its_own_check_refuses_says_only_how_many(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str, line: str
) -> None:
    monkeypatch.setattr(plain_figures, "narrative_from_rows", lambda *_a: "The total is 12345.")
    out = _ask(tmp_path, sql, "It was 999.", [999])
    assert _said(out) == line
    assert out["rows"] and "12345" not in out["text"] and "999" not in out["text"]
