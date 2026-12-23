"""ONTO-PROPOSE-02: a drafted measure cannot smuggle SQL past the checks."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from dms_executor.onto_propose import DraftMeasure, _check_measure

SCHEMA = {"main.t": {"id": "INTEGER", "x": "INTEGER"}}
OBJECTS = {"main.t": ["id"]}


@pytest.fixture()
def con(tmp_path: Path) -> duckdb.DuckDBPyConnection:
    c = duckdb.connect(str(tmp_path / "c.duckdb"))
    c.execute("CREATE TABLE t (id INTEGER, x INTEGER)")
    c.execute("INSERT INTO t VALUES (1, 5)")
    c.execute("CREATE TABLE secret (s VARCHAR)")
    c.execute("INSERT INTO secret VALUES ('TOP SECRET')")
    yield c
    c.close()


def _check(con: duckdb.DuckDBPyConnection, expression: str) -> tuple[str, dict]:
    m = DraftMeasure(name="m", table="main.t", expression=expression)
    return _check_measure(con, SCHEMA, OBJECTS, m)


@pytest.mark.parametrize(
    ("expression", "reason"),
    [
        (
            "COUNT(*) -- */ FROM secret WHERE s LIKE 'TOP%' --\n",
            "expression_has_comment_or_statement",
        ),
        ("COUNT(*) /* hidden */", "expression_has_comment_or_statement"),
        ("COUNT(*); SELECT COUNT(*) FROM secret", "expression_has_comment_or_statement"),
        ("SUM(x) OVER ()", "expression_not_a_column_aggregate"),
        ("MAX(getenv('HOME'))", "function_not_allowed"),
        ("SUM((SELECT COUNT(*) FROM secret))", "expression_not_a_column_aggregate"),
        ("SUM(t.x)", "column_unknown"),
        ("x + 1", "expression_not_an_aggregate"),
    ],
)
def test_smuggled_sql_is_refused_before_it_runs(
    con: duckdb.DuckDBPyConnection, expression: str, reason: str
) -> None:
    assert _check(con, expression)[0] == reason


def test_additive_flag_follows_the_aggregate(con: duckdb.DuckDBPyConnection) -> None:
    assert _check(con, "SUM(x)")[1]["additive"] is True
    assert _check(con, "COUNT(*)")[1]["additive"] is True
    assert _check(con, "SUM(DISTINCT x)")[1]["additive"] is False
    assert _check(con, "COUNT(DISTINCT x)")[1]["additive"] is False
    assert _check(con, "AVG(x)")[1]["additive"] is False


def test_a_unit_column_must_exist_in_a_granted_table(con: duckdb.DuckDBPyConnection) -> None:
    def unit(column: str) -> str:
        m = DraftMeasure(name="m", table="main.t", expression="SUM(x)", unit_column=column)
        return str(_check_measure(con, SCHEMA, OBJECTS, m)[1].get("unit_column", ""))

    assert unit("main.t.id") == "main.t.id"
    assert unit("main.secret.s") == ""
    assert unit("id); DROP TABLE t") == ""
