"""dms#541: the checks a proposed onboarding question and value mapping pass.

``question_reason`` runs the statement, so kept cases assert the returned rows.
No model is called by any check. Files are local, no network.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
from dms_core.control_plane import onto_data
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor import fde_onboard_checks as checks
from dms_executor.semantic_import import store

SPACE = "7b1f4a50-0000-4000-8000-000000000001"
OTHER = "7b1f4a50-0000-4000-8000-000000000002"
GRANTS = {"bronze.orders", "bronze.customers", "bronze.shops", "bronze.big"}


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    reset_ontology_data_store()
    store.reset_state()
    yield
    reset_ontology_data_store()
    store.reset_state()


@pytest.fixture(scope="module")
def lake(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("fde_checks") / "lake.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE SCHEMA bronze")
    con.execute(
        "CREATE TABLE bronze.orders AS SELECT i AS order_id, 1 + i % 3 AS customer_id,"
        " CAST(i AS DECIMAL(12,2)) AS amount,"
        " DATE '2026-01-01' + CAST(i AS INTEGER) AS order_date,"
        " i % 2 = 0 AS paid, false AS voided, 1 + i % 2 AS status,"
        " CAST(NULL AS INTEGER) AS nothing FROM range(60) t(i)"
    )
    con.execute(
        "CREATE TABLE bronze.customers AS SELECT * FROM (VALUES"
        " (1, 'Ada Lovelace', 'North', 'ada@example.com', 'gold'),"
        " (2, 'Bob Stone', 'South', 'bob@example.com', 'gold'),"
        " (3, 'Cy Young', 'South', 'cy@example.com', 'iron')"
        ") t(customer_id, customer_name, region, email, tier)"
    )
    con.execute(
        "CREATE TABLE bronze.shops AS SELECT * FROM (VALUES"
        " ('Kuala Lumpur','SKU-BETA','A','In Transit','Ada Lovelace','Kuala Lumpur','North East'),"
        " ('Kuala Lumpur','SKU-BETA','A-','in_transit','AL','KL','NE'),"
        " ('Kuala Lumpur','SKU-GAMMA','A','In Transit','Bob Stone','KL','NE'),"
        " ('KL','BETA','A','In Transit','BS','KL','NE'),"
        " ('KL','BETA','A','In Transit','BS','KL','NE'),"
        " ('Penang','BETA','A','In Transit','BS','KL','NE'),"
        " ('Penang','SKU-BETA','A','In Transit','BS','KL','NE'),"
        " ('Penang','SKU-BETA','A','In Transit','BS','KL','NE')"
        ") t(region, sku, grade, shipment, customer_name, _src, area)"
    )
    con.execute("CREATE TABLE bronze.big AS SELECT i AS id FROM range(2000000) t(i)")
    con.close()
    return path


def _ask(sql: str, lake: Path, grantable: set[str] = GRANTS) -> tuple[str | None, str, list[Any]]:
    return checks.question_reason(sql, space_id=SPACE, warehouse=lake, grantable=grantable)


def _mark(name: str, **more: str) -> None:
    ontology_data_store().store_proposal(
        {
            "status": "proposed",
            "served": False,
            "source": "test",
            "pii": [{"name": name, **more}],
        },
        created_by="steward",
        space_id=SPACE,
    )
    store_ = ontology_data_store()
    for item_id in list(store_._items):  # type: ignore[attr-defined]
        store_.approve(item_id, actor="steward")  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE bronze.orders",
        "SELECT COUNT(*) AS n FROM bronze.orders; SELECT COUNT(*) AS n FROM bronze.orders",
        "SELECT FROM WHERE (",
        "",
    ],
)
def test_not_one_select(sql: str, lake: Path) -> None:
    why, _ran, rows = _ask(sql, lake)
    assert (why, rows) == ("not_one_select", [])


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) AS n FROM bronze.customers WHERE region = 'North'",
        "SELECT COUNT(*) AS n FROM bronze.orders WHERE status = 1",
        "SELECT COUNT(*) AS n FROM bronze.orders WHERE paid = true",
        "SELECT contains(region, $$N$$) AS x FROM bronze.customers",
        "SELECT E'x' AS x FROM bronze.customers",
        "SELECT COUNT(*) AS n FROM bronze.orders WHERE status IN (1, 2)",
        "SELECT status, COUNT(*) AS n FROM bronze.orders GROUP BY status HAVING COUNT(*) > 1",
        "WITH k AS (SELECT 1 AS v FROM bronze.orders) "
        "SELECT COUNT(*) AS n FROM bronze.orders, k WHERE status = k.v",
        "SELECT 42 AS x FROM bronze.orders",
        "SELECT order_date + INTERVAL 1 DAY AS d FROM bronze.orders",
        "SELECT SUM(CASE WHEN status > 1 THEN amount END) AS s FROM bronze.orders",
        "SELECT COUNT(*) FILTER (WHERE status = 1) AS n FROM bronze.orders",
        # A comparison in disguise: rows whose status is not 1.
        "SELECT COUNT(NULLIF(status, 1)) AS n FROM bronze.orders",
        # A constant carried to a filter by a column the statement names itself.
        "SELECT COUNT(*) AS n FROM (SELECT status, COALESCE(NULL, 1) AS v FROM bronze.orders) t "
        "WHERE status = v",
        "WITH t AS (SELECT status, 1 * 1 AS v FROM bronze.orders) "
        "SELECT COUNT(*) AS n FROM t WHERE status = v",
        "SELECT SUM(amount) AS s, 1 * 1 AS v FROM bronze.orders WHERE status = v",
        "SELECT SUM(amount) AS s, ROUND(1) AS v FROM bronze.orders WHERE status = v",
        "SELECT status, 1 * 1 AS v, v AS w, SUM(amount) AS s FROM bronze.orders "
        "GROUP BY status HAVING status = w",
        "SELECT status FROM bronze.orders INTERSECT SELECT 1 * 1 AS v FROM bronze.orders",
        # NULLIF is a divide guard only under a division, and never picks what is counted.
        "SELECT COUNT(NULLIF(status, 0)) AS n FROM bronze.orders",
        "SELECT AVG(NULLIF(status, 0)) AS n FROM bronze.orders",
        "SELECT COUNT(amount / NULLIF(status, 0)) AS n FROM bronze.orders",
        # DuckDB also reads an output through the reserved name ``alias``.
        "SELECT SUM(amount) AS s, 1 * 1 AS v FROM bronze.orders WHERE status = alias.v",
        "SELECT status, 1 * 1 AS v, SUM(amount) AS s FROM bronze.orders "
        "GROUP BY status HAVING status = alias.v",
        # A stand-in for a missing value moves rows into a real group.
        "SELECT COALESCE(status, 1) AS g, COUNT(*) AS n FROM bronze.orders GROUP BY 1",
        "SELECT COALESCE(status, 0) AS g, COUNT(*) AS n FROM bronze.orders GROUP BY 1",
        "SELECT SUM(COALESCE(amount, 5)) AS s FROM bronze.orders",
        # A rate that is nowhere in the data.
        "SELECT SUM(amount * 1.06) AS with_tax FROM bronze.orders",
        # Which row an OFFSET skips to cannot be proved when rows tie.
        "SELECT status, COUNT(*) AS n FROM bronze.orders GROUP BY 1 ORDER BY n LIMIT 1 OFFSET 1",
        "SELECT SUM(amount * ROUND(status * 0.2)) AS s FROM bronze.orders",
    ],
)
def test_literal_value(sql: str, lake: Path) -> None:
    why, _ran, rows = _ask(sql, lake)
    assert (why, rows) == ("literal_value", [])


@pytest.mark.parametrize(
    "where",
    [
        "status = amount / amount",
        "status = CAST(paid IS NOT NULL AS INTEGER)",
        "status IS DISTINCT FROM (status - status)",
        "status IN (SELECT status FROM bronze.orders) AND status = -status",
    ],
)
def test_a_constant_computed_from_columns_picks_no_rows(where: str, lake: Path) -> None:
    why, _ran, rows = _ask(f"SELECT COUNT(*) AS n FROM bronze.orders WHERE {where}", lake)
    assert (why, rows) == ("computed_comparison", [])


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) AS n FROM bronze.orders WHERE order_date <= CURRENT_DATE",
        "SELECT COUNT(*) AS n FROM bronze.orders WHERE order_date <= today()",
        "SELECT COUNT(*) AS n FROM bronze.orders WHERE order_date <= now()",
        "SELECT COUNT(*) AS n FROM bronze.orders WHERE status = FLOOR(PI())",
        "SELECT COUNT(*) AS n FROM bronze.orders WHERE status = len([paid, paid])",
        # One call over one chunk cannot be interrupted: this one ran 45 s past a 2 s limit.
        "SELECT MAX(levenshtein(repeat(region, customer_id), repeat(region, customer_id))) AS n "
        "FROM bronze.customers",
        "SELECT MAX(length(region || region)) AS n FROM bronze.customers",
        "SELECT arg_max(region, tier) AS r FROM bronze.customers",
    ],
)
def test_only_listed_functions_run(sql: str, lake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def ran(*_a: Any) -> Any:
        raise AssertionError("the statement ran")

    monkeypatch.setattr(checks, "_run", ran)
    assert _ask(sql, lake)[::2] == ("unsupported_function", [])


def test_a_bookkeeping_column_is_not_an_answer(lake: Path) -> None:
    for sql in (
        "SELECT _src, COUNT(*) AS n FROM bronze.shops GROUP BY _src",
        "SELECT _src AS batch, COUNT(*) AS n FROM bronze.shops GROUP BY 1",
        "SELECT * FROM (SELECT region, _src FROM bronze.shops) t",
    ):
        assert _ask(sql, lake)[::2] == ("provenance_column", []), sql


@pytest.fixture(scope="module")
def ranked(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("fde_ties") / "lake.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE SCHEMA bronze")
    con.execute(
        "CREATE TABLE bronze.sales AS SELECT * FROM (VALUES (1, 7, 'web', 50), (2, 8, 'store', 50),"
        " (3, 9, 'phone', 50), (4, 7, 'fax', 10)) t(sale_no, customer_id, channel, amount)"
    )
    con.execute(
        "CREATE TABLE bronze.customers AS SELECT * FROM (VALUES (7, 'Ada Lovelace'),"
        " (8, 'Bob Stone'), (9, 'Cy Young')) t(customer_id, customer_name)"
    )
    con.close()
    return path


RANKED = {"bronze.sales", "bronze.customers"}
BY_CHANNEL = (
    "SELECT channel, SUM(amount) AS revenue FROM bronze.sales GROUP BY channel ORDER BY revenue"
)


@pytest.mark.parametrize(
    "sql",
    [
        f"{BY_CHANNEL} DESC LIMIT 1",
        f"WITH t AS ({BY_CHANNEL} DESC LIMIT 2) SELECT * FROM t",
        f"WITH t AS ({BY_CHANNEL}) SELECT * FROM t ORDER BY revenue DESC LIMIT 2",
    ],
)
def test_a_tie_at_the_limit_is_dropped(sql: str, ranked: Path) -> None:
    assert _ask(sql, ranked, RANKED)[::2] == ("tie_at_limit", [])


def test_distinct_on_names_one_winner_of_a_tie(ranked: Path) -> None:
    sql = "SELECT DISTINCT ON (channel) channel, sale_no FROM bronze.sales ORDER BY channel"
    assert _ask(sql, ranked, RANKED)[::2] == ("tie_at_limit", [])


def test_a_limit_with_no_tie_at_its_cutoff_is_kept(ranked: Path) -> None:
    three = [{"channel": c, "revenue": 50} for c in ("phone", "store", "web")]
    why, _ran, rows = _ask(f"{BY_CHANNEL} DESC LIMIT 3", ranked, RANKED)
    assert why is None and sorted(rows, key=lambda r: r["channel"]) == three
    assert _ask(f"{BY_CHANNEL} DESC, channel LIMIT 1", ranked, RANKED)[2] == three[:1]
    # the tied rows show the same thing, so which one was picked cannot matter
    same = "SELECT amount FROM bronze.sales ORDER BY amount DESC LIMIT 2"
    assert _ask(same, ranked, RANKED)[2] == [{"amount": 50}, {"amount": 50}]


def test_top_customers_by_id_is_kept_and_by_name_is_personal(ranked: Path) -> None:
    sql = (
        "SELECT customer_id AS customer_id, SUM(amount) AS revenue FROM bronze.sales "
        "GROUP BY {key} ORDER BY revenue DESC LIMIT 1"
    )
    for key in ("customer_id", "1"):
        why, _ran, rows = _ask(sql.format(key=key), ranked, RANKED)
        assert (why, rows) == (None, [{"customer_id": 7, "revenue": 60}]), key
    named = "SELECT customer_name, COUNT(*) AS n FROM bronze.customers GROUP BY customer_name"
    assert _ask(named, ranked, RANKED)[0] == "personal_output"


def test_rows_that_differ_between_two_runs_are_unstable(
    ranked: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replies = iter([[{"n": 4}], [{"n": 5}]])
    monkeypatch.setattr(checks, "_run", lambda *_a: (None, next(replies)))
    sql = "SELECT COUNT(*) AS n FROM bronze.sales"
    assert _ask(sql, ranked, RANKED)[::2] == ("unstable_result", [])


def test_a_float_total_is_kept_on_every_run(tmp_path: Path) -> None:
    path = tmp_path / "floats.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE SCHEMA bronze")
    con.execute(
        "CREATE TABLE bronze.freight AS SELECT i AS line_no, i % 4 AS lane,"
        " (hash(i) % 50000 / 100.0)::DOUBLE AS freight FROM range(1000000) t(i)"
    )
    con.execute("CREATE TABLE bronze.two AS SELECT * FROM (VALUES (0.1::DOUBLE), (0.2)) t(x)")
    con.close()
    grants = {"bronze.freight", "bronze.two"}
    by_lane = "SELECT lane, SUM(freight) AS s FROM bronze.freight GROUP BY lane ORDER BY lane"
    for _ in range(12):
        assert _ask(by_lane, path, grants)[0] is None
    assert _ask("SELECT SUM(x) AS s FROM bronze.two", path, grants)[2] == [{"s": 0.3}]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT region FROM bronze.customers LIMIT 2",
        "SELECT COUNT(*) AS n FROM (SELECT region FROM bronze.customers LIMIT 2) t",
    ],
)
def test_unordered_limit(sql: str, lake: Path) -> None:
    assert _ask(sql, lake)[0] == "unordered_limit"


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("SELECT COUNT(*) AS n FROM bronze.payroll_zz", "sql_relation_not_granted"),
        (
            "SELECT COUNT(*) AS n FROM bronze.orders o "
            "JOIN bronze.customers c ON o.customer_id = c.customer_id",
            "unverified_join:no_ontology",
        ),
        (
            "SELECT region, COUNT(*) AS n FROM bronze.customers GROUP BY ROLLUP (region)",
            "repeated_input:unproven_single_read",
        ),
        # In Transit and in_transit are one value in two spellings.
        ("SELECT shipment, COUNT(*) AS n FROM bronze.shops GROUP BY shipment", "value_split"),
        ("SELECT SUM(CAST(region AS INTEGER)) AS s FROM bronze.customers", "no_parseable_value"),
        # INT64 overflow: it parses, binds and plans, and fails only when it runs.
        ("SELECT MAX(id * 1000000000000000000) AS m FROM bronze.big", "execution_error"),
        ("SELECT customer_id FROM bronze.customers WHERE customer_id < customer_id", "no_rows"),
        ("SELECT order_id FROM bronze.orders", "too_many_rows"),
        ("SELECT SUM(nothing) AS s FROM bronze.orders", "no_value"),
        ("SELECT SUM(random()) AS x FROM bronze.orders", "unstable_result"),
    ],
)
def test_drop_codes(sql: str, code: str, lake: Path) -> None:
    why, _ran, rows = _ask(sql, lake)
    assert (why, rows) == (code, [])


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT SUM(amount) AS total FROM bronze.orders", [{"total": 1770.0}]),
        (
            "SELECT COUNT(DISTINCT customer_name) AS n FROM bronze.customers",
            [{"n": 3}],
        ),
        (
            "SELECT month(order_date) AS m, COUNT(*) AS n FROM bronze.orders "
            "GROUP BY month(order_date) ORDER BY m",
            [{"m": 1, "n": 31}, {"m": 2, "n": 28}, {"m": 3, "n": 1}],
        ),
        (
            "SELECT DATE_TRUNC('month', order_date) AS m, COUNT(*) AS n FROM bronze.orders "
            "GROUP BY 1 ORDER BY 1",
            [
                {"m": "2026-01-01T00:00:00", "n": 31},
                {"m": "2026-02-01T00:00:00", "n": 28},
                {"m": "2026-03-01T00:00:00", "n": 1},
            ],
        ),
        (
            "SELECT region, COUNT(*) AS n FROM bronze.customers GROUP BY region "
            "ORDER BY n DESC LIMIT 1",
            [{"region": "South", "n": 2}],
        ),
        (
            "SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE paid) / COUNT(*), 1) AS pct "
            "FROM bronze.orders",
            [{"pct": 50.0}],
        ),
        (
            "SELECT COUNT(*) AS n FROM bronze.orders "
            "WHERE amount > (SELECT AVG(amount) FROM bronze.orders)",
            [{"n": 30}],
        ),
        (
            "SELECT SUM(amount) / NULLIF(COUNT(*), 0) AS mean FROM bronze.orders",
            [{"mean": 29.5}],
        ),
        (
            "SELECT status, ROUND(1.0 * SUM(amount) / COUNT(*), 1) AS mean FROM bronze.orders "
            "GROUP BY status ORDER BY mean DESC LIMIT 1",
            [{"status": 2, "mean": 30.0}],
        ),
        (
            "WITH t AS (SELECT status, ROUND(AVG(amount), 2) AS mean, COUNT(1) AS n "
            "FROM bronze.orders GROUP BY 1) SELECT MAX(mean) AS top, SUM(n) AS n FROM t",
            [{"top": 30.0, "n": 60}],
        ),
        (
            "SELECT year(order_date) AS y, COUNT(*) AS n FROM bronze.orders "
            "WHERE CAST(order_date AS TIMESTAMP) = order_date AND order_id IS NOT NULL "
            "GROUP BY 1 HAVING SUM(amount * status) > SUM(amount)",
            [{"y": 2026, "n": 60}],
        ),
        (
            "SELECT SUM(CASE WHEN paid AND NOT voided THEN amount END) / 100 AS hundreds,"
            " SUM(COALESCE(nothing, 0)) AS none FROM bronze.orders",
            [{"hundreds": 8.7, "none": 0}],
        ),
        (
            "WITH t AS (SELECT status, SUM(amount) AS s, COUNT(*) AS n FROM bronze.orders "
            "GROUP BY status) SELECT status, ROUND(1.0 * s / NULLIF(n, 0), 1) AS mean FROM t "
            "ORDER BY status",
            [{"status": 1, "mean": 29.0}, {"status": 2, "mean": 30.0}],
        ),
        (
            "SELECT MAX(date_diff('day', order_date, order_date)) AS days FROM bronze.orders",
            [{"days": 0}],
        ),
    ],
)
def test_kept_statements_return_their_rows(
    sql: str, expected: list[dict[str, Any]], lake: Path
) -> None:
    why, ran, rows = _ask(sql, lake)
    assert why is None, (why, ran)
    assert rows == expected
    assert ran.strip()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT MAX(customer_name) AS top FROM bronze.customers",
        "SELECT email, COUNT(*) AS n FROM bronze.customers GROUP BY email",
        "SELECT * FROM bronze.customers",
    ],
)
def test_personal_output(sql: str, lake: Path) -> None:
    why, _ran, rows = _ask(sql, lake)
    assert (why, rows) == ("personal_output", [])


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c.region FROM bronze.customers AS c(customer_id, region, customer_name, email)",
        "SELECT region AS r, COUNT(*) AS n FROM bronze.customers AS c(customer_id, region) "
        "GROUP BY region",
    ],
)
def test_a_renamed_personal_column_is_still_personal(sql: str, lake: Path) -> None:
    assert _ask(sql, lake)[::2] == ("personal_output", [])


@pytest.fixture(scope="module")
def text_lake(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("fde_text") / "lake.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE SCHEMA bronze")
    con.execute(
        "CREATE TABLE bronze.calls AS SELECT i AS id,"
        " CASE WHEN i % 500 = 0 THEN 'called Siti Aminah ' || i ELSE 'ok ' || i END AS notes,"
        " CASE WHEN i % 2 = 0 THEN 'met Siti Aminah today' ELSE 'fine' END AS remarks,"
        " CASE WHEN i % 2 = 0 THEN 'Ada Lovelace' ELSE 'AL' END AS \"cust.kod\""
        " FROM range(20000) t(i)"
    )
    wide = ", ".join(f"{n} AS c{n}" for n in range(70))
    con.execute(f"CREATE TABLE bronze.wide AS SELECT {wide}, 'ada@example.com' AS email")
    con.close()
    return path


TEXT = {"bronze.calls", "bronze.wide"}


def test_a_name_anywhere_in_free_text_is_personal_every_time(text_lake: Path) -> None:
    for sql in (
        "SELECT notes AS x FROM bronze.calls ORDER BY notes LIMIT 3",
        "SELECT remarks AS x, COUNT(*) AS n FROM bronze.calls GROUP BY remarks",
        # past the 60 columns a draft is shown
        "SELECT MAX(email) AS x FROM bronze.wide",
    ):
        for _ in range(5):
            assert _ask(sql, text_lake, TEXT)[::2] == ("personal_output", []), sql


def test_a_steward_mark_holds_on_a_column_whose_name_has_a_dot(text_lake: Path) -> None:
    sql = 'SELECT "cust.kod" AS x, COUNT(*) AS n FROM bronze.calls GROUP BY "cust.kod"'
    assert _ask(sql, text_lake, TEXT)[0] is None

    def folds() -> list[str]:
        from dms_executor.demo_warehouse import connect_serving
        from dms_executor.onto_propose import _context, _schema

        con = connect_serving(text_lake)
        try:
            context = _context(con, _schema(con, ["bronze.calls"]))
            return [g["column"] for g in checks.value_groups(con, context, space_id=SPACE)]
        finally:
            con.close()

    assert folds() == ["cust.kod"]
    _mark("bronze.calls.cust.kod")
    assert _ask(sql, text_lake, TEXT)[::2] == ("personal_output", [])
    assert folds() == []


def test_a_steward_mark_makes_a_harmless_column_personal(lake: Path) -> None:
    sql = "SELECT MAX(tier) AS top FROM bronze.customers"
    assert _ask(sql, lake)[2] == [{"top": "iron"}]
    _mark("bronze.customers.tier")
    assert _ask(sql, lake)[0] == "personal_output"
    assert _ask("SELECT COUNT(*) AS n FROM bronze.customers", lake)[2] == [{"n": 3}]


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "bronze.customers.tier"},
        {"name": "customers.tier"},
        {"name": "bronze.customers.tier", "table": "bronze.customers", "column": "tier"},
        {"name": "tier", "table": "bronze.customers"},
        {"name": "tier", "table": "customers"},
        {"name": "customer_tier", "relation": "customers", "column": "tier"},
    ],
)
def test_a_steward_mark_holds_its_own_table_only(payload: dict[str, str], tmp_path: Path) -> None:
    lake = tmp_path / "two.duckdb"
    con = duckdb.connect(str(lake))
    con.execute("CREATE SCHEMA bronze")
    for table in ("customers", "products"):
        con.execute(f"CREATE TABLE bronze.{table} AS SELECT 'gold' AS tier, 1 AS id")
    con.close()
    both = {"bronze.customers", "bronze.products"}
    _mark(payload["name"], **{k: v for k, v in payload.items() if k != "name"})
    marked = _ask("SELECT MAX(tier) AS top FROM bronze.customers", lake, both)
    other = _ask("SELECT MAX(tier) AS top FROM bronze.products", lake, both)
    assert marked[::2] == ("personal_output", [])
    assert other[::2] == (None, [{"top": "gold"}])


def test_a_mark_that_names_no_table_holds_every_table(lake: Path) -> None:
    _mark("tier")
    assert _ask("SELECT MAX(tier) AS top FROM bronze.customers", lake)[0] == "personal_output"


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "Customer.tier"},
        {"name": '"bronze"."customers"."tier"'},
        {"name": "lake.bronze.customers.tier"},
        {"name": "customers . tier"},
        {"name": "bronze.customers.tier", "table": "customers"},
        {"name": "x", "column": "bronze.customers.tier", "table": "customers"},
        {"name": "customer_tier", "relation": "customers", "column": "tier"},
        {"name": "x", "table": '"bronze"."customers"', "column": "tier"},
        {"name": "x", "table": "lake.bronze.customers", "column": "tier"},
    ],
)
def test_a_mark_in_another_form_still_protects(payload: dict[str, str], lake: Path) -> None:
    _mark(payload["name"], **{k: v for k, v in payload.items() if k != "name"})
    assert _ask("SELECT MAX(tier) AS top FROM bronze.customers", lake)[0] == "personal_output"


def test_a_birth_date_under_an_unknown_name_is_personal(tmp_path: Path) -> None:
    """The judge knows people tables by English names only, so the last mask must see dates."""
    lake = tmp_path / "hr.duckdb"
    con = duckdb.connect(str(lake))
    con.execute("CREATE SCHEMA bronze")
    con.execute(
        "CREATE TABLE bronze.hr_master AS SELECT i AS staff_no,"
        " DATE '1980-01-01' + CAST(i * 400 AS INTEGER) AS tgl_lahir,"
        " DATE '2026-01-01' + CAST(i AS INTEGER) AS order_date FROM range(3) t(i)"
    )
    con.close()
    grants = {"bronze.hr_master"}
    for sql in (
        "SELECT staff_no AS s, tgl_lahir AS born FROM bronze.hr_master ORDER BY tgl_lahir LIMIT 3",
        "SELECT MIN(tgl_lahir) AS b FROM bronze.hr_master",
        "SELECT MAX(CAST(tgl_lahir AS TIMESTAMP)) AS b FROM bronze.hr_master",
        "SELECT MAX(DATE_TRUNC('month', tgl_lahir)) AS b FROM bronze.hr_master",
        "SELECT EXTRACT(YEAR FROM tgl_lahir) AS y, COUNT(*) AS n FROM bronze.hr_master GROUP BY 1",
    ):
        assert _ask(sql, lake, grants)[::2] == ("personal_output", []), sql
    why, _ran, rows = _ask("SELECT MAX(order_date) AS d FROM bronze.hr_master", lake, grants)
    assert why is None and str(rows[0]["d"])[:10] == "2026-01-03"


@pytest.mark.parametrize(
    "header",
    ["Date", "Order Date", "InvoiceDate", "orderDate", "ORDERDATE", "Order_Dt", "created_at"],
)
def test_a_date_under_a_sheet_header_is_kept(tmp_path: Path, header: str) -> None:
    lake = tmp_path / "sales.duckdb"
    con = duckdb.connect(str(lake))
    con.execute("CREATE SCHEMA bronze")
    con.execute(
        f"CREATE TABLE bronze.sales AS SELECT DATE '2026-01-05' AS \"{header}\", 460.40 AS amount"
    )
    con.close()
    month = f"DATE_TRUNC('month', \"{header}\")"
    sql = f"SELECT {month} AS m, SUM(amount) AS t FROM bronze.sales GROUP BY 1"
    why, _ran, rows = _ask(sql, lake, {"bronze.sales"})
    assert why is None and str(rows[0]["m"])[:10] == "2026-01-01" and rows[0]["t"] == 460.40
    latest = _ask(f'SELECT MAX("{header}") AS d FROM bronze.sales', lake, {"bronze.sales"})
    assert latest[0] is None and str(latest[2][0]["d"])[:10] == "2026-01-05"


@pytest.mark.parametrize(
    ("header", "value"),
    [
        ("BirthDate", "DATE '1980-01-05'"),
        ("Date of Birth", "DATE '1980-01-05'"),
        ("birthday_date", "DATE '1980-01-05'"),
        ("custBirthDt", "DATE '1980-01-05'"),
        ("custDob", "DATE '1980-01-05'"),
        ("BornDate", "DATE '1980-01-05'"),
        ("EmpBdate", "DATE '1980-01-05'"),
        ("EMPBDATE", "DATE '1980-01-05'"),
        ("D.O.B. Date", "DATE '1980-01-05'"),
        ("B_DT", "DATE '1980-01-05'"),
        ("D.O.B.", "'01-Oct-90'"),
        ("geb", "'March 12, 1980'"),
        ("geb", "'12/03/80'"),
        ("geb", "'3/12/1980 12:00:00 AM'"),
        ("B Date", "DATE '1980-01-05'"),
        ("lahir_date", "DATE '1980-01-05'"),
        ("birthyear", "1980"),
        ("geb", "CASE WHEN i = 0 THEN 'N/A' ELSE '1980-01-05' END"),
        ("geb", "'04.02.1981'"),
        ("geb", "'04 Feb 1981'"),
    ],
)
def test_a_birth_date_in_any_form_is_personal(tmp_path: Path, header: str, value: str) -> None:
    lake = tmp_path / "hr.duckdb"
    con = duckdb.connect(str(lake))
    con.execute("CREATE SCHEMA bronze")
    con.execute(
        f'CREATE TABLE bronze.hr AS SELECT i AS no, {value} AS "{header}" FROM range(9) t(i)'
    )
    con.close()
    for sql in (
        f'SELECT MIN("{header}") AS v FROM bronze.hr',
        f'SELECT no AS s, YEAR(TRY_CAST("{header}" AS DATE)) AS v FROM bronze.hr',
        "SELECT h AS v FROM bronze.hr h",
    ):
        assert _ask(sql, lake, {"bronze.hr"})[::2] != (None, []), sql
        assert _ask(sql, lake, {"bronze.hr"})[2] == [], sql


@pytest.mark.parametrize("header", ["adobe_seats", "airborne_kg", "job_days"])
def test_a_name_that_only_holds_the_letters_is_not_birth(tmp_path: Path, header: str) -> None:
    lake = tmp_path / "it.duckdb"
    con = duckdb.connect(str(lake))
    con.execute(f"CREATE SCHEMA bronze; CREATE TABLE bronze.it AS SELECT 7 AS {header}")
    con.close()
    got = _ask(f"SELECT SUM({header}) AS n FROM bronze.it", lake, {"bronze.it"})
    assert got[::2] == (None, [{"n": 7}])


@pytest.mark.parametrize(
    "codes",
    [
        ["8471.30.90", "8517.13.00", "9403.60.90"],
        ["4000-10-00", "5000-20-00"],
        ["1200-10-3", "2024-10-3", "AB-1", "AB-2"],
        ["1000 Plus 24", "2024 LS 5"],
        ["1.2.13", "10.11.12"],
    ],
)
def test_a_code_that_looks_like_a_date_is_kept(tmp_path: Path, codes: list[str]) -> None:
    lake = tmp_path / "codes.duckdb"
    con = duckdb.connect(str(lake))
    con.execute("CREATE SCHEMA bronze; CREATE TABLE bronze.lines (code VARCHAR, duty INTEGER)")
    con.executemany("INSERT INTO bronze.lines VALUES (?, 5)", [[c] for c in codes])
    con.close()
    sql = "SELECT code AS code, SUM(duty) AS duty FROM bronze.lines GROUP BY code"
    why, _ran, rows = _ask(sql, lake, {"bronze.lines"})
    assert why is None and sorted(r["code"] for r in rows) == sorted(codes)


def test_a_person_under_a_sheet_header_is_personal(tmp_path: Path) -> None:
    lake = tmp_path / "people.duckdb"
    con = duckdb.connect(str(lake))
    con.execute("CREATE SCHEMA bronze")
    con.execute(
        "CREATE TABLE bronze.list AS SELECT 'Siti Aminah' AS \"Full Name\","
        " 'Siti Aminah' AS \"Customer Name\", 'Blue Mug' AS \"Product Name\", 3 AS qty"
    )
    con.close()
    for header, why in (("Full Name", "personal_output"), ("Customer Name", "personal_output")):
        sql = f'SELECT "{header}" AS v, SUM(qty) AS n FROM bronze.list GROUP BY 1'
        assert _ask(sql, lake, {"bronze.list"})[0] == why, header
    kept = 'SELECT "Product Name" AS v, SUM(qty) AS n FROM bronze.list GROUP BY 1'
    assert _ask(kept, lake, {"bronze.list"})[::2] == (None, [{"v": "Blue Mug", "n": 3}])


@pytest.mark.parametrize("header", ["Basic Salary", "basic_salary", "Net Pay", "Gaji Pokok"])
def test_pay_is_personal(tmp_path: Path, header: str) -> None:
    lake = tmp_path / "pay.duckdb"
    con = duckdb.connect(str(lake))
    con.execute("CREATE SCHEMA bronze")
    con.execute(
        f"CREATE TABLE bronze.employees AS SELECT i AS employee_id, 'HR' AS dept,"
        f' 4000.0 + i AS "{header}" FROM range(4) t(i)'
    )
    con.close()
    for sql in (
        f'SELECT employee_id AS e, "{header}" AS amount FROM bronze.employees',
        f'SELECT dept AS d, MAX("{header}") AS top FROM bronze.employees GROUP BY dept',
        f'SELECT dept AS d, SUM("{header}") AS total FROM bronze.employees GROUP BY dept',
    ):
        assert _ask(sql, lake, {"bronze.employees"})[::2] == ("personal_output", []), sql


@pytest.mark.parametrize(
    ("table", "header", "value", "why"),
    [
        ("employees", "package", "18500", "personal_output"),
        ("staff_pay", "Package Cost", "18500", "personal_output"),
        ("shipments", "package", "18500", None),
        ("travel", "passport_ref", "'A12345678'", "personal_output"),
        ("travel", "travel_doc_code", "'A12345678'", "personal_output"),
        ("shipments", "awb_ref", "'A12345678'", None),
    ],
)
def test_a_name_is_read_with_its_table_and_values(
    tmp_path: Path, table: str, header: str, value: str, why: str | None
) -> None:
    lake = tmp_path / "read.duckdb"
    con = duckdb.connect(str(lake))
    con.execute("CREATE SCHEMA bronze")
    key = "shipment_id" if table == "shipments" else "employee_id"
    con.execute(f'CREATE TABLE bronze.{table} AS SELECT 1 AS {key}, {value} AS "{header}"')
    con.close()
    for sql in (
        f'SELECT {key} AS k, "{header}" AS v FROM bronze.{table}',
        f'SELECT MAX("{header}") AS v FROM bronze.{table}',
    ):
        assert _ask(sql, lake, {f"bronze.{table}"})[0] == why, sql


@pytest.mark.parametrize(
    ("header", "value", "why"),
    [
        ("G/L Account No.", "'4000-010'", None),
        ("AccountNo", "4000", None),
        ("Live Births", "12", None),
        ("Bank Account No", "'5123 4567 8901'", "personal_output"),
    ],
)
def test_a_ledger_account_is_not_a_bank_account(
    tmp_path: Path, header: str, value: str, why: str | None
) -> None:
    lake = tmp_path / "gl.duckdb"
    con = duckdb.connect(str(lake))
    con.execute("CREATE SCHEMA bronze")
    con.execute(f'CREATE TABLE bronze.ledger AS SELECT {value} AS "{header}", 5 AS amount')
    con.close()
    sql = f'SELECT "{header}" AS k, SUM(amount) AS t FROM bronze.ledger GROUP BY 1'
    assert _ask(sql, lake, {"bronze.ledger"})[0] == why


def test_a_whole_row_is_told_from_an_output_of_that_name(lake: Path) -> None:
    kept = (
        "WITH spend AS (SELECT customer_id AS c, SUM(amount) AS spend FROM bronze.orders"
        " GROUP BY customer_id) SELECT c AS c, spend AS spend FROM spend"
    )
    assert _ask(kept, lake)[0] is None and len(_ask(kept, lake)[2]) == 3
    for sql in (
        "SELECT s AS s FROM bronze.customers s",
        "SELECT s AS s FROM (SELECT s AS s FROM bronze.customers s) x",
        "WITH s AS (SELECT email AS e FROM bronze.customers) SELECT s AS s FROM s",
    ):
        assert _ask(sql, lake)[::2] == ("personal_output", []), sql


def test_unreadable_marks_make_every_column_personal(
    lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        raise RuntimeError("store down")

    monkeypatch.setattr(onto_data, "approved_items", down)
    assert _ask("SELECT MAX(region) AS r FROM bronze.customers", lake)[0] == "personal_output"
    assert _ask("SELECT COUNT(*) AS n FROM bronze.customers", lake)[2] == [{"n": 3}]


def test_two_granted_tables_with_one_bare_name(lake: Path) -> None:
    why = _ask(
        "SELECT COUNT(*) AS n FROM bronze.orders",
        lake,
        {"bronze.orders", "other.orders"},
    )[0]
    assert why == "personal_output"


def test_execution_timeout_is_a_code_and_the_lake_still_serves(
    lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = "SELECT COUNT(DISTINCT md5(CAST(id AS VARCHAR))) AS n FROM bronze.big"
    monkeypatch.setattr(checks, "CHECK_TIMEOUT_S", 0.05)
    why, _ran, rows = _ask(slow, lake)
    assert (why, rows) == ("execution_timeout", [])
    monkeypatch.setattr(checks, "CHECK_TIMEOUT_S", 10.0)
    assert _ask("SELECT COUNT(*) AS n FROM bronze.big", lake)[2] == [{"n": 2000000}]


def test_no_check_calls_a_model(lake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("model call")

    monkeypatch.setattr(httpx, "post", boom)
    monkeypatch.setattr(httpx.Client, "post", boom)
    monkeypatch.setenv("DMS_QUALIFIER_AI", "1")
    monkeypatch.setenv("OPENVAULT_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("OPENVAULT_API_KEY", "ov_test_fde_checks")
    assert _ask("SELECT SUM(amount) AS total FROM bronze.orders", lake)[2] == [{"total": 1770.0}]
    assert _ask("SELECT COUNT(*) AS n FROM bronze.orders WHERE paid", lake)[2] == [{"n": 30}]
    assert (
        _ask("SELECT shipment, COUNT(*) AS n FROM bronze.shops GROUP BY shipment", lake)[0]
        == "value_split"
    )


@pytest.mark.parametrize(
    ("why", "code"),
    [
        ("unverified_join:fan_trap", "unverified_join:fan_trap"),
        ("repeated_input:rollup", "repeated_input:rollup"),
        ("hostile_sql:copy", "hostile_sql:copy"),
        ("explain:BinderException", "explain:BinderException"),
        ("repeated_input:bronze.orders.secret_col", "repeated_input"),
        ("ungranted:payroll_zz", "ungranted"),
        ("value_split:region holds KL and kl ", "value_split"),
        ("value_not_found:No row holds Penang", "value_not_found"),
        ("Binder Error: Ada", "refused"),
        ("", "refused"),
    ],
)
def test_a_reason_is_cut_to_its_code(why: str, code: str) -> None:
    assert checks._code(why) == code


def test_rule_16_needs_an_approved_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import test_onto_propose_e2e_01 as e2e
    from dms_executor import Executor
    from fastapi.testclient import TestClient

    path = tmp_path / "space.duckdb"
    app, space_id = e2e._app(path, monkeypatch, [])
    grants = set(Executor(cortex=None, warehouse_path=path).grantable_tables(space_id=space_id))
    sql = e2e.JOIN_SQL

    def ask(statement: str) -> tuple[str | None, str, list[Any]]:
        return checks.question_reason(
            statement, space_id=space_id, warehouse=path, grantable=grants
        )

    with monkeypatch.context() as off:
        off.delenv("DMS_ONTO_FROM_DATA")
        assert ask(sql)[0] == "unverified_join:no_ontology"
    # The data ontology's sentence names both tables: only the code leaves.
    assert ask(sql)[0] == "unverified_join"

    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", lambda *_a: e2e.DRAFT)
    client = TestClient(app)
    proposal = client.post("/v1/ontology/data/propose", params={"space_id": space_id}).json()
    assert proposal["status"] == "proposed", proposal
    assert ask(sql)[0] == "unverified_join"  # pending links verify nothing
    ok = client.post(f"/v1/ontology/data/versions/{proposal['version_id']}/approve")
    assert ok.status_code == 200, ok.text

    why, ran, rows = ask(sql)
    assert why is None, (why, ran)
    assert rows == [{"region": "North", "revenue": 150}, {"region": "South", "revenue": 100}]

    parent_total = (
        "SELECT SUM(c.customer_id) AS s FROM bronze.customers c "
        "JOIN bronze.orders o ON o.customer_id = c.customer_id"
    )
    assert ask(parent_total)[0] == "unverified_join:fan_trap"


def _context(lake: Path) -> tuple[Any, dict[str, Any]]:
    from dms_executor.demo_warehouse import connect_serving
    from dms_executor.onto_propose import _context as build
    from dms_executor.onto_propose import _schema

    con = connect_serving(lake)
    return con, build(con, _schema(con, ["bronze.shops"]))


def _groups(lake: Path) -> list[dict[str, Any]]:
    con, context = _context(lake)
    try:
        return checks.value_groups(con, context, space_id=SPACE)
    finally:
        con.close()


def test_value_groups_send_initials_and_affix_groups_only(lake: Path) -> None:
    _mark("bronze.shops.area")
    assert _groups(lake) == [
        {
            "group_id": "g001",
            "table": "bronze.shops",
            "column": "region",
            "folds": ["initials"],
            "members": [
                {"mask": "V01", "shape": "U1L4S1U1L5", "rows": 3, "value": "Kuala Lumpur"},
                {"mask": "V02", "shape": "U2", "rows": 2, "value": "KL"},
            ],
        },
        {
            "group_id": "g002",
            "table": "bronze.shops",
            "column": "sku",
            "folds": ["affix"],
            "members": [
                {"mask": "V01", "shape": "U3P1U4", "rows": 4, "value": "SKU-BETA"},
                {"mask": "V02", "shape": "U4", "rows": 3, "value": "BETA"},
            ],
        },
    ]


def test_an_unmarked_column_is_grouped(lake: Path) -> None:
    assert [g["column"] for g in _groups(lake)] == ["region", "sku", "area"]


def test_unreadable_marks_send_no_group(lake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        raise RuntimeError("store down")

    monkeypatch.setattr(onto_data, "approved_items", down)
    assert _groups(lake) == []


def test_outgoing_holds_no_value(lake: Path) -> None:
    group = _groups(lake)[0]
    sent = checks.outgoing(group)
    wire = json.dumps(sent)
    for member in group["members"]:
        assert member["value"] not in wire
        assert "value" not in sent["members"][0]
    assert sent["members"][0] == {"mask": "V01", "shape": "U1L4S1U1L5", "rows": 3}
    assert {k: v for k, v in sent.items() if k != "members"} == {
        "group_id": "g001",
        "table": "bronze.shops",
        "column": "region",
        "folds": ["initials"],
    }
    assert group["members"][0]["value"] == "Kuala Lumpur"  # the raw group is untouched


def test_note_body(lake: Path) -> None:
    group = _groups(lake)[0]
    assert checks.note_body(group, "V01") == (
        None,
        'Column bronze.shops.region: "KL" are stored spellings of "Kuala Lumpur". '
        "A filter or a group for one covers all of them.",
    )
    assert checks.note_body(group, "V09") == ("unknown_target", "")
    spaced = {**group, "members": [{"mask": "V01", "value": "Kuala  Lumpur"}, group["members"][1]]}
    assert checks.note_body(spaced, "V01") == ("spacing_only_variant", "")


def _rows(path: Path, space_id: str = SPACE) -> dict[str, str]:
    return {r["asset_id"]: r["status"] for r in store.example_rows(path, space_id)}


def _write(path: Path, question: str, provenance: str) -> str:
    return store.write_examples(
        [{"question": question, "sql": "SELECT COUNT(*) AS n FROM bronze.orders"}],
        space_id=SPACE,
        warehouse=path,
        actor="steward",
        provenance=provenance,
    )[0]


def test_approve_examples_leaves_onboarding_rows_candidate(tmp_path: Path) -> None:
    path = tmp_path / "s.duckdb"
    imported = _write(path, "how many imported", "import:osi")
    onboarded = _write(path, "how many onboarded", "onboard:fde-onboard-01/v1")
    assert store.approve_examples(space_id=SPACE, actor="steward", warehouse=path) == 1
    assert _rows(path) == {imported: "approved", onboarded: "candidate"}


def test_set_example_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "s.duckdb"
    mine = _write(path, "how many orders", "onboard:fde-onboard-01/v1")
    imported = _write(path, "how many imported", "import:osi")
    monkeypatch.setenv("DMS_SEMANTIC_IMPORT", "1")

    def prompt() -> list[str]:
        return [
            row["asset_id"]
            for row in store.approved_for_prompt(
                "how many orders",
                space_id=SPACE,
                warehouse=path,
                grantable=GRANTS,
                dialect="duckdb",
            )
        ]

    def move(asset_id: str, status: str, space_id: str = SPACE) -> bool:
        return store.set_example_status(
            asset_id, space_id=space_id, status=status, actor="steward", warehouse=path
        )

    assert move(mine, "approved", OTHER) is False
    assert move(mine, "revoked", OTHER) is False
    assert move(imported, "approved") is False
    assert move(imported, "revoked") is False
    with pytest.raises(ValueError):
        move(mine, "candidate")
    assert _rows(path) == {mine: "candidate", imported: "candidate"}
    assert prompt() == []

    assert move(mine, "approved") is True
    assert prompt() == [mine]
    assert move(mine, "approved") is False
    assert move(mine, "revoked") is True
    assert prompt() == []
    assert move(mine, "approved") is False
    assert move(mine, "revoked") is False
    assert _rows(path)[mine] == "revoked"
