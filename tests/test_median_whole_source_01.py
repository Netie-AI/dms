"""MEDIAN-BIG-01: a median over one live source is the source's to work out, not ours.

A median over more rows than DMS holds was refused although the whole statement read one
database. PostgreSQL now runs it whole where the figure is the one DuckDB gives. MariaDB,
MySQL and SQL Server have no such aggregate, so there the refusal stays and says so.

The PostgreSQL cases that read rows need ``DMS_TEST_SOURCES_PG`` (``test_same_meaning_live``).
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
import sqlglot
from dms_core.people_map import InplaceSourceConfig, space_map_store
from dms_executor import inplace_query
from dms_executor import same_meaning as sm
from dms_executor.inplace_query import (
    InplaceQueryError,
    build_space_catalog,
    execute_space_sql,
    reset_inplace_cache,
)
from dms_executor.pay_totals import pay_withheld
from fixtures import same_meaning_corpus as corpus
from fixtures.mysql_fake import FakeMySQLServer
from test_same_meaning import PERSON, SERVERS, _translate, desk  # noqa: F401 - pytest fixture

MIDDLES = [
    "MEDIAN(qty)",
    "MEDIAN(amount)",
    "MEDIAN(score)",
    "quantile_cont(score, 0.9)",
    "percentile_cont(0.5) WITHIN GROUP (ORDER BY amount)",
    "percentile_cont(0.25) WITHIN GROUP (ORDER BY qty DESC)",
    "MEDIAN(amount) FILTER (WHERE status = 'Paid')",
    "ROUND(MEDIAN(qty), 1)",
]


@pytest.mark.parametrize("what", MIDDLES)
def test_postgresql_is_asked_for_the_middle(what: str) -> None:
    made = _translate("postgresql", f"SELECT {what} AS v FROM erp.tickets").sql
    assert "percentile_" in made and "WITHIN GROUP" in made


@pytest.mark.parametrize("kind", [k for k in SERVERS if k != "postgresql"])
def test_a_server_without_the_aggregate_is_not_sent_one(kind: str) -> None:
    with pytest.raises(sm.NotSame) as stopped:
        _translate(kind, "SELECT MEDIAN(qty) AS v FROM erp.tickets")
    assert stopped.value.why == "median()"


@pytest.mark.parametrize(
    "what",
    [
        "MEDIAN(status)",  # text
        "MEDIAN(opened)",  # DuckDB answers a time between two times
        "MEDIAN(DISTINCT qty)",
        "quantile_cont(amount, 0.9)",  # exact figures, away from the middle
        "quantile_cont(qty, [0.25, 0.75])",
        "quantile_cont(qty, score)",
        "percentile_disc(0.5) WITHIN GROUP (ORDER BY qty)",
        "MODE(qty)",  # a tie is broken differently
        "MEDIAN(qty) OVER ()",
    ],
)
def test_what_is_not_shown_to_mean_the_same_stays_here(what: str) -> None:
    with pytest.raises(sm.NotSame):
        sm.translate(
            sqlglot.parse_one(f"SELECT {what} AS v FROM erp.tickets", read="duckdb"),
            lambda node: (node.name, _PG_COLUMNS),
            SERVERS["postgresql"],
        )


_PG_COLUMNS = [
    {"name": "qty", "type": "integer"},
    {"name": "score", "type": "double precision"},
    {"name": "amount", "type": "numeric", "scale": 2},
    {"name": "status", "type": "text"},
    {"name": "opened", "type": "timestamp without time zone"},
]


def test_the_refusal_says_the_database_cannot_and_how_many_rows(
    desk: tuple[FakeMySQLServer, dict[str, Any]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(inplace_query, "FETCH_CAP", 3)
    _server, catalog = desk
    with pytest.raises(InplaceQueryError) as stopped:
        execute_space_sql("SELECT MEDIAN(id) AS m FROM desk_db.tickets", catalog)
    assert stopped.value.code == "too_many_rows"
    for words in (
        "median() cannot be worked out on this kind of database",
        "more than 3 rows of desk_db.tickets would have to be read",
    ):
        assert words in stopped.value.detail


# ---------------------------------------------------------------- at a real PostgreSQL
@pytest.fixture(scope="module")
def pg() -> Iterator[corpus.Bench]:
    admin = corpus.admin_of("postgresql")
    if admin is None:
        pytest.skip(f"{corpus.ENV['postgresql']} is not set")
    with corpus.bench("postgresql", admin) as made:
        yield made


@pytest.mark.parametrize(
    "what",
    [*MIDDLES, "MEDIAN(amount * 3)", "MEDIAN(amount) + 1", "MEDIAN(flag::INTEGER)"],
)
@pytest.mark.parametrize("tail", ["", " WHERE id % 2 = 0", " WHERE id < 0"])
def test_more_rows_than_are_held_give_one_figure(
    pg: corpus.Bench, monkeypatch: pytest.MonkeyPatch, what: str, tail: str
) -> None:
    sql = f"SELECT {what} AS v FROM erp.tickets{tail}"
    want = [tuple(r) for r in pg.duck.execute(sql).fetchall()]
    monkeypatch.setattr(inplace_query, "FETCH_CAP", 3)
    res = execute_space_sql(sql, pg.catalog)
    got = [tuple(r.values()) for r in res.rows]
    assert len(got) == 1 and res.computed_here == ""
    assert [q.row_count for q in res.pushed_queries] == [1]
    if want[0][0] is None:
        assert got == [(None,)]
    else:
        assert float(got[0][0]) == pytest.approx(float(want[0][0]), rel=1e-12)


def test_a_median_of_exact_figures_is_cut_the_way_duckdb_cuts_it(pg: corpus.Bench) -> None:
    """Small groups of both signs: every half cent, and figures too long for a double."""
    rnd = random.Random(11)
    figures: list[Decimal] = []
    for _ in range(600):
        top = rnd.choice((5, 500, 10**15))
        figures.append(Decimal(rnd.randint(-top, top)).scaleb(-2))
    rows = ", ".join(f"({i % 190}, {v})" for i, v in enumerate(figures))
    pg.duck.execute("CREATE TEMP TABLE halves (g INTEGER, v DECIMAL(38,2))")
    pg.duck.execute(f"INSERT INTO halves VALUES {rows}")
    want = pg.duck.execute("SELECT g, MEDIAN(v) FROM halves GROUP BY g ORDER BY g").fetchall()
    con = corpus.connect("postgresql", pg.admin, pg.database)
    try:
        con.execute("CREATE TABLE halves (g integer, v numeric(38,2))")
        con.execute(f"INSERT INTO halves VALUES {rows}")
        made = sm.translate(
            sqlglot.parse_one(
                "SELECT g, MEDIAN(v) AS m FROM halves GROUP BY g ORDER BY g", read="duckdb"
            ),
            lambda _node: (
                "halves",
                [{"name": "g", "type": "integer"}, {"name": "v", "type": "numeric", "scale": 2}],
            ),
            SERVERS["postgresql"],
        )
        assert con.execute(made.sql).fetchall() == want
    finally:
        con.close()


def test_one_part_that_cannot_move_keeps_the_statement_here(
    pg: corpus.Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inplace_query, "FETCH_CAP", 3)
    with pytest.raises(InplaceQueryError) as stopped:
        execute_space_sql("SELECT MEDIAN(qty) AS m, MODE(qty) AS o FROM erp.tickets", pg.catalog)
    assert stopped.value.code == "too_many_rows"
    assert "more than 3 rows of erp.tickets would have to be read" in stopped.value.detail


def test_a_table_that_is_not_granted_is_not_read(
    desk: tuple[FakeMySQLServer, dict[str, Any]],  # noqa: F811
) -> None:
    server, catalog = desk
    server.statements.clear()
    with pytest.raises(InplaceQueryError) as stopped:
        execute_space_sql("SELECT MEDIAN(amount) AS m FROM desk_db.salaries", catalog)
    assert stopped.value.code == "ungranted"
    assert server.data_statements() == []


def test_two_sources_are_still_read_and_still_capped(
    desk: tuple[FakeMySQLServer, dict[str, Any]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = FakeMySQLServer(database="shop", tables={"orders": ("id INTEGER", [(7,), (9,)])})
    store = space_map_store()
    store.register_inplace_source(
        InplaceSourceConfig(
            source_id="src_shop",
            space_id="sp_same_meaning",
            alias="shop_db",
            name="Shop",
            kind="mariadb",
            host="shop.test.internal",
            port=3306,
            database="shop",
            opener=other.open_connection,
        ),
        owner_person_id=PERSON,
        query_person_ids=[PERSON],
        location="HQ",
        exposed_tables=["shop_db.orders"],
    )
    reset_inplace_cache()
    # The join rule refuses a UNION over two sources. Only the running is tested here.
    monkeypatch.setattr(inplace_query, "_check_cross_source_joins", lambda *_a, **_k: None)
    catalog = build_space_catalog(
        space_id="sp_same_meaning", warehouse=None, lake_grantable=set(), caller_person_id=PERSON
    )
    sql = (
        "SELECT MEDIAN(id) AS m FROM (SELECT id FROM desk_db.tickets "
        "UNION ALL SELECT id FROM shop_db.orders) AS q"
    )
    assert execute_space_sql(sql, catalog).rows == [{"m": 4.0}]
    monkeypatch.setattr(inplace_query, "FETCH_CAP", 3)
    with pytest.raises(InplaceQueryError) as stopped:
        execute_space_sql(sql, catalog)
    assert stopped.value.code.startswith("too_many")


def test_a_median_of_pay_is_withheld_wherever_it_ran() -> None:
    """The pay rule reads the statement, not the place it ran. A median is not a total."""
    held = pay_withheld(
        "SELECT MEDIAN(gross_pay) AS m FROM hr.payroll",
        {"hr.payroll": ["emp_no", "gross_pay"]},
        ["m"],
        None,
        dialect="duckdb",
    )
    assert held == {"m": None}
