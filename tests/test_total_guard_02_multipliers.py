# ruff: noqa: E501 - the SQL shapes read best one per line
"""TOTAL-GUARD-01 follow-up: every way to multiply one table's rows, at the envelope.

The #529 adversary round (salvage row 3) found row generators that multiply one
table's rows with no second relation in any FROM; on main ``ec1c2f57`` eleven
of them served 214 for a true 107 as ``L2_VALIDATED``. TOTAL-GUARD-01 (#714)
owns that class in ``dms_executor.total_guard``. This file pins the #529 shapes
and every other multiplier the north-star lane listed (range and generate_series
in FROM and LATERAL, a VALUES cross join, a comma self-join, UNION ALL of one
table, string_split / str_split / json_keys / list_transform / list_apply / a
list comprehension fed to unnest, json_each and json_tree in FROM, and a macro
stored in the lake wrapping any of them).

One shape got past #714's head 918a126c: a scalar macro stored in the lake.
``twice(x) AS unnest([x, x])`` is not in the engine's own catalog, so the guard
read it as a plain scalar and the derived table's rows doubled unseen. Now a
function the engine cannot bind fails closed (``unproven_function``). Its cost,
named below: a lake macro that adds no rows abstains too.

Every case posts ``POST /v1/chat/ask`` through the generate, extract-loop and
contract ``sql_used`` doors and asserts the envelope (rules 10/10a): ABSTAIN,
no rows, no values, neither figure in the text, nothing submitted, and the
guard's own reason. The Cortex fake runs the SQL on the lake, so each wrong
figure is real.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
import test_onto_derive_01 as od
import test_total_guard_01 as tg
from cortex_client.models import AskResponse
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor.manifest import ManifestMinter
from dms_executor.total_guard import repeated_input_reason
from test_onto_derive_01 import minter, store  # noqa: F401 - fixtures

T = tg.T
N = tg.N
TRUE = tg.TRUE
GENERATOR = tg.GENERATOR
SELF_JOIN = tg.SELF_JOIN
SET_OP = tg.SET_OP
UNPROVEN_FN = "unproven_function_under_aggregate"

_DERIVED = f"SELECT SUM(n) AS total FROM (SELECT {N} AS n, {{gen}} AS u FROM {T})"

#: Macros stored in the lake before the ask: what a customer's own DuckDB file can hold.
LAKE_MACROS = (
    "CREATE OR REPLACE MACRO twice(x) AS unnest([x, x])",
    "CREATE OR REPLACE MACRO parts(s) AS unnest(string_split(s, ','))",
    "CREATE OR REPLACE MACRO two_rows() AS TABLE SELECT * FROM range(2)",
    "CREATE OR REPLACE MACRO plus0(x) AS x + 0",
)

#: name -> (sql, wrong figure the statement returns, the guard's reason)
MULTIPLIERS: dict[str, tuple[str, int, str]] = {
    # The #529 row generators (salvage row 3).
    "unlist": (_DERIVED.format(gen="unlist([1, 2])"), 214, GENERATOR),
    "unlist_mixed_case": (_DERIVED.format(gen="Unlist([1, 2])"), 214, GENERATOR),
    "generate_subscripts": (_DERIVED.format(gen="generate_subscripts([1, 2], 1)"), 214, GENERATOR),
    "regexp_split_to_table": (
        _DERIVED.format(gen="regexp_split_to_table('a,b', ',')"),
        214,
        GENERATOR,
    ),
    "unnest_method_call": (_DERIVED.format(gen="[1, 2].unnest()"), 214, GENERATOR),
    "unnest_pg_catalog": (_DERIVED.format(gen="pg_catalog.unnest([1, 2])"), 214, GENERATOR),
    "unnest_schema_qualified": (_DERIVED.format(gen="main.unnest([1, 2])"), 214, GENERATOR),
    "unnest_projection": (_DERIVED.format(gen="UNNEST([1, 2])"), 214, GENERATOR),
    "unlist_in_order_by": (
        f"SELECT SUM(n) AS total FROM (SELECT {N} AS n FROM {T} ORDER BY unlist([1, 2]))",
        214,
        GENERATOR,
    ),
    "unnest_in_order_by": (
        f"SELECT SUM(n) AS total FROM (SELECT {N} AS n FROM {T} ORDER BY UNNEST([1, 2]))",
        214,
        GENERATOR,
    ),
    "recursive_cte_beside_the_table": (
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 3) "
        f"SELECT SUM(CAST(o.students AS INTEGER)) AS total FROM {T} o, r",
        321,
        SET_OP,
    ),
    # The north-star list.
    "range_in_from": (f"SELECT SUM({N}) AS total FROM {T}, range(2)", 214, GENERATOR),
    "generate_series_cross_join": (
        f"SELECT SUM({N}) AS total FROM {T} CROSS JOIN generate_series(1, 2)",
        214,
        GENERATOR,
    ),
    "lateral_generate_series": (
        f"SELECT SUM({N}) AS total FROM {T}, LATERAL generate_series(1, 2)",
        214,
        GENERATOR,
    ),
    "lateral_range_subquery": (
        f"SELECT SUM({N}) AS total FROM {T}, LATERAL (SELECT * FROM range(2))",
        214,
        GENERATOR,
    ),
    "values_cross_join": (
        f"SELECT SUM({N}) AS total FROM {T} CROSS JOIN (VALUES (1), (2)) v(k)",
        214,
        GENERATOR,
    ),
    "self_join_comma": (
        f"SELECT SUM(CAST(a.students AS INTEGER)) AS total FROM {T} a, {T} b",
        428,
        SELF_JOIN,
    ),
    "union_all_same_table": (
        f"SELECT SUM(s) AS total FROM (SELECT {N} AS s FROM {T} UNION ALL SELECT {N} AS s FROM {T})",
        214,
        SET_OP,
    ),
    "unnest_string_split": (
        _DERIVED.format(gen="unnest(string_split('a,b', ','))"),
        214,
        GENERATOR,
    ),
    "unnest_str_split": (_DERIVED.format(gen="unnest(str_split('a,b', ','))"), 214, GENERATOR),
    "json_each_in_from": (
        f"SELECT SUM({N}) AS total FROM {T}, json_each('[1, 2]')",
        214,
        GENERATOR,
    ),
    "json_tree_in_from": (
        f"SELECT SUM({N}) AS total FROM {T}, json_tree('[1, 2]')",
        321,
        GENERATOR,
    ),
    "unnest_json_keys": (
        _DERIVED.format(gen="""unnest(json_keys('{"a": 1, "b": 2}'))"""),
        214,
        GENERATOR,
    ),
    "unnest_list_transform": (
        _DERIVED.format(gen="unnest(list_transform([1, 2], x -> x))"),
        214,
        GENERATOR,
    ),
    "unnest_list_apply": (
        _DERIVED.format(gen="unnest(list_apply([1, 2], x -> x))"),
        214,
        GENERATOR,
    ),
    "unnest_list_comprehension": (
        _DERIVED.format(gen="unnest([x for x in [1, 2]])"),
        214,
        GENERATOR,
    ),
    "lake_macro_over_unnest": (_DERIVED.format(gen="twice(1)"), 214, UNPROVEN_FN),
    "lake_macro_over_string_split": (_DERIVED.format(gen="parts('a,b')"), 214, UNPROVEN_FN),
    "lake_table_macro_in_from": (f"SELECT SUM({N}) AS total FROM {T}, two_rows()", 214, GENERATOR),
}

#: The cost of failing closed on a function the engine cannot bind: correct, and abstains.
NEWLY_ABSTAIN: dict[str, tuple[str, int, str]] = {
    "lake_macro_that_adds_no_row": (
        f"SELECT SUM(n) AS total FROM (SELECT plus0({N}) AS n FROM {T})",
        TRUE,
        UNPROVEN_FN,
    ),
}


def _ask(
    door: str,
    sql: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,  # noqa: F811
) -> tuple[od._Space, dict[str, Any]]:
    """``tg._ask`` with the lake macros stored first."""
    if door == "loop":
        monkeypatch.setenv("DMS_CLOOP_B", "1")
        monkeypatch.setenv("DMS_LANE_ONTOLOGY_RANKED", "0")
    rig = od._space(tmp_path, monkeypatch, minter)
    for path in {rig.lake, rig.cortex.warehouse}:
        con = duckdb.connect(str(path))
        try:
            for ddl in LAKE_MACROS:
                con.execute(ddl)
        finally:
            con.close()
    if door != "contract":
        return rig, rig.ask(tg.Q, {"query_sql": sql, "plan_source": "ontology_plan"})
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
    env = rig.ask(tg.Q, {})
    assert rig.cortex.asks, "the contract ask was not reached"
    return rig, env


@pytest.mark.parametrize("door", tg.DOORS)
@pytest.mark.parametrize("name", sorted(MULTIPLIERS))
def test_a_multiplied_total_is_never_served(
    name: str,
    door: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,  # noqa: F811
    store: OntologyStore,  # noqa: F811
) -> None:
    sql, wrong, why = MULTIPLIERS[name]
    rig, env = _ask(door, sql, tmp_path, monkeypatch, minter)
    # The danger is real: the statement runs and returns the wrong figure.
    assert od._oracle(rig.lake, sql) == [{"total": wrong}], name
    assert od._oracle(rig.lake, tg.TRUE_SQL) == [{"total": TRUE}]
    if door == "contract" and env.get("answer_id") == "ans_sql_refused":
        _refused_by_the_grant_gate(env, rig, sql, why, (wrong, TRUE))
        return
    tg._assert_refused_by_the_rule(env, rig, sql, why, (wrong, TRUE))


def _refused_by_the_grant_gate(
    env: dict[str, Any], rig: od._Space, sql: str, why: str, figures: tuple[int, ...]
) -> None:
    """A table function in FROM (``range``, ``json_each``, a lake table macro) on
    the contract door: the grant gate reads it as an ungranted relation and
    refuses before the class rule runs. Nothing ran, no figure is shown, and the
    class rule would refuse the same statement for its own reason."""
    assert env["badge"] == "ABSTAIN", env.get("text")
    assert env["abstained"] is True
    assert env["rows"] == [] and env["values"] == []
    assert env["sql_used"] is None
    text = str(env.get("text") or "")
    for figure in figures:
        assert str(figure) not in text, (figure, text)
    assert "validate:sql_relation_not_granted" in od._reasons(env), env.get("assumptions")
    assert rig.cortex.executed == [], "refused SQL reached Cortex submit"
    assert (repeated_input_reason(sql) or "").startswith(f"repeated_input:{why}")


@pytest.mark.parametrize("door", tg.DOORS)
@pytest.mark.parametrize("name", sorted(NEWLY_ABSTAIN))
def test_a_correct_lake_macro_abstains_named(
    name: str,
    door: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,  # noqa: F811
    store: OntologyStore,  # noqa: F811
) -> None:
    """Named cost: on 918a126c this served 107 ``L2_VALIDATED``, which is correct.

    The guard cannot see a lake macro's body, so it cannot tell this one from
    ``twice``; it abstains with the reason, never a figure.
    """
    sql, figure, why = NEWLY_ABSTAIN[name]
    rig, env = _ask(door, sql, tmp_path, monkeypatch, minter)
    assert od._oracle(rig.lake, sql) == [{"total": figure}]
    tg._assert_refused_by_the_rule(env, rig, sql, why, (figure,))
