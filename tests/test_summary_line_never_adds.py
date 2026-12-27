"""The line DMS writes under a list says how far the values go. It never adds them up.

The figure check refuses the same sums when the model writes them (REPEAT-TOTAL-01).
The model is scripted; no provider is called.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_figures import narrative_from_rows
from dms_executor.plain_path import run_plain
from test_plain_figure_words_01 import _quantities
from test_plain_path_01 import Script, _answer, _use

MONTHS = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]

LISTS = {
    "price list": ([{"sku": f"A{i}", "unit_price": 10 * i} for i in range(1, 8)], "280"),
    "stock at month end": ([{"month": m, "closing_balance": 1000} for m in MONTHS], "6000"),
    "revenue of a month beside each machine": (
        [
            {"machine": p, "month": m, "scrap": 5, "revenue": r}
            for p in ("P1", "P2", "P3")
            for m, r in (("2026-10", 150), ("2026-11", 120))
        ],
        "810",
    ),
    "two different measures in one list": (
        [
            {"kpi": k, "month": m, "value": v}
            for k, v in (("Scrap", 5), ("Good output", 80))
            for m in MONTHS[:3]
        ],
        "255",
    ),
    "a row for all beside its parts": (
        [
            {"site": s, "month": m, "scrap": v}
            for s, v in (("All", 10), ("North", 6), ("South", 4))
            for m in MONTHS[:2]
        ],
        "40",
    ),
    "the whole beside each part": (
        [{"customer": f"C{i}", "grand_total": 280} for i in range(1, 8)],
        "1960",
    ),
}


@pytest.mark.parametrize("name", LISTS)
def test_a_list_is_never_added_up(name: str) -> None:
    rows, wrong = LISTS[name]
    text = narrative_from_rows(rows)
    assert text.startswith(f"I found {len(rows)} results; the table lists all of them.")
    assert "total" not in text.replace("grand total", "")
    assert wrong not in text.replace(",", "")


def test_the_lowest_and_highest_are_said() -> None:
    rows = [{"month": m, "sales_rm": 100 + i} for i, m in enumerate(MONTHS)]
    assert narrative_from_rows(rows).endswith("They range over sales rm from 100 to 105.")


def test_a_total_that_a_query_worked_out_is_still_said() -> None:
    assert "1093179.32" in narrative_from_rows([{"sales_rm": 1093179.32}]).replace(",", "")


def _db(path: Path, table: str, columns: str, rows: Sequence[tuple[Any, ...]]) -> None:
    con = sqlite3.connect(path)
    con.execute(f"create table {table} ({columns})")
    marks = ", ".join("?" * len(rows[0]))
    con.executemany(f"insert into {table} values ({marks})", rows)
    con.commit()
    con.close()


def _serve(db: Path, sql: str, grants: set[str], said: str, stated: list[float]) -> Any:
    """One ask where the model runs ``sql`` and then, both times, writes ``said``."""

    def _step(messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities(stated)
        if tools == ["return_answer"]:
            return _answer(said, ())
        return _use("run_sql", {"sql": sql}, "1")

    script = Script([_step])
    return run_plain(
        "Show it", warehouse=db, grantable=grants, dialect="sqlite", chat=script
    )


def _assert_not_said(out: Any, figure: str, rows: list[tuple[Any, ...]]) -> str:
    text = str(out["text"])
    assert out["abstained"] is False, text
    assert figure not in text and figure not in text.replace(",", ""), text
    assert "totals are" not in text, text
    assert f"I found {len(rows)} results" in text, text
    assert [tuple(row.values()) for row in out["rows"]] == rows
    assert_envelope_valid(out["envelope"])
    return text


def _month_join(tmp_path: Path) -> tuple[Path, str, list[tuple[Any, ...]]]:
    db = tmp_path / "join.sqlite"
    orders = [(m, mon, 5) for mon in ("2026-10", "2026-11") for m in ("P1", "P2", "P3")]
    _db(db, "work_orders", "machine text, mon text, scrap integer", orders)
    _db(db, "ledger", "period text, revenue integer", [("2026-10", 100), ("2026-11", 170)])
    sql = (
        "with s as (select mon, machine, sum(scrap) as scrap from work_orders group by 1, 2),"
        " r as (select period as mon, sum(revenue) as revenue from ledger group by 1)"
        " select s.mon, s.machine, s.scrap, r.revenue from s join r on r.mon = s.mon"
        " order by 1, 2"
    )
    rows = [
        (mon, m, 5, revenue)
        for mon, revenue in (("2026-10", 100), ("2026-11", 170))
        for m in ("P1", "P2", "P3")
    ]
    return db, sql, rows


@pytest.mark.parametrize("said", ["Here are the query results", "Revenue was 810 in all."])
def test_a_months_revenue_beside_each_machine_is_not_added_up(
    tmp_path: Path, said: str
) -> None:
    db, sql, rows = _month_join(tmp_path)
    out = _serve(db, sql, {"work_orders", "ledger"}, said, [810])
    text = _assert_not_said(out, "810", rows)
    assert "revenue from 100 to 170" in text


@pytest.mark.parametrize("said", ["Here are the query results", "The value is 265 in all."])
def test_two_measures_listed_in_one_column_are_not_added_up(
    tmp_path: Path, said: str
) -> None:
    db = tmp_path / "kpi.sqlite"
    months = [("2026-09", 5, 70), ("2026-10", 10, 80), ("2026-11", 5, 95)]
    _db(db, "output", "mon text, scrap integer, good integer", months)
    sql = (
        "select 'Scrap' as kpi, mon, scrap as value from output "
        "union all select 'Good output', mon, good from output order by kpi desc, mon"
    )
    rows = [("Scrap", m, s) for m, s, _g in months]
    rows += [("Good output", m, g) for m, _s, g in months]
    out = _serve(db, sql, {"output"}, said, [265])
    assert "value from 5 to 95" in _assert_not_said(out, "265", rows)


@pytest.mark.parametrize("said", ["Here are the query results", "Scrap was 40 in all."])
def test_a_whole_listed_beside_its_parts_is_not_added_up(tmp_path: Path, said: str) -> None:
    db = tmp_path / "whole.sqlite"
    parts = [("North", "2026-10", 7), ("North", "2026-11", 3)]
    parts += [("South", "2026-10", 4), ("South", "2026-11", 6)]
    _db(db, "scrap_log", "region text, mon text, scrap integer", parts)
    national = [("All", "2026-10", 11), ("All", "2026-11", 9)]
    _db(db, "national", "region text, mon text, scrap integer", national)
    sql = (
        "select region, mon, scrap from national "
        "union all select region, mon, scrap from scrap_log order by region, mon"
    )
    rows = [("All", "2026-10", 11), ("All", "2026-11", 9), *parts]
    out = _serve(db, sql, {"national", "scrap_log"}, said, [40])
    assert "scrap from 3 to 11" in _assert_not_said(out, "40", rows)


@pytest.mark.parametrize(
    "said", ["Here are the query results", "Work in progress totals 17,116,575.90."]
)
def test_one_total_on_every_row_is_not_added_up(tmp_path: Path, said: str) -> None:
    db = tmp_path / "wip.sqlite"
    rows = [(f"W{n:02d}", 1711657.59) for n in range(1, 11)]
    _db(db, "wip", "sku text, wip_total real", rows)
    sql = "select sku, wip_total from wip order by sku"
    out = _serve(db, sql, {"wip"}, said, [17116575.90])
    _assert_not_said(out, "17116575", rows)


@pytest.mark.parametrize(
    "sql",
    [
        "select day, sum(qty) over (order by day) as moved from moves order by day",
        "select day, avg(qty) as moved from moves group by day order by day",
        "select day, max(qty) as moved from moves group by day order by day",
        "with a as (select day, max(qty) as top from moves group by day)"
        " select day, top as moved from a order by day",
        "select day, 100.0 * sum(qty) / (select sum(qty) from moves) as moved"
        " from moves group by day order by day",
    ],
)
def test_a_figure_the_statement_shows_is_no_amount_is_not_added_up(
    tmp_path: Path, sql: str
) -> None:
    db = tmp_path / "moves.sqlite"
    _db(db, "moves", "day text, qty integer", [(f"D{n}", n * 4) for n in range(1, 7)])
    con = sqlite3.connect(db)
    rows = [tuple(row) for row in con.execute(sql).fetchall()]
    con.close()
    figure = round(sum(value for _day, value in rows))
    said = f"Moved {figure} in all."
    out = _serve(db, sql, {"moves"}, said, [figure])
    text = str(out["text"])
    assert out["abstained"] is False, text
    assert said not in text and "totals are" not in text, text
    assert f"I found {len(rows)} results" in text, text
    assert [tuple(row.values()) for row in out["rows"]] == rows
    assert_envelope_valid(out["envelope"])


def test_a_total_the_query_worked_out_is_still_said(tmp_path: Path) -> None:
    db = tmp_path / "sales.sqlite"
    sales = [(f"R{n}", n * 10) for n in range(1, 7)]
    _db(db, "sales", "region text, revenue integer", sales)
    one = "select sum(revenue) as revenue from sales"
    out = _serve(db, one, {"sales"}, "Revenue is 210.", [210])
    assert "210" in str(out["text"]), out["text"]
    assert out["rows"] == [{"revenue": 210}]
    assert_envelope_valid(out["envelope"])

    _db(db, "totals", "region text, revenue integer", [("Total", 210)])
    listed = (
        "select region, revenue from sales "
        "union all select region, revenue from totals order by region"
    )
    rows = [*sales, ("Total", 210)]
    out = _serve(db, listed, {"sales", "totals"}, "The total is 210.", [210])
    assert "The total is 210." in str(out["text"]), out["text"]
    assert [tuple(row.values()) for row in out["rows"]] == rows
    assert_envelope_valid(out["envelope"])
    # And DMS's own line for the same rows does not add the total to its parts.
    out = _serve(db, listed, {"sales", "totals"}, "Here are the query results", [])
    _assert_not_said(out, "420", rows)


def test_an_amount_is_an_amount_whatever_it_is_called(tmp_path: Path) -> None:
    db = tmp_path / "due.sqlite"
    sites = [(f"S{n}", n * 100) for n in range(1, 8)]
    _db(db, "due", "site text, amount_overdue integer", sites)
    sql = "select site, amount_overdue from due order by site"
    out = _serve(db, sql, {"due"}, "Overdue amounts come to 2800.", [2800])
    assert "Overdue amounts come to 2800." in str(out["text"]), out["text"]
    assert [tuple(row.values()) for row in out["rows"]] == sites
    assert_envelope_valid(out["envelope"])


def test_the_line_dms_writes_ranges_and_never_adds_up(tmp_path: Path) -> None:
    db = tmp_path / "due.sqlite"
    sites = [(f"S{n}", n * 100) for n in range(1, 8)]
    _db(db, "due", "site text, amount_overdue integer", sites)
    sql = "select site, amount_overdue from due order by site"
    out = _serve(db, sql, {"due"}, "Here are the query results", [])
    text = _assert_not_said(out, "2800", sites)
    assert "They range over amount overdue from 100 to 700." in text


def test_a_month_join_or_labelled_list_adds_up_nothing() -> None:
    from dms_executor.plain_figures import (
        addable_columns,
        build_summary_stats,
        derived_row_figures,
    )

    rows = [{"mon": f"2026-{n:02d}", "revenue": n * 10} for n in range(1, 7)]
    sql = "select mon, revenue from sales"
    assert addable_columns(rows, sql=sql) == {"revenue"}
    assert addable_columns(rows, sql=sql, joined_or_listed=True) == set()
    assert 210 in derived_row_figures(rows, sql=sql)
    assert 210 not in derived_row_figures(rows, sql=sql, joined_or_listed=True)
    stats = build_summary_stats(rows, sql=sql, joined_or_listed=True)
    assert "sum" not in stats["numeric_columns"]["revenue"]


@pytest.mark.parametrize(
    ("sql", "may"),
    [
        ("select mon, revenue from sales", True),
        ("with a as (select mon, revenue from sales) select mon, revenue from a", True),
        ("select s.mon, sum(s.revenue) as revenue from sales s join t using (mon)"
         " group by s.mon", True),
        ("with a as (select mon, sum(revenue) as revenue from sales group by mon)"
         " select mon, revenue from a", True),
        ("select s.mon, t.budget as revenue from sales s join t using (mon)", False),
        ("select s.mon, t.budget as revenue from sales s, t", False),
        ("with a as (select mon, sum(revenue) as revenue from sales group by mon)"
         " select a.mon, a.revenue from a join t using (mon)", False),
        ("select mon, (select max(budget) from t) as revenue from sales", False),
        ("select mon, revenue from sales union all select mon, revenue from t", False),
        ("select mon, count(distinct who) as revenue from sales group by mon", False),
        ("select mon, revenue from (", False),
        ("", False),
    ],
)
def test_a_column_is_added_up_only_when_the_statement_shows_it_may(
    sql: str, may: bool
) -> None:
    from dms_executor.plain_figures import addable_columns

    rows = [{"mon": f"2026-{n:02d}", "revenue": n * 10} for n in range(1, 7)]
    assert addable_columns(rows, sql=sql) == ({"revenue"} if may else set())


@pytest.mark.parametrize("said", ["Here are the query results", "The budget is 5000."])
def test_a_depot_budget_beside_each_truck_is_not_added_up(tmp_path: Path, said: str) -> None:
    db = tmp_path / "fleet.sqlite"
    trucks = [(f"T{n}", "North" if n <= 4 else "South") for n in range(1, 7)]
    _db(db, "trucks", "truck text, depot text", trucks)
    _db(db, "depots", "depot text, budget integer", [("North", 1000), ("South", 500)])
    sql = (
        "select t.truck, d.budget from trucks t join depots d on t.depot = d.depot"
        " order by t.truck"
    )
    rows = [(truck, 1000 if depot == "North" else 500) for truck, depot in trucks]
    out = _serve(db, sql, {"trucks", "depots"}, said, [5000])
    _assert_not_said(out, "5000", rows)


@pytest.mark.parametrize("said", ["Here are the query results", "Write-offs come to 60."])
def test_write_offs_beside_all_staff_are_not_added_up(tmp_path: Path, said: str) -> None:
    db = tmp_path / "offs.sqlite"
    _db(db, "writeoffs", "eur integer", [(5,), (10,), (15,)])
    _db(db, "staff", "name text", [("Aida",), ("Ben",)])
    sql = "select s.name, w.eur from writeoffs w, staff s order by s.name, w.eur"
    rows = [(name, eur) for name in ("Aida", "Ben") for eur in (5, 10, 15)]
    out = _serve(db, sql, {"writeoffs", "staff"}, said, [60])
    _assert_not_said(out, "60", rows)


def test_a_grouped_total_list_over_one_table_still_states_its_sum(tmp_path: Path) -> None:
    db = tmp_path / "log.sqlite"
    log = [(f"R{n}", n * 10) for n in range(1, 7) for _ in range(2)]
    _db(db, "log", "region text, qty integer", log)
    sql = "select region, sum(qty) as qty from log group by region order by region"
    out = _serve(db, sql, {"log"}, "Quantity comes to 420.", [420])
    assert "Quantity comes to 420." in str(out["text"]), out["text"]
    assert [tuple(r.values()) for r in out["rows"]] == [(f"R{n}", n * 20) for n in range(1, 7)]
    assert_envelope_valid(out["envelope"])
