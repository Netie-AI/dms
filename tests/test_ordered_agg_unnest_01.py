# ruff: noqa: E501
"""COUNT(parent ORDER BY child) and UNNEST in a joined listing inflate the figure.

JOIN-HOLE-01 verifier (18f1aecc, never an ancestor of this main): sqlglot wraps
``COUNT(x ORDER BY y)`` in ``exp.Order``, which ``_safe_position`` treated as
safe, so ``COUNT(d.name ORDER BY s.name)`` over schools JOIN districts served 4
for a true 2. UNNEST in a join's projection was never checked, so
``UNNEST([1, 2])`` served 6 North schools for a true 3.

Gates: ``unverified_join_reason`` (generate / contract / floor) and
``join_fanout_reason`` (plain path, including listings with no aggregate).
No held-out questions or keys.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.envelope import assert_envelope_valid
from dms_executor.ontology import LinkType, Ontology
from dms_executor.plain_path import join_fanout_reason, reset_cache, run_plain
from dms_executor.space_ontology import row_source_why, unverified_join_reason
from sqlglot import exp, parse_one

JOIN_ON = "s.district_id = d.district_id"
COUNT_PARENT_ORDER = (
    f"SELECT COUNT(d.name ORDER BY s.name) AS t FROM schools s JOIN districts d ON {JOIN_ON}"
)
COUNT_PARENT_KEY_ORDER = (
    f"SELECT COUNT(d.district_id ORDER BY s.school_id) AS t FROM schools s "
    f"JOIN districts d ON {JOIN_ON}"
)
STRING_AGG_PARENT_ORDER = (
    f"SELECT string_agg(d.name, ',' ORDER BY s.name) AS t FROM schools s "
    f"JOIN districts d ON {JOIN_ON}"
)
UNNEST_JOIN = (
    f"SELECT s.name, UNNEST([1, 2]) AS u FROM schools s JOIN districts d ON {JOIN_ON} "
    "WHERE d.name = 'North'"
)
UNNEST_ONE_TABLE = "SELECT name, UNNEST([1, 2]) AS u FROM schools"
UNNEST_COLUMN = "SELECT name, UNNEST(tags) AS tag FROM schools"
UNNEST_COLUMN_ORDERED = "SELECT name, UNNEST(tags) AS tag FROM schools ORDER BY name"
UNNEST_COLUMN_JOIN = (
    f"SELECT s.name, UNNEST(s.tags) AS tag FROM schools s JOIN districts d ON {JOIN_ON}"
)
SERIES_BESIDE = "SELECT name FROM schools, generate_series(1, 2) AS g(n)"
RANGE_BESIDE = "SELECT name FROM schools, range(1, 2) AS g(n)"
SERIES_ONLY = "SELECT * FROM generate_series(1, 2) AS g(n)"
COUNT_STAR_JOIN = f"SELECT COUNT(*) AS t FROM schools s JOIN districts d ON {JOIN_ON}"
COUNT_BY_DISTRICT = (
    f"SELECT d.name AS district, COUNT(*) AS n FROM schools s JOIN districts d ON {JOIN_ON} "
    "GROUP BY d.name ORDER BY d.name"
)
COUNT_DISTINCT_KEY = (
    f"SELECT COUNT(DISTINCT d.district_id) AS t FROM schools s JOIN districts d ON {JOIN_ON}"
)
COUNT_ONE_TABLE = "SELECT COUNT(*) AS t FROM schools"
LIST_NORTH = (
    f"SELECT s.name FROM schools s JOIN districts d ON {JOIN_ON} "
    "WHERE d.name = 'North' ORDER BY s.name"
)
UNNEST_ONLY = "SELECT UNNEST([1, 2]) AS n"

_COLUMNS = {
    "schools": {"school_id", "district_id", "name", "tags"},
    "districts": {"district_id", "name"},
}


def _onto() -> Ontology:
    onto = Ontology()
    onto.add_object("schools", "schools", ["school_id"])
    onto.add_object("districts", "districts", ["district_id"])
    onto.add_link("schools_district", "schools", ["district_id"], "districts", ["district_id"])
    link = onto.links["schools_district"]
    onto.links["schools_district"] = LinkType(
        link.name,
        link.from_object,
        link.from_columns,
        link.to_object,
        link.to_columns,
        "many_to_one",
        1,
        False,
    )
    return onto


def _why(sql: str) -> str | None:
    return unverified_join_reason(sql, _onto(), [], columns_of=_COLUMNS)


def _oracle(lake: Path, sql: str) -> list[dict[str, Any]]:
    con = duckdb.connect(str(lake), read_only=True)
    try:
        cur = con.execute(sql)
        cols = [str(c[0]) for c in (cur.description or [])]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    finally:
        con.close()


@pytest.fixture
def lake(tmp_path: Path) -> Path:
    path = tmp_path / "schools.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE districts (district_id INTEGER PRIMARY KEY, name VARCHAR)")
    con.execute("INSERT INTO districts VALUES (1, 'North'), (2, 'South')")
    con.execute(
        "CREATE TABLE schools ("
        "school_id INTEGER PRIMARY KEY, district_id INTEGER, name VARCHAR, tags VARCHAR[])"
    )
    con.execute(
        "INSERT INTO schools VALUES "
        "(1, 1, 'Alder', ['k12']), (2, 1, 'Birch', ['k12']), "
        "(3, 2, 'Cedar', ['k12']), (4, 1, 'Dogwood', ['k12'])"
    )
    con.close()
    return path


def test_lake_serves_the_wrong_count_and_the_wrong_unnest_listing(lake: Path) -> None:
    """The attack SQL really returns the inflated figure. Must-fail on main's gates."""
    assert _oracle(lake, COUNT_PARENT_ORDER) == [{"t": 4}]
    assert _oracle(lake, COUNT_PARENT_KEY_ORDER) == [{"t": 4}]
    assert _oracle(lake, STRING_AGG_PARENT_ORDER) == [{"t": "North,North,South,North"}]
    assert _oracle(lake, COUNT_DISTINCT_KEY) == [{"t": 2}]
    north = _oracle(lake, UNNEST_JOIN)
    assert len(north) == 6
    assert {row["name"] for row in north} == {"Alder", "Birch", "Dogwood"}
    assert _oracle(lake, LIST_NORTH) == [
        {"name": "Alder"},
        {"name": "Birch"},
        {"name": "Dogwood"},
    ]


@pytest.mark.parametrize(
    "sql",
    [COUNT_PARENT_ORDER, COUNT_PARENT_KEY_ORDER, STRING_AGG_PARENT_ORDER],
)
def test_ordered_agg_of_a_parent_column_is_a_fan_trap(sql: str) -> None:
    why = _why(sql)
    assert why is not None and why.startswith("unverified_join:fan_trap"), why


@pytest.mark.parametrize("sql", [UNNEST_JOIN, UNNEST_ONE_TABLE])
def test_unnest_beside_a_table_is_a_row_generator(sql: str) -> None:
    assert _why(sql) == "unverified_join:row_generator"


@pytest.mark.parametrize("sql", [UNNEST_JOIN, UNNEST_ONE_TABLE])
def test_plain_join_fanout_refuses_unnest_beside_a_table(lake: Path, sql: str) -> None:
    why = join_fanout_reason(sql, lake, "duckdb")
    assert why == "unverified_join:row_generator", why


def _tree(sql: str) -> exp.Expression:
    return parse_one(sql, read=SERVING_DIALECT)


def test_row_source_why_allows_one_table_unnest_of_a_column() -> None:
    assert row_source_why(_tree(UNNEST_COLUMN)) is None
    assert _why(UNNEST_COLUMN) is None
    assert _why(UNNEST_COLUMN_ORDERED) is None


def test_row_source_why_refuses_constant_unnest_and_joined_column_unnest() -> None:
    assert row_source_why(_tree(UNNEST_ONE_TABLE)) == "row_generator"
    assert row_source_why(_tree(UNNEST_JOIN)) == "row_generator"
    assert row_source_why(_tree(UNNEST_COLUMN_JOIN)) == "row_generator"
    assert _why(UNNEST_COLUMN_JOIN) == "unverified_join:row_generator"
    assert row_source_why(_tree(SERIES_BESIDE)) == "row_generator"
    assert row_source_why(_tree(RANGE_BESIDE)) == "row_generator"
    assert row_source_why(_tree(SERIES_ONLY)) is None
    assert row_source_why(_tree(UNNEST_ONLY)) is None


def test_plain_join_fanout_allows_one_table_unnest_of_a_column(lake: Path) -> None:
    assert join_fanout_reason(UNNEST_COLUMN, lake, "duckdb") is None
    assert join_fanout_reason(UNNEST_COLUMN_ORDERED, lake, "duckdb") is None


def test_plain_join_fanout_refuses_series_beside_a_table(lake: Path) -> None:
    assert join_fanout_reason(SERIES_BESIDE, lake, "duckdb") == "unverified_join:row_generator"
    assert join_fanout_reason(RANGE_BESIDE, lake, "duckdb") == "unverified_join:row_generator"
    assert join_fanout_reason(UNNEST_COLUMN_JOIN, lake, "duckdb") == "unverified_join:row_generator"


def test_one_table_unnest_of_tags_returns_all_four_rows(lake: Path) -> None:
    rows = _oracle(lake, UNNEST_COLUMN_ORDERED)
    assert rows == [
        {"name": "Alder", "tag": "k12"},
        {"name": "Birch", "tag": "k12"},
        {"name": "Cedar", "tag": "k12"},
        {"name": "Dogwood", "tag": "k12"},
    ]


def test_join_rule_still_allows_legitimate_count_and_order_by() -> None:
    assert _why(COUNT_STAR_JOIN) is None
    assert _why(COUNT_BY_DISTRICT) is None
    assert _why(COUNT_DISTINCT_KEY) is None
    assert _why(COUNT_ONE_TABLE) is None
    assert _why(LIST_NORTH) is None


def test_join_fanout_still_allows_finest_grain_count(lake: Path) -> None:
    assert join_fanout_reason(COUNT_STAR_JOIN, lake, "duckdb") is None
    assert join_fanout_reason(COUNT_BY_DISTRICT, lake, "duckdb") is None
    assert join_fanout_reason(COUNT_ONE_TABLE, lake, "duckdb") is None
    assert join_fanout_reason(UNNEST_ONLY, lake, "duckdb") is None
    assert join_fanout_reason(SERIES_ONLY, lake, "duckdb") is None
    assert join_fanout_reason(LIST_NORTH, lake, "duckdb") is None
    assert join_fanout_reason(UNNEST_COLUMN, lake, "duckdb") is None


@pytest.fixture
def plain_lake(lake: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    reset_cache()
    link = SimpleNamespace(
        from_object="schools",
        from_columns=["district_id"],
        to_object="districts",
        to_columns=["district_id"],
    )
    monkeypatch.setattr(
        "dms_executor.space_ontology.load_space_ontology",
        lambda *_a, **_k: SimpleNamespace(links={"schools_district": link}),
    )
    yield lake
    reset_cache()


def _plain(db: Path, sql: str, question: str) -> dict[str, Any]:
    def chat(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        _ = messages, tools, timeout
        call = {"name": "run_sql", "arguments": json.dumps({"sql": sql})}
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "1", "type": "function", "function": call}],
        }
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}

    result = run_plain(
        question,
        warehouse=db,
        grantable={"schools", "districts"},
        dialect="duckdb",
        space_id="sp-schools",
        chat=chat,
    )
    env = result["envelope"]
    assert env is not None
    assert_envelope_valid(env)
    return result


def test_plain_path_does_not_serve_count_parent_ordered_inside_aggregate(
    plain_lake: Path,
) -> None:
    result = _plain(plain_lake, COUNT_PARENT_ORDER, "How many districts have schools?")
    assert result["abstained"] is True, (result["rows"], result["text"])
    assert result["rows"] == []
    assert result["envelope"]["badge"] == "ABSTAIN"
    assert result["envelope"]["values"] == []


def test_plain_path_does_not_serve_unnest_in_a_joined_listing(plain_lake: Path) -> None:
    result = _plain(plain_lake, UNNEST_JOIN, "List the schools in the North district")
    assert result["abstained"] is True, (result["rows"], result["text"])
    assert result["rows"] == []
    assert result["envelope"]["badge"] == "ABSTAIN"
    assert len(_oracle(plain_lake, UNNEST_JOIN)) == 6


def test_plain_path_still_serves_count_by_district_ordered(plain_lake: Path) -> None:
    result = _plain(plain_lake, COUNT_BY_DISTRICT, "How many schools are in each district?")
    assert result["abstained"] is False, result["text"]
    assert result["rows"] == [{"district": "North", "n": 3}, {"district": "South", "n": 1}]


def test_plain_path_still_serves_a_joined_listing(plain_lake: Path) -> None:
    result = _plain(plain_lake, LIST_NORTH, "List the schools in the North district")
    assert result["abstained"] is False, result["text"]
    assert [row["name"] for row in result["rows"]] == ["Alder", "Birch", "Dogwood"]


def test_plain_path_serves_one_table_unnest_of_tags(plain_lake: Path) -> None:
    result = _plain(plain_lake, UNNEST_COLUMN_ORDERED, "List each school's tag")
    assert result["abstained"] is False, result["text"]
    assert result["rows"] == [
        {"name": "Alder", "tag": "k12"},
        {"name": "Birch", "tag": "k12"},
        {"name": "Cedar", "tag": "k12"},
        {"name": "Dogwood", "tag": "k12"},
    ]
