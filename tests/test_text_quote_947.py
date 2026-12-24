"""TEXT-MONEY-04 (dms#947): what a refusal about unread cells may quote, and what it is about.

Full CI on round 3 found ``RS622XK``, a stock code, quoted to the asker as an example cell. A
sentence may quote an amount, a date or an empty mark. It never quotes a code, a name or free
text, whichever cast the writer used. No live model.
"""

from __future__ import annotations

import json

import duckdb
import pytest
from dms_executor.parse_coverage import Source, check, showable
from dms_executor.text_numbers import read_cell
from test_text_money_947 import _Desk, _held, _served, desk  # noqa: F401 - desk is a fixture

T = "bronze.jobs"
STOCK = [
    ("RS622XK", "Northshore Materials", "5"),
    ("RS622XKR", "Orbit Packing", "7"),
    ("SKU-GAMMA", "Peninsula Polymers", "9"),
]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT TRY_CAST({c} AS INTEGER) AS n FROM {t}",
        "SELECT SUM(TRY_CAST({c} AS INTEGER)) AS n FROM {t}",
        "SELECT SUM(TRY_CAST(REGEXP_REPLACE({c}, '[^0-9]', '', 'g') AS INTEGER)) AS n FROM {t}",
        "SELECT COUNT(*) AS n FROM {t} WHERE TRY_CAST({c} AS INTEGER) > 1",
        "SELECT CAST({c} AS INTEGER) AS n FROM {t}",
    ],
)
@pytest.mark.parametrize("column", ["code", "maker"])
def test_no_code_or_name_reaches_the_asker_or_the_writer(
    desk: _Desk, column: str, sql: str  # noqa: F811
) -> None:
    desk.csv(STOCK, head="code,maker,qty")
    env = desk.ask(sql.format(c=column, t=T), question="What is the stock?")
    shown = {k: v for k, v in env.items() if k not in {"rows", "sql_used"}}
    said = json.dumps(shown, default=str) + desk.model.told
    for code, maker, _qty in STOCK:
        assert code not in said and maker not in said, said


def test_what_may_be_quoted() -> None:
    cells = ["1,200", "RM 5000", "-", "TBC", "RS622XK", "INV-0012", "Unit 5", "4/5"]
    mostly_numbers = showable("bronze.jobs", "cost", cells, words=True)
    assert mostly_numbers == ("1,200", "RM 5000", "-", "TBC")
    assert showable("bronze.orders", "order_date", ["13/02/2024", "in May"], words=False) == (
        "13/02/2024",
    )
    # Nothing says this column is numbers, so a word in it may be anything.
    assert "TBC" not in showable("bronze.jobs", "cost", cells, words=False)


@pytest.mark.parametrize("cell", ["RS622XK", "RS622", "RM622XK"])
def test_a_code_is_not_an_amount(cell: str) -> None:
    assert read_cell(cell) is None


@pytest.mark.parametrize(
    ("cell", "value"), [("RM1.2M", 1.2e6), ("RM500K", 5e5), ("RM500CR", 500.0), ("Rs622", 622.0)]
)
def test_a_mark_written_against_the_number_still_is(cell: str, value: float) -> None:
    got = read_cell(cell)
    assert got is not None and got.values[0] == value and got.money


@pytest.mark.parametrize("cast", ["CAST", "TRY_CAST"])
def test_one_cell_used_twice_is_computed_and_one_counted_twice_is_not(
    desk: _Desk, cast: str  # noqa: F811
) -> None:
    desk.csv([("A", "N", "10"), ("B", "N", "20"), ("C", "S", "x")])  # "x" keeps it text
    kept = f"{T} WHERE item <> 'C'"
    n = f"{cast}(cost AS DOUBLE)"
    # 10 x 1.5 + 20 x 1.5, and 10 x 10 + 20 x 20
    _served(desk.ask(f"SELECT SUM({n} + {n} * 0.5) AS n FROM {kept}"), [{"n": 45}])
    _served(desk.ask(f"SELECT SUM({n} * {n}) AS n FROM {kept}"), [{"n": 500}])
    _held(desk.ask(f"SELECT SUM({n} + {n}) AS n FROM {kept}"), "added each value of cost to itself")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM({n} + ({n})) AS n FROM t",
        "SELECT SUM(v) AS n FROM (SELECT {n} + {n} AS v FROM t) q",
        "SELECT SUM(v) AS n FROM (SELECT {n} + {n} AS v FROM t UNION ALL SELECT 1) q",
        "SELECT COUNT(*) AS n FROM t WHERE {n} + {n} > 5",
    ],
)
def test_a_cell_counted_twice_is_found_through_a_subquery(sql: str) -> None:
    """The check alone: on the plain path the total guard refuses some of these first."""
    con = duckdb.connect()
    con.execute("CREATE TABLE t AS SELECT * FROM (VALUES ('10'), ('20')) v(cost)")
    source = Source(
        run=lambda q: con.execute(q).fetchall(),
        table=lambda _t: ("t", {"cost": "VARCHAR"}),
        regex=True,
    )
    found = check(sql.format(n="TRY_CAST(cost AS DOUBLE)"), source)
    assert found is not None and found.kind == "twice"
    assert "each cell there is added to itself" in found.reason()


def test_a_plain_cast_offers_no_figure_it_cannot_run(desk: _Desk) -> None:  # noqa: F811
    desk.csv([("A", "N", "300"), ("B", "N", "500"), ("C", "S", "TBC")])
    for cast, offered in (("TRY_CAST", True), ("CAST", False)):
        env = desk.ask(f"SELECT SUM({cast}(cost AS DOUBLE)) AS n FROM {T}")
        _held(env, "1 of the 3 filled cells", "'TBC'")
        choices = [r["text"] for r in env["clarify"]["readings"]]
        assert any(c.startswith("Give the figure") for c in choices) is offered, choices


@pytest.mark.parametrize("name", ["ConversionException", "DataError", "InvalidTextRepresentation"])
def test_a_database_error_names_the_column_and_never_the_cell(name: str) -> None:
    """The same rule for the plain path and the in-place path, whichever engine stopped."""
    from dms_executor.plain_path import database_error

    exc = type(name, (Exception,), {})("could not convert 'RS622XK' to INT32 from column code")
    said = database_error(exc, "SELECT CAST(code AS INTEGER) FROM t", "postgres")
    assert "RS622XK" not in said
    assert said.startswith(f"{name}: a stored value")
    assert "RS622XK" not in database_error(exc, "not sql at all (", "postgres")
