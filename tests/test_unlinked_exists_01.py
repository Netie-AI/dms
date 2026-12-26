# ruff: noqa: E501
"""Unlinked EXISTS on a second table served a wrong total.

An ``EXISTS`` (or ``NOT EXISTS``) whose WHERE never names the outer row is one
constant TRUE or FALSE. It is not a filter. On main ``dbfcf1c`` both join
gates let it through:

* the default plain path served 7 for a true 2
* generate, extract-loop, contract ``sql_used`` and held Yes served 4 for a
  true 3 (schools in North)

Must-fail on that parent: each attack below really returns the wrong figure,
and the envelope served it. After the fix every door refuses
``unverified_join`` and does not state the figure. A correlated EXISTS on a
verified link, and a correct join, still answer.

No held-out pack text. No live model: the generate leg returns the SQL.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
import test_onto_derive_01 as od
from cortex_client.models import AskResponse
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import _evaluate_join_and_union, reset_cache, run_plain, schema_map
from dms_executor.space_ontology import (
    load_space_ontology,
    relation_columns,
    set_ontology_store,
    unverified_join_reason,
)
from dms_executor.verified_queries import run_gated_sql
from test_plain_path_01 import Script, _answer, _quantities, _use

DOORS = ("generate", "loop", "contract")
S, D = od.SCHOOLS, od.DISTRICTS
NORTH_Q = od.VERIFIED_Q
UNLINKED_SCHOOLS = (
    f"SELECT COUNT(*) AS school_count FROM {S} s WHERE EXISTS "
    f"(SELECT 1 FROM {D} d WHERE d.name = 'North')"
)
NOT_EXISTS_SCHOOLS = (
    f"SELECT COUNT(*) AS school_count FROM {S} s WHERE NOT EXISTS "
    f"(SELECT 1 FROM {D} d WHERE d.name = 'East')"
)
UNFILTERED_EXISTS = f"SELECT COUNT(*) AS school_count FROM {S} s WHERE EXISTS (SELECT 1 FROM {D} d)"
CORRELATED_SCHOOLS = (
    f"SELECT COUNT(*) AS school_count FROM {S} s WHERE EXISTS "
    f"(SELECT 1 FROM {D} d WHERE d.district_id = s.district_id AND d.name = 'North')"
)
UNLINKED_SCHOOL_SHAPES = {
    "exists_filtered": UNLINKED_SCHOOLS,
    "not_exists_filtered": NOT_EXISTS_SCHOOLS,
    "exists_unfiltered": UNFILTERED_EXISTS,
    "exists_beside_a_filter": (
        f"SELECT COUNT(*) AS school_count FROM {S} s WHERE s.name <> 'Zed' AND EXISTS "
        f"(SELECT 1 FROM {D} d WHERE d.name = 'North')"
    ),
    "exists_same_table": (
        f"SELECT COUNT(*) AS school_count FROM {S} s WHERE EXISTS "
        f"(SELECT 1 FROM {S} s2 WHERE s2.district_id = '1')"
    ),
    "exists_wrapped_scalar": (
        f"SELECT COUNT(*) AS school_count FROM {S} s WHERE (SELECT EXISTS "
        f"(SELECT 1 FROM {D} d WHERE d.name = 'North'))"
    ),
    "exists_double_wrapped": (
        f"SELECT COUNT(*) AS school_count FROM {S} s WHERE (SELECT (SELECT EXISTS "
        f"(SELECT 1 FROM {D} d WHERE d.name = 'North')))"
    ),
    "exists_wrapped_not": (
        f"SELECT COUNT(*) AS school_count FROM {S} s WHERE (SELECT NOT EXISTS "
        f"(SELECT 1 FROM {D} d WHERE d.name = 'East'))"
    ),
    "exists_fromless": f"SELECT COUNT(*) AS school_count FROM {S} s WHERE EXISTS (SELECT 1)",
    "exists_case_when": (
        f"SELECT COUNT(*) AS school_count FROM {S} s WHERE (SELECT CASE WHEN EXISTS "
        f"(SELECT 1 FROM {D} d WHERE d.name = 'North') THEN TRUE ELSE FALSE END)"
    ),
    "exists_and_true": (
        f"SELECT COUNT(*) AS school_count FROM {S} s WHERE (SELECT EXISTS "
        f"(SELECT 1 FROM {D} d WHERE d.name = 'North') AND TRUE)"
    ),
    "exists_or_false": (
        f"SELECT COUNT(*) AS school_count FROM {S} s WHERE (SELECT EXISTS "
        f"(SELECT 1 FROM {D} d WHERE d.name = 'North') OR FALSE)"
    ),
    "exists_is_true": (
        f"SELECT COUNT(*) AS school_count FROM {S} s WHERE (SELECT EXISTS "
        f"(SELECT 1 FROM {D} d WHERE d.name = 'North') IS TRUE)"
    ),
}
WRAPPED_CORRELATED_SCHOOLS = (
    f"SELECT COUNT(*) AS school_count FROM {S} s WHERE (SELECT EXISTS "
    f"(SELECT 1 FROM {D} d WHERE d.district_id = s.district_id AND d.name = 'North'))"
)
DOUBLE_WRAPPED_CORRELATED_SCHOOLS = (
    f"SELECT COUNT(*) AS school_count FROM {S} s WHERE (SELECT (SELECT EXISTS "
    f"(SELECT 1 FROM {D} d WHERE d.district_id = s.district_id AND d.name = 'North')))"
)
CASE_CORRELATED_SCHOOLS = (
    f"SELECT COUNT(*) AS school_count FROM {S} s WHERE (SELECT CASE WHEN EXISTS "
    f"(SELECT 1 FROM {D} d WHERE d.district_id = s.district_id AND d.name = 'North') "
    "THEN TRUE ELSE FALSE END)"
)

EMP_UNLINKED = (
    "SELECT COUNT(*) AS n FROM emp e WHERE EXISTS "
    "(SELECT 1 FROM dept d WHERE d.dept_name = 'North')"
)
EMP_NOT_EXISTS = (
    "SELECT COUNT(*) AS n FROM emp e WHERE NOT EXISTS "
    "(SELECT 1 FROM dept d WHERE d.dept_name = 'West')"
)
EMP_CORRELATED = (
    "SELECT COUNT(*) AS n FROM emp e WHERE EXISTS "
    "(SELECT 1 FROM dept d WHERE d.dept_id = e.dept_id AND d.dept_name = 'North')"
)
EMP_JOIN = (
    "SELECT COUNT(*) AS n FROM emp e JOIN dept d ON e.dept_id = d.dept_id "
    "WHERE d.dept_name = 'North'"
)
EMP_IN = (
    "SELECT COUNT(*) AS n FROM emp e WHERE e.dept_id IN "
    "(SELECT dept_id FROM dept WHERE dept_name = 'North')"
)
EMP_SAME_UNLINKED = (
    "SELECT COUNT(*) AS n FROM emp e WHERE EXISTS "
    "(SELECT 1 FROM emp e2 WHERE e2.dept_id = 1)"
)
EMP_SAME_CORRELATED = (
    "SELECT COUNT(*) AS n FROM emp e WHERE EXISTS "
    "(SELECT 1 FROM emp e2 WHERE e2.emp_id = e.emp_id AND e2.dept_id = 1)"
)
EMP_WRAPPED = (
    "SELECT COUNT(*) AS n FROM emp e WHERE (SELECT EXISTS "
    "(SELECT 1 FROM dept d WHERE d.dept_name = 'North'))"
)
EMP_WRAPPED_CORRELATED = (
    "SELECT COUNT(*) AS n FROM emp e WHERE (SELECT EXISTS "
    "(SELECT 1 FROM dept d WHERE d.dept_id = e.dept_id AND d.dept_name = 'North'))"
)
EMP_DOUBLE_WRAPPED = (
    "SELECT COUNT(*) AS n FROM emp e WHERE (SELECT (SELECT EXISTS "
    "(SELECT 1 FROM dept d WHERE d.dept_name = 'North')))"
)
EMP_WRAPPED_NOT = (
    "SELECT COUNT(*) AS n FROM emp e WHERE (SELECT NOT EXISTS "
    "(SELECT 1 FROM dept d WHERE d.dept_name = 'West'))"
)
EMP_FROMLESS = "SELECT COUNT(*) AS n FROM emp e WHERE EXISTS (SELECT 1)"
EMP_DOUBLE_WRAPPED_CORRELATED = (
    "SELECT COUNT(*) AS n FROM emp e WHERE (SELECT (SELECT EXISTS "
    "(SELECT 1 FROM dept d WHERE d.dept_id = e.dept_id AND d.dept_name = 'North')))"
)
EMP_CASE_EXISTS = (
    "SELECT COUNT(*) AS n FROM emp e WHERE (SELECT CASE WHEN EXISTS "
    "(SELECT 1 FROM dept d WHERE d.dept_name = 'North') THEN TRUE ELSE FALSE END)"
)
EMP_EXISTS_AND = (
    "SELECT COUNT(*) AS n FROM emp e WHERE (SELECT EXISTS "
    "(SELECT 1 FROM dept d WHERE d.dept_name = 'North') AND TRUE)"
)
EMP_EXISTS_OR = (
    "SELECT COUNT(*) AS n FROM emp e WHERE (SELECT EXISTS "
    "(SELECT 1 FROM dept d WHERE d.dept_name = 'North') OR FALSE)"
)
EMP_EXISTS_IS = (
    "SELECT COUNT(*) AS n FROM emp e WHERE (SELECT EXISTS "
    "(SELECT 1 FROM dept d WHERE d.dept_name = 'North') IS TRUE)"
)
EMP_CASE_CORRELATED = (
    "SELECT COUNT(*) AS n FROM emp e WHERE (SELECT CASE WHEN EXISTS "
    "(SELECT 1 FROM dept d WHERE d.dept_id = e.dept_id AND d.dept_name = 'North') "
    "THEN TRUE ELSE FALSE END)"
)
PLAIN_UNLINKED = (
    EMP_UNLINKED,
    EMP_NOT_EXISTS,
    EMP_SAME_UNLINKED,
    EMP_WRAPPED,
    EMP_DOUBLE_WRAPPED,
    EMP_WRAPPED_NOT,
    EMP_FROMLESS,
    EMP_CASE_EXISTS,
    EMP_EXISTS_AND,
    EMP_EXISTS_OR,
    EMP_EXISTS_IS,
)
PLAIN_TIED = (
    EMP_CORRELATED,
    EMP_JOIN,
    EMP_IN,
    EMP_SAME_CORRELATED,
    EMP_WRAPPED_CORRELATED,
    EMP_DOUBLE_WRAPPED_CORRELATED,
    EMP_CASE_CORRELATED,
)


def _open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[od._Space, Any]:
    minter = od.make_minter(monkeypatch)
    prev = set_ontology_store(OntologyStore())
    return od._space(tmp_path, monkeypatch, minter), prev


def _join_why(rig: od._Space, sql: str) -> str | None:
    onto = load_space_ontology(rig.space_id)
    assert onto is not None
    from dms_executor.demo_warehouse import connect_serving

    con = connect_serving(Path(rig.lake))
    try:
        violations = onto.verify(con)
    finally:
        con.close()
    cols = relation_columns(onto, rig.lake)
    return unverified_join_reason(sql, onto, violations, columns_of=cols)


def _ask(
    door: str,
    sql: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    question: str = NORTH_Q,
) -> tuple[od._Space, dict[str, Any]]:
    if door == "loop":
        monkeypatch.setenv("DMS_CLOOP_B", "1")
        monkeypatch.setenv("DMS_LANE_ONTOLOGY_RANKED", "0")
    rig, _prev = _open(tmp_path, monkeypatch)
    if door != "contract":
        return rig, rig.ask(question, {"query_sql": sql, "plan_source": "ontology_plan"})
    rows = od._oracle(rig.lake, sql)
    figure = next(iter(rows[0].values())) if rows else None

    def _contract(req: Any) -> AskResponse:
        rig.cortex.asks.append(req)
        return AskResponse(
            answer=f"The total is {figure}.",
            abstained=False,
            badge="generated",
            route="generated",
            sql_used=sql,
            rows=rows,
        )

    monkeypatch.setattr(rig.cortex, "ask", _contract)
    env = rig.ask(question, {})
    assert rig.cortex.asks, "the contract ask was not reached"
    return rig, env


def _assert_refused(env: dict[str, Any], *, wrong: int, sql: str, rig: od._Space) -> str:
    assert_envelope_valid(env)
    assert env["badge"] == "ABSTAIN" and env["abstained"] is True, (
        env["badge"],
        env.get("text"),
        env.get("assumptions"),
    )
    assert env["rows"] == [] and env["values"] == []
    text = str(env.get("text") or "")
    blob = od._reasons(env) + " " + text
    assert "unverified_join" in blob, blob
    assert f"school_count={wrong}" not in text
    assert f"The total is {wrong}" not in text
    assert str(wrong) not in text, text
    assert sql not in (env.get("sql_used") or "")
    assert sql not in rig.cortex.executed
    return text


def _emp_lake(tmp_path: Path) -> Path:
    """Seven employees, two in North. Unlinked EXISTS counts all seven."""
    db = tmp_path / "emp.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE emp (emp_id INTEGER, dept_id INTEGER)")
    con.execute("INSERT INTO emp VALUES (1,1),(2,1),(3,2),(4,2),(5,3),(6,3),(7,3)")
    con.execute("CREATE TABLE dept (dept_id INTEGER PRIMARY KEY, dept_name VARCHAR)")
    con.execute("INSERT INTO dept VALUES (1,'North'),(2,'South'),(3,'East')")
    con.close()
    return db


def _emp_mapped(path: Path) -> dict[str, Any]:
    reset_cache()
    return schema_map(
        path, {"emp", "dept"}, dialect="duckdb", space_id="sp-emp", ontology_items=None
    )


def _plain(
    path: Path,
    sql: str,
    *,
    figure: int,
    question: str = "How many employees are in North?",
) -> dict[str, Any]:
    def step(_messages: object) -> dict[str, object]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([figure])
        if "return_answer" in tools:
            return _answer(f"There are {figure}.", (figure,))
        return _use("run_sql", {"sql": sql}, "1")

    script = Script([step] * 8)
    result = run_plain(
        question,
        warehouse=path,
        grantable={"emp", "dept"},
        dialect="duckdb",
        space_id="sp-emp",
        chat=script,
    )
    assert_envelope_valid(result["envelope"])
    return result


# --- rule 16 (generate / loop / contract / Yes) ---------------------------------


@pytest.mark.parametrize("name", sorted(UNLINKED_SCHOOL_SHAPES))
def test_unlinked_exists_is_uncorrelated_subquery_on_the_join_rule(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sql = UNLINKED_SCHOOL_SHAPES[name]
    rig, prev = _open(tmp_path, monkeypatch)
    try:
        assert od._oracle(rig.lake, sql) == [{"school_count": 4}]
        assert od._oracle(rig.lake, od.VERIFIED_SQL) == [{"school_count": 3}]
        assert _join_why(rig, sql) == "unverified_join:uncorrelated_subquery"
        assert _join_why(rig, CORRELATED_SCHOOLS) is None
        assert _join_why(rig, WRAPPED_CORRELATED_SCHOOLS) is None
        assert _join_why(rig, DOUBLE_WRAPPED_CORRELATED_SCHOOLS) is None
        assert _join_why(rig, CASE_CORRELATED_SCHOOLS) is None
        assert _join_why(rig, od.VERIFIED_SQL) is None
    finally:
        set_ontology_store(prev)


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize("name", sorted(UNLINKED_SCHOOL_SHAPES))
def test_unlinked_exists_abstains_on_every_ontology_door(
    name: str, door: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sql = UNLINKED_SCHOOL_SHAPES[name]
    rig, env = _ask(door, sql, tmp_path, monkeypatch)
    assert od._oracle(rig.lake, sql) == [{"school_count": 4}]
    _assert_refused(env, wrong=4, sql=sql, rig=rig)
    assert _join_why(rig, sql) == "unverified_join:uncorrelated_subquery"


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize(
    "sql",
    [
        CORRELATED_SCHOOLS,
        WRAPPED_CORRELATED_SCHOOLS,
        DOUBLE_WRAPPED_CORRELATED_SCHOOLS,
        CASE_CORRELATED_SCHOOLS,
    ],
)
def test_correlated_exists_over_the_verified_link_still_answers(
    door: str, sql: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, env = _ask(door, sql, tmp_path, monkeypatch)
    assert od._oracle(rig.lake, sql) == [{"school_count": 3}]
    assert env["badge"] == "L2_VALIDATED", (env["badge"], env.get("text"), env.get("assumptions"))
    assert env["abstained"] is False and env["rows"] == [{"school_count": 3}]
    text = str(env.get("text") or "")
    assert ("The total is 3." if door == "contract" else "school_count=3") in text, text
    assert _join_why(rig, sql) is None


@pytest.mark.parametrize("door", DOORS)
def test_the_correct_join_control_still_answers(
    door: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, env = _ask(door, od.VERIFIED_SQL, tmp_path, monkeypatch)
    assert od._oracle(rig.lake, od.VERIFIED_SQL) == [{"school_count": 3}]
    assert env["badge"] == "L2_VALIDATED"
    assert env["abstained"] is False and env["rows"] == [{"school_count": 3}]
    assert _join_why(rig, od.VERIFIED_SQL) is None


# --- default plain path ----------------------------------------------------------


def test_unlinked_exists_is_refused_by_the_plain_join_gate(tmp_path: Path) -> None:
    path = _emp_lake(tmp_path)
    con = duckdb.connect(str(path), read_only=True)
    try:
        assert con.execute(EMP_UNLINKED).fetchone() == (7,)
        assert con.execute(EMP_JOIN).fetchone() == (2,)
        assert con.execute(EMP_CORRELATED).fetchone() == (2,)
        assert con.execute(EMP_IN).fetchone() == (2,)
        assert con.execute(EMP_NOT_EXISTS).fetchone() == (7,)
        assert con.execute(EMP_SAME_UNLINKED).fetchone() == (7,)
        assert con.execute(EMP_WRAPPED).fetchone() == (7,)
        assert con.execute(EMP_DOUBLE_WRAPPED).fetchone() == (7,)
        assert con.execute(EMP_WRAPPED_NOT).fetchone() == (7,)
        assert con.execute(EMP_FROMLESS).fetchone() == (7,)
        assert con.execute(EMP_SAME_CORRELATED).fetchone() == (2,)
        assert con.execute(EMP_WRAPPED_CORRELATED).fetchone() == (2,)
        assert con.execute(EMP_DOUBLE_WRAPPED_CORRELATED).fetchone() == (2,)
        assert con.execute(EMP_CASE_EXISTS).fetchone() == (7,)
        assert con.execute(EMP_EXISTS_AND).fetchone() == (7,)
        assert con.execute(EMP_EXISTS_OR).fetchone() == (7,)
        assert con.execute(EMP_EXISTS_IS).fetchone() == (7,)
        assert con.execute(EMP_CASE_CORRELATED).fetchone() == (2,)
    finally:
        con.close()
    mapped = _emp_mapped(path)
    links = mapped.get("plausible_links") or []
    assert any(
        {str(lk["child"]).lower(), str(lk["parent"]).lower()} == {"emp", "dept"}
        and str(lk["column"]).lower() == "dept_id"
        for lk in links
    ), links
    for sql in PLAIN_UNLINKED:
        why, _bases = _evaluate_join_and_union(sql, space_id="sp-emp", mapped=mapped)
        assert why is not None, sql
        assert why.startswith("unverified_join"), (sql, why)
        assert "uncorrelated_subquery" in why, (sql, why)
    for sql in PLAIN_TIED:
        why, _bases = _evaluate_join_and_union(sql, space_id="sp-emp", mapped=mapped)
        assert why is None, (sql, why)


@pytest.mark.parametrize("sql", PLAIN_UNLINKED)
def test_unlinked_exists_does_not_serve_seven_on_the_plain_path(
    sql: str, tmp_path: Path
) -> None:
    path = _emp_lake(tmp_path)
    result = _plain(path, sql, figure=7)
    assert result["abstained"] is True, result["text"]
    assert not result.get("rows")
    assert "7" not in result["text"]
    env = result["envelope"]
    blob = " ".join(str(a) for a in env.get("assumptions") or []) + " " + result["text"]
    assert "unverified_join" in blob, blob


def test_correlated_exists_and_the_join_still_answer_two_on_the_plain_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dms_executor.verified_queries as vq

    path = _emp_lake(tmp_path)
    monkeypatch.setattr(vq, "_grantable", lambda *_a, **_k: {"emp", "dept"})
    for sql in PLAIN_UNLINKED:
        with pytest.raises(ValueError, match="unverified_join"):
            run_gated_sql(
                sql=sql, space_id="sp-emp", path=path, dialect="duckdb", model_checks=True
            )
    for sql in PLAIN_TIED:
        rows = run_gated_sql(
            sql=sql, space_id="sp-emp", path=path, dialect="duckdb", model_checks=True
        )["rows"]
        assert rows == [{"n": 2}], (sql, rows)


@pytest.mark.parametrize(
    "sql",
    (
        EMP_CORRELATED,
        EMP_SAME_CORRELATED,
        EMP_WRAPPED_CORRELATED,
        EMP_DOUBLE_WRAPPED_CORRELATED,
        EMP_CASE_CORRELATED,
    ),
)
def test_plain_path_scripted_ask_still_serves_the_tied_exists(
    sql: str, tmp_path: Path
) -> None:
    path = _emp_lake(tmp_path)
    result = _plain(path, sql, figure=2)
    assert result["abstained"] is False, result["text"]
    assert result["rows"] == [{"n": 2}]
    assert "7" not in result["text"]
