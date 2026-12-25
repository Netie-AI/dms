"""TEXT-MONEY-03 (dms#947): raw text that is ranked, two text columns compared, and 1.2M.

``MAX(cost)`` over the text 300, 1200 and 90 is 90. It is judged on its result: held when the
numbers pick another row than the text does, served when both pick the same one, so years and
padded codes answer as before. Every case asks through ``POST /v1/chat/ask`` and asserts the
envelope, the text and the rows. No live model.
"""

from __future__ import annotations

from typing import Any

import pytest
from dms_executor import parse_coverage
from dms_executor.text_numbers import read_cell
from test_text_money_947 import (  # noqa: F401 - desk is a fixture
    BLUNT,
    NAIVE,
    _Desk,
    _held,
    _served,
    desk,
)

T = "bronze.jobs"
#: TBC keeps the column text on the way in: as text TBC, 90, 300, 1200.
COSTS = [("A", "N", "300"), ("B", "N", "1200"), ("C", "S", "90"), ("D", "Z", "TBC")]
ONLY = "WHERE item <> 'D'"


def _raw(desk: _Desk, sql: str) -> Any:  # noqa: F811
    return desk.rig.sql(sql)[0][0]


@pytest.mark.parametrize(
    ("shape", "wrong", "right"),
    [
        ("SELECT MAX({c}) AS n FROM {t} {w}", "90", 1200.0),
        ("SELECT MIN({c}) AS n FROM {t} {w}", "1200", 90.0),
        ("SELECT ARG_MAX(item, {c}) AS n FROM {t} {w}", "C", "B"),
        ("SELECT ARG_MIN(item, {c}) AS n FROM {t} {w}", "B", "C"),
        ("SELECT item AS n FROM {t} {w} ORDER BY {c} DESC LIMIT 1", "C", "B"),
        ("SELECT item AS n FROM {t} WHERE {c} = (SELECT MAX({c}) FROM {t} {w})", "C", "B"),
        (
            "SELECT item AS n FROM (SELECT item, ROW_NUMBER() OVER (ORDER BY {c} DESC) AS rn "
            "FROM {t} {w}) WHERE rn = 1",
            "C",
            "B",
        ),
    ],
    ids=["max", "min", "arg_max", "arg_min", "order_by", "subquery", "row_number"],
)
def test_the_top_of_a_text_column_of_numbers(
    desk: _Desk, shape: str, wrong: str, right: Any  # noqa: F811
) -> None:
    desk.csv(COSTS)
    raw = shape.format(c="cost", t=T, w=ONLY)
    assert _raw(desk, raw) == wrong
    text = _held(desk.ask(raw, question="Which cost is the top one?"), "cost was ranked as text")
    assert "'90'" in text and "'1200'" in text
    assert "ranked as text" in desk.model.told
    env = desk.ask(raw, shape.format(c=NAIVE, t=T, w=ONLY), question="Which is the top one?")
    _served(env, [{"n": right}])


def test_the_top_of_each_group_and_the_top_group(desk: _Desk) -> None:  # noqa: F811
    desk.csv(COSTS)
    by = f"SELECT region, MAX(cost) AS n FROM {T} {ONLY} GROUP BY region"
    # North holds 300 and 1200. As text its highest is 300.
    _held(desk.ask(f"{by} ORDER BY region"), "ranked as text", "'300'", "'1200'")
    _held(desk.ask(f"{by} ORDER BY n DESC LIMIT 1"), "ranked as text")
    # South holds only 90.
    _served(desk.ask(f"SELECT MAX(cost) AS n FROM {T} WHERE region = 'S'"), [{"n": "90"}])


def test_a_word_is_not_the_highest_number(desk: _Desk) -> None:  # noqa: F811
    desk.csv(COSTS)
    assert _raw(desk, f"SELECT MAX(cost) FROM {T}") == "TBC"
    _held(desk.ask(f"SELECT MAX(cost) AS n FROM {T}"), "ranked as text", "'TBC'", "'1200'")


def test_an_order_that_agrees_with_the_numbers_is_served(desk: _Desk) -> None:  # noqa: F811
    desk.csv(
        [
            ("INV-0012", "2023", "Ali", "100", "x"),
            ("INV-0007", "2024", "Mei", "250", "y"),
            ("INV-0009", "2022", "Tan", "900", "z"),
            ("INV-0001", "n/a", "Zed", "n/a", "w"),
        ],
        head="inv,yr,name,cost,k",
    )
    known = "WHERE k <> 'w'"
    for sql, n in (
        (f"SELECT MAX(inv) AS n FROM {T}", "INV-0012"),
        (f"SELECT MAX(yr) AS n FROM {T} {known}", "2024"),
        (f"SELECT MIN(name) AS n FROM {T}", "Ali"),
        (f"SELECT MAX(cost) AS n FROM {T} {known}", "900"),
        (f"SELECT name AS n FROM {T} {known} ORDER BY yr LIMIT 1", "Tan"),
        (f"SELECT name AS n FROM {T} ORDER BY name DESC LIMIT 1", "Zed"),
    ):
        _served(desk.ask(sql, question="Which one?"), [{"n": n}])


def test_two_currencies_have_no_highest(desk: _Desk) -> None:  # noqa: F811
    desk.csv([("A", "N", "RM 300"), ("B", "N", "USD 200"), ("C", "S", "RM 90")])
    _held(desk.ask(f"SELECT MAX(cost) AS n FROM {T}"), "MYR and USD", "cannot be ranked together")


def test_two_text_columns_compared(desk: _Desk) -> None:  # noqa: F811
    rows = [("A", "1000", "900"), ("B", "500", "1200"), ("C", "80", "90"), ("D", "n/a", "n/a")]
    desk.csv(rows, head="item,budget,actual")
    over = f"SELECT item FROM {T} WHERE {{0}} > {{1}} AND item <> 'D' ORDER BY item"
    raw = over.format("actual", "budget")
    # As text 900 is more than 1000 and 1200 is less than 500.
    assert desk.rig.sql(raw) == [("A",), ("C",)]
    _held(desk.ask(raw, question="Which went over?"), "compared as text", "'900'")
    both = over.format("TRY_CAST(actual AS DOUBLE)", "TRY_CAST(budget AS DOUBLE)")
    _served(desk.ask(both, question="Which went over?"), [{"item": "B"}, {"item": "C"}])


def test_two_text_columns_of_names_are_compared_as_text(desk: _Desk) -> None:  # noqa: F811
    desk.csv([("Ali", "Mei"), ("Tan", "Bob")], head="buyer,seller")
    sql = f"SELECT COUNT(*) AS n FROM {T} WHERE buyer > seller"
    _served(desk.ask(sql, question="How many?"), [{"n": 1}])


# -- 1.2M with nothing to say what M is ----------------------------------------------------------


def test_an_undecided_m_is_told_once_and_said_beside_the_figure(desk: _Desk) -> None:  # noqa: F811
    desk.csv([("A", "N", "1.2M"), ("B", "N", "3.4M")])
    bare = f"SELECT SUM({BLUNT}) AS n FROM {T}"
    sized = f"SELECT SUM({BLUNT} * 1000000) AS n FROM {T}"
    env = desk.ask(bare)
    assert desk.model.told.count("Nothing in the column says") >= 1
    _served(env, [{"n": pytest.approx(4.6)}])  # 1.2 + 3.4
    assert "M after a number in cost was read as a unit, not a size." in env["text"]
    env = desk.ask(bare, sized)
    _served(env, [{"n": pytest.approx(4600000.0)}])
    assert "was read as a size, millions or billions." in env["text"]
    # The writer that sizes it at once is not sent back.
    env = desk.ask(sized)
    assert "Nothing in the column says" not in desk.model.told
    assert "was read as a size" in env["text"]


def test_a_k_in_the_column_decides_the_m(desk: _Desk) -> None:  # noqa: F811
    desk.csv([("A", "N", "1.2M"), ("B", "N", "500K")])
    _held(desk.ask(f"SELECT SUM({BLUNT}) AS n FROM {T}"), "read correctly", "'1.2M'", "'500K'")
    sizes = "CASE WHEN cost LIKE '%M' THEN 1000000 ELSE 1000 END"
    env = desk.ask(f"SELECT SUM({BLUNT} * {sizes}) AS n FROM {T}")
    _served(env, [{"n": pytest.approx(1700000.0)}])  # 1,200,000 + 500,000
    assert "was read as" not in env["text"]


def test_only_a_capital_m_is_undecided() -> None:
    for cell, undecided in (("1.2M", True), ("5 m", False), ("RM 1.2M", False), ("500K", False)):
        reading = read_cell(cell)
        assert reading is not None and reading.undecided is undecided, cell


# -- what it costs --------------------------------------------------------------------------------


def test_a_typed_column_is_ranked_with_no_query(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    rows = [("A", "300", "2024-01-05"), ("B", "1200", "2024-02-05"), ("C", "90", "2023-01-05")]
    desk.csv(rows, head="item,cost,placed")
    assert desk.rig.sql(f"SELECT typeof(cost), typeof(placed) FROM {T} LIMIT 1") == [
        ("BIGINT", "DATE")
    ]
    real, seen = parse_coverage._select_from, []

    def counted(*args: Any) -> Any:
        seen.append(args)
        return real(*args)

    monkeypatch.setattr(parse_coverage, "_select_from", counted)
    for sql, n in (
        (f"SELECT MAX(cost) AS n FROM {T}", 1200),
        (f"SELECT ARG_MAX(item, cost) AS n FROM {T}", "B"),
        (f"SELECT item AS n FROM {T} ORDER BY cost DESC LIMIT 1", "B"),
        (f"SELECT item AS n FROM {T} ORDER BY placed LIMIT 1", "C"),
        (f"SELECT COUNT(*) AS n FROM {T} WHERE cost > 100", 2),
    ):
        _served(desk.ask(sql, question="Which one?"), [{"n": n}])
    assert seen == []
    # The counter does count: a text column is looked at.
    desk.ask(f"SELECT MAX(item) AS n FROM {T}", question="Which one?")
    assert len(seen) == 1, "names cost one short read"
