"""Measure the MySQL vs DuckDB differences listed in docs/eval/MYSQL_DIALECT_GAPS.md.

Offline: DuckDB results are run, MySQL results are the documented MySQL 8.0
behaviour (cited in the doc), and the sqlglot rows show what DMS's own transpile
step emits in each direction. Run with the repo venv:

  python eval/mysql_warehouse/dialect_probe.py

Prints one block per probe. Nothing here is imported by DMS.
"""

from __future__ import annotations

import duckdb
import sqlglot

#: (name, SQL as a MySQL author writes it, what MySQL 8.0 returns)
MYSQL_TO_DUCKDB = (
    ("backticks", "SELECT `a` FROM (SELECT 1 AS `a`) AS `t`", "1"),
    ("date_format", "SELECT DATE_FORMAT('2026-03-05', '%Y-%m')", "2026-03"),
    ("date_format_month_name", "SELECT DATE_FORMAT('2026-03-05', '%b %Y')", "Mar 2026"),
    ("date_sub_type", "SELECT DATE_SUB('2026-03-05', INTERVAL 7 DAY)", "2026-02-26 (DATE)"),
    ("date_add_month_end", "SELECT DATE_ADD('2026-01-31', INTERVAL 1 MONTH)", "2026-02-28"),
    ("integer_division", "SELECT 7 / 2", "3.5000"),
    ("div_operator", "SELECT 7 DIV 2", "3"),
    ("div_precision", "SELECT 1 / 3", "0.3333 (div_precision_increment=4)"),
    ("dayofweek", "SELECT DAYOFWEEK('2026-03-01')", "1 (Sunday=1)"),
    ("weekday", "SELECT WEEKDAY('2026-03-01')", "6 (Monday=0)"),
    ("week", "SELECT WEEK('2026-01-01')", "0 (mode 0)"),
    ("yearweek", "SELECT YEARWEEK('2026-01-01')", "202552"),
    ("limit_offset_comma", "SELECT x FROM (SELECT 1 AS x UNION ALL SELECT 2) t LIMIT 1, 1", "2"),
    ("ci_equality", "SELECT 'Shah Alam' = 'shah alam'", "1 (utf8mb4_0900_ai_ci)"),
    ("ci_trailing_space", "SELECT 'KL' = 'KL '", "0 (NO PAD collation)"),
    ("ifnull", "SELECT IFNULL(NULL, 0)", "0"),
    ("boolean_literal", "SELECT TRUE + 1", "2"),
    (
        "group_concat",
        "SELECT GROUP_CONCAT(x ORDER BY x SEPARATOR '|') FROM "
        "(SELECT 'b' AS x UNION ALL SELECT 'a') t",
        "a|b",
    ),
    ("str_to_date", "SELECT STR_TO_DATE('05/03/2026', '%d/%m/%Y')", "2026-03-05"),
    ("datediff", "SELECT DATEDIFF('2026-03-05', '2026-03-01')", "4"),
    ("timestampdiff_month", "SELECT TIMESTAMPDIFF(MONTH, '2026-01-31', '2026-02-28')", "0"),
    ("last_day", "SELECT LAST_DAY('2026-02-10')", "2026-02-28"),
    ("concat_null", "SELECT CONCAT('a', NULL)", "NULL"),
    ("round_half", "SELECT ROUND(2.5), ROUND(-2.5)", "3, -3 (exact DECIMAL)"),
)

#: (name, DuckDB SQL, what DuckDB returns): the in-place pushdown direction.
DUCKDB_TO_MYSQL = (
    ("float_division", "SELECT 7 / 2", "3.5"),
    ("integer_division_op", "SELECT 7 // 2", "3"),
    ("ilike", "SELECT 'Shah Alam' ILIKE 'shah%'", "true"),
    ("date_trunc", "SELECT DATE_TRUNC('month', DATE '2026-03-05')", "2026-03-01"),
    ("strftime", "SELECT STRFTIME(DATE '2026-03-05', '%Y-%m')", "2026-03"),
    ("filter_clause", "SELECT COUNT(*) FILTER (WHERE x > 1) FROM (SELECT 2 AS x) t", "1"),
    ("qualify", "SELECT x FROM (SELECT 1 AS x) t QUALIFY ROW_NUMBER() OVER () = 1", "1"),
    ("double_quote_ident", 'SELECT "x" FROM (SELECT 1 AS "x") t', "1"),
    ("dayofweek", "SELECT DAYOFWEEK(DATE '2026-03-01')", "0 (Sunday=0)"),
)


def _duck(con: duckdb.DuckDBPyConnection, sql: str) -> str:
    try:
        rows = con.sql(sql).fetchall()
        return ", ".join(repr(v) for v in rows[0]) if rows else "(no rows)"
    except Exception as exc:  # noqa: BLE001 - an error is a result here
        return f"ERROR {type(exc).__name__}: {str(exc).splitlines()[0][:90]}"


def main() -> int:
    con = duckdb.connect()
    print(f"duckdb {duckdb.__version__}, sqlglot {sqlglot.__version__}\n")
    print("== MySQL-authored SQL: sqlglot mysql->duckdb, then run on DuckDB ==")
    for name, sql, mysql in MYSQL_TO_DUCKDB:
        try:
            out = sqlglot.transpile(sql, read="mysql", write="duckdb")[0]
        except Exception as exc:  # noqa: BLE001
            out = f"TRANSPILE ERROR {exc}"
        print(f"[{name}]\n  mysql:      {sql}\n  mysql8 ->   {mysql}")
        print(f"  transpiled: {out}\n  duckdb ->   {_duck(con, out)}")
        print(f"  raw duckdb: {_duck(con, sql)}")
    print("\n== DuckDB-authored SQL: sqlglot duckdb->mysql (in-place pushdown) ==")
    for name, sql, duck in DUCKDB_TO_MYSQL:
        try:
            out = sqlglot.transpile(sql, read="duckdb", write="mysql")[0]
        except Exception as exc:  # noqa: BLE001
            out = f"TRANSPILE ERROR {exc}"
        print(f"[{name}]\n  duckdb:     {sql}\n  duckdb ->   {duck}\n  to mysql:   {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
