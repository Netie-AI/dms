"""PLAIN-ACCURACY-01: four ways a right question got a wrong or blank reply.

- VALUE-LOOKALIKE-01: a filter that takes some writings of a value and not others.
- a SUM over no rows served as a blank total.
- E10-BY-VALUE-01: "paid by cash" refused as a breakdown.
- F32-JOINED-SHEETS-01: a join across one workbook's sheets refused as a conflict.

The model is scripted. The SQL runs on a real DuckDB file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import _should_demote_ambiguous_ranking, _should_demote_shape_mismatch
from dms_executor.plain_path import LISTED_VALUES, reset_cache, run_plain, schema_map
from dms_executor.value_lookalikes import alike, left_out

GRANTS = {"clinics", "visits"}


def _call(name: str, args: dict[str, Any], n: int) -> dict[str, Any]:
    fn = {"name": name, "arguments": json.dumps(args)}
    calls = [{"id": f"c{n}", "type": "function", "function": fn}]
    message = {"role": "assistant", "tool_calls": calls}
    return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}


class Model:
    """Sends each SQL in turn, then answers with ``figure``. Keeps every tool result."""

    def __init__(self, sqls: list[str], figure: float) -> None:
        self.sqls, self.figure = sqls, figure
        self.n = 0
        self.results: list[str] = []

    def __call__(self, messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        names = [t["function"]["name"] for t in tools]
        if names == ["list_quantities"]:
            return _call("list_quantities", {"quantities": [self.figure]}, 98)
        if names == ["return_answer"]:
            args = {"direct_answer": "The figure is {f1}.", "explanation": "none"}
            args |= {"chart_hint": "none", "caveats": "none", "figures": [self.figure]}
            return _call("return_answer", args, 99)
        self.results = [str(m["content"]) for m in messages if m["role"] == "tool"]
        sql = self.sqls[min(self.n, len(self.sqls) - 1)]
        self.n += 1
        return _call("run_sql", {"sql": sql}, self.n)


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("DMS_PLAIN_PATH", raising=False)
    reset_cache()
    path = tmp_path / "clinic.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        "create table clinics (id integer, region varchar, code varchar);"
        "insert into clinics values (1, 'Negeri Sembilan', 'c1'), (2, 'N. Sembilan', 'c2'),"
        " (3, 'Pahang', 'c3'), (4, 'Kelantan', 'c4'), (5, 'Perlis', 'c5');"
        "create table visits (clinic_id integer, fee double, year integer, seen varchar);"
        "insert into visits values (1, 100, 2031, 'Walk-in'), (2, 300, 2031, 'Booked');"
        f"create table wide as select 'item ' || range as item from range({LISTED_VALUES + 1});"
    )
    con.close()
    return path


def _ask(db: Path, model: Model, question: str = "How many clinics are there?") -> dict[str, Any]:
    return run_plain(
        question,
        warehouse=db,
        grantable=GRANTS,
        dialect="duckdb",
        space_id="s",
        session_id="a",
        chat=model,
    )


SHORT = "select count(*) as n from clinics where region = 'Negeri Sembilan'"
FULL = "select count(*) as n from clinics where region in ('Negeri Sembilan', 'N. Sembilan')"


def test_partial_filter_goes_back_once_and_the_full_count_is_served(db: Path) -> None:
    model = Model([SHORT, FULL], 2)
    out = _ask(db, model)
    assert out["rows"] == [{"n": 2}]
    assert "'N. Sembilan'" in model.results[0]
    assert "Not counted" not in out["text"]


def test_a_kept_partial_filter_is_served_with_what_it_leaves_out(db: Path) -> None:
    out = _ask(db, Model([SHORT, SHORT], 1))
    assert out["abstained"] is False, out["text"]
    assert out["rows"] == [{"n": 1}]
    assert "Not counted" in out["text"]
    assert "'N. Sembilan'" in out["text"]


def test_function_wrapped_filter_is_seen_too(db: Path) -> None:
    sql = "select count(*) from clinics where lower(trim(region)) in ('n. sembilan')"
    found = left_out(sql, db, grantable=GRANTS, dialect="duckdb")
    assert [f.left_out for f in found] == [("Negeri Sembilan",)]


def test_exclusion_says_what_is_still_counted(db: Path) -> None:
    sql = "select count(*) from clinics where region <> 'Negeri Sembilan'"
    found = left_out(sql, db, grantable=GRANTS, dialect="duckdb")
    assert found[0].excluded is True
    assert "still counts 'N. Sembilan'" in found[0].hint()


def test_a_personal_column_is_never_named(tmp_path: Path) -> None:
    path = tmp_path / "p.duckdb"
    con = duckdb.connect(str(path))
    con.execute("create table staff (full_name varchar)")
    con.execute("insert into staff values ('Siti Aminah'), ('S. Aminah')")
    con.close()
    sql = "select count(*) from staff where full_name = 'Siti Aminah'"
    assert left_out(sql, path, grantable={"staff"}, dialect="duckdb") == []


def test_or_over_both_writings_is_one_choice(db: Path) -> None:
    sql = "select 1 from clinics where region = 'N. Sembilan' or region = 'Negeri Sembilan'"
    assert left_out(sql, db, grantable=GRANTS, dialect="duckdb") == []


def test_ungranted_table_is_not_read(db: Path) -> None:
    assert left_out(SHORT, db, grantable={"visits"}, dialect="duckdb") == []


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("Sel.", "Selangor", True),
        ("P. Pinang", "Pulau Pinang", True),
        ("KL", "Kuala Lumpur", True),
        ("Stationary", "Stationery", True),
        ("posted", "POSTED", True),
        ("Kuala Lumpur", "Kuala Terengganu", False),
        ("Plant 1", "Plant 2", False),
        ("Product A", "Product B", False),
        ("Johor", "Johor Bahru", False),
        ("Cash", "Cheque", False),
        ("Hardware", "Software", False),
        ("Paid", "Unpaid", False),
        ("Active", "Inactive", False),
        ("Available", "Unavailable", False),
        ("Credit card", "Debit card", False),
        ("", "Penang", False),
    ],
)
def test_alike(a: str, b: str, same: bool) -> None:
    assert alike(a, b) is same
    assert alike(b, a) is same


def test_short_text_column_lists_every_value_and_a_wide_one_does_not(db: Path) -> None:
    mapped = schema_map(
        db, {"clinics", "wide"}, dialect="duckdb", space_id=None, ontology_items=[]
    )
    text = mapped["prefix"]
    region = next(line for line in text.splitlines() if "region" in line and "VARCHAR" in line)
    assert "all values:" in region
    listed = region.split("all values:")[1].split(",")
    assert len(listed) == 5
    item = next(line for line in text.splitlines() if line.strip().startswith("item "))
    assert "samples:" in item
    assert item.count("item ") <= 4


def test_total_over_no_rows_is_no_data(db: Path) -> None:
    model = Model(["select sum(fee) as total from visits where year = 2024"], 400)
    out = _ask(db, model, "What were total fees in 2024?")
    assert out["abstained"] is True
    assert not out["rows"]
    assert "None" not in out["text"]


def test_a_count_of_zero_is_still_an_answer(db: Path) -> None:
    out = _ask(db, Model(["select count(*) as n from visits where year = 2024"], 0))
    assert out["rows"] == [{"n": 0}]


CASH = "select sum(amount) from pay where method = 'Cash'"
BY_NAME = "select avg(rating) from reviews r join users u on u.id = r.uid where u.name = 'marlow'"


@pytest.mark.parametrize(
    ("question", "sql", "demote"),
    [
        ("How much was paid by Cash in total?", CASH, False),
        ("how much was paid by cash?", CASH, False),
        ("How much was paid by method?", CASH, True),
        ("What are sales by state?", "select sum(x) from s where status = 'POSTED'", True),
        ("Paid by cash per branch?", CASH, True),
        ("Top 3 products paid by cash", CASH, True),
        ("How much was paid by cashier?", CASH, True),
        # "by the <noun> <value>" names one entity the SQL filters on.
        ("Average rating of reviews written by the user marlow?", BY_NAME, False),
        ("Average rating of reviews by the user?", BY_NAME, True),
        ("Sales by the region for status marlow", BY_NAME, True),
    ],
)
def test_by_value_is_not_a_breakdown(question: str, sql: str, demote: bool) -> None:
    rows = [{"total": 5.0}]
    assert _should_demote_shape_mismatch(question=question, sql=sql, rows=rows) is demote


def _conflict(sql: str) -> list[str]:
    return _should_demote_ambiguous_ranking(
        question="Top customers by value",
        grounded_tables=None,
        competing_scopes=None,
        source_labels=[],
        sql_used=sql,
        text="",
        values=[],
        rows=[{"n": "a", "t": 900.5}, {"n": "b", "t": 800.25}],
    )


def test_joined_sheets_do_not_conflict_but_stacked_ones_do() -> None:
    a, b = "bronze.shopbook_orders", "bronze.shopbook_customers"
    joined = f"select c.n, sum(o.t) t from {a} o join {b} c on c.id = o.cid group by 1"
    stacked = f"select n, t from {a} union all select n, t from {b}"
    assert _conflict(joined) == []
    assert _conflict(stacked) == [a, b]


def test_the_named_sales_pair_still_conflicts_when_joined() -> None:
    a, b = "bronze.book_Sales", "bronze.book_Wide_Fill"
    assert _conflict(f"select x.n, x.t from {a} x join {b} y on x.n = y.n")
