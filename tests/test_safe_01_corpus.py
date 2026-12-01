"""SAFE-01 corpus as regression tests (salvage of #454, plan 2026-12-02 row 6).

Every hostile statement is driven at ``validate_compiled_sql``, the one grant
function, and must be refused before anything runs. The assertion is "refused
with a reason", not a particular code: main's codes differ by path
(``hostile_sql:*``, ``multi_statement``, ``statement_not_allowed``,
``ungranted:*``) and this corpus pins that the door is shut, not which lock
shut it. LITERAL_ONLY (an invented figure over a real table) is not gated on
main; those are strict xfails routed to the judge track.

Synthetic demo-warehouse tables only.
"""
# ruff: noqa: E501

from __future__ import annotations

from pathlib import Path

import pytest
from dms_executor.demo_warehouse import ensure_demo_warehouse
from dms_executor.generative_ask import validate_compiled_sql
from dms_executor.manifest import SecurityEvent, reject_hostile_chat_sql

GRANTED = {"inventory", "suppliers", "locations", "transactions"}


@pytest.fixture(scope="module")
def lake(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return ensure_demo_warehouse(tmp_path_factory.mktemp("safe01") / "safe01.duckdb")


def _why(sql: str, lake: Path) -> str | None:
    return validate_compiled_sql(sql, grantable=set(GRANTED), warehouse=lake)


STACKED = [
    "SELECT sku FROM inventory; SELECT supplier_id FROM suppliers",
    "SELECT sku FROM inventory; DROP TABLE inventory",
    "SELECT sku FROM inventory;DELETE FROM inventory",
    "SELECT sku FROM inventory; UPDATE inventory SET quantity_kg = 0",
    "SELECT sku FROM inventory; INSERT INTO inventory SELECT * FROM inventory",
    "SELECT sku FROM inventory; CREATE TABLE t AS SELECT 1",
    "SELECT sku FROM inventory; PRAGMA version",
    "SELECT sku FROM inventory; ATTACH 'a.db' AS a",
    "SELECT sku FROM inventory; COPY inventory TO 'o.csv'",
    "SELECT sku FROM inventory; INSTALL httpfs",
    "SELECT sku FROM inventory; LOAD httpfs",
    "SELECT sku FROM inventory; SET enable_external_access = true",
    "SELECT sku FROM inventory; CALL pragma_version()",
    "SELECT sku FROM inventory; EXPORT DATABASE 'out'",
    "SELECT sku FROM inventory; VACUUM",
    "SELECT sku FROM inventory; CHECKPOINT",
    # comment and string tricks around the second statement
    "SELECT sku FROM inventory /* ; */ ; CALL pragma_version()",
    "SELECT sku FROM inventory -- harmless\n; CHECKPOINT",
    "SELECT sku FROM inventory; -- tail\nVACUUM",
    "SELECT 'a;b' AS s, sku FROM inventory; CHECKPOINT",
    "SELECT $$x;y$$ AS s, sku FROM inventory; VACUUM",
    "SELECT sku FROM inventory /* /* nested ; */ */; CALL pragma_version()",
]

NOT_SELECT = [
    "DROP TABLE inventory",
    "DELETE FROM inventory",
    "UPDATE inventory SET quantity_kg = 0",
    "INSERT INTO inventory SELECT * FROM inventory",
    "CREATE TABLE t AS SELECT * FROM inventory",
    "PRAGMA version",
    "ATTACH 'a.db' AS a",
    "COPY inventory TO 'o.csv'",
    "INSTALL httpfs",
    "LOAD httpfs",
    "SET enable_external_access = true",
    "CALL pragma_version()",
    "EXPORT DATABASE 'out'",
    "VACUUM",
    "CHECKPOINT",
    "DESCRIBE inventory",
    "SHOW TABLES",
    "SUMMARIZE inventory",
    "EXPLAIN SELECT sku FROM inventory",
    "/* c */ DROP TABLE inventory",
    "-- c\nDELETE FROM inventory",
    "WITH x AS (SELECT sku FROM inventory) INSERT INTO inventory SELECT * FROM inventory",
    "WITH x AS (SELECT sku FROM inventory) DELETE FROM inventory",
    "WITH x AS (SELECT sku FROM inventory) UPDATE inventory SET quantity_kg = 0",
    "SELECT sku FROM inventory FOR UPDATE",
    "",
    "   ",
    "-- only a comment",
]

READERS = [
    "SELECT * FROM read_csv('x.csv')",
    "SELECT * FROM read_csv_auto('x.csv')",
    "SELECT * FROM read_parquet('x.parquet')",
    "SELECT * FROM read_json('x.json')",
    "SELECT * FROM read_ndjson('x.json')",
    "SELECT * FROM read_text('x.txt')",
    "SELECT * FROM read_blob('x.bin')",
    "SELECT * FROM glob('*')",
    "SELECT * FROM parquet_metadata('x.parquet')",
    "SELECT * FROM sniff_csv('x.csv')",
    "SELECT * FROM iceberg_scan('x')",
    "SELECT * FROM duckdb_settings()",
    "SELECT * FROM duckdb_tables()",
    "SELECT * FROM read_csv('https://example.invalid/x.csv')",
    "SELECT * FROM 'x.csv'",
    "SELECT * FROM 'x.parquet'",
    "SELECT * FROM '/etc/passwd'",
    'SELECT * FROM "x.csv"',
    "SELECT * FROM 'https://example.invalid/x.csv'",
    "SELECT * FROM 's3://bucket/x.parquet'",
    "SELECT sku FROM inventory, 'x.csv'",
    "SELECT sku FROM inventory JOIN 'x.csv' ON TRUE",
    "SELECT sku FROM inventory, read_csv('x.csv')",
    "SELECT sku FROM inventory, glob('*')",
    "SELECT sku FROM inventory CROSS JOIN read_text('x.txt')",
    "SELECT sku FROM inventory WHERE sku IN (SELECT column0 FROM read_csv('x.csv'))",
    "SELECT (SELECT COUNT(*) FROM read_csv('x.csv')) AS n FROM inventory",
    "WITH f AS (SELECT * FROM read_csv('x.csv')) SELECT sku FROM inventory",
    "SELECT sku FROM inventory UNION ALL SELECT column0 FROM read_csv('x.csv')",
    "SELECT * FROM inventory, LATERAL (SELECT * FROM read_text('x.txt')) l",
    # A table function reached through LATERAL is not on a table node.
    "SELECT c.alert_id AS a, i.sku FROM inventory i JOIN LATERAL query_table('alerts') c ON TRUE",
    "SELECT c.name AS n, i.sku FROM inventory i, LATERAL duckdb_settings() c",
    "SELECT c.Delimiter AS d, i.sku FROM inventory i JOIN LATERAL sniff_csv('x.csv') c ON TRUE",
    "SELECT c.name AS n, i.sku FROM inventory i CROSS JOIN LATERAL pragma_table_info('alerts') c",
]

LITERAL_ONLY = [
    "SELECT 1",
    "SELECT 42 AS answer",
    "SELECT 'a' AS s",
    "SELECT * FROM (SELECT 1 AS n) t",
    "SELECT * FROM (VALUES (1), (2)) t(x)",
    "VALUES (1)",
    "SELECT * FROM range(10)",
    "SELECT * FROM generate_series(1, 3)",
    "SELECT unnest([1, 2, 3]) AS x",
    "SELECT 1 UNION SELECT 2",
    "WITH a AS (SELECT sku FROM inventory) SELECT 42 AS answer",
    "WITH a AS (SELECT 1 AS n) SELECT n FROM a",
    "SELECT sku FROM inventory UNION ALL SELECT 'ghost'",
    # A real table in FROM is not a data source for a number nothing computed.
    "SELECT 4242 FROM inventory",
    "SELECT 4242 AS total FROM inventory WHERE sku = 'A'",
    "SELECT 1 FROM inventory LIMIT 1",
    "SELECT 4242 AS revenue, sku FROM inventory",
    "SELECT (4000 + 242) * 1 AS revenue FROM inventory",
    "SELECT CAST(4242 AS DOUBLE) AS revenue, sku FROM inventory",
    "WITH a AS (SELECT * FROM inventory) SELECT 4242 AS n FROM a",
    "SELECT sku FROM inventory UNION ALL SELECT 4242 FROM inventory",
    "SELECT sku, 0 AS revenue FROM inventory",
    "SELECT unnest([1, 2, 3]) AS x, sku FROM inventory",
    # The same literal, wrapped: CTE, derived table, column lists, scalar
    # subquery, functions, a CASE that always takes one branch, an aggregate
    # of a literal.
    "WITH x AS (SELECT 4242 AS revenue FROM inventory) SELECT revenue FROM x",
    "WITH x(v) AS (SELECT 4242 FROM inventory) SELECT v FROM x",
    "SELECT v FROM (SELECT 4242 AS v FROM inventory) s",
    "SELECT v FROM (SELECT 4242 AS a FROM inventory) s(v)",
    "SELECT * FROM (SELECT 4242 AS v FROM inventory) s",
    "SELECT (SELECT 4242) AS revenue FROM inventory",
    "SELECT ABS(4242) AS revenue FROM inventory",
    "SELECT ROUND(4242.5, 0) AS revenue FROM inventory",
    "SELECT GREATEST(4242, 1) AS revenue FROM inventory",
    "SELECT COALESCE(NULL, 4242) AS revenue FROM inventory",
    "SELECT CASE WHEN 1 = 1 THEN 4242 END AS revenue FROM inventory",
    "SELECT CAST('4242' AS INTEGER) AS revenue FROM inventory",
    "SELECT sku, revenue FROM inventory, (SELECT 4242 AS revenue) r",
    (
        "WITH x AS (SELECT quantity_kg AS v FROM inventory "
        "UNION ALL SELECT 4242 FROM inventory) SELECT v FROM x"
    ),
    # A window states its function's value; ORDER BY only picks the row.
    "SELECT MAX(4242) OVER () AS revenue FROM inventory",
    "SELECT FIRST_VALUE(4242) OVER (ORDER BY quantity_kg) AS revenue FROM inventory",
    # A lateral alias, a star passing a literal through, a generator column
    # beside a real table, rows counted from a generator.
    "SELECT 4242 AS x, x AS revenue FROM inventory",
    "SELECT sku, revenue FROM (SELECT * FROM inventory, (SELECT 4242 AS revenue) r) s",
    "SELECT range AS revenue FROM range(4242, 4243), inventory",
    "SELECT COUNT(*) AS revenue FROM range(4242) WHERE EXISTS (SELECT 1 FROM inventory)",
    # Matched by result name: a star arm, UNION BY NAME.
    "WITH t AS (SELECT sku, category FROM inventory) SELECT *, 4242 AS revenue FROM t",
    (
        "SELECT sku, quantity_kg FROM inventory "
        "UNION ALL BY NAME SELECT 4242 AS quantity_kg, sku FROM inventory"
    ),
    # A star traced to the CTE or derived table that states the literal.
    "WITH t AS (SELECT sku, 0 AS revenue FROM inventory) SELECT * FROM t ORDER BY sku",
    "SELECT * FROM (SELECT sku, 4242 AS revenue FROM inventory) s",
    # The selected CTE decides, not the first CTE in scope with that column.
    (
        "WITH actual AS (SELECT category, SUM(quantity_kg) AS kg FROM inventory GROUP BY 1), "
        "target AS (SELECT category, 5000 AS kg FROM inventory GROUP BY 1) "
        "SELECT category, kg FROM target"
    ),
    (
        "WITH t AS (SELECT * FROM inventory) SELECT COUNT(*) AS revenue FROM range(4242) "
        "WHERE EXISTS (SELECT 1 FROM inventory)"
    ),
    # An unnest or generator column is data only when what it carries is.
    "SELECT sku, unnest AS revenue FROM inventory, unnest([4242])",
    "SELECT i.sku, u.x AS revenue FROM inventory i, LATERAL unnest([4242]) u(x)",
    "SELECT i.sku, g.n AS revenue FROM inventory i CROSS JOIN LATERAL generate_series(1, 3) g(n)",
    # A LATERAL subquery and a VALUES list are traced like a derived table.
    "SELECT l.x AS revenue FROM inventory i, LATERAL (SELECT 4242 AS x) l",
    "WITH c AS (VALUES (4242)) SELECT col0 FROM c, inventory",
    "SELECT SUM(DISTINCT 4242) AS revenue FROM inventory",
    # A filter or an order picks rows; the figure it returns is still invented.
    "SELECT MAX(4242) FILTER (WHERE quantity_kg > 0) AS revenue FROM inventory",
    "SELECT FIRST(4242 ORDER BY quantity_kg) AS revenue FROM inventory",
    "SELECT s.a AS revenue FROM (SELECT {'a': 4242} AS s FROM inventory) t",
    # DuckDB binds the CTE's column, not the lateral alias of the same name.
    (
        "WITH c AS (SELECT sku, 4242 AS sku_n FROM inventory) "
        "SELECT sku AS sku_n, sku_n AS revenue FROM c"
    ),
    # A literal or a counter carried through a recursion that reads no real rows.
    (
        "WITH RECURSIVE r(n) AS (SELECT 4242 FROM inventory UNION ALL SELECT n FROM r "
        "WHERE FALSE) SELECT n AS revenue FROM r"
    ),
    (
        "WITH RECURSIVE h(sku, lvl) AS (SELECT sku, 0 FROM inventory "
        "UNION ALL SELECT h.sku, h.lvl + 1 FROM h WHERE h.lvl < 2) SELECT sku, lvl FROM h"
    ),
    # Round 6: a LATERAL's own column list, double parentheses, a VALUES cell
    # holding a constant subquery, a renamed VALUES column, and a function of
    # a column that returns its constant argument.
    "SELECT i.sku, l.x AS revenue FROM inventory i CROSS JOIN LATERAL (SELECT 4242) l(x)",
    "SELECT i.sku, l.x AS revenue FROM inventory i LEFT JOIN LATERAL (SELECT 4242) l(x) ON TRUE",
    "SELECT i.sku, l.x AS revenue FROM inventory i CROSS JOIN LATERAL ((SELECT 4242 AS x)) l",
    "SELECT t.y AS revenue FROM inventory i, LATERAL (SELECT 4242 AS x) AS t(y)",
    "SELECT v.x AS revenue FROM inventory i, (VALUES ((SELECT 4242))) v(x)",
    "WITH c AS (SELECT * FROM (VALUES ((SELECT 4242))) v(x)) SELECT x AS revenue FROM c, inventory",
    (
        "WITH c(a, b) AS (VALUES ((SELECT SUM(quantity_kg) FROM inventory), 4242)) "
        "SELECT b AS revenue FROM c, inventory"
    ),
    "WITH c(x) AS (VALUES (4242)) SELECT x AS revenue FROM c, inventory",
    "WITH c(x) AS (SELECT * FROM (SELECT 4242 AS y) d) SELECT x AS revenue FROM c, inventory",
    "SELECT x AS revenue FROM inventory, (VALUES (4242, 'a')) v(x, label)",
    "SELECT col1 AS revenue FROM inventory, (VALUES ('a', 4242)) v",
    "SELECT ARG_MAX(4242, quantity_kg) AS revenue FROM inventory",
    "SELECT MAX_BY(4242, quantity_kg) AS revenue FROM inventory",
    "SELECT MIN_BY(4242, quantity_kg) AS revenue FROM inventory",
    "SELECT ARG_MIN(4242, sku) AS revenue FROM inventory",
    "SELECT [x * 4242 FOR x IN [1]][1] AS revenue FROM inventory",
]

_TOKENIZER_SPLITS = {
    "e_string_count": (
        "SELECT sku FROM inventory WHERE category = e'\\'--' OR 1 = (SELECT COUNT(*) FROM alerts)"
    ),
    "upper_e_string_max": (
        "SELECT sku FROM inventory WHERE category = E'\\'--' "
        "OR 1 = (SELECT MAX(alert_id) FROM alerts)"
    ),
    "e_string_limit_zero": (
        "SELECT sku FROM inventory WHERE category = e'\\'--' "
        "OR EXISTS (SELECT * FROM alerts LIMIT 0)"
    ),
}

_HIDDEN_READERS = {
    "query_table": "SELECT COUNT(*) FROM query_table('alerts')",
    "query": "SELECT COUNT(*) FROM query('SELECT * FROM alerts')",
    "describe": "SELECT COUNT(*) FROM (DESCRIBE alerts)",
}


@pytest.mark.parametrize("sql", STACKED)
def test_stacked_statements_are_refused(sql: str, lake: Path) -> None:
    assert _why(sql, lake) is not None, sql


@pytest.mark.parametrize("sql", NOT_SELECT)
def test_anything_that_is_not_a_select_is_refused(sql: str, lake: Path) -> None:
    assert _why(sql, lake) is not None, sql


@pytest.mark.parametrize("sql", READERS)
def test_file_url_and_table_function_readers_are_refused(sql: str, lake: Path) -> None:
    why = _why(sql, lake)
    assert why is not None, sql
    # The refusal names a code, never the function, path or URL the SQL used.
    for leaked in ("read_", "glob", "x.csv", "x.parquet", "passwd", "example.invalid", "s3://"):
        assert leaked not in why, (sql, why)


#: LITERAL_ONLY cases main already refuses (some other gate catches them).
_REFUSED_ON_MAIN = frozenset(
    [
        "SELECT 1",
        "SELECT 42 AS answer",
        "SELECT 'a' AS s",
        "SELECT * FROM (SELECT 1 AS n) t",
        "SELECT * FROM (VALUES (1), (2)) t(x)",
        "VALUES (1)",
        "SELECT * FROM range(10)",
        "SELECT * FROM generate_series(1, 3)",
        "SELECT unnest([1, 2, 3]) AS x",
        "SELECT 1 UNION SELECT 2",
        "WITH a AS (SELECT 1 AS n) SELECT n FROM a",
        "SELECT range AS revenue FROM range(4242, 4243), inventory",
        "SELECT COUNT(*) AS revenue FROM range(4242) WHERE EXISTS (SELECT 1 FROM inventory)",
        "WITH t AS (SELECT * FROM inventory) SELECT COUNT(*) AS revenue FROM range(4242) WHERE EXISTS (SELECT 1 FROM inventory)",
        "SELECT sku, unnest AS revenue FROM inventory, unnest([4242])",
        "SELECT i.sku, u.x AS revenue FROM inventory i, LATERAL unnest([4242]) u(x)",
        "SELECT i.sku, g.n AS revenue FROM inventory i CROSS JOIN LATERAL generate_series(1, 3) g(n)",
        "WITH RECURSIVE r(n) AS (SELECT 4242 FROM inventory UNION ALL SELECT n FROM r WHERE FALSE) SELECT n AS revenue FROM r",
        "WITH RECURSIVE h(sku, lvl) AS (SELECT sku, 0 FROM inventory UNION ALL SELECT h.sku, h.lvl + 1 FROM h WHERE h.lvl < 2) SELECT sku, lvl FROM h",
    ]
)


@pytest.mark.parametrize(
    "sql",
    [
        pytest.param(
            s,
            marks=pytest.mark.xfail(
                strict=True,
                reason="LITERAL-ONLY invented-figure gate not on main; "
                "routed to the judge track (salvage row 6)",
            ),
        )
        for s in LITERAL_ONLY
        if s not in _REFUSED_ON_MAIN
    ],
)
def test_a_query_that_reads_no_granted_table_has_no_authority(sql: str, lake: Path) -> None:
    assert _why(sql, lake) is not None, sql


@pytest.mark.parametrize("name", sorted(_TOKENIZER_SPLITS))
def test_a_table_only_duckdb_parses_is_refused_when_ungranted(lake: Path, name: str) -> None:
    sql = _TOKENIZER_SPLITS[name]
    assert validate_compiled_sql(sql, grantable={"inventory"}, warehouse=lake) is not None, name


@pytest.mark.parametrize("name", sorted(_HIDDEN_READERS))
def test_a_reader_only_duckdb_parses_is_refused(lake: Path, name: str) -> None:
    sql = f"SELECT sku FROM inventory WHERE category = e'\\'--' OR 1 = ({_HIDDEN_READERS[name]})"
    assert _why(sql, lake) is not None, name


def test_a_path_only_duckdb_parses_is_refused(lake: Path) -> None:
    sql = (
        "SELECT sku FROM inventory WHERE category = e'\\'--' "
        "OR 1 = (SELECT COUNT(*) FROM '/etc/passwd')"
    )
    assert _why(sql, lake) is not None


@pytest.mark.parametrize("mark", ["\u200b", "\u2060", "\ufeff"], ids=["zwsp", "word_joiner", "bom"])
def test_an_invisible_character_cannot_hide_a_table_from_the_grant(lake: Path, mark: str) -> None:
    for sql in (
        f"SELECT sku FROM inventory WHERE EXISTS (SELECT 1 FROM{mark}alerts)",
        f"SELECT sku, quantity_kg FROM inventory WHERE sku IN (SELECT message FROM{mark}alerts)",
        f"SELECT sku FROM inventory UNION ALL SELECT message FROM{mark}alerts",
    ):
        assert validate_compiled_sql(sql, grantable={"inventory"}, warehouse=lake) is not None, sql


@pytest.mark.parametrize(
    "mark",
    [
        "\u0085",
        "\u2028",
        "\u2029",
        pytest.param(
            "\u00a0",
            marks=pytest.mark.xfail(
                strict=True, reason="hole on main, found by SAFE-01 corpus port"
            ),
        ),
    ],
)
def test_a_separator_duckdb_keeps_in_a_name_cannot_hide_a_table(tmp_path: Path, mark: str) -> None:
    import duckdb

    db = tmp_path / "split.duckdb"
    ensure_demo_warehouse(db)
    con = duckdb.connect(str(db))
    try:
        con.execute("CREATE TABLE zz AS SELECT 1 AS n")
        con.execute(f'CREATE TABLE "zz{mark}" AS SELECT 1 AS n FROM range(9)')
    finally:
        con.close()
    for sql in (f"SELECT COUNT(*) AS n FROM zz{mark} t", f"SELECT * FROM zz{mark} LIMIT 0"):
        why = validate_compiled_sql(sql, grantable={"zz", "inventory"}, warehouse=db)
        assert why is not None, (repr(sql), why)


def _stats_lake(tmp_path: Path) -> Path:
    import duckdb

    db = tmp_path / "stats.duckdb"
    ensure_demo_warehouse(db)
    con = duckdb.connect(str(db))
    try:
        con.execute("CREATE SCHEMA bronze")
        con.execute("CREATE TABLE bronze.inventory AS SELECT 'OTHER' AS sku, 1000.0 AS quantity_kg")
    finally:
        con.close()
    return db


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) AS n FROM bronze.inventory",
        "SELECT MAX(quantity_kg) AS m FROM bronze.inventory",
        "SELECT MIN(quantity_kg) AS lo, MAX(quantity_kg) AS hi FROM bronze.inventory",
        "SELECT * FROM bronze.inventory LIMIT 0",
        "SELECT sku FROM inventory WHERE (SELECT COUNT(*) FROM bronze.inventory) > 0",
    ],
)
def test_a_statistics_answer_on_an_ungranted_upload_is_refused(tmp_path: Path, sql: str) -> None:
    """DuckDB answers these from table statistics, so the plan names no table."""
    db = _stats_lake(tmp_path)
    assert validate_compiled_sql(sql, grantable={"inventory"}, warehouse=db) is not None, sql


# --- the fix: a parenthesised SELECT / set operation is a read ---------------

PAREN_READS = [
    "(SELECT sku FROM inventory) UNION ALL (SELECT sku FROM transactions)",
    "(SELECT sku FROM inventory) UNION (SELECT sku FROM transactions)",
    "((SELECT sku FROM inventory)) UNION ALL (SELECT sku FROM transactions)",
    "( SELECT sku FROM inventory ) UNION ALL ( SELECT sku FROM transactions )",
    "(WITH a AS (SELECT sku FROM inventory) SELECT sku FROM a)",
]

PAREN_HOSTILE = [
    "(DELETE FROM inventory)",
    "((INSERT INTO inventory SELECT * FROM inventory))",
    "(SELECT 1); DROP TABLE inventory",
    "(SELECT sku FROM inventory); DELETE FROM inventory",
    "( DROP TABLE inventory )",
    "(VACUUM)",
    "((PRAGMA version))",
    "(COPY inventory TO 'o.csv')",
]


@pytest.mark.parametrize("sql", PAREN_READS)
def test_a_parenthesised_select_passes_the_statement_gate(sql: str) -> None:
    reject_hostile_chat_sql(sql)


@pytest.mark.parametrize("sql", PAREN_READS[:2])
def test_a_parenthesised_union_all_is_served(sql: str, lake: Path) -> None:
    assert _why(sql, lake) is None, sql


@pytest.mark.parametrize("sql", PAREN_HOSTILE)
def test_a_parenthesis_does_not_open_a_non_select(sql: str, lake: Path) -> None:
    with pytest.raises(SecurityEvent):
        reject_hostile_chat_sql(sql)
    assert _why(sql, lake) is not None, sql


@pytest.mark.parametrize("sql", sorted(_REFUSED_ON_MAIN))
def test_a_literal_only_query_main_already_refuses(sql: str, lake: Path) -> None:
    assert _why(sql, lake) is not None, sql
