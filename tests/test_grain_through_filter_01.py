"""GRAIN-FILTER-CTE-01: a key stays unique through a step that only filters and selects.

The other half: a step that can hand one row out twice, or that computes the key, proves
nothing, and the total is refused. The adversary cases ask ``join_fanout_reason`` itself, so
no later check can stand in for it.
"""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import verified_queries as vq
from dms_executor.plain_path import join_fanout_reason, reset_cache

COLUMNS = {
    "invoices": ("invoice_id", "customer_id", "status", "code"),
    "payments": ("payment_id", "invoice_id", "amount"),
    "lines": ("invoice_id", "line_no"),
}
KEYS = {"invoices": {"invoice_id"}, "payments": {"payment_id"}, "lines": {"invoice_id", "line_no"}}
CATALOG = {
    table: {"name": table, "columns": [{"name": c, "pk": c in KEYS[table]} for c in columns]}
    for table, columns in COLUMNS.items()
}


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "g.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        "create table invoices(invoice_id int primary key, customer_id int, status varchar, "
        "code varchar)"
    )
    con.execute("insert into invoices values (1,7,'open','1'),(2,7,'paid','01'),(3,8,'open','3')")
    con.execute("create table payments(payment_id int primary key, invoice_id int, amount int)")
    con.execute("insert into payments values (1,1,10),(2,1,20),(3,2,5),(4,3,100)")
    con.execute("create table lines(invoice_id int, line_no int, primary key(invoice_id, line_no))")
    con.execute("insert into lines values (1,1),(1,2),(2,1)")
    con.close()
    monkeypatch.setattr(vq, "_grantable", lambda _s, _w: set(CATALOG))
    reset_cache()
    return path


def _total(on: str) -> str:
    return f"SELECT SUM(p.amount) AS total FROM payments p JOIN {on}"


def _reason(lake: Path, sql: str) -> str | None:
    return join_fanout_reason(sql, lake, "duckdb", tables=CATALOG)


OPEN = "SELECT invoice_id, customer_id FROM invoices WHERE status = 'open'"
ON_ID = "o ON o.invoice_id = p.invoice_id"

SERVED = {
    "filter_cte": (f"WITH o AS ({OPEN}) {_total(ON_ID)}", 130),
    "renamed_key": (
        "WITH o AS (SELECT invoice_id AS id FROM invoices WHERE status = 'open') "
        f"{_total('o ON o.id = p.invoice_id')}",
        130,
    ),
    "distinct_key": (f"WITH o AS (SELECT DISTINCT invoice_id FROM invoices) {_total(ON_ID)}", 135),
    "two_levels": (
        f"WITH a AS ({OPEN}), o AS (SELECT * FROM a WHERE customer_id = 7) {_total(ON_ID)}",
        30,
    ),
    "derived_table": (_total(f"({OPEN}) {ON_ID}"), 130),
    "derived_in_from": (
        f"SELECT SUM(p.amount) AS total FROM ({OPEN}) o JOIN payments p "
        "ON o.invoice_id = p.invoice_id",
        130,
    ),
    "many_side_in_a_cte": (
        "WITH x AS (SELECT invoice_id, amount FROM payments WHERE amount > 5) "
        "SELECT SUM(x.amount) AS total FROM x JOIN invoices i ON i.invoice_id = x.invoice_id",
        130,
    ),
    "grouped_by_the_key_and_more": (
        "WITH o AS (SELECT invoice_id, status FROM invoices GROUP BY invoice_id, status) "
        f"{_total(ON_ID)}",
        135,
    ),
}


@pytest.mark.parametrize(("sql", "total"), SERVED.values(), ids=SERVED)
def test_a_total_through_a_filter_is_served(lake: Path, sql: str, total: int) -> None:
    assert _reason(lake, sql) is None
    rows = vq.run_gated_sql(sql=sql, space_id="sp", path=lake, dialect="duckdb", model_checks=True)[
        "rows"
    ]
    assert rows == [{"total": total}]


def _cte(body: str) -> str:
    return f"WITH o AS ({body}) {_total(ON_ID)}"


REFUSED = {
    "joins_a_many_side": _cte(
        "SELECT i.invoice_id FROM invoices i JOIN lines l ON l.invoice_id = i.invoice_id"
    ),
    "union_all": _cte("SELECT invoice_id FROM invoices UNION ALL SELECT invoice_id FROM invoices"),
    "non_key_column": (
        "WITH o AS (SELECT customer_id FROM invoices) "
        f"{_total('o ON o.customer_id = p.invoice_id')}"
    ),
    "grouped_by_more_than_the_column": (
        "WITH o AS (SELECT customer_id FROM invoices GROUP BY customer_id, status) "
        f"{_total('o ON o.customer_id = p.invoice_id')}"
    ),
    "computed": _cte("SELECT invoice_id // 10 AS invoice_id FROM invoices"),
    "function": (
        "WITH o AS (SELECT LOWER(code) AS code FROM invoices) "
        f"{_total('o ON o.code = p.invoice_id')}"
    ),
    "cast": _cte("SELECT CAST(code AS INT) AS invoice_id FROM invoices"),
    "try_cast_derived": _total(
        f"(SELECT TRY_CAST(code AS INT) AS invoice_id FROM invoices) {ON_ID}"
    ),
    "cast_of_the_key": _cte("SELECT CAST(invoice_id / 10 AS INT) AS invoice_id FROM invoices"),
    "inner_level_fans_out": (
        "WITH a AS (SELECT i.invoice_id FROM invoices i JOIN lines l "
        "ON l.invoice_id = i.invoice_id), "
        f"o AS (SELECT invoice_id FROM a) {_total(ON_ID)}"
    ),
    "name_hides_a_table": (
        "WITH invoices AS (SELECT invoice_id FROM lines) "
        f"{_total('invoices o ON o.invoice_id = p.invoice_id')}"
    ),
    "cross_join": _cte("SELECT i.invoice_id FROM invoices i CROSS JOIN lines l"),
    "lateral": _cte(
        "SELECT i.invoice_id FROM invoices i, LATERAL (SELECT l.line_no FROM lines l "
        "WHERE l.invoice_id = i.invoice_id) x"
    ),
    "unnest_in_from": _cte("SELECT i.invoice_id FROM invoices i, UNNEST([1, 2]) u(n)"),
    "unnest_in_the_list": _cte("SELECT invoice_id, UNNEST([1, 2]) AS n FROM invoices"),
    "unnest_beside_distinct": _cte("SELECT DISTINCT invoice_id, UNNEST([1, 2]) AS n FROM invoices"),
    "grouping_sets": _cte(
        "SELECT invoice_id FROM invoices GROUP BY GROUPING SETS ((invoice_id), (invoice_id))"
    ),
    "key_and_grouping_sets": _cte(
        "SELECT invoice_id FROM invoices GROUP BY invoice_id, GROUPING SETS ((status), (code))"
    ),
    "part_of_a_composite_key": _cte("SELECT invoice_id FROM lines WHERE line_no > 0"),
}


@pytest.mark.parametrize("sql", REFUSED.values(), ids=REFUSED)
def test_a_step_that_proves_no_key_is_refused(lake: Path, sql: str) -> None:
    reason = _reason(lake, sql)
    assert reason is not None and reason.startswith("fanout_refused:"), reason


FILTERED = "SELECT {cols} FROM parent WHERE flag <= {cut}"
SHAPES = (
    "WITH o AS ({f_id}) {head} o ON o.id = c.pid",
    "WITH o AS ({f_as}) {head} o ON o.k = c.pid",
    "WITH o AS (SELECT DISTINCT id FROM parent WHERE flag <= {cut}) {head} o ON o.id = c.pid",
    "WITH a AS ({f_id}), o AS (SELECT id FROM a) {head} o ON o.id = c.pid",
    "{head} ({f_as}) o ON o.k = c.pid",
)


def test_served_shapes_add_up_like_the_in_form(tmp_path: Path) -> None:
    rng = random.Random(20261225)
    path = tmp_path / "p.duckdb"
    catalog: dict[str, Any] = {
        "parent": {"name": "parent", "columns": [{"name": "id", "pk": True}, {"name": "flag"}]},
        "child": {"name": "child", "columns": [{"name": "pid"}, {"name": "amount"}]},
    }
    head = "SELECT SUM(c.amount) FROM child c JOIN"
    con = duckdb.connect(str(path))
    con.execute("create table parent(id int primary key, flag int)")
    con.execute("create table child(pid int, amount int)")
    cases: list[tuple[str, Any]] = []
    for case in range(300):
        if case % len(SHAPES) == 0:
            con.execute("delete from child")
            con.execute("drop table parent")
            con.execute("create table parent(id int primary key, flag int)")
            for key in rng.sample(range(12), rng.randint(0, 8)):
                con.execute("insert into parent values (?, ?)", [key, rng.randint(0, 3)])
            for _ in range(rng.randint(0, 15)):
                pid = rng.choice([None, *range(12)])
                con.execute("insert into child values (?, ?)", [pid, rng.randint(-5, 50)])
        cut = rng.randint(0, 3)
        sql = SHAPES[case % len(SHAPES)].format(
            f_id=FILTERED.format(cols="id", cut=cut),
            f_as=FILTERED.format(cols="id AS k", cut=cut),
            head=head,
            cut=cut,
        )
        truth = con.execute(
            "SELECT SUM(amount) FROM child WHERE pid IN "
            f"(SELECT id FROM parent WHERE flag <= {cut})"
        ).fetchone()
        assert truth is not None
        assert con.execute(sql).fetchone() == truth, sql
        cases.append((sql, truth))
    con.close()
    assert len(cases) == 300
    for sql in {sql for sql, _ in cases}:
        assert join_fanout_reason(sql, path, "duckdb", tables=catalog) is None, sql
