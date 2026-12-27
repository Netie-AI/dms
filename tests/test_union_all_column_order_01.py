"""UNION ALL SELECT * with swapped column order must not serve a wrong total.

Two monthly files can carry the same logical columns in a different order.
DuckDB binds ``UNION ALL SELECT *`` by position, so ``SUM(amount)`` returns
460 instead of the true 1,120. That figure must not be served.

Fails on main ``dbfcf1c``: positional union of the fixtures below is 460.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.batch_ingest import ingest_batch
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import reset_cache, run_plain
from dms_executor.sql_loop import align_star_union_sql, run_readonly

WRONG_TOTAL = 460
TRUE_TOTAL = 1120

# Jan: amount in column 2. Feb: amount in column 3, units in column 2.
# Positional UNION ALL names columns from Jan, so Feb's units land in amount.
JAN_CSV = b"sku,amount,units\nA,300,50\n"
FEB_SWAPPED_CSV = b"sku,units,amount\nB,160,820\n"
FEB_SAME_ORDER_CSV = b"sku,amount,units\nB,820,160\n"

STAR_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "SELECT * FROM bronze.jan_sheet "
    "UNION ALL SELECT * FROM bronze.feb_sheet"
    ") u"
)
QUALIFIED_STAR_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "SELECT a.* FROM bronze.jan_sheet a "
    "UNION ALL SELECT b.* FROM bronze.feb_sheet b"
    ") u"
)
COMPACT_STAR_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "SELECT*FROM bronze.jan_sheet "
    "UNION ALL SELECT*FROM bronze.feb_sheet"
    ") u"
)
QUOTED_ALIAS_STAR_UNION = (
    'SELECT SUM(amount) AS total FROM ('
    'SELECT "a".* FROM bronze.jan_sheet AS "a" '
    'UNION ALL SELECT "b".* FROM bronze.feb_sheet AS "b"'
    ") u"
)
QUOTED_TABLE_STAR_UNION = (
    'SELECT SUM(amount) AS total FROM ('
    'SELECT "jan_sheet".* FROM bronze.jan_sheet '
    'UNION ALL SELECT "feb_sheet".* FROM bronze.feb_sheet'
    ") u"
)
COLUMNS_STAR_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "SELECT COLUMNS(*) FROM bronze.jan_sheet "
    "UNION ALL SELECT COLUMNS(*) FROM bronze.feb_sheet"
    ") u"
)
RECURSIVE_WRAP_STAR_UNION = (
    "WITH RECURSIVE r AS ("
    "SELECT * FROM bronze.jan_sheet "
    "UNION ALL SELECT * FROM bronze.feb_sheet"
    ") SELECT SUM(amount) AS total FROM r"
)
REVIEW_STAR_UNIONS = (
    QUOTED_ALIAS_STAR_UNION,
    QUOTED_TABLE_STAR_UNION,
    COLUMNS_STAR_UNION,
    RECURSIVE_WRAP_STAR_UNION,
)
# Plain path's total_guard abstains WITH RECURSIVE as repeated_input.
# Execute still has to return 1,120; the other three spellings serve it.
REVIEW_STAR_UNIONS_PLAIN = (
    QUOTED_ALIAS_STAR_UNION,
    QUOTED_TABLE_STAR_UNION,
    COLUMNS_STAR_UNION,
)
FROM_FIRST_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "FROM bronze.jan_sheet "
    "UNION ALL FROM bronze.feb_sheet"
    ") u"
)
COLUMNS_LAMBDA_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "SELECT COLUMNS(c -> true) FROM bronze.jan_sheet "
    "UNION ALL SELECT COLUMNS(c -> true) FROM bronze.feb_sheet"
    ") u"
)
COLUMNS_LIST_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "SELECT COLUMNS(['sku','amount','units']) FROM bronze.jan_sheet "
    "UNION ALL SELECT COLUMNS(['sku','amount','units']) FROM bronze.feb_sheet"
    ") u"
)
TABLE_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "TABLE bronze.jan_sheet "
    "UNION ALL TABLE bronze.feb_sheet"
    ") u"
)
NO_STAR_CHAR_UNIONS = (
    FROM_FIRST_UNION,
    COLUMNS_LAMBDA_UNION,
    COLUMNS_LIST_UNION,
    TABLE_UNION,
)
FROM_WHERE_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "FROM bronze.jan_sheet WHERE true "
    "UNION ALL FROM bronze.feb_sheet WHERE true"
    ") u"
)
FROM_SAMPLE_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "FROM bronze.jan_sheet USING SAMPLE 100% "
    "UNION ALL FROM bronze.feb_sheet"
    ") u"
)
TABLE_BLOCK_COMMENT_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "TABLE /*x*/ bronze.jan_sheet "
    "UNION ALL TABLE /*x*/ bronze.feb_sheet"
    ") u"
)
TABLE_LINE_COMMENT_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "TABLE --x\n bronze.jan_sheet "
    "UNION ALL TABLE --x\n bronze.feb_sheet"
    ") u"
)
UNPARSEABLE_STAR_UNIONS = (
    FROM_WHERE_UNION,
    FROM_SAMPLE_UNION,
    TABLE_BLOCK_COMMENT_UNION,
    TABLE_LINE_COMMENT_UNION,
)
EXPLICIT_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "SELECT sku, amount, units FROM bronze.jan_sheet "
    "UNION ALL SELECT sku, amount, units FROM bronze.feb_sheet"
    ") u"
)
TRIM_EXPLICIT_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "SELECT TRIM(FROM sku) AS sku, amount, units FROM bronze.jan_sheet "
    "UNION ALL SELECT TRIM(FROM sku) AS sku, amount, units FROM bronze.feb_sheet"
    ") u"
)
TRIM_STAR_UNION = (
    "SELECT SUM(amount) AS total FROM ("
    "SELECT *, TRIM(FROM sku) AS sku_t FROM bronze.jan_sheet "
    "UNION ALL SELECT *, TRIM(FROM sku) AS sku_t FROM bronze.feb_sheet"
    ") u"
)
PIVOT_UNION = (
    "PIVOT bronze.jan_sheet ON sku USING SUM(amount) "
    "UNION ALL PIVOT bronze.feb_sheet ON sku USING SUM(amount)"
)
DOLLAR_TABLE_STRING = (
    "SELECT SUM(amount) AS total FROM bronze.jan_sheet "
    "WHERE sku = $$UNION ALL TABLE bronze.feb_sheet$$"
)
DOLLAR_TAG_TABLE_STRING = (
    "SELECT SUM(amount) AS total FROM bronze.jan_sheet "
    "WHERE sku = $q$UNION ALL TABLE bronze.feb_sheet$q$"
)


def _call(name: str, args: dict[str, Any], n: int) -> dict[str, Any]:
    fn = {"name": name, "arguments": json.dumps(args)}
    calls = [{"id": f"c{n}", "type": "function", "function": fn}]
    message = {"role": "assistant", "tool_calls": calls}
    return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}


class Model:
    def __init__(self, sql: str, figure: float) -> None:
        self.sql, self.figure = sql, figure
        self.n = 0

    def __call__(self, messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        names = [t["function"]["name"] for t in tools]
        if names == ["list_quantities"]:
            return _call("list_quantities", {"quantities": [self.figure]}, 98)
        if names == ["return_answer"]:
            args = {
                "direct_answer": "The total is {f1}.",
                "explanation": "none",
                "chart_hint": "none",
                "caveats": "none",
                "figures": [self.figure],
            }
            return _call("return_answer", args, 99)
        self.n += 1
        return _call("run_sql", {"sql": self.sql}, self.n)


def _lake(tmp_path: Path, files: list[tuple[str, bytes]]) -> Path:
    path = tmp_path / "lake.duckdb"
    duckdb.connect(str(path)).close()
    receipt = ingest_batch(files, path=path)
    assert receipt.ingested == len(files), receipt.to_dict()
    return path


def test_duckdb_positional_star_union_is_the_wrong_total(tmp_path: Path) -> None:
    """The engine bug this ticket closes: 460, not 1,120."""
    jan, feb = tmp_path / "j.csv", tmp_path / "f.csv"
    jan.write_bytes(JAN_CSV)
    feb.write_bytes(FEB_SWAPPED_CSV)
    con = duckdb.connect(str(tmp_path / "raw.duckdb"))
    con.execute("CREATE TABLE t1 AS SELECT * FROM read_csv_auto(?)", [str(jan)])
    con.execute("CREATE TABLE t2 AS SELECT * FROM read_csv_auto(?)", [str(feb)])
    positional = con.execute(
        "SELECT SUM(amount) FROM (SELECT * FROM t1 UNION ALL SELECT * FROM t2)"
    ).fetchone()
    by_name = con.execute(
        "SELECT SUM(amount) FROM (SELECT * FROM t1 UNION ALL BY NAME SELECT * FROM t2)"
    ).fetchone()
    con.close()
    assert positional == (WRONG_TOTAL,)
    assert by_name == (TRUE_TOTAL,)


def test_align_rewrites_star_union_and_leaves_controls() -> None:
    star = align_star_union_sql(STAR_UNION)
    assert "UNION ALL BY NAME" in star.upper().replace("\n", " ")
    explicit = align_star_union_sql(EXPLICIT_UNION)
    assert "BY NAME" not in explicit.upper()
    rec = (
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 3) "
        "SELECT n FROM r"
    )
    assert "BY NAME" not in align_star_union_sql(rec).upper()
    plain = "SELECT SUM(amount) AS total FROM bronze.jan_sheet"
    assert align_star_union_sql(plain) is plain
    star_no_union = "SELECT * FROM bronze.jan_sheet"
    assert align_star_union_sql(star_no_union) is star_no_union
    count_union = (
        "SELECT COUNT(*) AS n FROM bronze.jan_sheet "
        "UNION ALL SELECT COUNT(*) FROM bronze.feb_sheet"
    )
    assert align_star_union_sql(count_union) is count_union
    for sql in (
        QUALIFIED_STAR_UNION,
        COMPACT_STAR_UNION,
        *REVIEW_STAR_UNIONS,
        *NO_STAR_CHAR_UNIONS,
        *UNPARSEABLE_STAR_UNIONS,
    ):
        assert "UNION ALL BY NAME" in align_star_union_sql(sql).upper().replace("\n", " ")
    trim_explicit = align_star_union_sql(TRIM_EXPLICIT_UNION)
    assert "SELECT * FROM sku" not in trim_explicit.upper().replace("\n", " ")
    assert "BY NAME" not in trim_explicit.upper()
    trim_star = align_star_union_sql(TRIM_STAR_UNION)
    compact = trim_star.upper().replace("\n", " ")
    assert "SELECT * FROM SKU" not in compact
    assert "TRIM(FROM SKU)" in compact or "TRIM(SKU)" in compact
    assert "UNION ALL BY NAME" in compact
    pivot = align_star_union_sql(PIVOT_UNION).upper().replace("\n", " ")
    assert "BY NAME PIVOT" in pivot
    assert "BY NAMEPIVOT" not in pivot
    for sql in (DOLLAR_TABLE_STRING, DOLLAR_TAG_TABLE_STRING):
        out = align_star_union_sql(sql)
        assert "TABLE bronze.feb_sheet" in out
        assert "SELECT * FROM bronze.feb_sheet" not in out


def test_monthly_files_group_by_name_not_position(tmp_path: Path) -> None:
    path = _lake(
        tmp_path,
        [
            ("sales_2024_01.csv", JAN_CSV),
            ("sales_2024_02.csv", FEB_SWAPPED_CSV),
        ],
    )
    con = duckdb.connect(str(path), read_only=True)
    try:
        tables = {
            str(r[0])
            for r in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'bronze'"
            ).fetchall()
        }
        assert "sales" in tables
        total = con.execute("SELECT SUM(amount) FROM bronze.sales").fetchone()
    finally:
        con.close()
    assert total == (TRUE_TOTAL,)


def test_run_readonly_star_union_returns_the_true_total(tmp_path: Path) -> None:
    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    rows, err = run_readonly(STAR_UNION, path)
    assert err is None, err
    assert rows == [{"total": TRUE_TOTAL}]


def test_explicit_column_union_still_returns_the_true_total(tmp_path: Path) -> None:
    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    rows, err = run_readonly(EXPLICIT_UNION, path)
    assert err is None, err
    assert rows == [{"total": TRUE_TOTAL}]


def test_same_order_star_union_still_returns_the_stacked_total(tmp_path: Path) -> None:
    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SAME_ORDER_CSV),
        ],
    )
    rows, err = run_readonly(
        "SELECT SUM(amount) AS total FROM ("
        "SELECT * FROM bronze.jan_sheet "
        "UNION ALL SELECT * FROM bronze.feb_sheet"
        ") u",
        path,
    )
    assert err is None, err
    assert rows == [{"total": TRUE_TOTAL}]


def test_plain_path_star_union_serves_the_true_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DMS_PLAIN_PATH", raising=False)
    reset_cache()
    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    model = Model(STAR_UNION, float(TRUE_TOTAL))
    out = run_plain(
        "What is the total amount?",
        warehouse=path,
        grantable={"bronze.jan_sheet", "bronze.feb_sheet"},
        dialect="duckdb",
        space_id="s",
        session_id="a",
        chat=model,
    )
    env = out["envelope"]
    assert_envelope_valid(env)
    assert out["abstained"] is False, out
    assert out["rows"] == [{"total": TRUE_TOTAL}]
    text = str(out.get("text") or "").replace(",", "")
    assert str(WRONG_TOTAL) not in text
    assert str(TRUE_TOTAL) in text


@pytest.mark.parametrize("sql", [QUALIFIED_STAR_UNION, COMPACT_STAR_UNION])
def test_run_readonly_star_spellings_return_the_true_total(tmp_path: Path, sql: str) -> None:
    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    rows, err = run_readonly(sql, path)
    assert err is None, err
    assert rows == [{"total": TRUE_TOTAL}]


@pytest.mark.parametrize("sql", [QUALIFIED_STAR_UNION, COMPACT_STAR_UNION])
def test_plain_path_star_spellings_serve_the_true_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    monkeypatch.delenv("DMS_PLAIN_PATH", raising=False)
    reset_cache()
    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    out = run_plain(
        "What is the total amount?",
        warehouse=path,
        grantable={"bronze.jan_sheet", "bronze.feb_sheet"},
        dialect="duckdb",
        space_id="s",
        session_id="a",
        chat=Model(sql, float(TRUE_TOTAL)),
    )
    env = out["envelope"]
    assert_envelope_valid(env)
    assert out["abstained"] is False, out
    assert out["rows"] == [{"total": TRUE_TOTAL}]
    text = str(out.get("text") or "").replace(",", "")
    assert str(WRONG_TOTAL) not in text
    assert str(TRUE_TOTAL) in text


def test_execute_space_sql_star_union_returns_the_true_total(tmp_path: Path) -> None:
    from dms_executor.inplace_query import (
        build_space_catalog,
        execute_space_sql,
        reset_inplace_cache,
    )

    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    reset_inplace_cache()
    catalog = build_space_catalog(
        space_id="s",
        warehouse=path,
        lake_grantable={"bronze.jan_sheet", "bronze.feb_sheet"},
        caller_person_id=None,
    )
    result = execute_space_sql(STAR_UNION, catalog)
    assert result.rows == [{"total": TRUE_TOTAL}]


def test_demo_warehouse_execute_sql_star_union_returns_the_true_total(tmp_path: Path) -> None:
    from dms_executor.demo_warehouse import execute_sql

    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    rows = execute_sql(STAR_UNION, path=path)
    assert rows == [{"total": TRUE_TOTAL}]


@pytest.mark.parametrize("sql", list(REVIEW_STAR_UNIONS))
def test_run_readonly_review_star_unions_return_the_true_total(
    tmp_path: Path, sql: str
) -> None:
    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    rows, err = run_readonly(sql, path)
    assert err is None, err
    assert rows == [{"total": TRUE_TOTAL}]


@pytest.mark.parametrize("sql", list(REVIEW_STAR_UNIONS_PLAIN))
def test_plain_path_review_star_unions_serve_the_true_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    monkeypatch.delenv("DMS_PLAIN_PATH", raising=False)
    reset_cache()
    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    out = run_plain(
        "What is the total amount?",
        warehouse=path,
        grantable={"bronze.jan_sheet", "bronze.feb_sheet"},
        dialect="duckdb",
        space_id="s",
        session_id="a",
        chat=Model(sql, float(TRUE_TOTAL)),
    )
    env = out["envelope"]
    assert_envelope_valid(env)
    assert out["abstained"] is False, out
    assert out["rows"] == [{"total": TRUE_TOTAL}]
    text = str(out.get("text") or "").replace(",", "")
    assert str(WRONG_TOTAL) not in text
    assert str(TRUE_TOTAL) in text


@pytest.mark.parametrize("sql", list(REVIEW_STAR_UNIONS))
def test_demo_warehouse_review_star_unions_return_the_true_total(
    tmp_path: Path, sql: str
) -> None:
    from dms_executor.demo_warehouse import execute_sql

    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    rows = execute_sql(sql, path=path)
    assert rows == [{"total": TRUE_TOTAL}]


@pytest.mark.parametrize("sql", list(NO_STAR_CHAR_UNIONS))
def test_run_readonly_no_star_char_unions_return_the_true_total(
    tmp_path: Path, sql: str
) -> None:
    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    rows, err = run_readonly(sql, path)
    assert err is None, err
    assert rows == [{"total": TRUE_TOTAL}]


@pytest.mark.parametrize("sql", list(NO_STAR_CHAR_UNIONS))
def test_plain_path_no_star_char_unions_serve_the_true_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    monkeypatch.delenv("DMS_PLAIN_PATH", raising=False)
    reset_cache()
    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    out = run_plain(
        "What is the total amount?",
        warehouse=path,
        grantable={"bronze.jan_sheet", "bronze.feb_sheet"},
        dialect="duckdb",
        space_id="s",
        session_id="a",
        chat=Model(sql, float(TRUE_TOTAL)),
    )
    env = out["envelope"]
    assert_envelope_valid(env)
    assert out["abstained"] is False, out
    assert out["rows"] == [{"total": TRUE_TOTAL}]
    text = str(out.get("text") or "").replace(",", "")
    assert str(WRONG_TOTAL) not in text
    assert str(TRUE_TOTAL) in text


@pytest.mark.parametrize("sql", list(NO_STAR_CHAR_UNIONS))
def test_demo_warehouse_no_star_char_unions_return_the_true_total(
    tmp_path: Path, sql: str
) -> None:
    from dms_executor.demo_warehouse import execute_sql

    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    rows = execute_sql(sql, path=path)
    assert rows == [{"total": TRUE_TOTAL}]


@pytest.mark.parametrize("sql", list(UNPARSEABLE_STAR_UNIONS))
def test_run_readonly_unparseable_star_unions_return_the_true_total(
    tmp_path: Path, sql: str
) -> None:
    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    rows, err = run_readonly(sql, path)
    assert err is None, err
    assert rows == [{"total": TRUE_TOTAL}]


@pytest.mark.parametrize("sql", list(UNPARSEABLE_STAR_UNIONS))
def test_demo_warehouse_unparseable_star_unions_return_the_true_total(
    tmp_path: Path, sql: str
) -> None:
    from dms_executor.demo_warehouse import execute_sql

    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    rows = execute_sql(sql, path=path)
    assert rows == [{"total": TRUE_TOTAL}]


@pytest.mark.parametrize("sql", list(UNPARSEABLE_STAR_UNIONS))
def test_db_run_unparseable_star_unions_return_the_true_total(
    tmp_path: Path, sql: str
) -> None:
    from dms_executor.ai_floor_direct import Db

    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    db = Db(path, "duckdb")
    try:
        cols, raw, _capped = db.run(sql)
    finally:
        db.close()
    assert cols == ["total"]
    assert raw == [(TRUE_TOTAL,)]


def test_trim_from_unions_do_not_rewrite_the_function_arg(tmp_path: Path) -> None:
    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    rows, err = run_readonly(TRIM_EXPLICIT_UNION, path)
    assert err is None, err
    assert rows == [{"total": TRUE_TOTAL}]
    rows, err = run_readonly(TRIM_STAR_UNION, path)
    assert err is None, err
    assert rows == [{"total": TRUE_TOTAL}]


def test_pivot_union_fallback_keeps_a_space_after_by_name(tmp_path: Path) -> None:
    from dms_executor.demo_warehouse import execute_sql

    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    rows = execute_sql(PIVOT_UNION, path=path)
    assert rows, rows


def test_dollar_quoted_union_text_is_not_rewritten(tmp_path: Path) -> None:
    path = _lake(
        tmp_path,
        [
            ("jan_sheet.csv", JAN_CSV),
            ("feb_sheet.csv", FEB_SWAPPED_CSV),
        ],
    )
    for sql in (DOLLAR_TABLE_STRING, DOLLAR_TAG_TABLE_STRING):
        rows, err = run_readonly(sql, path)
        assert err is None, err
        assert rows == [{"total": None}]
