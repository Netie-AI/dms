# ruff: noqa: E501
"""Join checks run per sqlglot scope. A CTE or a set operation is not a blanket refusal.

A CTE over a verified many-to-one link passes. A CTE that fans out refuses.
A UNION of two safe branches passes. A filter in a LEFT JOIN ON asks back
with that SQL and serves nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
import test_onto_derive_01 as od
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor.envelope import assert_envelope_valid
from dms_executor.space_ontology import set_ontology_store, unverified_join_reason

_Q = "How many schools are there?"


def _safe_count_inside() -> str:
    return (
        "WITH c AS ("
        f"SELECT COUNT(*) AS school_count FROM {od.SCHOOLS} s "
        f"JOIN {od.DISTRICTS} d ON s.district_id = d.district_id "
        "WHERE d.name = 'North') "
        "SELECT school_count FROM c"
    )


def _safe_count_outside() -> str:
    return (
        "WITH c AS ("
        f"SELECT s.school_id FROM {od.SCHOOLS} s "
        f"JOIN {od.DISTRICTS} d ON s.district_id = d.district_id "
        "WHERE d.name = 'North') "
        "SELECT COUNT(*) AS school_count FROM c"
    )


def _safe_union() -> str:
    branch = (
        f"SELECT COUNT(*) AS n FROM {od.SCHOOLS} s "
        f"JOIN {od.DISTRICTS} d ON s.district_id = d.district_id WHERE d.name = "
    )
    return branch + "'North' UNION ALL " + branch + "'South'"


def _wrap(sql: str, layers: int) -> str:
    wrapped = sql
    for _ in range(layers):
        wrapped = f"({wrapped})"
    return wrapped


def _unjoined_union(op: str, layers: int) -> str:
    left = _wrap(f"SELECT school_id FROM {od.SCHOOLS}", layers)
    right = _wrap(f"SELECT district_id FROM {od.DISTRICTS}", layers)
    return f"{left} {op} {right}"


def _distinct_parent_fan() -> str:
    return (
        "WITH c AS ("
        f"SELECT DISTINCT d.district_id, s.school_id FROM {od.SCHOOLS} s "
        f"JOIN {od.DISTRICTS} d ON s.district_id = d.district_id) "
        "SELECT SUM(CAST(district_id AS INTEGER)) AS total FROM c"
    )


def _distinct_grain_only() -> str:
    return (
        "WITH c AS ("
        f"SELECT DISTINCT s.school_id FROM {od.SCHOOLS} s "
        f"JOIN {od.DISTRICTS} d ON s.district_id = d.district_id "
        "WHERE d.name = 'North') "
        "SELECT COUNT(*) AS school_count FROM c"
    )


def _overlapping_union() -> str:
    one = (
        f"SELECT COUNT(*) AS n FROM {od.SCHOOLS} s "
        f"JOIN {od.DISTRICTS} d ON s.district_id = d.district_id WHERE d.name = 'North'"
    )
    return f"{one} UNION ALL {one}"


def _left_filter() -> str:
    return (
        f"SELECT COUNT(*) AS n FROM {od.SCHOOLS} s "
        f"LEFT JOIN {od.DISTRICTS} d ON s.district_id = d.district_id AND d.name = 'North'"
    )


def _carried_fan() -> str:
    return (
        "WITH c AS ("
        f"SELECT d.district_id, s.school_id FROM {od.SCHOOLS} s "
        f"JOIN {od.DISTRICTS} d ON s.district_id = d.district_id) "
        "SELECT SUM(CAST(district_id AS INTEGER)) AS total FROM c"
    )


def _open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[od._Space, Any]:
    prev = set_ontology_store(OntologyStore())
    return od._space(tmp_path, monkeypatch, od.make_minter(monkeypatch)), prev


def _why(rig: od._Space):
    from dms_executor.space_ontology import load_space_ontology, relation_columns

    onto = load_space_ontology(rig.space_id)
    assert onto is not None
    con = duckdb.connect(str(rig.lake))
    try:
        violations = onto.verify(con)
    finally:
        con.close()
    cols = relation_columns(onto, rig.lake)

    def why(sql: str) -> str | None:
        return unverified_join_reason(sql, onto, violations, columns_of=cols)

    return why


def test_cte_and_union_scopes_keep_the_join_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, prev = _open(tmp_path, monkeypatch)
    try:
        why = _why(rig)
        flat = od._oracle(rig.lake, od.VERIFIED_SQL)
        for sql in (_safe_count_inside(), _safe_count_outside()):
            assert why(sql) is None, (sql, why(sql))
            assert od._oracle(rig.lake, sql) == flat

        union = _safe_union()
        assert why(union) is None, why(union)
        north = (
            f"SELECT COUNT(*) AS n FROM {od.SCHOOLS} s "
            f"JOIN {od.DISTRICTS} d ON s.district_id = d.district_id WHERE d.name = 'North'"
        )
        south = north.replace("'North'", "'South'")
        assert od._oracle(rig.lake, union) == od._oracle(rig.lake, north) + od._oracle(
            rig.lake, south
        )

        fan = od.JOIN_HOLE_SHAPES["s1_cte_self_join_on"]
        assert why(fan["sql"]) == fan["reason"]
        carried = _carried_fan()
        carried_why = why(carried) or ""
        assert carried_why.startswith("unverified_join:fan_trap") or carried_why.startswith(
            "unverified_join:parent_rows_repeat"
        ), carried_why
        assert od._oracle(rig.lake, carried) != od._oracle(
            rig.lake, f"SELECT SUM(CAST(district_id AS INTEGER)) AS total FROM {od.DISTRICTS}"
        )

        assert why(_left_filter()) == "unverified_join:left_join_reconfirm"
        parenthesized = f"({_safe_union().replace(' UNION ALL ', ') UNION ALL (')})"
        assert why(parenthesized) is None, why(parenthesized)
    finally:
        set_ontology_store(prev)


def test_overlapping_union_all_of_verified_joins_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, prev = _open(tmp_path, monkeypatch)
    try:
        one = (
            f"SELECT COUNT(*) AS n FROM {od.SCHOOLS} s "
            f"JOIN {od.DISTRICTS} d ON s.district_id = d.district_id WHERE d.name = 'North'"
        )
        sql = _overlapping_union()
        assert (_why(rig)(sql) or "").startswith("unverified_join:union_all_overlap")
        assert od._oracle(rig.lake, sql) != od._oracle(rig.lake, one)
    finally:
        set_ontology_store(prev)


def test_distinct_keeps_a_repeated_parent_column_and_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, prev = _open(tmp_path, monkeypatch)
    try:
        sql = _distinct_parent_fan()
        reason = _why(rig)(sql) or ""
        assert reason.startswith("unverified_join:fan_trap") or reason.startswith(
            "unverified_join:parent_rows_repeat"
        ), reason
        once = f"SELECT SUM(CAST(district_id AS INTEGER)) AS total FROM {od.DISTRICTS}"
        assert od._oracle(rig.lake, sql) != od._oracle(rig.lake, once)
    finally:
        set_ontology_store(prev)


def test_distinct_on_the_grain_key_only_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, prev = _open(tmp_path, monkeypatch)
    try:
        sql = _distinct_grain_only()
        assert _why(rig)(sql) is None
        assert od._oracle(rig.lake, sql) == od._oracle(rig.lake, od.VERIFIED_SQL)
    finally:
        set_ontology_store(prev)


@pytest.mark.parametrize("op", ["UNION", "UNION ALL"])
@pytest.mark.parametrize("layers", [1, 2], ids=["paren", "nested"])
def test_parenthesized_union_of_unjoined_tables_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, op: str, layers: int
) -> None:
    rig, prev = _open(tmp_path, monkeypatch)
    try:
        why = _why(rig)(_unjoined_union(op, layers)) or ""
        assert why.startswith("unverified_join:cross_product"), why
        assert od.SCHOOLS in why and od.DISTRICTS in why
    finally:
        set_ontology_store(prev)


def test_left_join_filter_asks_back_with_the_sql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, prev = _open(tmp_path, monkeypatch)
    try:
        sql = _left_filter()
        env = rig.ask(_Q, {"query_sql": sql, "plan_source": "ontology_plan"})
        assert_envelope_valid(env)
        assert env["badge"] == "ABSTAIN", (env["badge"], env.get("text"))
        assert env["abstained"] is True
        assert env["rows"] == []
        assert env["values"] == []
        offer = env.get("reconfirm")
        assert isinstance(offer, dict), env.get("text")
        assert offer.get("definition") == sql
        blob = " ".join(str(offer.get(key) or "") for key in ("reason_code", "why"))
        assert "left_join_reconfirm" in blob
        assert sql not in (env.get("sql_used") or "")
        assert sql not in rig.cortex.executed
    finally:
        set_ontology_store(prev)
