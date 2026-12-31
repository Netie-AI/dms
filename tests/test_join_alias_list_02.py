# ruff: noqa: E501, F811 - SQL reads best one per line; the imported fixtures are used by name
"""JOIN-ALIAS-LIST-01, after an independent attack (refs #277, epic #178).

The first fix asked "two tables and a list?". That missed two things and refused too much:

- The default plain path never asked. ``s(district_id, school_id) WHERE s.district_id =
  (SELECT district_id FROM districts ...)`` served 1 for a true 3 there.
- One table can be read twice. ``WITH top(n, district_id) AS (SELECT district_id, COUNT(*) ...
  LIMIT 1)`` joined back to its own table served 3 for a true 1 on every door, stored
  queries at ``L0_CERTIFIED`` too.
- A list that hides nothing was refused: a stack of two files, a grouped query under its
  own names, a daily count beside a calendar.

Every answer case posts ``POST /v1/chat/ask`` and asserts the customer envelope. Each wrong
statement is run beside the same question written with no list, so the figure it would have
served and the true one are both read from the data. No live model.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import test_connect_ask_03 as ca03
import test_connect_ask_04 as ca04
import test_demo_join_rule_01 as dj
import test_join_alias_list_01 as jal
import test_onto_derive_01 as od
from cortex_client.models import AskResponse
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor import plain_path
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from dms_executor.space_ontology import catalog_columns, column_alias_list_reason
from test_floor_stated_values_01 import _floor_space
from test_join_alias_list_01 import (  # noqa: F401 - fixtures
    NAMED,
    _abstains,
    _flags,
    _gen,
    _states,
    _stored_before,
    edu,
)
from test_onto_derive_01 import DISTRICTS, SCHOOLS, minter, store  # noqa: F401 - fixtures
from test_plain_door_guards_01 import _Model
from test_trading_company_ops import (  # noqa: F401 - fixtures
    _return_answer_reply,
    _tool_call_reply,
    rig,
    shim,
)

#: A second file of the same shape: school 5 in district 1, school 6 in district 2.
SCHOOLS_B = "bronze.public_schools_b"
Q = "How many are there?"

_STACK = f"SELECT school_id, district_id FROM {SCHOOLS} UNION ALL SELECT school_id, district_id FROM {SCHOOLS_B}"
_SMALLEST = f"SELECT district_id, COUNT(*) AS c FROM {SCHOOLS} GROUP BY district_id ORDER BY c ASC LIMIT 1"
_LARGEST = f"SELECT district_id FROM {SCHOOLS} GROUP BY district_id ORDER BY COUNT(*) DESC LIMIT 1"
_BACK = f"SELECT COUNT(*) AS n FROM {SCHOOLS} s JOIN"

#: name -> (the SQL, the same question with no list). The list makes the first one wrong.
WRONG: dict[str, tuple[str, str]] = {
    "scalar_subquery": (
        f"SELECT COUNT(*) AS n FROM {SCHOOLS} s(district_id, school_id) WHERE s.district_id = (SELECT district_id FROM {DISTRICTS} WHERE name = 'North')",
        f"SELECT COUNT(*) AS n FROM {SCHOOLS} s WHERE s.district_id = (SELECT district_id FROM {DISTRICTS} WHERE name = 'North')",
    ),
    "stack_with_a_list_on_each_arm": (
        f"SELECT COUNT(DISTINCT q.district_id) AS n FROM (SELECT district_id FROM {SCHOOLS} a(district_id, school_id) UNION ALL SELECT district_id FROM {SCHOOLS_B} b(district_id, school_id)) q",
        f"SELECT COUNT(DISTINCT q.district_id) AS n FROM ({_STACK}) q",
    ),
    "stack_under_a_swapped_list": (
        f"SELECT COUNT(DISTINCT q.district_id) AS n FROM ({_STACK}) q(district_id, school_id)",
        f"SELECT COUNT(DISTINCT q.district_id) AS n FROM ({_STACK}) q",
    ),
    "stack_whose_arms_differ_in_order": (
        f"WITH q(id, area) AS (SELECT school_id, district_id FROM {SCHOOLS} UNION ALL SELECT district_id, school_id FROM {SCHOOLS_B}) SELECT COUNT(DISTINCT area) AS n FROM q",
        f"SELECT COUNT(DISTINCT q.district_id) AS n FROM ({_STACK}) q",
    ),
    "one_row_cte_joined_back": (
        f"WITH top(n, district_id) AS ({_SMALLEST}) {_BACK} top ON s.district_id = top.district_id",
        f"WITH top AS ({_SMALLEST}) {_BACK} top ON s.district_id = top.district_id",
    ),
    "one_row_subquery_joined_back": (
        f"{_BACK} ({_SMALLEST}) t(n, district_id) ON s.district_id = t.district_id",
        f"{_BACK} ({_SMALLEST}) t ON s.district_id = t.district_id",
    ),
    "one_row_of_a_renamed_table": (
        f"WITH top AS (SELECT x.district_id FROM {SCHOOLS} x(district_id, school_id) WHERE x.name = 'Birch' LIMIT 1) {_BACK} top ON s.district_id = top.district_id",
        f"WITH top AS (SELECT x.district_id FROM {SCHOOLS} x WHERE x.name = 'Birch' LIMIT 1) {_BACK} top ON s.district_id = top.district_id",
    ),
    "cte_read_again_under_a_list": (
        f"WITH c AS (SELECT * FROM {SCHOOLS}) SELECT COUNT(*) AS n FROM c WHERE c.district_id IN (SELECT x.district_id FROM c x(district_id, school_id) WHERE x.name = 'Birch')",
        f"WITH c AS (SELECT * FROM {SCHOOLS}) SELECT COUNT(*) AS n FROM c WHERE c.district_id IN (SELECT x.district_id FROM c x WHERE x.name = 'Birch')",
    ),
    "swapped_cte_read_twice": (
        f"WITH c(district_id, school_id, name) AS (SELECT school_id, district_id, name FROM {SCHOOLS}) SELECT COUNT(*) AS n FROM c WHERE district_id IN (SELECT district_id FROM c WHERE name = 'Birch')",
        f"WITH c AS (SELECT * FROM {SCHOOLS}) SELECT COUNT(*) AS n FROM c WHERE district_id IN (SELECT district_id FROM c WHERE name = 'Birch')",
    ),
    # ``top`` has no district_id after the list, so the database reads the outer row's: all match.
    "name_the_list_took_away": (
        f"WITH top(k) AS ({_LARGEST}) SELECT COUNT(*) AS n FROM {SCHOOLS} s WHERE EXISTS (SELECT 1 FROM top WHERE district_id = s.district_id)",
        f"WITH top AS ({_LARGEST}) SELECT COUNT(*) AS n FROM {SCHOOLS} s WHERE EXISTS (SELECT 1 FROM top WHERE top.district_id = s.district_id)",
    ),
}
#: Definition checking cannot read this one, so it holds no SQL for a Yes.
_NO_YES = "cte_read_again_under_a_list"
DOORS = ("generate", "loop", "contract", "held_yes", "floor", "register", "replay", "plain")

#: name -> (the figure, SQL whose list hides nothing). The parent answered each one right.
RIGHT: dict[str, tuple[int, str]] = {
    "stack_under_its_own_names": (6, f"WITH q(school_id, district_id) AS ({_STACK}) SELECT COUNT(*) AS n FROM q"),
    "stack_under_new_names": (2, f"WITH q(id, area) AS ({_STACK}) SELECT COUNT(DISTINCT area) AS n FROM q"),
    "stack_of_whole_tables_under_new_names": (2, f"SELECT COUNT(DISTINCT q.area) AS n FROM (SELECT * FROM {SCHOOLS} UNION ALL SELECT * FROM {SCHOOLS_B}) q(id, area)"),
    "grouped_subquery": (3, f"SELECT g.n AS n FROM {DISTRICTS} d JOIN (SELECT district_id, COUNT(*) AS n FROM {SCHOOLS} GROUP BY district_id) g(district_id, n) ON g.district_id = d.district_id WHERE d.name = 'North'"),
    "grouped_cte_under_left_join": (3, f"WITH g(district_id, n) AS (SELECT district_id, COUNT(*) AS n FROM {SCHOOLS} GROUP BY district_id) SELECT g.n AS n FROM {DISTRICTS} d LEFT JOIN g ON g.district_id = d.district_id WHERE d.name = 'North'"),
    "one_row_cte_under_its_own_name": (3, f"WITH top(district_id) AS ({_LARGEST}) {_BACK} top ON s.district_id = top.district_id"),
    "one_row_cte_under_a_new_name": (3, f"WITH top(k) AS ({_LARGEST}) {_BACK} top ON s.district_id = top.k"),
    "above_the_average": (3, f"WITH c(district_id, n) AS (SELECT district_id, COUNT(*) FROM {SCHOOLS} GROUP BY district_id) SELECT SUM(n) AS n FROM c WHERE n > (SELECT AVG(n) FROM c)"),
}
#: This lane has no key check for a grouped query, list or no list (``key_not_bare``).
_PLAIN_REFUSES = {"grouped_subquery", "grouped_cte_under_left_join"}


@pytest.fixture()
def two_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """The connected Space of ``test_onto_derive_01`` with one more table of the same shape."""
    link = ("schools_b_fk", "public", "schools_b", "district_id", "public", "districts", "district_id", 1)
    monkeypatch.setattr(od, "PG_TABLES", [*od.PG_TABLES, ("public", "schools_b")])
    monkeypatch.setattr(od, "PG_PKS", [*od.PG_PKS, ("public", "schools_b", "school_id", 1)])
    monkeypatch.setattr(od, "PG_FKS", [*od.PG_FKS, link])
    rows = [["5", "1", "Elm"], ["6", "2", "Fir"]]
    monkeypatch.setitem(od.TABLE_DATA, '"public"."schools_b"', (["school_id", "district_id", "name"], rows))


def _n(lake: Path, sql: str) -> int:
    rows = od._oracle(lake, sql)
    assert len(rows) == 1, rows
    return int(next(iter(rows[0].values())))


def _plain(
    own: Any, monkeypatch: pytest.MonkeyPatch, sqls: list[str], question: str = Q
) -> tuple[dict[str, Any], _Model]:
    """One ask on the default plain path. The scripted model runs ``sqls`` in turn."""
    monkeypatch.setenv("DMS_PLAIN_PATH", "1")
    plain_path.reset_cache()
    model = _Model(sqls, lambda rows: f"The count is {next(iter(rows[0].values()))}.")
    monkeypatch.setattr(plain_path, "ov_chat", model)
    try:
        env = own.ask(question, {})
    finally:
        plain_path.reset_cache()
        monkeypatch.setenv("DMS_PLAIN_PATH", "0")
    assert model.ran, "the plain path did not run"
    return env, model


def _serves(env: dict[str, Any], figure: int, sql: str, badge: str) -> None:
    assert_envelope_valid(env)
    assert env["badge"] == badge, (env["badge"], env.get("text"), env.get("assumptions"))
    assert env["abstained"] is False
    assert [list(r.values()) for r in env["rows"]] == [[figure]]
    assert [v["value"] for v in env["values"]] == [float(figure)]
    assert _states(env["text"], figure), env["text"]
    if badge != "AI_SQL_RAN":
        assert env["sql_used"] == sql


# --- 1. wrong statements, on every door -----------------------------------------------


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize("name", sorted(WRONG))
def test_a_list_that_hides_a_column_abstains(
    name: str,
    door: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
    two_files: None,
) -> None:
    sql, unlisted = WRONG[name]
    ask: dict[str, Any] = _gen(sql)
    if door == "loop":
        monkeypatch.setenv("DMS_CLOOP_B", "1")
        monkeypatch.setenv("DMS_LANE_ONTOLOGY_RANKED", "0")
    if door == "held_yes":
        own = ca04._held_rig(tmp_path, monkeypatch, minter)
    elif door == "floor":
        own, ask = _floor_space(tmp_path, monkeypatch, minter), {"query_sql": sql}
    else:
        own = od._space(tmp_path, monkeypatch, minter)
    wrong, truth = _n(own.lake, sql), _n(own.lake, unlisted)
    assert wrong != truth, "the list has to change the figure"

    if door == "register":
        body = {"space_id": own.space_id, "question": Q, "sql": sql}
        r = own.client.post("/v1/studio/verified-queries", json=body)
        assert r.status_code == 400, r.text
        assert r.json()["detail"] == NAMED
        return
    if door == "replay":
        body = {"space_id": own.space_id, "question": Q, "sql": od.VERIFIED_SQL}
        r = own.client.post("/v1/studio/verified-queries", json=body)
        assert r.status_code == 200, r.text
        _stored_before(own.lake, sql)
        ask = {}
    if door == "contract":
        answer = AskResponse(
            answer=f"The count is {wrong}.",
            abstained=False,
            badge="generated",
            route="generated",
            sql_used=sql,
            rows=[{"n": wrong}],
        )
        monkeypatch.setattr(own.cortex, "ask", lambda req: own.cortex.asks.append(req) or answer)
        ask = {}

    if door == "plain":
        env, _ = _plain(own, monkeypatch, [sql, sql])
    elif door == "held_yes":
        if name == _NO_YES:
            env = own.ask(Q, sql)
            assert_envelope_valid(env)
            assert env["badge"] == "ABSTAIN" and env["abstained"] is True
            assert env["rows"] == [] and env["values"] == []
            assert not _states(env["text"], wrong), env["text"]
            assert not (env.get("reconfirm") or {}).get("token")
            assert own.cortex.executed == []
            return
        env = own.yes(own.park(Q, sql))
    else:
        env = own.ask(Q, ask)

    _abstains(env, wrong)
    assert env.get("route") != "verified_query"
    assert own.cortex.executed == [], "the refused SQL ran"


# --- 2. right statements the first fix refused ----------------------------------------


@pytest.mark.parametrize("door", ["generate", "held_yes", "floor", "stored", "plain"])
@pytest.mark.parametrize("name", sorted(RIGHT))
def test_a_list_that_hides_nothing_still_answers(
    name: str,
    door: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
    two_files: None,
) -> None:
    truth, sql = RIGHT[name]
    if door == "held_yes":
        own = ca04._held_rig(tmp_path, monkeypatch, minter)
    elif door == "floor":
        own = _floor_space(tmp_path, monkeypatch, minter)
    else:
        own = od._space(tmp_path, monkeypatch, minter)
    assert _n(own.lake, sql) == truth
    if door == "held_yes" and name == "stack_of_whole_tables_under_new_names":
        # As on the parent: definition checking cannot read ``SELECT *``, so no Yes is offered.
        env = own.ask(Q, sql)
        assert_envelope_valid(env)
        assert env["badge"] == "ABSTAIN" and env["rows"] == [] and env["values"] == []
        assert not (env.get("reconfirm") or {}).get("token")
        return
    if door == "plain":
        env, _ = _plain(own, monkeypatch, [sql, sql])
        if name in _PLAIN_REFUSES:
            _abstains(env, truth, named="key_not_bare")
            assert NAMED not in od._reasons(env)
            return
        return _serves(env, truth, sql, "AI_SQL_RAN")
    if door == "held_yes":
        env = own.yes(own.park(Q, sql))
    elif door == "floor":
        env = own.ask(Q, {"query_sql": sql})
    elif door == "stored":
        body = {"space_id": own.space_id, "question": Q, "sql": sql}
        r = own.client.post("/v1/studio/verified-queries", json=body)
        assert r.status_code == 200, r.text
        env = own.ask(Q, {})
        assert env["route"] == "verified_query"
        return _serves(env, truth, sql, "L0_CERTIFIED")
    else:
        env = own.ask(Q, _gen(sql))
    _serves(env, truth, sql, "L2_VALIDATED")


def test_the_plain_path_tells_the_model_to_leave_the_list_out(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
    two_files: None,
) -> None:
    """Refused once, with the reason and how to write it. The second statement answers."""
    sql, unlisted = WRONG["scalar_subquery"]
    own = od._space(tmp_path, monkeypatch, minter)
    seen: list[str] = []

    class _Reads(_Model):
        def __call__(self, messages: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
            seen.append(str(messages[-1]))
            return super().__call__(messages, **kw)

    monkeypatch.setattr("test_join_alias_list_02._Model", _Reads)
    env, model = _plain(own, monkeypatch, [sql, unlisted])
    assert model.ran == [sql, unlisted]
    told = [m for m in seen if NAMED in m]
    assert told and "renames the columns by position" in told[0]
    _serves(env, 3, unlisted, "AI_SQL_RAN")


def test_a_list_over_a_join_still_answers_on_the_plain_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter, store: OntologyStore
) -> None:
    """The join is inside the list. The guard may not cost this lane an answer it gave."""
    sql = (
        f"WITH r(area, total) AS (SELECT d.name, COUNT(*) FROM {SCHOOLS} s JOIN {DISTRICTS} d "
        "ON s.district_id = d.district_id GROUP BY d.name) SELECT total AS n FROM r WHERE area = 'North'"
    )
    own = od._space(tmp_path, monkeypatch, minter)
    env, _ = _plain(own, monkeypatch, [sql, sql])
    _serves(env, 3, sql, "AI_SQL_RAN")


# --- 3. demo Spaces, uploads, a connected database ------------------------------------

DEMO_SCALAR = (
    "SELECT SUM(i.quantity_kg) AS total FROM inventory i(sku, location_id, reorder_level_kg, quantity_kg) "
    "WHERE i.location_id = (SELECT location_id FROM locations WHERE name = 'Warehouse A')"
)


def test_a_demo_scalar_subquery_over_a_list_abstains_on_the_plain_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    client, cortex, _app, lake = ca03._app(tmp_path, monkeypatch, minter)
    own = ca03._Rig(client, cortex, dj.OPS, lake)
    unlisted = DEMO_SCALAR.replace("i(sku, location_id, reorder_level_kg, quantity_kg)", "i")
    assert od._oracle(lake, DEMO_SCALAR) == [{"total": 700.0}]
    assert od._oracle(lake, unlisted) == [{"total": 1280.0}]
    env, _ = _plain(own, monkeypatch, [DEMO_SCALAR, DEMO_SCALAR], jal.DEMO_Q)
    _abstains(env, 700)


@pytest.mark.parametrize("counted", ["COUNT(*) AS n", "COUNT(*)"])
def test_a_daily_count_with_a_list_beside_a_calendar_still_answers(
    counted: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sql = jal.CALENDAR.replace("daily AS (", "daily(day, n) AS (").replace("COUNT(*) AS n", counted)
    assert "daily(day, n)" in sql
    env, db, executed = dj._ask(
        monkeypatch, tmp_path, asked=jal.CALENDAR_Q, planted=sql, space_id=dj.FINANCE
    )
    assert dj._rows(db, sql) == [{"total": jal.CALENDAR_TRUTH}]
    _serves(env, jal.CALENDAR_TRUTH, sql, "L2_VALIDATED")
    assert executed == [sql]


ORDERS, CUSTOMERS = ca03.ORDERS, ca03.CUSTOMERS
_BUSIEST = f"SELECT customer_id, COUNT(*) AS k FROM {ORDERS} GROUP BY customer_id ORDER BY k DESC, customer_id LIMIT 1"
_CAST_BACK = f"SELECT COUNT(*) AS n FROM {ORDERS} o JOIN t ON CAST(o.customer_id AS VARCHAR) = CAST(t.customer_id AS VARCHAR)"
UPLOAD_WRONG = {
    "scalar_subquery": (
        f"SELECT COUNT(*) AS n FROM {ORDERS} o(customer_id, order_id) WHERE o.customer_id = (SELECT MAX(customer_id) FROM {CUSTOMERS})",
        f"SELECT COUNT(*) AS n FROM {ORDERS} o WHERE o.customer_id = (SELECT MAX(customer_id) FROM {CUSTOMERS})",
    ),
    "one_row_cte_joined_back": (
        f"WITH t(n, customer_id) AS ({_BUSIEST}) {_CAST_BACK}",
        f"WITH t AS ({_BUSIEST}) {_CAST_BACK}",
    ),
}


@pytest.mark.parametrize("door", ["generate", "schema_context", "floor", "plain"])
@pytest.mark.parametrize("name", sorted(UPLOAD_WRONG))
def test_an_upload_abstains_on_a_list_that_hides_a_column(
    name: str,
    door: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
) -> None:
    sql, unlisted = UPLOAD_WRONG[name]
    if door == "schema_context":
        monkeypatch.setenv("DMS_SCHEMA_CONTEXT", "1")
    own = ca03._file_space(tmp_path, monkeypatch, minter)
    wrong, truth = _n(own.lake, sql), _n(own.lake, unlisted)
    assert wrong != truth
    if door == "floor":
        monkeypatch.setenv("DMS_AI_FLOOR", "1")
        monkeypatch.delenv("DMS_AI_FLOOR_DIRECT", raising=False)
    if door == "plain":
        env, _ = _plain(own, monkeypatch, [sql, sql])
    else:
        env = own.ask(Q, {"query_sql": sql} if door == "floor" else _gen(sql))
    _abstains(env, wrong, named="unverified_join")
    assert NAMED in od._reasons(env) + str(env.get("ai_floor")), env
    # No card: a Yes would run the renamed columns.
    assert (env.get("reconfirm") or {}).get("reason_code") != "join_unconfirmed"
    assert own.cortex.executed == []


def test_an_upload_keeps_a_one_row_cte_under_its_own_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    own = ca03._file_space(tmp_path, monkeypatch, minter)
    sql = f"WITH t(customer_id, k) AS ({_BUSIEST}) SELECT COUNT(*) AS n FROM {ORDERS} o JOIN t ON o.customer_id = t.customer_id"
    truth = _n(own.lake, sql)
    assert truth == 2
    _serves(own.ask(Q, _gen(sql)), truth, sql, "L2_VALIDATED")
    env, _ = _plain(own, monkeypatch, [sql, sql])
    _serves(env, truth, sql, "AI_SQL_RAN")


#: name -> (SQL on the connected database, the right figure). The parent answered each.
_G = "SELECT district_id{0}, COUNT(*) AS n FROM edu.school GROUP BY district_id"
_ON_G = "FROM edu.district d JOIN g ON g.{0} = d.district_id WHERE d.name = 'North'"
INPLACE_RIGHT = {
    "its_own_names": f"WITH g(district_id, n) AS ({_G.format('')}) SELECT g.n AS n {_ON_G.format('district_id')}",
    "the_name_as_gave_it": f"WITH g(area, n) AS ({_G.format(' AS area')}) SELECT g.n AS n {_ON_G.format('area')}",
}


@pytest.mark.parametrize("name", sorted(INPLACE_RIGHT))
def test_a_connected_database_keeps_a_grouped_cte_under_its_own_names(
    name: str, edu: Any, shim: Any
) -> None:
    sql = INPLACE_RIGHT[name]
    shim.set_script(
        [
            _tool_call_reply("run_sql", {"sql": sql}),
            _return_answer_reply("There are {f1} schools.", figures=[3.0]),
        ]
    )
    env = edu.ask(edu.space_id, jal.Q)
    assert_envelope_valid(env)
    assert env["badge"] == "AI_SQL_RAN", (env.get("text"), env.get("assumptions"))
    assert env["abstained"] is False
    assert env["rows"] == [{"n": 3}]
    assert [v["value"] for v in env["values"]] == [3.0] and "3" in env["text"]


# --- 4. the named cost, in its other forms --------------------------------------------

#: Right, and refused. The list repeats real names in order where the statement does not
#: write the columns out, or gives a stored table one new name. Mapping a list to the
#: stored column order is parked.
COST: dict[str, tuple[str, int]] = {
    "exists_over_a_listed_table": (
        f"SELECT COUNT(*) AS n FROM {SCHOOLS} s WHERE EXISTS (SELECT 1 FROM {DISTRICTS} d(district_id, name) WHERE d.district_id = s.district_id AND d.name = 'North')",
        3,
    ),
    "stack_of_whole_tables": (
        f"SELECT COUNT(DISTINCT q.district_id) AS n FROM (SELECT * FROM {SCHOOLS} UNION ALL SELECT * FROM {SCHOOLS_B}) q(school_id, district_id, name)",
        2,
    ),
    "whole_table_cte_read_twice": (
        f"WITH c(school_id, district_id, name) AS (SELECT * FROM {SCHOOLS}) SELECT COUNT(*) AS n FROM c WHERE district_id = (SELECT MAX(district_id) FROM c)",
        1,
    ),
    "one_new_name_on_a_table": (
        f"SELECT COUNT(*) AS n FROM {SCHOOLS} s(a) JOIN {DISTRICTS} d ON s.district_id = d.district_id WHERE d.name = 'North'",
        3,
    ),
}


@pytest.mark.parametrize("name", sorted(COST))
def test_named_cost_a_right_list_over_unwritten_columns_abstains(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
    two_files: None,
) -> None:
    sql, truth = COST[name]
    own = od._space(tmp_path, monkeypatch, minter)
    assert _n(own.lake, sql) == truth
    _abstains(own.ask(Q, _gen(sql)), truth)
    assert own.cortex.executed == []


# --- 5. units -------------------------------------------------------------------------

_COLS = {"t": {"a", "b", "c"}, "u": {"a", "b", "d"}}


def _why(sql: str, columns_of: dict[str, set[str]] | None = _COLS) -> str | None:
    return column_alias_list_reason(sql, columns_of=columns_of)


@pytest.mark.parametrize(
    "sql",
    [
        # A stored name on another column, however the list is read.
        "WITH q(b, a) AS (SELECT a, b FROM t) SELECT 1 FROM q JOIN u ON q.a = u.a",
        "WITH q(b, a) AS (SELECT a, b FROM t), z AS (SELECT * FROM q) SELECT 1 FROM z WHERE a IN (SELECT a FROM z)",
        "WITH q(n, a) AS (SELECT a, COUNT(*) FROM t GROUP BY a) SELECT 1 FROM t JOIN q ON t.a = q.a",
        "WITH q(k, a) AS (SELECT a, MAX(b) FROM t GROUP BY a) SELECT 1 FROM t JOIN q ON t.a = q.a",
        "WITH q(a) AS (SELECT b AS a FROM t) SELECT 1 FROM q JOIN u ON q.a = u.a",
        "SELECT 1 FROM t WHERE a = (SELECT a FROM (SELECT b FROM t LIMIT 1) q(a))",
        # A query that reads no table can still read the outer row.
        "SELECT 1 FROM t, LATERAL (SELECT t.b) x(a) JOIN u ON x.a = u.a",
        "SELECT 1 FROM t, (SELECT b) x(a), u WHERE x.a = u.a",
        # More names than outputs, or one name for two queries: not followed.
        "WITH q(a, b) AS (SELECT a FROM t) SELECT 1 FROM q JOIN u ON q.a = u.a",
        "SELECT 1 FROM (WITH q(a) AS (SELECT a FROM t) SELECT * FROM q) JOIN (WITH q AS (SELECT a FROM u) SELECT * FROM q) ON true",
        "SELECT 1 FROM (SELECT a, b, c FROM t) PIVOT (COUNT(c) FOR b IN (1, 2)) AS p(b, a, d) JOIN u ON p.b = u.b",
        "SELECT 1 FROM t WHERE a IN (SELECT a FROM (SELECT a FROM t) q(k))",
    ],
)
def test_a_list_that_can_hide_a_column_refuses(sql: str) -> None:
    assert _why(sql) == NAMED


@pytest.mark.parametrize(
    "sql",
    [
        "WITH q(a, n) AS (SELECT a, COUNT(*) FROM t GROUP BY a) SELECT 1 FROM q JOIN u ON q.a = u.a",
        "WITH q(a, b) AS (SELECT a, SUM(b) FROM t GROUP BY a) SELECT 1 FROM q JOIN u ON q.a = u.a",
        "WITH q(who) AS (SELECT a FROM t UNION ALL SELECT a FROM u) SELECT COUNT(DISTINCT who) FROM q",
        "WITH q(x, y) AS (SELECT a, b FROM t) SELECT 1 FROM q WHERE y = (SELECT MAX(y) FROM q)",
        "WITH p(least) AS (SELECT 5) SELECT 1 FROM t JOIN u ON t.a = u.a WHERE t.b > (SELECT least FROM p)",
        # ``d`` is the label of a sum here, and nothing is joined on it.
        "WITH r(a, d) AS (SELECT t.a, SUM(t.b * t.c) FROM t JOIN u ON t.a = u.a GROUP BY t.a) SELECT SUM(d) FROM r",
        # ``u.a`` is meant: a name outside the list's own query.
        "WITH top(k) AS (SELECT a FROM t LIMIT 1) SELECT 1 FROM t WHERE a = (SELECT k FROM top)",
    ],
)
def test_a_list_that_hides_nothing_is_kept(sql: str) -> None:
    assert _why(sql) is None


def test_a_new_name_needs_the_column_names_to_be_known() -> None:
    """Fail closed: without them ``who`` may be a stored column's name."""
    stack = "WITH q(who) AS (SELECT a FROM t UNION ALL SELECT a FROM u) SELECT COUNT(DISTINCT who) FROM q"
    assert _why(stack) is None
    assert _why(stack, None) == NAMED
    assert _why(stack, {"t": {"a", "b"}}) == NAMED
    assert _why(stack, {**_COLS, "u": {"a", "who"}}) == NAMED


def test_a_table_that_shows_no_column_counts_as_not_known() -> None:
    shown = {"edu.school": {"columns": [{"name": "School_ID"}]}, "edu.empty": {"columns": []}}
    assert catalog_columns(shown) == {"edu.school": {"school_id"}, "school": {"school_id"}}
    assert catalog_columns(None) == {}
