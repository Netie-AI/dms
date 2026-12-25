"""TEXT-MONEY-02 (dms#947): the figures an adversary still got served over text cells.

Each held case came back through ``POST /v1/chat/ask`` as one plausible figure with nothing
beside it. The wrong figure is written next to each statement and proved by running it.
Every held shape is paired with the statement that reads the cells, which is served, and
the plain questions at the end cost no probe. No live model.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor import parse_coverage, plain_path
from dms_executor.envelope import assert_envelope_valid
from dms_executor.inplace_ask import run_inplace_ask
from dms_executor.text_numbers import read_cell
from fixtures.trading_company import build_trading_company_space
from test_text_money_947 import (  # noqa: F401 - desk is a fixture
    BLUNT,
    JOBS,
    NAIVE,
    READS,
    _Desk,
    _held,
    _served,
    _Writer,
    desk,
)
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

T = "bronze.jobs"
_NOT_READ = "could not be read"


def _wrong(desk: _Desk, sql: str, value: Any) -> None:  # noqa: F811
    """The statement runs and gives the wrong figure: the check is what stops it."""
    got = desk.rig.sql(sql)[0][-1]
    assert got == pytest.approx(value) if isinstance(value, float) else got == value, got


# -- A. a condition that cannot read the cell -------------------------------------------------


@pytest.mark.parametrize(
    ("shape", "wrong", "right"),
    [
        # 1200 and 5000 are more than 1000, 300 is not.
        ("SUM(CASE WHEN {0} > 1000 THEN 1 ELSE 0 END)", 0, 2),
        ("COUNT(CASE WHEN {0} > 1000 THEN 1 END)", 0, 2),
        ("COUNT(*) FILTER (WHERE {0} > 1000)", 0, 2),
        ("COUNT_IF({0} > 1000)", 0, 2),
        ("COALESCE(SUM(({0} > 1000)::INT), 0)", 0, 2),
        # 1200 + 5000, and with 300 in it.
        ("SUM(CASE WHEN {0} > 1000 THEN {0} ELSE 0 END)", 0.0, 6200.0),
        ("SUM(CASE WHEN {0} > 250 THEN {0} ELSE 0 END)", 300.0, 6500.0),
        ("COUNT({0})", 1, 3),
        ("FSUM({0})", 300.0, 6500.0),
    ],
)
def test_a_condition_on_the_cast(
    desk: _Desk, shape: str, wrong: float, right: float  # noqa: F811
) -> None:
    desk.csv(JOBS)
    naive = f"SELECT {shape.format(NAIVE)} AS n FROM {T}"
    _wrong(desk, naive, wrong)
    _held(desk.ask(naive), _NOT_READ, "'1,200'")
    _served(desk.ask(f"SELECT {shape.format(READS)} AS n FROM {T}"), [{"n": right}])


def test_a_condition_reaches_only_the_rows_the_others_leave(desk: _Desk) -> None:  # noqa: F811
    desk.csv([*JOBS, ("D", "South", "TBC")])
    # South holds 300 and TBC. TBC is in no comparison; as an amount it is still missing.
    for sql, n in (
        (f"SELECT SUM(CASE WHEN region = 'South' AND {NAIVE} > 100 THEN 1 ELSE 0 END)", 1),
        (f"SELECT COUNT(CASE WHEN {READS} > 1000 THEN 1 END)", 2),
        (f"SELECT SUM(CASE WHEN region = 'North' AND {READS} > 9 THEN {READS} ELSE 0 END)", 6200),
    ):
        _served(desk.ask(f"{sql} AS n FROM {T}"), [{"n": n}])
    env = desk.ask(f"SELECT SUM(CASE WHEN {READS} > 250 THEN {READS} ELSE 0 END) AS n FROM {T}")
    _held(env, "1 of the 4 filled cells", "'TBC'")


# -- B. M beside a currency is a size ---------------------------------------------------------


def test_millions_are_not_read_as_ones(desk: _Desk) -> None:  # noqa: F811
    desk.csv([("A", "N", "RM 1.2M"), ("B", "N", "3.4M"), ("C", "S", "500,000")])
    naive = f"SELECT SUM({BLUNT}) AS total FROM {T}"
    _wrong(desk, naive, 500004.6)
    _held(desk.ask(naive), "read correctly as a number", "'RM 1.2M'", "'3.4M'")
    sized = f"SELECT SUM({BLUNT} * CASE WHEN cost LIKE '%M' THEN 1000000 ELSE 1 END) AS total"
    # 1,200,000 + 3,400,000 + 500,000
    _served(desk.ask(f"{sized} FROM {T}"), [{"total": pytest.approx(5100000.0)}])


def test_a_bare_m_with_no_currency_near_it_is_either() -> None:
    either = read_cell("5 m")
    money = read_cell("5 m", money=True)
    assert either is not None and either.values == (5.0, 5e6)
    assert money is not None and money.values == (5e6,)


# -- C. dates written two ways ----------------------------------------------------------------

ORDERS = [
    ("A", "2024-01-05", "10"),
    ("B", "13/02/2024", "2000"),
    ("C", "2023-05-01", "7"),
    ("D", "2024-03-05", "20"),
]
DAY = "TRY_CAST(day AS DATE)"
BOTH = "COALESCE(TRY_CAST(day AS DATE), TRY_STRPTIME(day, '%d/%m/%Y')::DATE)"


@pytest.mark.parametrize(
    ("shape", "wrong", "right"),
    [
        # 10 + 20, and the 2000 of 13 February.
        ("SELECT SUM(amount) AS n FROM {t} WHERE YEAR({d}) = 2024", 30, 2030),
        ("SELECT COUNT(*) AS n FROM {t} WHERE YEAR({d}) = 2024", 2, 3),
        (
            "SELECT SUM(amount) AS n FROM {t} WHERE {d} >= DATE '2024-01-01' "
            "AND {d} < DATE '2025-01-01'",
            30,
            2030,
        ),
        ("SELECT SUM(CASE WHEN YEAR({d}) = 2024 THEN amount ELSE 0 END) AS n FROM {t}", 30, 2030),
    ],
)
def test_a_date_the_filter_cannot_read(
    desk: _Desk, shape: str, wrong: int, right: int  # noqa: F811
) -> None:
    desk.csv(ORDERS, head="item,day,amount")
    naive = shape.format(t=T, d=DAY)
    _wrong(desk, naive, wrong)
    _held(desk.ask(naive), "1 cell there could not be read as a date")
    _held(desk.ask(shape.format(t=T, d="TRY_STRPTIME(day, '%Y-%m-%d')")), "as a date")
    _served(desk.ask(shape.format(t=T, d=BOTH)), [{"n": right}])


def test_days_between_two_dates_read_by_strptime(desk: _Desk) -> None:  # noqa: F811
    rows = [("A", "2024-01-05", "2024-01-07"), ("B", "13/02/2024", "13/03/2024")]
    desk.csv([*rows, ("C", "2024-05-01", "2024-05-03")], head="item,ordered,shipped")
    diff = "SELECT AVG(DATE_DIFF('day', {a}, {b})) AS n FROM bronze.jobs"
    one = "TRY_STRPTIME({}, '%Y-%m-%d')"
    naive = diff.format(a=one.format("ordered"), b=one.format("shipped"))
    _wrong(desk, naive, 2.0)
    _held(desk.ask(naive), "1 of the 3 filled cells", "as a date")
    two = "TRY_STRPTIME({}, ['%Y-%m-%d', '%d/%m/%Y'])"
    env = desk.ask(diff.format(a=two.format("ordered"), b=two.format("shipped")))
    _served(env, [{"n": 11.0}])  # (2 + 29 + 2) / 3


# -- D. no aggregate ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("shape", "wrong", "right"),
    [
        ("SELECT item FROM {t} ORDER BY {c} DESC NULLS LAST LIMIT 1", "C", [{"item": "B"}]),
        (
            "SELECT {c} AS c, item FROM {t} ORDER BY c DESC NULLS LAST LIMIT 1",
            "C",
            [{"c": 5000.0, "item": "B"}],
        ),
        ("SELECT ARG_MAX(item, {c}) AS item FROM {t}", "C", [{"item": "B"}]),
        (
            "SELECT item FROM (SELECT item, ROW_NUMBER() OVER (ORDER BY {c} DESC NULLS LAST) "
            "AS rn FROM {t}) WHERE rn = 1",
            "C",
            [{"item": "B"}],
        ),
        (
            "SELECT item FROM {t} WHERE {c} > 100 ORDER BY item",
            "C",
            [{"item": "A"}, {"item": "B"}, {"item": "C"}],
        ),
    ],
    ids=["order_by", "order_by_alias", "arg_max", "row_number", "where"],
)
def test_a_row_picked_by_the_cast(
    desk: _Desk, shape: str, wrong: str, right: list[dict[str, Any]]  # noqa: F811
) -> None:
    desk.csv(JOBS)
    naive = shape.format(t=T, c=NAIVE)
    _wrong(desk, naive, wrong)
    _held(desk.ask(naive), _NOT_READ, "'1,200'", "'RM 5000'")
    _served(desk.ask(shape.format(t=T, c=READS)), right)


def test_a_missing_cost_shown_as_zero(desk: _Desk) -> None:  # noqa: F811
    desk.csv(JOBS)
    naive = f"SELECT COALESCE({NAIVE}, 0) AS cost FROM {T} WHERE item = 'B'"
    _wrong(desk, naive, 0.0)
    _held(desk.ask(naive), _NOT_READ, "'RM 5000'")


# -- F. numbers compared as text ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("shape", "wrong"),
    [
        # As text '300' and 'RM 5000' are more than '1000', and '1,200' is not.
        ("SELECT SUM((cost > '1000')::INT) AS n FROM {t}", 2),
        ("SELECT SUM(CASE WHEN cost > '1000' THEN 1 ELSE 0 END) AS n FROM {t}", 2),
        ("SELECT COUNT(*) AS n FROM {t} WHERE cost > '1000'", 2),
        ("SELECT COUNT(*) AS n FROM {t} WHERE cost BETWEEN '1000' AND '2000'", 0),
    ],
)
def test_text_compared_with_a_quoted_number(
    desk: _Desk, shape: str, wrong: int  # noqa: F811
) -> None:
    desk.csv(JOBS)
    _wrong(desk, shape.format(t=T), wrong)
    env = desk.ask(shape.format(t=T))
    _held(env, "cost was compared as text, not as a number", "'1,200'")
    assert "compare" in desk.model.told and "as text" in desk.model.told


def test_other_comparisons_of_text_are_served(desk: _Desk) -> None:  # noqa: F811
    desk.csv([("A", "2023", "90"), ("B", "2024", "100"), ("C", "2024", "n/a")], "item,yr,num")
    for where, n in (
        ("num = '100'", 1),
        ("num <> '100'", 2),
        ("item > '5'", 3),  # names, not numbers
        ("yr >= '2024'", 2),  # as text and as numbers alike
        ("item >= 'B'", 2),
    ):
        _served(desk.ask(f"SELECT COUNT(*) AS n FROM {T} WHERE {where}"), [{"n": n}])


@pytest.mark.parametrize("read", ["GREATEST(cost, '0')", "LEAST(cost, 'zz')"])
def test_a_function_that_hands_the_text_on_is_read(desk: _Desk, read: str) -> None:  # noqa: F811
    desk.csv(JOBS)
    _held(desk.ask(f"SELECT SUM(TRY_CAST({read} AS DOUBLE)) AS total FROM {T}"), _NOT_READ)


# -- G. grouped CTE, whole numbers, sides of an account, parts of a cell ------------------------


@pytest.mark.parametrize(
    "inner",
    [
        "SELECT item, {c} AS c FROM {t} GROUP BY item, cost",
        "SELECT item, {c} AS c, COUNT(*) AS k FROM {t} GROUP BY ALL",
        "SELECT item, TRY_CAST(MAX(cost) AS DOUBLE) AS c FROM {t} GROUP BY item",
        "SELECT TRY_CAST(raw AS DOUBLE) AS c FROM "
        "(SELECT item, MAX(cost) AS raw FROM {t} GROUP BY item)",
    ],
    ids=["group", "group_all", "max_cast", "max_then_cast"],
)
def test_a_grouped_step_does_not_hide_the_cells(desk: _Desk, inner: str) -> None:  # noqa: F811
    desk.csv(JOBS)
    sql = f"WITH d AS ({inner.format(c=NAIVE, t=T)}) SELECT SUM(c) AS total FROM d"
    _wrong(desk, sql, 300.0)
    _held(desk.ask(sql), _NOT_READ, "'RM 5000'")


def test_a_cast_to_whole_numbers_drops_the_cents(desk: _Desk) -> None:  # noqa: F811
    desk.csv([("A", "N", "10.60"), ("B", "N", "20.70"), ("C", "N", "30.80"), ("D", "N", "RM 5")])
    read = "SELECT SUM(TRY_CAST(REPLACE(cost, 'RM ', '') AS {})) AS total FROM bronze.jobs"
    _wrong(desk, read.format("INTEGER"), 68)
    for whole in ("INTEGER", "DECIMAL(18,0)"):
        _held(desk.ask(read.format(whole)), "read correctly as a number", "'10.60'")
    # 10.60 + 20.70 + 30.80 + 5
    _served(desk.ask(read.format("DOUBLE")), [{"total": pytest.approx(67.1)}])


def test_debits_are_not_added_to_credits(desk: _Desk) -> None:  # noqa: F811
    desk.csv([("A", "N", "RM 1,200 CR"), ("B", "N", "RM 500 DR"), ("C", "N", "RM 300 CR")])
    _wrong(desk, f"SELECT SUM({BLUNT}) FROM {T}", 2000.0)
    _held(desk.ask(f"SELECT SUM({BLUNT}) AS total FROM {T}"), "CR and DR", "cannot be added")
    signed = f"CASE WHEN cost LIKE '%DR' THEN -1 ELSE 1 END * {BLUNT}"
    _served(desk.ask(f"SELECT SUM({signed}) AS total FROM {T}"), [{"total": 1000.0}])


def test_a_part_of_a_cell_taken_on_purpose_is_served(desk: _Desk) -> None:  # noqa: F811
    desk.csv(
        [
            ("INV-0012", "1 box", "4/5", "2024/01"),
            ("INV-0007", "3 boxes", "3/5", "2024/03"),
            ("INV-0009", "2 boxes", "5/5", "2023/03"),
        ],
        head="inv,qty,rating,period",
    )
    for sql, n in (
        ("SUM(TRY_CAST(REGEXP_EXTRACT(qty, '[0-9]+') AS INTEGER))", 6),
        ("SUM(TRY_CAST(REGEXP_REPLACE(qty, '[^0-9]', '', 'g') AS INTEGER))", 6),
        ("AVG(TRY_CAST(SPLIT_PART(rating, '/', 1) AS DOUBLE))", 4.0),
        ("MAX(TRY_CAST(REPLACE(inv, 'INV-', '') AS INTEGER))", 12),
        ("MIN(CAST(SUBSTR(period, 1, 4) AS INTEGER))", 2023),
    ):
        _served(desk.ask(f"SELECT {sql} AS n FROM {T}", question="How many?"), [{"n": n}])


def test_a_part_of_an_amount_is_not_the_amount(desk: _Desk) -> None:  # noqa: F811
    desk.csv(JOBS)
    sql = f"SELECT SUM(TRY_CAST(REGEXP_EXTRACT(cost, '[0-9]+') AS INTEGER)) AS total FROM {T}"
    _wrong(desk, sql, 5301)  # 1 + 5000 + 300
    _held(desk.ask(sql), "read correctly as a number", "'1,200'")


# -- plain questions: served, with no probe --------------------------------------------------------


def test_plain_questions_over_clean_columns_cost_nothing(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rows = [
        ("Ali", "paid", "2", "10", "2024-01-05"),
        ("Mei", "open", "1", "20", "2023-01-05"),
        ("Tan", "paid", "3", "30", "2024-02-05"),
    ]
    desk.csv(rows, head="name,status,qty,amount,placed")
    kinds = desk.rig.sql(f"SELECT typeof(qty), typeof(amount), typeof(placed) FROM {T} LIMIT 1")
    assert kinds == [("BIGINT", "BIGINT", "DATE")], kinds

    def no_probe(*_a: Any, **_k: Any) -> str:
        raise AssertionError("a clean column was probed")

    monkeypatch.setattr(parse_coverage, "_counted_sql", no_probe)
    for sql, n in (
        ("SUM(CASE WHEN status = 'paid' THEN 1 ELSE 0 END)", 2),
        ("SUM((status <> 'paid')::INT)", 1),
        ("COUNT(*) FILTER (WHERE status = 'paid')", 2),
        ("AVG(LENGTH(name))", 3.0),
        ("SUM(CASE WHEN placed >= DATE '2024-01-01' THEN amount ELSE 0 END)", 40),
        ("SUM(CASE WHEN YEAR(CAST(placed AS DATE)) = 2024 THEN amount ELSE 0 END)", 40),
        ("ARG_MAX(name, amount)", "Tan"),
    ):
        _served(desk.ask(f"SELECT {sql} AS n FROM {T}", question="How many?"), [{"n": n}])
    for sql, n in (
        (f"SELECT SUM(amount) AS n FROM {T} WHERE qty >= 2", 40),
        (f"SELECT SUM(CAST(amount AS DOUBLE)) AS n FROM {T} WHERE CAST(qty AS INTEGER) > 1", 40),
        (f"SELECT name AS n FROM {T} ORDER BY amount DESC LIMIT 1", "Tan"),
    ):
        _served(desk.ask(sql, question="How many?"), [{"n": n}])


# -- E. a connected database that casts in silence ------------------------------------------------


COLUMNS = "job text primary key, status text, ordered text, shipped text, amount real, cost text"
SHOP = [
    ("Ana", "shipped", "1997-01-05", "1997-01-08", 10.5, "1,200"),
    ("Bob", "open", "1997-02-05", None, 20.0, "RM 5000"),
    ("Cid", "shipped", "1998-01-05", "1998-01-10", 30.0, "300"),
]


@pytest.fixture
def shop(rig: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """Asks a SQLite source queried where it is."""
    monkeypatch.delenv(parse_coverage.FLAG, raising=False)
    monkeypatch.delenv("DMS_PLAIN_REASONS", raising=False)
    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "shop.sqlite")
    con.execute(f"CREATE TABLE site_jobs ({COLUMNS})")
    con.executemany("INSERT INTO site_jobs VALUES (?, ?, ?, ?, ?, ?)", SHOP)
    con.commit()
    con.close()
    rig.as_person("mei_sg")
    source = {
        "source_id": "src_shop",
        "alias": "shop_db",
        "name": "Shop",
        "kind": "sqlite",
        "database": "shop.sqlite",
        "owner_person_id": "mei_sg",
        "query_person_ids": ["mei_sg"],
        "location": "Singapore",
    }
    made = rig.client.post(f"/v1/spaces/{fx.space_id}/inplace-sources", json=source)
    assert made.status_code == 201, made.text

    def ask(expr: str) -> dict[str, Any]:
        plain_path.reset_cache()
        model = _Writer()
        model.plan = [f"SELECT {expr.format(t='shop_db.site_jobs')}"]
        env = run_inplace_ask(
            "How many jobs?",
            warehouse=rig.lake,
            grantable=set(),
            dialect="duckdb",
            space_id=fx.space_id,
            asker="mei_sg",
            chat=model,
        )["envelope"]
        assert_envelope_valid(env)
        return dict(env)

    return ask


def test_text_that_is_only_compared_or_measured_is_not_a_cast(shop: Any) -> None:
    for expr, n in (
        ("SUM(CASE WHEN status <> 'shipped' THEN 1 ELSE 0 END)", 1),
        ("SUM(CASE WHEN status != 'shipped' THEN amount ELSE 0 END)", 20.0),
        ("SUM(CASE WHEN ordered < '1998-01-01' THEN amount ELSE 0 END)", 30.5),  # 10.5 + 20
        ("SUM(CASE WHEN shipped IS NOT NULL THEN 1 ELSE 0 END)", 2),
        ("AVG(LENGTH(job))", 3.0),
    ):
        _served(shop(f"{expr} AS n FROM {{t}}"), [{"n": n}])


def test_text_that_is_added_or_ranked_in_silence_is_still_held(shop: Any) -> None:
    for expr in (
        "SUM(CASE WHEN status = 'shipped' THEN TRY_CAST(cost AS DOUBLE) ELSE 0 END) AS n FROM {t}",
        "SUM(CASE WHEN TRY_CAST(cost AS DOUBLE) > 1000 THEN 1 ELSE 0 END) AS n FROM {t}",
        "job FROM {t} ORDER BY TRY_CAST(cost AS DOUBLE) DESC LIMIT 1",
    ):
        _held(shop(expr), _NOT_READ)
    _held(shop("COUNT(*) AS n FROM {t} WHERE cost > '1000'"), "compared as text")


@pytest.mark.parametrize(
    ("expr", "held"),
    [
        ("SUM(cost)", True),  # 1 + 0 + 300
        ("SUM(REPLACE(cost, ',', ''))", True),
        ("COUNT(CASE WHEN cost > 1000 THEN 1 END)", True),  # SQLite compares as text
        ("AVG(LENGTH(job))", False),
        ("SUM(CASE WHEN shipped IS NOT NULL THEN 1 ELSE 0 END)", False),
        ("MAX(CAST(strftime('%Y', ordered) AS INTEGER))", False),
        ("AVG(julianday(shipped) - julianday(ordered))", False),
    ],
)
def test_the_same_in_the_sql_of_the_file_itself(tmp_path: Path, expr: str, held: bool) -> None:
    db = tmp_path / "shop.sqlite"
    con = sqlite3.connect(db)
    con.execute(f"CREATE TABLE jobs ({COLUMNS})")
    con.executemany("INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?)", SHOP)
    con.commit()
    con.close()
    sql = f"SELECT {expr} AS n FROM jobs"
    assert (parse_coverage.lake_finding(sql, db, dialect="sqlite") is not None) is held
