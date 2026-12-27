"""DATES-LINE-01: DMS says which dates the rows behind an answer carry.

"Is our margin still above 32%?" was answered with a figure over 18 months. The model warned
that it covers every month since July 2025. The figure check refused that text, because no row
holds 2025, and DMS showed the bare figure. With ``DMS_DATES_LINE=1`` DMS reads the dates of
the rows itself and says them, whoever wrote the rest of the text.

Every expected date below is worked out by hand from the rows in ``ORDERS`` and ``BOOK``.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import dates_line, personal_output, plain_path
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import reset_cache, run_plain
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

R, C, B, S, E = (
    f"bronze.{name}" for name in ("orders", "clients", "book", "stock", "events")
)
ORDERS = [
    ("1", "2025-01-10", "2025-02-01", 100, "A"),
    ("2", "2025-06-15", "2025-07-01", 200, "B"),
    ("3", "2026-04-10", "2026-05-02", 300, "A"),
    ("4", "2026-07-20", "2026-09-02", 400, "B"),
    ("5", "2026-08-01", None, 50, "A"),
]
BOOK = [("2025-07", 100, 40), ("2026-11", 100, 30), ("2026-12", 100, 30)]
ALL = "Dates counted (order date): 10 January 2025 to 1 August 2026, all dates in the data."
PAID = "1 February 2025 to 2 September 2026"
#: Neither date is used, so both are named, and the row that was not paid is said.
BOTH = (
    "Dates counted (order date): 10 January 2025 to 1 August 2026. "
    f"Dates counted (paid date): {PAID}. Some of the rows counted have no date under \"paid date\"."
)


def _in(line: str, table: str) -> str:
    """The same line for a statement that reads several tables: whose date it is."""
    line = re.sub(r"( date| month)(?=\))", rf"\1 in {table}", line)
    return re.sub(r'( date| month)"\.', rf'\1" in {table}.', line)


#: Any of the sentences about dates.
NOT_SAID = re.compile(r"[Dd]ates|dated|no date under|DMS (could|did|found)")
FROM_BOTH = (
    "DMS looked at records dated 10 January 2025 to 1 August 2026 (order date). "
    f"DMS looked at records dated {PAID} (paid date). "
    "Some of the records DMS looked at have no date under \"paid date\"."
)
FROM_ALL = "DMS looked at records dated 10 January 2025 to 1 August 2026 (order date)."
BOOKED = "Dates counted (period month): July 2025 to December 2026, all dates in the data."


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("DMS_DATES_LINE", "1")
    monkeypatch.setattr(dates_line, "BUDGET_S", 60.0)  # a busy test machine is not the subject
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA bronze")
    con.execute(f"CREATE TABLE {C} (client VARCHAR PRIMARY KEY, label VARCHAR, since DATE)")
    con.execute(
        f"CREATE TABLE {R} (id VARCHAR PRIMARY KEY, order_date DATE, paid_date DATE, "
        f"amount INTEGER, client VARCHAR REFERENCES {C}(client))"
    )
    con.execute(f"CREATE TABLE {B} (period_month VARCHAR, revenue INTEGER, profit INTEGER)")
    con.execute(f"CREATE TABLE {S} (item VARCHAR, qty INTEGER)")
    con.execute(f"CREATE TABLE {E} (happened VARCHAR, minutes INTEGER)")
    con.executemany(
        f"INSERT INTO {C} VALUES (?, ?, ?)",
        [("A", "Acme", "2019-03-01"), ("B", "Borg", "2020-05-05")],
    )
    con.executemany(f"INSERT INTO {R} VALUES (?, ?, ?, ?, ?)", ORDERS)
    con.executemany(f"INSERT INTO {B} VALUES (?, ?, ?)", BOOK)
    con.execute(f"INSERT INTO {S} VALUES ('x', 5), ('y', 7)")
    con.execute(f"INSERT INTO {E} VALUES ('2026-03-05', 5), ('20-Mar-2026', 6), ('21/04/2026', 7)")
    con.close()
    reset_cache()
    yield db
    reset_cache()


def _ask(
    db: Path, sql: str, *, answer: dict[str, Any] | None = None, dialect: str = "duckdb",
    grants: set[str] | None = None,
) -> dict[str, Any]:
    """The scripted model runs ``sql``, then gives ``answer``. Without one, DMS writes the text."""

    def chat(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        names = {t["function"]["name"] for t in tools or []}
        if "run_sql" in names or answer is None:
            call = {"name": "run_sql", "arguments": json.dumps({"sql": sql})}
        elif "list_quantities" in names:
            call = {"name": "list_quantities", "arguments": json.dumps({"quantities": []})}
        else:
            call = {"name": "return_answer", "arguments": json.dumps(answer)}
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "1", "type": "function", "function": call}],
        }
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}

    env = run_plain(
        "How are we doing?",
        warehouse=db,
        grantable=grants or {R, C, B, S, E},
        dialect=dialect,
        space_id="0b8f9a52-6c3e-4f0a-9d59-0f4f3a1c2d11",
        chat=chat,
    )["envelope"]
    assert_envelope_valid(env)
    return env


CASES = {
    "no_limit": (f"SELECT SUM(amount) AS total FROM {R}", 1050, BOTH),
    "where": (
        f"SELECT SUM(amount) AS total FROM {R} WHERE paid_date >= DATE '2026-05-01'",
        700,
        "Dates counted (paid date): 2 May 2026 to 2 September 2026.",
    ),
    "filter": (
        f"SELECT SUM(amount) FILTER (WHERE order_date >= DATE '2026-04-01') AS total FROM {R}",
        750,
        "Dates counted (order date): 10 April 2026 to 1 August 2026.",
    ),
    "case": (
        "SELECT SUM(CASE WHEN order_date < DATE '2026-01-01' THEN amount ELSE 0 END) AS total "
        f"FROM {R}",
        300,
        "Dates counted (order date): 10 January 2025 to 15 June 2025.",
    ),
    "inner_step": (
        f"WITH s AS (SELECT amount FROM {R} WHERE order_date >= DATE '2026-04-01') "
        "SELECT SUM(amount) AS total FROM s",
        750,
        "Dates counted (order date): 10 April 2026 to 1 August 2026.",
    ),
    "month_as_text": (f"SELECT SUM(revenue) AS total FROM {B}", 300, BOOKED),
    "three_ways_to_write_a_date": (
        f"SELECT SUM(minutes) AS total FROM {E}",
        18,
        "Dates counted (happened): 5 March 2026 to 21 April 2026, all dates in the data.",
    ),
    "no_date_at_all": (f"SELECT SUM(qty) AS total FROM {S}", 12, dates_line.NO_DATES),
    "latest_row": (
        f"SELECT amount AS total FROM {R} ORDER BY order_date DESC LIMIT 1",
        50,
        "Dates counted (order date): 1 August 2026.",
    ),
    "arg_max": (f"SELECT arg_max(amount, order_date) AS total FROM {R}", 50, FROM_ALL),
    "row_number": (
        "SELECT amount AS total FROM (SELECT amount, ROW_NUMBER() OVER (ORDER BY order_date DESC) "
        f"AS n FROM {R}) AS q WHERE n = 1",
        50,
        FROM_ALL,
    ),
    "top_of_a_group": (
        f"SELECT client, SUM(amount) AS total FROM {R} GROUP BY client ORDER BY total DESC LIMIT 1",
        600,
        FROM_BOTH,
    ),
    "having": (
        f"SELECT client, SUM(amount) AS total FROM {R} GROUP BY client HAVING SUM(amount) > 500",
        600,
        FROM_BOTH,
    ),
    "filter_on_a_step": (
        f"WITH s AS (SELECT client, SUM(amount) AS total FROM {R} GROUP BY client) "
        "SELECT client, total FROM s WHERE total > 500",
        600,
        FROM_BOTH,
    ),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_dates_of_the_rows_are_said(lake: Path, name: str) -> None:
    sql, figure, line = CASES[name]
    env = _ask(lake, sql)
    assert env["abstained"] is False, env["text"]
    assert [int(r["total"]) for r in env["rows"]] == [figure]
    assert env["text"].startswith(line), env["text"]
    assert env["text"].split("\n")[0] == line, env["text"]


def test_a_table_joined_for_a_name_does_not_lend_its_dates(lake: Path) -> None:
    env = _ask(
        lake,
        f"SELECT c.label, SUM(o.amount) AS total FROM {R} o JOIN {C} c ON c.client = o.client "
        "GROUP BY c.label ORDER BY c.label",
    )
    assert [(r["label"], int(r["total"])) for r in env["rows"]] == [("Acme", 450), ("Borg", 600)]
    assert env["text"].startswith(_in(BOTH, "orders")), env["text"]
    assert "2019" not in env["text"] and "since" not in env["text"]


def test_a_join_that_drops_the_old_rows_gives_the_dates_that_are_left(lake: Path) -> None:
    con = duckdb.connect(str(lake))
    con.execute(
        f"CREATE TABLE bronze.checked (id VARCHAR PRIMARY KEY REFERENCES {R}(id), grade INTEGER)"
    )
    con.execute("INSERT INTO bronze.checked VALUES ('3', 1), ('4', 2)")
    con.close()
    reset_cache()
    env = _ask(
        lake,
        f"SELECT SUM(o.amount) AS total FROM {R} o JOIN bronze.checked k ON k.id = o.id",
        grants={R, "bronze.checked"},
    )
    assert env["abstained"] is False, env["text"]
    assert int(env["rows"][0]["total"]) == 700
    assert env["text"].startswith(
        "Dates counted (order date in orders): 10 April 2026 to 20 July 2026. "
        "Dates counted (paid date in orders): 2 May 2026 to 2 September 2026.\n"
    )


BILLS = "bronze.bills b JOIN bronze.trips t ON t.trip = b.trip"
#: bill date, shipped, eur per trip. By hand: shipped from 2026 are trips 2, 3 and 4.
TRIPS = [("1", "2025-03-01", "2025-03-05", 10), ("2", "2025-04-01", "2026-01-10", 20),
         ("3", "2026-02-02", "2026-01-31", 30), ("4", "2026-03-03", "2026-03-09", 40)]
LIMITS = {
    "and": (
        "b.bill_date >= DATE '2025-04-01' AND t.shipped >= DATE '2026-01-01'", 90,
        "Dates counted (bill date in bills): 1 April 2025 to 3 March 2026. "
        "Dates counted (shipped in trips): 10 January 2026 to 9 March 2026.",
    ),
    "or": (
        "b.bill_date < DATE '2025-03-15' OR t.shipped >= DATE '2026-02-01'", 50,
        "Dates counted (bill date in bills): 1 March 2025 to 3 March 2026. "
        "Dates counted (shipped in trips): 5 March 2025 to 9 March 2026.",
    ),
    "one_of_both": (
        "COALESCE(t.shipped, b.bill_date) >= DATE '2026-01-01'", 90,
        "Dates counted (bill date in bills): 1 April 2025 to 3 March 2026. "
        "Dates counted (shipped in trips): 10 January 2026 to 9 March 2026.",
    ),
    "the_later_one": (
        "GREATEST(t.shipped, b.bill_date) >= DATE '2026-01-01'", 90,
        "Dates counted (bill date in bills): 1 April 2025 to 3 March 2026. "
        "Dates counted (shipped in trips): 10 January 2026 to 9 March 2026.",
    ),
}


@pytest.mark.parametrize("name", LIMITS)
def test_every_date_that_the_query_limits_is_named(lake: Path, name: str) -> None:
    where, total, line = LIMITS[name]
    con = duckdb.connect(str(lake))
    con.execute("CREATE TABLE bronze.trips (trip VARCHAR PRIMARY KEY, shipped DATE)")
    con.execute("CREATE TABLE bronze.bills (trip VARCHAR REFERENCES "
                "bronze.trips(trip), bill_date DATE, eur INTEGER)")
    con.executemany("INSERT INTO bronze.trips VALUES (?, ?)", [(t, s) for t, _b, s, _e in TRIPS])
    con.executemany(
        "INSERT INTO bronze.bills VALUES (?, ?, ?)", [(t, b, e) for t, b, _s, e in TRIPS]
    )
    con.close()
    reset_cache()
    env = _ask(
        lake, f"SELECT SUM(b.eur) AS total FROM {BILLS} WHERE {where}",
        grants={"bronze.trips", "bronze.bills"},
    )
    assert env["abstained"] is False, env["text"]
    assert [int(r["total"]) for r in env["rows"]] == [total]
    assert env["text"].split("\n")[0] == line, env["text"]


def _billed(lake: Path) -> set[str]:
    """The bills and trips of ``TRIPS``, and one payment: 40 on 1 April 2026 for trip 4."""
    con = duckdb.connect(str(lake))
    con.execute("CREATE TABLE bronze.trips (trip VARCHAR PRIMARY KEY, shipped DATE)")
    con.execute("CREATE TABLE bronze.bills (no VARCHAR PRIMARY KEY, trip VARCHAR REFERENCES "
                "bronze.trips(trip), bill_date DATE, due_date DATE, eur INTEGER)")
    con.execute("CREATE TABLE bronze.pay (no VARCHAR REFERENCES bronze.bills(no), "
                "got_on DATE, eur INTEGER)")
    con.execute("CREATE TABLE bronze.loads (trip VARCHAR REFERENCES bronze.trips(trip), "
                "qty INTEGER)")
    con.executemany("INSERT INTO bronze.trips VALUES (?, ?)", [(t, s) for t, _b, s, _e in TRIPS])
    con.executemany(
        "INSERT INTO bronze.bills VALUES (?, ?, ?, CAST(? AS DATE) + INTERVAL 30 DAY, ?)",
        # Trip 1 has two bills, so a trip's own date is not simply one of the bill's.
        [(t, t, b, b, e) for t, b, _s, e in TRIPS] + [("5", "1", "2025-03-01", "2025-03-01", 0)],
    )
    con.execute("INSERT INTO bronze.loads VALUES ('1', 7), ('4', 15), ('4', 25)")
    con.execute("INSERT INTO bronze.pay VALUES ('4', '2026-04-01', 40)")
    con.execute("CREATE TABLE bronze.depots (trip VARCHAR PRIMARY KEY "
                "REFERENCES bronze.trips(trip))")
    con.execute("INSERT INTO bronze.depots SELECT trip FROM bronze.trips")
    con.close()
    reset_cache()
    return {"bronze.trips", "bronze.bills", "bronze.pay", "bronze.loads", "bronze.depots"}


SINCE = "b.bill_date >= DATE '2026-01-01'"
LATE = "t.shipped >= DATE '2026-02-01'"
TO_TRIPS = f"bronze.bills b LEFT JOIN bronze.trips t ON t.trip = b.trip AND {LATE}"
TO_PAY = (
    "bronze.bills b LEFT JOIN bronze.pay p ON p.no = b.no AND p.got_on >= DATE '2026-04-01'"
)
FROM_JAN = "Dates counted (bill date in bills): 2 February 2026 to 3 March 2026."
#: A limit in the ON of an outer join drops no bill, so its date is not one of the figure's.
OPTIONAL = {
    "beside_a_limit": (
        f"SELECT SUM(b.eur) AS total FROM {TO_TRIPS} WHERE {SINCE}", [70], FROM_JAN,
    ),
    "in_groups": (
        f"SELECT t.trip, SUM(b.eur) AS total FROM {TO_TRIPS} WHERE {SINCE} "
        "GROUP BY 1 ORDER BY 1 NULLS LAST", [40, 30], FROM_JAN,
    ),
    "only_what_was_billed": (
        f"SELECT SUM(b.eur) AS total FROM {TO_PAY} WHERE {SINCE}", [70], FROM_JAN,
    ),
    "rows_counted": (f"SELECT COUNT(*) AS total FROM {TO_TRIPS} WHERE {SINCE}", [2], FROM_JAN),
    "no_other_limit": (
        f"SELECT SUM(b.eur) AS total FROM {TO_TRIPS}", [100],
        "Dates counted (bill date in bills): 1 March 2025 to 3 March 2026. "
        "Dates counted (due date in bills): 31 March 2025 to 2 April 2026.",
    ),
    "the_payments_too": (
        f"SELECT SUM(b.eur) AS billed, SUM(p.eur) AS total FROM {TO_PAY} WHERE {SINCE}", [40],
        f"{FROM_JAN} Dates counted (got on in pay): 1 April 2026.",
    ),
    "in_the_where": (
        "SELECT SUM(b.eur) AS total FROM bronze.bills b LEFT JOIN bronze.trips t "
        f"ON t.trip = b.trip WHERE {SINCE} AND {LATE}", [40],
        "Dates counted (bill date in bills): 3 March 2026. "
        "Dates counted (shipped in trips): 9 March 2026.",
    ),
    # Here a bill without a late trip is dropped after all, so the limit in ON does count.
    "a_value_is_needed": (
        f"SELECT SUM(b.eur) AS total FROM {TO_TRIPS} WHERE t.trip IS NOT NULL", [40],
        "Dates counted (shipped in trips): 9 March 2026.",
    ),
    "another_column_is_asked": (
        f"SELECT SUM(b.eur) AS total FROM {TO_TRIPS} WHERE t.trip = '4'", [40],
        "Dates counted (shipped in trips): 9 March 2026.",
    ),
    "an_inner_join_follows": (
        f"SELECT SUM(b.eur) AS total FROM {TO_TRIPS} "
        "JOIN bronze.depots d ON d.trip = t.trip", [40],
        "Dates counted (shipped in trips): 9 March 2026.",
    ),
    "two_payments_and_trips": (
        f"SELECT SUM(b.eur) AS total FROM {TO_TRIPS} LEFT JOIN bronze.pay p ON p.no = b.no "
        f"AND p.got_on >= DATE '2026-04-01' WHERE {SINCE}", [70], FROM_JAN,
    ),
    # Only the bill of 3 March was paid. The other one feeds nothing into this total.
    "only_what_was_paid": (
        f"SELECT SUM(p.eur) AS total FROM {TO_PAY} WHERE {SINCE}", [40],
        "Dates counted (got on in pay): 1 April 2026. "
        "Dates counted (bill date in bills): 3 March 2026.",
    ),
}


@pytest.mark.parametrize("name", OPTIONAL)
def test_a_limit_that_drops_no_row_does_not_lend_its_date(lake: Path, name: str) -> None:
    sql, totals, line = OPTIONAL[name]
    env = _ask(lake, sql, grants=_billed(lake))
    assert env["abstained"] is False, env["text"]
    assert [int(r["total"]) for r in env["rows"]] == totals
    assert env["text"].split("\n")[0] == line, env["text"]


#: A date limit in an ON beside an outer join, in a shape that is not on the list.
NOT_LISTED = {
    "what_is_missing": f"SELECT SUM(b.eur) AS total FROM {TO_TRIPS} WHERE t.trip IS NULL",
    "the_kept_table_is_limited": (
        "SELECT SUM(p.eur) AS total FROM bronze.bills b LEFT JOIN bronze.pay p "
        "ON p.no = b.no AND b.bill_date >= DATE '2026-03-01'"
    ),
    "right": f"SELECT SUM(b.eur) AS total FROM {TO_TRIPS.replace('LEFT', 'RIGHT')}",
    "full": f"SELECT SUM(b.eur) AS total FROM {TO_TRIPS.replace('LEFT', 'FULL')}",
    "either": f"SELECT SUM(b.eur) AS total FROM {TO_TRIPS} WHERE t.trip = '4' OR b.eur > 0",
    "in_a_step": (
        f"WITH s AS (SELECT b.eur, t.shipped FROM {TO_TRIPS}) "
        "SELECT SUM(eur) AS total FROM s WHERE shipped IS NOT NULL"
    ),
}


@pytest.mark.parametrize("name", NOT_LISTED)
def test_an_outer_join_that_is_not_listed_is_not_read(lake: Path, name: str) -> None:
    env = _ask(lake, NOT_LISTED[name], grants=_billed(lake))
    assert env["abstained"] is False, env["text"]
    assert env["rows"][0]["total"] > 0
    assert env["text"].split("\n")[0] == dates_line.UNKNOWN, env["text"]


SOLD = "SELECT client, SUM(amount) AS total FROM bronze.orders {} GROUP BY 1"
#: The rows shown are not all the rows compared, so the line does not call them the answer's.
SORTED_OUT = {
    # Borg has 400 of 750. The range is that of all orders of 2026, also Acme's.
    "the_largest": (
        SOLD.format("WHERE order_date >= DATE '2026-01-01'") + " ORDER BY 2 DESC LIMIT 1",
        [400], "DMS looked at records dated 10 April 2026 to 1 August 2026 (order date).",
    ),
    "a_step_of_totals": (
        f"WITH s AS ({SOLD.format('WHERE paid_date IS NOT NULL')}) "
        "SELECT client, total FROM s WHERE total < 500", [400], "DMS looked at records dated ",
    ),
}


@pytest.mark.parametrize("name", SORTED_OUT)
def test_the_words_are_true_when_rows_are_sorted_out(lake: Path, name: str) -> None:
    sql, totals, line = SORTED_OUT[name]
    env = _ask(lake, sql)
    assert [int(r["total"]) for r in env["rows"]] == totals
    assert env["text"].startswith(line), env["text"]
    assert "behind this answer are dated" not in env["text"]


LATER = "SELECT trip{also} FROM bronze.trips t WHERE t.shipped >= DATE '2026-02-01'"
#: The limited date stands where the line does not follow it.
UNFOLLOWED = {
    "in": f"SELECT SUM(eur) AS total FROM bronze.bills WHERE trip IN ({LATER.format(also='')})",
    "in_beside_an_own_limit": (
        "SELECT SUM(b.eur) AS total FROM bronze.bills b "
        f"WHERE {SINCE} AND b.trip IN ({LATER.format(also='')})"
    ),
    "exists": (
        f"SELECT SUM(b.eur) AS total FROM bronze.bills b WHERE {SINCE} AND EXISTS "
        f"(SELECT 1 FROM bronze.trips t WHERE t.trip = b.trip AND {LATE})"
    ),
    "a_step": (
        f"WITH late AS ({LATER.format(also='')}) SELECT SUM(b.eur) AS total "
        "FROM bronze.bills b JOIN late l ON l.trip = b.trip"
    ),
    "a_step_that_hands_it_on": (
        f"WITH late AS ({LATER.format(also=', shipped')}) SELECT SUM(b.eur) AS total "
        "FROM bronze.bills b JOIN late l ON l.trip = b.trip"
    ),
    "a_date_worked_out_in_a_step": (
        "WITH x AS (SELECT b.eur, GREATEST(t.shipped, b.bill_date) AS d FROM bronze.bills b "
        "JOIN bronze.trips t ON t.trip = b.trip) "
        "SELECT SUM(eur) AS total FROM x WHERE d >= DATE '2026-03-01'"
    ),
    "a_table_without_a_date": (
        f"SELECT SUM(qty) AS total FROM bronze.loads WHERE trip IN ({LATER.format(also='')})"
    ),
}


@pytest.mark.parametrize("name", UNFOLLOWED)
def test_a_limit_that_is_not_followed_leaves_no_line(lake: Path, name: str) -> None:
    env = _ask(lake, UNFOLLOWED[name], grants=_billed(lake))
    assert env["abstained"] is False, env["text"]
    assert [int(r["total"]) for r in env["rows"]] == [40]
    assert not NOT_SAID.search(env["text"]), env["text"]


def test_a_limit_that_covers_nothing_gives_no_range(lake: Path) -> None:
    env = _ask(
        lake,
        f"SELECT COUNT(*) AS total FROM {BILLS} WHERE {SINCE} AND t.shipped >= DATE '2030-01-01'",
        grants=_billed(lake),
    )
    assert [int(r["total"]) for r in env["rows"]] == [0]
    assert "Dates counted" not in env["text"] and "2026" not in env["text"], env["text"]


def test_a_date_that_most_rows_lack_is_not_the_age_of_a_count(lake: Path) -> None:
    """"How many products" is not a figure of the one expiry date among them."""
    con = duckdb.connect(str(lake))
    con.execute("CREATE TABLE bronze.goods (sku VARCHAR, added DATE, expires DATE)")
    con.execute("INSERT INTO bronze.goods SELECT 's' || range, DATE '2026-05-01', "
                "CASE WHEN range = 0 THEN DATE '2020-01-15' END FROM range(5)")
    con.execute("CREATE TABLE bronze.shelf AS SELECT sku, expires FROM bronze.goods")
    con.close()
    reset_cache()
    grants = {"bronze.goods", "bronze.shelf"}
    env = _ask(lake, "SELECT COUNT(sku) AS total FROM bronze.shelf", grants=grants)
    assert [int(r["total"]) for r in env["rows"]] == [5]
    assert not NOT_SAID.search(env["text"]), env["text"]
    env = _ask(lake, "SELECT COUNT(sku) AS total FROM bronze.goods", grants=grants)
    assert [int(r["total"]) for r in env["rows"]] == [5]
    assert env["text"].split("\n")[0] == "Dates counted (added): 1 May 2026.", env["text"]


def test_an_order_date_beside_late_suppliers_names_its_table(lake: Path) -> None:
    con = duckdb.connect(str(lake))
    con.execute("CREATE TABLE bronze.suppliers (sup VARCHAR PRIMARY KEY, days INTEGER)")
    con.execute("INSERT INTO bronze.suppliers VALUES ('S', 12), ('T', 4)")
    con.execute(
        "CREATE TABLE bronze.sales_orders (sup VARCHAR REFERENCES bronze.suppliers(sup), "
        "order_date DATE, promised_date DATE)"
    )
    con.execute(
        "INSERT INTO bronze.sales_orders VALUES ('S', '2026-12-28', '2027-01-31'), "
        "('S', '2026-12-30', NULL)"
    )
    con.close()
    reset_cache()
    env = _ask(
        lake,
        "SELECT s.sup, s.days, COUNT(*) AS open_orders FROM bronze.suppliers s JOIN "
        "bronze.sales_orders o ON o.sup = s.sup WHERE s.days > 10 GROUP BY s.sup, s.days",
        grants={"bronze.suppliers", "bronze.sales_orders"},
    )
    assert [(r["sup"], r["days"], r["open_orders"]) for r in env["rows"]] == [("S", 12, 2)]
    assert env["text"].split("\n")[0] == (
        "Dates counted (order date in sales orders): 28 December 2026 to 30 December 2026. "
        "Dates counted (promised date in sales orders): 31 January 2027. "
        'Some of the rows counted have no date under "promised date" in sales orders.'
    ), env["text"]


@pytest.mark.parametrize(
    ("one", "two"),
    [("sales_20251231", "sales_20261231"), ("bronze.till", "other.till")],
    ids=["an_eight_digit_end", "one_name_in_two_schemas"],
)
def test_two_tables_that_look_alike_are_told_apart(lake: Path, one: str, two: str) -> None:
    """The schema is shown only when it is all that tells them apart."""
    named = {t: t if "." in t else f"bronze.{t}" for t in (one, two)}
    con = duckdb.connect(str(lake))
    con.execute("CREATE SCHEMA other")
    for table, day, eur in ((named[one], "2025-12-31", 5), (named[two], "2026-12-30", 7)):
        con.execute(f"CREATE TABLE {table} (day DATE, eur INTEGER)")
        con.execute(f"INSERT INTO {table} VALUES ('{day}', {eur})")
    con.close()
    reset_cache()
    env = _ask(
        lake,
        f"SELECT (SELECT SUM(eur) FROM {named[one]}) AS before, "
        f"(SELECT SUM(eur) FROM {named[two]}) AS total",
        grants=set(named.values()),
    )
    assert env["abstained"] is False, env["text"]
    assert [(int(r["before"]), int(r["total"])) for r in env["rows"]] == [(5, 7)]
    assert env["text"].split("\n")[0] == (
        f"Dates counted (day in {one}): 31 December 2025, all dates in the data. "
        f"Dates counted (day in {two}): 30 December 2026, all dates in the data."
    ), env["text"]


SUM_BOTH = (
    f"SELECT (SELECT 100.0 * SUM(profit) / SUM(revenue) FROM {B}) AS margin_pct, "
    f"(SELECT SUM(amount) FROM {R}) AS total"
)


def test_two_figures_from_two_tables_have_two_lines(lake: Path) -> None:
    env = _ask(lake, SUM_BOTH)
    assert _in(BOOKED, "book") in env["text"], env["text"]
    assert _in(BOTH, "orders") in env["text"], env["text"]
    assert env["text"].count("Dates counted") == 3
    assert int(env["rows"][0]["total"]) == 1050


MARGIN = f"SELECT 100.0 * SUM(profit) / SUM(revenue) AS margin_pct FROM {B}"


@pytest.mark.parametrize("warned", [True, False], ids=["text_refused_twice", "text_accepted"])
def test_the_warning_is_not_lost_with_the_models_text(lake: Path, warned: bool) -> None:
    answer = {
        "answers_question": True,
        "direct_answer": "The margin is {f1}%.",
        "explanation": "Profit divided by revenue.",
        "caveats": "Over all months since 2025, not only the latest." if warned else "none",
        "figures": [33.333333333333336],
        "chart_hint": "none",
    }
    env = _ask(lake, MARGIN, answer=answer)
    assert env["abstained"] is False, env["text"]
    assert "33.33" in env["text"] and BOOKED in env["text"], env["text"]
    assert ("The margin is" in env["text"]) is not warned
    assert len(env["rows"]) == 1 and round(float(env["rows"][0]["margin_pct"]), 2) == 33.33


def test_the_second_look_keeps_what_dms_says(lake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The envelope withholds the first text, DMS writes it again from the rows."""
    from dms_executor import envelope

    real, calls = envelope.build_answer_envelope, []

    def first_withheld(**kw: Any) -> dict[str, Any]:
        calls.append(kw["text"])
        if len(calls) == 1:
            kw = {**kw, "text": f"{kw['text']} It was 987.65."}
        return real(**kw)

    monkeypatch.setattr(envelope, "build_answer_envelope", first_withheld)
    env = _ask(lake, f"SELECT order_date, SUM(amount) AS total FROM {R} GROUP BY 1 ORDER BY 1")
    assert len(calls) == 2 and env["abstained"] is False, env["text"]
    assert "987" not in env["text"] and ALL in env["text"], env["text"]
    assert len(env["rows"]) == 5


@pytest.mark.parametrize("flag", ["1", "0"])
def test_a_notice_beside_the_answer_survives_the_second_look(
    lake: Path, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    from dms_executor import envelope

    monkeypatch.setenv("DMS_DATES_LINE", flag)
    real, calls = envelope.build_answer_envelope, []

    class Notice:
        name = "note"

        def line(self) -> str:
            return "Two currencies are in this table."

    def first_withheld(**kw: Any) -> dict[str, Any]:
        calls.append(kw["text"])
        return real(**({**kw, "text": f"{kw['text']} It was 987.65."} if len(calls) == 1 else kw))

    monkeypatch.setattr(envelope, "build_answer_envelope", first_withheld)
    before = plain_path._envelope

    def with_notice(state: Any, *a: Any, **kw: Any) -> dict[str, Any]:
        state.notices = [Notice()]
        return before(state, *a, **kw)

    monkeypatch.setattr(plain_path, "_envelope", with_notice)
    env = _ask(lake, f"SELECT order_date, SUM(amount) AS total FROM {R} GROUP BY 1 ORDER BY 1")
    assert len(calls) == 2 and env["abstained"] is False, env["text"]
    assert env["text"].count("Two currencies are in this table.") == 1, env["text"]


def test_a_month_written_before_its_year_is_a_date(lake: Path) -> None:
    con = duckdb.connect(str(lake))
    turned = "right(period_month, 2) || '/' || left(period_month, 4)"
    con.execute(f"UPDATE {B} SET period_month = {turned}")
    con.close()
    reset_cache()
    env = _ask(lake, f"SELECT SUM(revenue) AS total FROM {B}")
    assert env["text"].startswith(BOOKED), env["text"]
    assert int(env["rows"][0]["total"]) == 300


@pytest.mark.parametrize(
    ("fmt", "proof"), [("%m/%d/%Y", False), ("%d/%m/%Y", False), ("%d/%m/%Y", True)]
)
def test_day_or_month_first_is_not_guessed(lake: Path, fmt: str, proof: bool) -> None:
    """The format in the SQL is the model's guess. Only a value such as 13/04/2026 proves it."""
    con = duckdb.connect(str(lake))
    con.execute(f"DELETE FROM {E}")
    con.execute(f"INSERT INTO {E} VALUES ('03/04/2026', 5), ('05/06/2026', 6), ('07/08/2026', 7)")
    if proof:
        con.execute(f"INSERT INTO {E} VALUES ('13/04/2026', 0)")
    con.close()
    reset_cache()
    env = _ask(
        lake,
        f"SELECT SUM(minutes) AS total FROM {E} "
        f"WHERE COALESCE(TRY_STRPTIME(happened, '{fmt}'), DATE '2026-02-01') > DATE '2026-01-01'",
    )
    said = "Dates counted (happened): 3 April 2026 to 7 August 2026."
    assert env["text"].startswith(said if proof else dates_line.EITHER_WAY), env["text"]
    assert int(env["rows"][0]["total"]) == 18


@pytest.mark.parametrize("cells", ["('TBC', 100)", "('11/26', 60), ('12/26', 40)"])
def test_a_date_that_cannot_be_read_is_not_passed_over(lake: Path, cells: str) -> None:
    con = duckdb.connect(str(lake))
    con.execute(f"INSERT INTO {E} VALUES {cells}")
    con.close()
    reset_cache()
    env = _ask(lake, f"SELECT SUM(minutes) AS total FROM {E}")
    assert env["text"].startswith(dates_line.UNKNOWN), env["text"]
    assert int(env["rows"][0]["total"]) == 118


@pytest.mark.parametrize(
    "case",
    [
        "CASE WHEN event_date > '2026-12-01' THEN 1 ELSE 0 END",
        "CASE WHEN machine = 'M1' THEN CAST(event_date AS DATE) ELSE DATE '2026-12-05' END",
        "CASE WHEN machine = 'M1' THEN event_date > '2026-12-01' END",
    ],
)
def test_a_case_that_is_not_a_reading_of_the_date_is_no_date(case: str) -> None:
    from dms_executor import period_used

    node = period_used.parse_one(case, read="duckdb")
    assert period_used._one_date_per_case(node) is False


def test_a_birth_date_is_never_named(lake: Path) -> None:
    con = duckdb.connect(str(lake))
    con.execute("CREATE TABLE bronze.people (code VARCHAR, date_of_birth DATE, hours INTEGER)")
    con.execute("INSERT INTO bronze.people VALUES ('p', '1990-02-03', 5), ('q', '1985-07-08', 6)")
    con.close()
    reset_cache()
    env = _ask(
        lake, "SELECT SUM(hours) AS total FROM bronze.people", grants={"bronze.people"}
    )
    assert env["text"].startswith(dates_line.UNKNOWN), env["text"]
    assert not any(w in env["text"] for w in ("birth", "1985", "1990"))
    assert int(env["rows"][0]["total"]) == 11


LEAVE = "bronze.leave"


def _leave(db: Path, monkeypatch: pytest.MonkeyPatch, *, marked: bool = True) -> None:
    """Sick days. A steward marked the first one personal."""
    con = duckdb.connect(str(db))
    con.execute(
        f"CREATE TABLE {LEAVE} (ref VARCHAR, sick_from DATE, entered_on DATE, "
        "days INTEGER)"
    )
    con.execute(
        f"INSERT INTO {LEAVE} VALUES ('r1', '2026-02-03', '2026-02-05', 5), "
        "('r2', '2026-07-08', '2026-07-09', 6)"
    )
    con.close()
    reset_cache()
    mark = {"kind": "pii", "payload": {"table": LEAVE, "column": "sick_from"}}
    monkeypatch.setattr(
        "dms_core.control_plane.onto_data.approved_items", lambda *_a: [mark] if marked else []
    )


SICK = "SELECT ref, sick_from{also} FROM {t}{where} ORDER BY ref"


@pytest.mark.parametrize("held", ["1", "0"], ids=["rows_withheld", "rows_shown"])
@pytest.mark.parametrize("where", ["", " WHERE ref = 'r1'"], ids=["everybody", "one_person"])
@pytest.mark.parametrize("also", ["", ", entered_on"])
def test_a_date_marked_personal_is_never_in_the_line(
    lake: Path, monkeypatch: pytest.MonkeyPatch, held: str, where: str, also: str
) -> None:
    monkeypatch.setenv("DMS_PII_BY_DATA", held)
    _leave(lake, monkeypatch)
    env = _ask(lake, SICK.format(also=also, t=LEAVE, where=where), grants={LEAVE})
    assert env["abstained"] is False, env["text"]
    assert dates_line.UNKNOWN in env["text"], env["text"]
    assert "Dates counted" not in env["text"] and "(sick from)" not in env["text"]
    assert len(env["rows"]) == (1 if where else 2)
    if held == "1":
        assert "withheld" in str(env["rows"][0]["sick_from"])
        assert not any(w in env["text"] for w in ("3 February", "2026-02-03", "8 July"))


def test_the_other_date_of_that_table_is_said_when_the_marked_one_is_not_used(
    lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _leave(lake, monkeypatch)
    env = _ask(lake, f"SELECT SUM(days) AS total FROM {LEAVE}", grants={LEAVE})
    said = "Dates counted (entered on): 5 February 2026 to 9 July 2026, all dates in the data."
    assert env["text"].startswith(said), env["text"]
    assert int(env["rows"][0]["total"]) == 11


STAFF = "bronze.staff"


@pytest.mark.parametrize(
    ("column", "where", "said"),
    [
        ("dt_lahir", "", dates_line.UNKNOWN),
        ("left_on", "", dates_line.UNKNOWN),
        ("start_day", "", dates_line.UNKNOWN),
        ("hire_date", "", "Dates counted (hire date): 8 July 1985 to 3 February 1990, all dates in "
         "the data."),
        ("hire_date", " WHERE ref = 'r1'", dates_line.UNKNOWN),
    ],
)
def test_in_a_table_about_people(lake: Path, column: str, where: str, said: str) -> None:
    """Every date is somebody's own, unless its name is a plain date name. Never a single day."""
    con = duckdb.connect(str(lake))
    con.execute(f"CREATE TABLE {STAFF} (ref VARCHAR, {column} DATE, seats INTEGER)")
    con.execute(f"INSERT INTO {STAFF} VALUES ('r1', '1990-02-03', 5), ('r2', '1985-07-08', 6)")
    con.close()
    reset_cache()
    env = _ask(lake, f"SELECT SUM(seats) AS total FROM {STAFF}{where}", grants={STAFF})
    assert env["text"].split("\n")[0] == said, env["text"]
    assert int(env["rows"][0]["total"]) == (5 if where else 11)


INV = "bronze.inv"
DUE = "Dates counted (due date): 9 February 2025 to 31 August 2026"
ISSUED = "Dates counted (issue date): 10 January 2025 to 1 August 2026"
WHOLE = ", all dates in the data."
STAMP, FEW, MANY = "bronze.imported", "bronze.gaps", "bronze.four"


@pytest.fixture
def ledger(lake: Path) -> Path:
    con = duckdb.connect(str(lake))
    con.execute(
        f"CREATE TABLE {INV} (id INTEGER PRIMARY KEY, due_date DATE, issue_date DATE, "
        f"paid_date DATE, amount INTEGER, client VARCHAR REFERENCES {C}(client))"
    )
    con.execute(
        f"INSERT INTO {INV} VALUES (1, '2025-02-09', '2025-01-10', '2025-02-01', 100, 'A'), "
        "(2, '2025-07-15', '2025-06-15', '2025-07-01', 200, 'B'), "
        "(3, '2026-05-10', '2026-04-10', '2026-05-02', 300, 'A'), "
        "(4, '2026-08-19', '2026-07-20', NULL, 400, 'B'), "
        "(5, '2026-08-31', '2026-08-01', NULL, 50, 'A')"
    )
    con.execute(f"CREATE TABLE {STAMP} (created_at TIMESTAMP, order_date DATE, amount INTEGER)")
    con.execute(
        f"INSERT INTO {STAMP} VALUES ('2026-12-26 10:00:00', '2025-01-10', 100), "
        "('2026-12-26 10:00:01', '2026-04-10', 300)"
    )
    con.execute(f"CREATE TABLE {FEW} (order_date DATE, amount INTEGER)")
    con.execute(f"INSERT INTO {FEW} VALUES ('2026-11-03', 100)")
    con.execute(f"INSERT INTO {FEW} SELECT NULL, 500 FROM range(9)")
    con.execute(f"CREATE TABLE {MANY} (a_at DATE, b_at DATE, c_at DATE, d_at DATE, n INTEGER)")
    con.execute(
        f"INSERT INTO {MANY} VALUES ('2026-01-01', '2026-01-02', '2026-01-03', '2026-01-04', 1)"
    )
    con.close()
    reset_cache()
    return lake


NAMED = {
    "by_issue_month": (
        f"SELECT strftime(issue_date, '%Y-%m') AS month, SUM(amount) AS total FROM {INV} "
        "GROUP BY 1 ORDER BY 1",
        [100, 200, 300, 400, 50],
        ISSUED + WHOLE,
    ),
    "by_paid_month": (
        f"SELECT strftime(paid_date, '%Y-%m') AS month, SUM(amount) AS total FROM {INV} "
        "WHERE paid_date IS NOT NULL GROUP BY 1 ORDER BY 1",
        [100, 200, 300],
        "Dates counted (paid date): 1 February 2025 to 2 May 2026" + WHOLE,
    ),
    "by_month_through_a_step": (
        f"WITH s AS (SELECT issue_date, paid_date, amount FROM {INV}) "
        "SELECT YEAR(issue_date) AS year, SUM(amount) AS total FROM s GROUP BY 1 ORDER BY 1",
        [300, 750],
        ISSUED + WHOLE,
    ),
    "latest_first": (
        f"SELECT amount AS total FROM {INV} ORDER BY issue_date DESC LIMIT 2",
        [50, 400],
        "Dates counted (issue date): 20 July 2026 to 1 August 2026.",
    ),
    "recent_beside_total": (
        f"SELECT SUM(amount) FILTER (WHERE issue_date >= DATE '2026-07-01') AS recent, "
        f"SUM(amount) AS total FROM {INV}",
        [1050],
        f"Dates counted (issue date): 20 July 2026 to 1 August 2026. {ISSUED}{WHOLE}",
    ),
    "unpaid": (
        f"SELECT SUM(amount) AS total FROM {INV} WHERE paid_date IS NULL",
        [450],
        "Dates counted (due date): 19 August 2026 to 31 August 2026. "
        "Dates counted (issue date): 20 July 2026 to 1 August 2026.",
    ),
    "unpaid_listed": (
        f"SELECT id, paid_date, amount AS total FROM {INV} WHERE paid_date IS NULL ORDER BY id",
        [400, 50],
        "Dates counted (due date): 19 August 2026 to 31 August 2026. "
        "Dates counted (issue date): 20 July 2026 to 1 August 2026.",
    ),
    "import_stamp": (
        f"SELECT SUM(amount) AS total FROM {STAMP}",
        [400],
        "Dates counted (created at): 26 December 2026. "
        "Dates counted (order date): 10 January 2025 to 10 April 2026.",
    ),
    "four_and_none_used": (f"SELECT SUM(n) AS total FROM {MANY}", [1], dates_line.UNKNOWN),
    "four_and_one_used": (
        f"SELECT SUM(n) AS total FROM {MANY} WHERE c_at > DATE '2026-01-01'",
        [1],
        "Dates counted (c at): 3 January 2026.",
    ),
    "most_have_no_date": (
        f"SELECT SUM(amount) AS total FROM {FEW}",
        [4600],
        "",
    ),
    "most_have_no_date_and_it_is_grouped_by": (
        f"SELECT strftime(order_date, '%Y-%m') AS month, SUM(amount) AS total FROM {FEW} "
        "GROUP BY 1 ORDER BY 2",
        [100, 4500],
        "Dates counted (order date): 3 November 2026. "
        'Most of the rows counted have no date under "order date".',
    ),
    "four_limited": (
        f"SELECT SUM(n) AS total FROM {MANY} WHERE a_at > DATE '2025-01-01' AND "
        "b_at > DATE '2025-01-01' AND c_at > DATE '2025-01-01' AND d_at > DATE '2025-01-01'",
        [1],
        "Dates counted (a at): 1 January 2026. Dates counted (b at): 2 January 2026. "
        "Dates counted (c at): 3 January 2026. Other dates were limited too.",
    ),
    "clients_without_an_order": (
        f"SELECT c.label, COALESCE(SUM(i.amount), 0) AS total FROM {C} c LEFT JOIN {INV} i "
        "ON i.client = c.client GROUP BY 1 ORDER BY 1",
        [450, 600, 0],
        _in(f"{DUE}. {ISSUED}. Dates counted (paid date): 1 February 2025 to 2 May 2026.", "inv"),
    ),
}


@pytest.mark.parametrize("name", NAMED)
def test_the_date_that_the_query_uses_is_the_one_named(ledger: Path, name: str) -> None:
    sql, figures, line = NAMED[name]
    con = duckdb.connect(str(ledger))
    con.execute(f"INSERT INTO {C} VALUES ('Z', 'Zeta', '2021-01-01')")
    con.close()
    env = _ask(ledger, sql, grants={R, C, INV, STAMP, FEW, MANY})
    assert env["abstained"] is False, env["text"]
    assert [int(r["total"]) for r in env["rows"]] == figures
    if line:
        assert env["text"].split("\n")[0] == line, env["text"]
    else:
        assert not NOT_SAID.search(env["text"]), env["text"]


@pytest.mark.parametrize("cells", ["20261103", "Oct-26", "Q3 FY26", "2026-W45", "7月"])
def test_a_way_of_writing_that_dms_cannot_read_is_not_called_dateless(
    lake: Path, cells: str
) -> None:
    con = duckdb.connect(str(lake))
    con.execute(f"DELETE FROM {E}")
    con.execute(f"INSERT INTO {E} VALUES (?, 5)", [cells])
    con.close()
    reset_cache()
    env = _ask(lake, f"SELECT SUM(minutes) AS total FROM {E}")
    assert env["text"].startswith("DMS found no date it can read in this data."), env["text"]
    assert int(env["rows"][0]["total"]) == 5


def test_marks_that_cannot_be_read_hide_every_date(
    lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*_a: Any) -> Any:
        raise RuntimeError("no store")

    monkeypatch.setattr("dms_core.control_plane.onto_data.approved_items", down)
    env = _ask(lake, f"SELECT SUM(amount) AS total FROM {R}")
    assert env["text"].startswith(dates_line.UNKNOWN), env["text"]
    assert int(env["rows"][0]["total"]) == 1050


def test_the_range_without_the_limit_is_not_read(
    lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It would read the whole table once more, and this line does not use it."""
    asked: list[bool] = []
    real = dates_line.find

    def spy(*a: Any, **kw: Any) -> Any:
        found, wide = real(*a, **kw)
        asked.append(wide is None)
        return found, wide

    monkeypatch.setattr(dates_line, "find", spy)
    env = _ask(lake, CASES["where"][0])
    assert asked == [True] and env["text"].startswith(CASES["where"][2]), env["text"]


def test_a_table_nobody_looked_into_is_not_called_dateless() -> None:
    from sqlglot import parse_one

    held = {S: {"name": S, "columns": [{"name": "qty", "type": "INTEGER"}]}}
    for table, kept_back in ((S, False), (E, True)):
        root = parse_one(f"SELECT SUM(qty) FROM {table}")
        judge = personal_output.Judge(held, run=_two_numbers, dialect="duckdb", space_id=None)
        assert dates_line._dates_kept_back(root, held, _two_numbers, judge) is kept_back


def _two_numbers(_sql: str) -> list[list[Any]]:
    return [[5], [7]]


def test_no_row_no_line(lake: Path) -> None:
    env = _ask(lake, f"SELECT id FROM {R} WHERE amount > 9999")
    assert "Dates" not in env["text"] and "dates this covers" not in env["text"]
    assert env["rows"] == []


@pytest.mark.parametrize("how", ["fails", "slow"])
def test_a_reading_that_fails_or_is_slow_leaves_the_answer(
    lake: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    def reader(_path: Any, _dialect: str) -> Any:
        def begin(until: float) -> Any:
            def run(_sql: str) -> Any:
                if how == "fails":
                    raise RuntimeError("no")
                time.sleep(max(0.0, until - time.monotonic()))
                raise TimeoutError

            return run

        return begin

    monkeypatch.setattr(dates_line, "stored", reader)
    monkeypatch.setattr(dates_line, "BUDGET_S", 0.3)
    start = time.monotonic()
    env = _ask(lake, f"SELECT SUM(amount) AS total FROM {R}")
    assert time.monotonic() - start < 10
    assert env["abstained"] is False and int(env["rows"][0]["total"]) == 1050
    said = dates_line.NO_TIME if how == "slow" else dates_line.UNKNOWN
    assert env["text"].startswith(said), env["text"]


def test_a_real_read_that_is_cut_off_says_so(
    lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = dates_line.stored

    def reader(path: Any, dialect: str) -> Any:
        def begin(until: float) -> Any:
            run = real(path, dialect)(until)
            long = "SELECT SUM(a.range * b.range) FROM range(10000000) a, range(100000) b"
            return lambda _sql: run(long)

        return begin

    monkeypatch.setattr(dates_line, "stored", reader)
    monkeypatch.setattr(dates_line, "BUDGET_S", 0.5)
    env = _ask(lake, f"SELECT SUM(amount) AS total FROM {R}")
    assert env["text"].startswith(dates_line.NO_TIME), env["text"]
    assert int(env["rows"][0]["total"]) == 1050


def test_one_long_read_is_stopped_when_the_time_is_up(lake: Path) -> None:
    run = dates_line.stored(lake, "duckdb")(time.monotonic() + 0.4)
    start = time.monotonic()
    with pytest.raises(Exception):  # noqa: B017 - the engine's own interrupt error
        run("SELECT SUM(a.range * b.range) FROM range(10000000) a, range(100000) b")
    assert time.monotonic() - start < 5


def test_the_figure_check_still_refuses_a_year_that_no_row_holds() -> None:
    from dms_executor.plain_figures import first_unbacked_literal

    assert first_unbacked_literal("The margin is 33.3 from 2025 on.", [{"margin": 33.3}])


@pytest.mark.parametrize("value", [None, "0", "true", "01"])
def test_off_nothing_is_read_and_nothing_is_said(
    lake: Path, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("DMS_DATES_LINE")
    else:
        monkeypatch.setenv("DMS_DATES_LINE", value)

    def never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("read with the flag off")

    monkeypatch.setattr(dates_line, "find", never)
    env = _ask(lake, f"SELECT SUM(amount) AS total FROM {R}")
    assert env["text"] == "total: 1,050." or "Dates" not in env["text"], env["text"]
    assert int(env["rows"][0]["total"]) == 1050


def test_period_02_writes_its_own_line_when_it_is_on(
    lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_ANSWER_DATES", "1")
    env = _ask(lake, f"SELECT SUM(amount) AS total FROM {R}")
    assert "Dates counted" not in env["text"]
    assert int(env["rows"][0]["total"]) == 1050


def test_a_sqlite_copy_gets_the_same_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_DATES_LINE", "1")
    db = tmp_path / "w.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE orders (id TEXT PRIMARY KEY, order_date TEXT, amount INTEGER)")
    rows = [(a, d, n) for a, d, _p, n, _c in ORDERS]
    con.executemany("INSERT INTO orders VALUES (?, ?, ?)", rows)
    con.commit()
    con.close()
    reset_cache()
    env = _ask(db, "SELECT SUM(amount) AS total FROM orders", dialect="sqlite", grants={"orders"})
    assert env["text"].startswith(ALL), env["text"]
    assert int(env["rows"][0]["total"]) == 1050


JOBS = "jobs_db.jobs"
ACME = f"{JOBS} j JOIN jobs_db.clients c ON c.client = j.client"
#: order date and amount per client: A 100 + 300 + 50, B 200 + 400.
CONNECTED = {
    "plain": (f"SELECT SUM(amount) AS total FROM {JOBS}", [1050], ALL),
    "limited": (
        f"SELECT SUM(amount) AS total FROM {JOBS} WHERE order_date >= '2026-04-01'",
        [750],
        "Dates counted (order date): 10 April 2026 to 1 August 2026.",
    ),
    "join": (
        f"SELECT SUM(j.amount) AS total FROM {ACME} WHERE c.label = 'Borg'",
        [600],
        "Dates counted (order date in jobs): 15 June 2025 to 20 July 2026.",
    ),
    "join_in_groups": (
        f"SELECT c.label, SUM(j.amount) AS total FROM {ACME} GROUP BY c.label ORDER BY c.label",
        [450, 600],
        _in(ALL, "jobs"),
    ),
    "join_personal": (
        f"SELECT SUM(j.amount) AS total FROM {ACME} WHERE c.label = 'Borg'",
        [600],
        dates_line.UNKNOWN,
    ),
    "cannot_be_read": (f"SELECT SUM(amount) AS total FROM {JOBS}", [1050], dates_line.UNKNOWN),
}


@pytest.mark.parametrize("name", CONNECTED)
def test_a_connected_database_is_read_where_it_is(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    from dms_executor.inplace_ask import run_inplace_ask
    from fixtures.trading_company import build_trading_company_space
    from test_text_money_947 import _Writer

    sql, totals, said = CONNECTED[name]
    monkeypatch.setattr(dates_line, "BUDGET_S", 60.0)
    monkeypatch.setenv("DMS_DATES_LINE", "1")
    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "jobs.sqlite")
    con.execute("create table clients (client text primary key, label text)")
    con.execute("insert into clients values ('A', 'Acme'), ('B', 'Borg')")
    con.execute(
        "create table jobs (job text primary key, order_date text, amount integer, "
        "client text references clients(client))"
    )
    con.executemany(
        "insert into jobs values (?, ?, ?, ?)", [(a, d, n, c) for a, d, _p, n, c in ORDERS]
    )
    con.commit()
    con.close()
    rig.as_person("mei_sg")
    reg = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-sources",
        json={
            "source_id": "src_jobs", "alias": "jobs_db", "name": "Jobs", "kind": "sqlite",
            "database": "jobs.sqlite", "owner_person_id": "mei_sg",
            "query_person_ids": ["mei_sg"], "location": "Singapore",
        },
    )
    assert reg.status_code == 201, reg.text
    if name == "join_personal":
        marks = {"pii": {("", "order_date")}}
        monkeypatch.setattr(personal_output, "_steward", lambda _s, kind: marks.get(kind, set()))
    if name == "cannot_be_read":
        def down(*_a: Any, **_k: Any) -> Any:
            raise RuntimeError("source is gone")

        real = dates_line.connected

        def reader(catalog: Any) -> Any:
            monkeypatch.setattr("dms_executor.inplace_query.execute_space_sql", down)
            return real(catalog)

        monkeypatch.setattr(dates_line, "connected", reader)
    model = _Writer()
    model.plan = [sql]
    env = run_inplace_ask(
        "what is the total for each client" if "GROUP BY" in sql else "what is the total",
        warehouse=rig.lake,
        grantable=set(),
        dialect="duckdb",
        space_id=fx.space_id,
        asker="mei_sg",
        chat=model,
    )["envelope"]
    assert_envelope_valid(env)
    assert env["abstained"] is False, env["text"]
    assert [int(r["total"]) for r in env["rows"]] == totals
    assert env["text"].startswith(said), env["text"]
