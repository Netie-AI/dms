"""Scalar-subquery * COUNT(*) and mismatched IN-subquery keys serve wrong figures.

On main ``dbfcf1c`` the default plain path executed both statements:

- ``(SELECT SUM(quantity_kg) FROM inventory) * COUNT(*)`` -> 55230 (true 7890)
- ``location_id IN (SELECT cctv_camera_id FROM locations)`` -> 0 (true 5)

F-TBD-132 keeps a table read again inside a scalar subquery that is not
multiplied by the outer COUNT. Matching-key IN subqueries still answer.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import verified_queries as vq
from dms_executor.envelope import assert_envelope_valid
from dms_executor.ontology import LinkType, Ontology
from dms_executor.plain_path import (
    _evaluate_join_and_union,
    reset_cache,
    run_plain,
    schema_map,
)
from dms_executor.space_ontology import unverified_join_reason
from test_plain_path_01 import Script, _answer, _quantities, _use

TRUE_TOTAL = 7890.0
WRONG_TIMES = 55230.0
TRUE_LOCATIONS = 5
WRONG_IN = 0

GRANTS = {"inventory", "locations"}

SCALAR_TIMES = "SELECT (SELECT SUM(quantity_kg) FROM inventory) * COUNT(*) AS total FROM inventory"
SCALAR_TIMES_CTE = (
    "WITH c AS (SELECT * FROM inventory) "
    "SELECT (SELECT SUM(quantity_kg) FROM c) * COUNT(*) AS total FROM c"
)
MISMATCHED_IN = (
    "SELECT COUNT(*) AS n FROM locations "
    "WHERE location_id IN (SELECT cctv_camera_id FROM locations)"
)
MISMATCHED_IN_TWO_TABLE = (
    "SELECT COUNT(*) AS n FROM inventory "
    "WHERE location_id IN (SELECT cctv_camera_id FROM locations)"
)
MISMATCHED_IN_CTE = (
    "WITH c AS (SELECT * FROM locations) "
    "SELECT COUNT(*) AS n FROM c WHERE location_id IN (SELECT cctv_camera_id FROM c)"
)

#: F-TBD-132: the same table read again in a scalar subquery, not times COUNT.
#: The contract gate's one-base early return counts CTE bodies, so the keep
#: cases use a CTE the way JOIN_HOLE_KEEP does.
FTBD132_PLAIN = (
    "SELECT (SELECT COUNT(*) FROM locations) AS n FROM locations LIMIT 1",
    "SELECT SUM(quantity_kg) * 100.0 / (SELECT SUM(quantity_kg) FROM inventory) "
    "AS pct FROM inventory",
)
FTBD132_CONTRACT = (
    "WITH c AS (SELECT * FROM locations) SELECT (SELECT COUNT(*) FROM c) AS n FROM c",
    "WITH c AS (SELECT quantity_kg FROM inventory) "
    "SELECT SUM(quantity_kg) * 100.0 / (SELECT SUM(quantity_kg) FROM c) AS pct FROM c",
    "WITH c AS (SELECT location_id, COUNT(*) AS n FROM inventory GROUP BY location_id) "
    "SELECT SUM(n) AS total FROM c WHERE n > (SELECT AVG(n) FROM c)",
)
MATCHING_IN_ONE = (
    "SELECT COUNT(*) AS n FROM locations WHERE location_id IN (SELECT location_id FROM locations)"
)
MATCHING_IN_TWO = (
    "SELECT COUNT(*) AS n FROM inventory WHERE location_id IN (SELECT location_id FROM locations)"
)

_COLUMNS = {
    "locations": {"location_id", "cctv_camera_id", "name"},
    "inventory": {"sku", "location_id", "quantity_kg"},
}


def _onto() -> Ontology:
    onto = Ontology()
    onto.add_object("locations", "locations", ["location_id"])
    onto.add_object("inventory", "inventory", ["sku"])
    onto.add_link("inv_at_loc", "inventory", ["location_id"], "locations", ["location_id"])
    link = onto.links["inv_at_loc"]
    onto.links["inv_at_loc"] = LinkType(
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


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    path = tmp_path / "w.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE locations ("
        "location_id VARCHAR PRIMARY KEY, name VARCHAR, cctv_camera_id VARCHAR)"
    )
    con.execute(
        "INSERT INTO locations VALUES "
        "('WH-A', 'Warehouse A', 'CAM-A-01'),"
        "('WH-B', 'Warehouse B', 'CAM-B-01'),"
        "('WH-C', 'Warehouse C', 'CAM-C-01'),"
        "('WH-D', 'Warehouse D', 'CAM-D-01'),"
        "('WH-E', 'Warehouse E', 'CAM-E-01')"
    )
    con.execute("CREATE TABLE inventory (sku VARCHAR, location_id VARCHAR, quantity_kg DOUBLE)")
    con.execute(
        "INSERT INTO inventory VALUES "
        "('RS622XK', 'WH-A', 1200),"
        "('RS622XKR', 'WH-A', 80),"
        "('SKU-ALPHA', 'WH-B', 3400),"
        "('SKU-BETA', 'WH-B', 900),"
        "('SKU-GAMMA', 'WH-C', 150),"
        "('SKU-DELTA', 'WH-D', 60),"
        "('SKU-EPSILON', 'WH-E', 2100)"
    )
    con.close()
    monkeypatch.setattr(vq, "_grantable", lambda _s, _w: GRANTS)
    reset_cache()
    yield path
    reset_cache()


def _oracle(path: Path, sql: str) -> list[dict[str, Any]]:
    con = duckdb.connect(str(path), read_only=True)
    try:
        rel = con.execute(sql)
        cols = [d[0] for d in rel.description]
        return [dict(zip(cols, row, strict=True)) for row in rel.fetchall()]
    finally:
        con.close()


def _mapped(path: Path) -> dict[str, Any]:
    return schema_map(path, GRANTS, dialect="duckdb", space_id="s", ontology_items=None)


def _join_why(path: Path, sql: str) -> str | None:
    why, _bases = _evaluate_join_and_union(sql, space_id="s", mapped=_mapped(path))
    return why


def _contract_why(sql: str) -> str | None:
    return unverified_join_reason(sql, _onto(), [], columns_of=_COLUMNS)


def test_the_attack_sql_really_returns_the_wrong_figures(lake: Path) -> None:
    """Pin the two holes: the statements run and the figures are wrong."""
    times = _oracle(lake, SCALAR_TIMES)
    truth = _oracle(lake, "SELECT SUM(quantity_kg) AS total FROM inventory")
    assert times == [{"total": WRONG_TIMES}], times
    assert truth == [{"total": TRUE_TOTAL}], truth
    assert WRONG_TIMES != TRUE_TOTAL

    mismatch = _oracle(lake, MISMATCHED_IN)
    locations = _oracle(lake, "SELECT COUNT(*) AS n FROM locations")
    assert mismatch == [{"n": WRONG_IN}], mismatch
    assert locations == [{"n": TRUE_LOCATIONS}], locations
    assert WRONG_IN != TRUE_LOCATIONS


@pytest.mark.parametrize("sql", [SCALAR_TIMES, SCALAR_TIMES_CTE])
def test_scalar_times_count_is_refused_on_the_plain_gate(lake: Path, sql: str) -> None:
    why = _join_why(lake, sql)
    assert why is not None and why.startswith("unverified_join:"), (sql, why)


@pytest.mark.parametrize("sql", [SCALAR_TIMES, SCALAR_TIMES_CTE])
def test_scalar_times_count_is_refused_on_the_contract_gate(sql: str) -> None:
    why = _contract_why(sql)
    assert why is not None and why.startswith("unverified_join:"), (sql, why)


@pytest.mark.parametrize("sql", [MISMATCHED_IN, MISMATCHED_IN_TWO_TABLE, MISMATCHED_IN_CTE])
def test_mismatched_in_is_refused_on_the_plain_gate(lake: Path, sql: str) -> None:
    why = _join_why(lake, sql)
    assert why is not None and why.startswith("unverified_join:"), (sql, why)


@pytest.mark.parametrize("sql", [MISMATCHED_IN, MISMATCHED_IN_TWO_TABLE, MISMATCHED_IN_CTE])
def test_mismatched_in_is_refused_on_the_contract_gate(sql: str) -> None:
    why = _contract_why(sql)
    assert why is not None and why.startswith("unverified_join:"), (sql, why)


@pytest.mark.parametrize("sql", [*FTBD132_PLAIN, MATCHING_IN_ONE, MATCHING_IN_TWO])
def test_ftbd132_and_matching_in_still_pass_the_plain_gate(lake: Path, sql: str) -> None:
    why = _join_why(lake, sql)
    assert why is None, (sql, why)
    rows = _oracle(lake, sql)
    assert rows, sql
    if sql == MATCHING_IN_ONE:
        assert rows[0]["n"] == TRUE_LOCATIONS, rows
    if sql == MATCHING_IN_TWO:
        assert rows[0]["n"] == 7, rows


@pytest.mark.parametrize("sql", [*FTBD132_CONTRACT, MATCHING_IN_TWO])
def test_ftbd132_and_matching_in_still_pass_the_contract_gate(sql: str) -> None:
    why = _contract_why(sql)
    assert why is None, (sql, why)


def _ask(lake: Path, sql: str, figure: float, question: str) -> dict[str, Any]:
    def step(_messages: object) -> dict[str, object]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([figure])
        if "return_answer" in tools:
            return _answer(f"The figure is {figure}.", (figure,))
        return _use("run_sql", {"sql": sql}, "1")

    script = Script([step] * 8)
    return run_plain(
        question,
        warehouse=lake,
        grantable=GRANTS,
        dialect="duckdb",
        space_id="s",
        chat=script,
    )


@pytest.mark.parametrize(
    ("sql", "wrong", "question"),
    [
        (SCALAR_TIMES, WRONG_TIMES, "What is the total inventory quantity?"),
        (MISMATCHED_IN, float(WRONG_IN), "How many locations are there?"),
    ],
)
def test_plain_path_does_not_serve_the_wrong_figure(
    lake: Path, sql: str, wrong: float, question: str
) -> None:
    env = _ask(lake, sql, wrong, question)
    inner = env.get("envelope") if isinstance(env.get("envelope"), dict) else env
    assert_envelope_valid(inner)
    assert env["abstained"] is True, env.get("text")
    assert not env.get("rows"), env.get("rows")
    text = str(env.get("text") or "")
    assert str(int(wrong)) not in text, text
    if wrong == WRONG_TIMES:
        assert "55230" not in text, text


@pytest.mark.parametrize("sql", [SCALAR_TIMES, MISMATCHED_IN])
def test_gated_sql_refuses_both_holes(lake: Path, sql: str) -> None:
    with pytest.raises(ValueError, match="unverified_join"):
        vq.run_gated_sql(
            sql=sql,
            space_id="s",
            path=lake,
            dialect="duckdb",
            model_checks=True,
        )


def test_gated_sql_still_serves_a_matching_in(lake: Path) -> None:
    out = vq.run_gated_sql(
        sql=MATCHING_IN_TWO,
        space_id="s",
        path=lake,
        dialect="duckdb",
        model_checks=True,
    )
    assert out["rows"] == [{"n": 7}]
