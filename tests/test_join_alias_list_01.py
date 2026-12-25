# ruff: noqa: E501, F811 - SQL reads best one per line; the imported fixtures are used by name
"""JOIN-ALIAS-LIST-01 (refs #277, epic #178): a renamed column list may not hide a wrong join.

``FROM t x(a, b)`` renames t's columns by position. Rule 16 looked the written name
up on the real table, so ``schools s(district_id, school_id) JOIN districts d ON
s.district_id = d.district_id`` read as the declared link while the database compared
school ids with district ids: 1 served as ``L2_VALIDATED`` for a true 3. A stored
query on a demo Space served an empty total for 7,890 at ``L0_CERTIFIED``.

Now a statement that reads two or more tables and carries such a list on a table, a
derived table or a CTE is refused ``unverified_join:column_alias_list`` on every door,
unless the query under the list writes its columns out and each keeps its own name.
One read of one table keeps its list. ``test_join_alias_list_02.py`` has the other shapes.

Every answer case posts ``POST /v1/chat/ask`` and asserts the customer envelope
(``assert_envelope_valid``, badge, abstained, rows, values, text). No live model: the
SQL is planted, and the fake Cortex runs what it is sent on the lake.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

import duckdb
import pytest
import test_connect_ask_03 as ca03
import test_connect_ask_04 as ca04
import test_demo_join_rule_01 as dj
import test_onto_derive_01 as od
import test_onto_propose_e2e_01 as e2e
from cortex_client.models import AskResponse
from dms_core.control_plane.onto_data import reset_ontology_data_store
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor import reconfirm as rc
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from dms_executor.ontology import Ontology
from dms_executor.space_ontology import unverified_join_reason
from fixtures.trading_company import build_trading_company_space
from test_floor_stated_values_01 import _floor_space
from test_onto_derive_01 import DISTRICTS, SCHOOLS, minter, store  # noqa: F401 - fixtures
from test_trading_company_ops import (  # noqa: F401 - fixtures
    _return_answer_reply,
    _tool_call_reply,
    rig,
    shim,
)

NAMED = "unverified_join:column_alias_list"
Q = od.VERIFIED_Q  # "How many schools are in the North district?"
TRUTH = 3

#: name -> (SQL, the wrong figure it returned on the parent). The right figure is 3.
SHAPES: dict[str, tuple[str, int]] = {
    "direct_join": (
        f"SELECT COUNT(*) AS school_count FROM {SCHOOLS} s(district_id, school_id) "
        f"JOIN {DISTRICTS} d ON s.district_id = d.district_id WHERE d.name = 'North'",
        1,
    ),
    "in_filter_over_a_renamed_outer_table": (
        f"SELECT COUNT(*) AS school_count FROM {SCHOOLS} s(district_id, school_id) "
        f"WHERE s.district_id IN (SELECT district_id FROM {DISTRICTS} WHERE name = 'North')",
        1,
    ),
    "renamed_derived_table": (
        f"SELECT COUNT(*) AS school_count FROM (SELECT * FROM {SCHOOLS}) s(district_id, school_id) "
        f"JOIN {DISTRICTS} d ON s.district_id = d.district_id WHERE d.name = 'North'",
        1,
    ),
    "renamed_table_inside_a_grouped_subquery": (
        f"SELECT g.n AS school_count FROM {DISTRICTS} d JOIN (SELECT s.district_id, COUNT(*) AS n "
        f"FROM {SCHOOLS} s(district_id, school_id) GROUP BY s.district_id) g "
        "ON g.district_id = d.district_id WHERE d.name = 'North'",
        1,
    ),
    "cte_with_a_swapped_list_under_left_join": (
        f"WITH g(n, district_id) AS (SELECT district_id, COUNT(*) FROM {SCHOOLS} GROUP BY district_id) "
        f"SELECT g.n AS school_count FROM {DISTRICTS} d LEFT JOIN g ON g.district_id = d.district_id "
        "WHERE d.name = 'North'",
        2,
    ),
}

#: Right, and its list repeats the real names in order. It served 3 before.
SAME_NAMES_IN_ORDER = (
    f"SELECT COUNT(*) AS school_count FROM {SCHOOLS} s(school_id, district_id) "
    f"JOIN {DISTRICTS} d ON s.district_id = d.district_id WHERE d.name = 'North'"
)
LEFT_JOIN_CTE = (
    f"WITH g AS (SELECT district_id, COUNT(*) AS n FROM {SCHOOLS} GROUP BY district_id) "
    f"SELECT g.n AS school_count FROM {DISTRICTS} d LEFT JOIN g ON g.district_id = d.district_id "
    "WHERE d.name = 'North'"
)
ONE_TABLE_Q = "How many schools are there?"
ONE_READ_WITH_A_LIST = {
    "table": f"SELECT COUNT(a) AS total FROM {SCHOOLS} s(a, b)",
    "derived_table": f"SELECT COUNT(a) AS total FROM (SELECT * FROM {SCHOOLS}) s(a, b)",
    "cte": f"WITH c(a, b) AS (SELECT school_id, district_id FROM {SCHOOLS}) SELECT COUNT(a) AS total FROM c",
}


@pytest.fixture(autouse=True)
def _flags(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every case states its own flags. None leaks in from the shell."""
    for name in (
        "DMS_AI_FIRST",
        "DMS_AI_FLOOR",
        "DMS_CLOOP_B",
        "DMS_DEF_VALIDATE",
        "DMS_JOIN_DECLARED_FK",
        "DMS_JOIN_MEASURED",
        "DMS_LANE_ONTOLOGY_RANKED",
        "DMS_ONTO_FROM_DATA",
        "DMS_RECONFIRM_RUN_HELD",
        "DMS_SCHEMA_CONTEXT",
        "DMS_VQ_RAG",
    ):
        monkeypatch.delenv(name, raising=False)
    rc._reset_reconfirm()


def _gen(sql: str) -> dict[str, Any]:
    return {"query_sql": sql, "plan_source": "ontology_plan"}


def _states(text: Any, figure: Any) -> bool:
    """``figure`` is in ``text`` as a whole number, the end of a sentence included."""
    return re.search(rf"(?<![\d.]){re.escape(str(figure))}(?!\.?\d)", str(text or "")) is not None


def _abstains(env: dict[str, Any], wrong: Any, *, named: str = NAMED) -> str:
    """The whole refused envelope: no badge, no row, no value, no token, no figure."""
    assert_envelope_valid(env)
    assert env["badge"] == "ABSTAIN", (env["badge"], env.get("text"), env.get("rows"))
    assert env["abstained"] is True
    assert env["rows"] == [] and env["values"] == []
    assert not env.get("drillthrough_token")
    assert not env.get("sql_used")
    text = str(env.get("text") or "")
    assert not _states(text, wrong), (wrong, text)
    assert named in od._reasons(env), (env.get("assumptions"), text)
    return text


def _serves(env: dict[str, Any], rows: list[dict[str, Any]], sql: str) -> None:
    assert_envelope_valid(env)
    assert env["badge"] == "L2_VALIDATED", (env["badge"], env.get("text"), env.get("assumptions"))
    assert env["abstained"] is False
    assert env["rows"] == rows
    shown = next(iter(rows[0].values()))
    assert [v["value"] for v in env["values"]] == [float(shown)]
    assert _states(env["text"], shown), env["text"]
    assert env["sql_used"] == sql


# --- 1. the five shapes, on three doors -----------------------------------------------


@pytest.mark.parametrize("door", ["generate", "loop", "contract"])
@pytest.mark.parametrize("name", sorted(SHAPES))
def test_a_renamed_column_list_over_two_tables_abstains(
    name: str,
    door: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    sql, wrong = SHAPES[name]
    if door == "loop":
        monkeypatch.setenv("DMS_CLOOP_B", "1")
        monkeypatch.setenv("DMS_LANE_ONTOLOGY_RANKED", "0")
    own = od._space(tmp_path, monkeypatch, minter)
    # It parses, runs and returns a plausible number: that is the danger.
    assert [int(r["school_count"]) for r in od._oracle(own.lake, sql)] == [wrong] != [TRUTH]
    if door == "contract":
        answer = AskResponse(
            answer=f"The count is {wrong}.",
            abstained=False,
            badge="generated",
            route="generated",
            sql_used=sql,
            rows=[{"school_count": wrong}],
        )
        monkeypatch.setattr(own.cortex, "ask", lambda req: own.cortex.asks.append(req) or answer)
        env = own.ask(Q, {})
        assert own.cortex.asks, "the contract ask was not reached"
        assert "The count is" not in str(env.get("text") or "")
    else:
        env = own.ask(Q, _gen(sql))
    _abstains(env, wrong)
    assert own.cortex.executed == [], "the refused SQL ran"


# --- 2. stored verified queries -------------------------------------------------------


def _stored_before(lake: Path, sql: str) -> None:
    """Put ``sql`` in the one stored row, as a query registered before the fix."""
    con = duckdb.connect(str(lake))
    try:
        con.execute("UPDATE _verified_queries SET sql_text = ?", [sql])
        assert con.execute("SELECT sql_text FROM _verified_queries").fetchall() == [(sql,)]
    finally:
        con.close()


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_registering_a_renamed_list_over_two_tables_is_refused_by_name(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    own = od._space(tmp_path, monkeypatch, minter)
    r = own.client.post(
        "/v1/studio/verified-queries",
        json={"space_id": own.space_id, "question": Q, "sql": SHAPES[name][0]},
    )
    assert r.status_code == 400, r.text
    assert r.json()["detail"] == NAMED
    listed = own.client.get("/v1/studio/verified-queries", params={"space_id": own.space_id})
    assert SCHOOLS not in listed.text, "the refused query was stored"


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_a_query_stored_before_the_fix_abstains_at_replay_on_a_connected_space(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    sql, wrong = SHAPES[name]
    own = od._space(tmp_path, monkeypatch, minter)
    r = own.client.post(
        "/v1/studio/verified-queries",
        json={"space_id": own.space_id, "question": Q, "sql": od.VERIFIED_SQL},
    )
    assert r.status_code == 200, r.text
    _stored_before(own.lake, sql)
    env = own.ask(Q, {})
    _abstains(env, wrong)
    assert env.get("route") != "verified_query"
    assert own.cortex.executed == []


DEMO_Q = "What is the total stock quantity in kg?"
#: ``i(location_id)`` renames the first column, ``sku``: no row matches, the total is empty.
DEMO_JOIN = (
    "SELECT SUM(i.quantity_kg) AS total FROM inventory i(location_id) "
    "JOIN locations l ON i.location_id = l.location_id"
)
DEMO_TRUE = (
    "SELECT SUM(i.quantity_kg) AS total FROM inventory i "
    "JOIN locations l ON i.location_id = l.location_id"
)


def _demo_register(space_id: str, sql: str, db: Path) -> None:
    from dms_executor.demo_warehouse import SERVING_DIALECT
    from dms_executor.verified_queries import register_verified_query

    register_verified_query(
        space_id=space_id, question=DEMO_Q, sql=sql, path=db, dialect=SERVING_DIALECT
    )


@pytest.mark.parametrize("space_id", [dj.OPS, dj.FINANCE])
def test_a_query_stored_before_the_fix_abstains_at_replay_on_a_demo_space(
    space_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def prepare(db: Path) -> None:
        with pytest.raises(ValueError, match=f"^{NAMED}$"):
            _demo_register(space_id, DEMO_JOIN, db)
        _demo_register(space_id, DEMO_TRUE, db)
        _stored_before(db, DEMO_JOIN)

    # The generate door would answer the truth: only the replay could serve the empty total.
    env, db, executed = dj._ask(
        monkeypatch, tmp_path, asked=DEMO_Q, planted=DEMO_TRUE, space_id=space_id, prepare=prepare
    )
    assert dj._rows(db, DEMO_JOIN) == [{"total": None}]
    assert dj._rows(db, DEMO_TRUE) == [{"total": 7890.0}]
    _abstains(env, 7890)
    assert env.get("route") != "verified_query"
    assert executed == []


# --- 3. held SQL confirmed with Yes ---------------------------------------------------


@pytest.mark.parametrize("name", sorted(set(SHAPES) - {"renamed_derived_table"}))
def test_yes_on_held_sql_with_a_renamed_list_abstains(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    sql, wrong = SHAPES[name]
    held = ca04._held_rig(tmp_path, monkeypatch, minter)
    assert int(od._oracle(held.lake, sql)[0]["school_count"]) == wrong
    env = held.yes(held.park(Q, sql))
    _abstains(env, wrong)
    assert held.cortex.executed == [] and held.ledger == []


def test_the_renamed_derived_table_is_refused_before_a_yes_is_offered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter, store: OntologyStore
) -> None:
    """Pins today: definition checking cannot read this shape, so it holds no SQL for a Yes."""
    sql, wrong = SHAPES["renamed_derived_table"]
    held = ca04._held_rig(tmp_path, monkeypatch, minter)
    env = held.ask(Q, sql)
    assert env["badge"] == "ABSTAIN" and env["abstained"] is True
    assert env["rows"] == [] and env["values"] == []
    assert not re.search(rf"\b{wrong}\b", str(env["text"])), env["text"]
    assert not (env.get("reconfirm") or {}).get("token")
    assert held.cortex.executed == []


@pytest.mark.parametrize("space_id", [dj.OPS, dj.FINANCE])
def test_yes_on_held_sql_with_a_renamed_list_abstains_on_a_demo_space(
    space_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    monkeypatch.setenv("DMS_DEF_VALIDATE", "1")
    monkeypatch.setenv("DMS_RECONFIRM_RUN_HELD", "1")
    client, cortex, _app, lake = ca03._app(tmp_path, monkeypatch, minter)
    own = ca03._Rig(client, cortex, space_id, lake)
    offer = own.ask(DEMO_Q, _gen(DEMO_JOIN))
    assert offer["badge"] == "ABSTAIN" and offer["rows"] == [] and offer["values"] == []
    token = offer["reconfirm"]["token"]
    pending = rc.peek_pending(token)
    assert pending is not None and rc.held_ready(pending) and pending["sql"] == DEMO_JOIN
    env = own.confirm(token)
    _abstains(env, 7890)
    assert cortex.executed == []


#: orders(order_id, customer_id, amount, order_date): the list reads order_id as customer_id.
FILE_JOIN = (
    f"SELECT COUNT(*) AS n FROM {ca03.ORDERS} o(customer_id, order_id) "
    f"JOIN {ca03.CUSTOMERS} c ON o.customer_id = c.customer_id"
)
FILE_Q = "How many orders have a customer?"


@pytest.mark.parametrize("schema_context", ["0", "1"])
def test_an_upload_join_with_a_renamed_list_abstains_with_no_confirm_card(
    schema_context: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    """The card would name ``orders.customer_id`` as the key while the SQL reads order_id."""
    monkeypatch.setenv("DMS_SCHEMA_CONTEXT", schema_context)
    own = ca03._file_space(tmp_path, monkeypatch, minter)
    assert od._oracle(own.lake, FILE_JOIN) == [{"n": 0}]  # 4 orders have a customer
    env = own.ask(FILE_Q, _gen(FILE_JOIN))
    text = _abstains(env, 0)
    assert "Proposed join keys" not in text
    assert (env.get("reconfirm") or {}).get("reason_code") != "join_unconfirmed"
    assert own.cortex.executed == []


def test_yes_on_a_join_card_parked_before_the_fix_abstains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    monkeypatch.setenv("DMS_SCHEMA_CONTEXT", "1")
    own = ca03._file_space(tmp_path, monkeypatch, minter)
    sound = FILE_JOIN.replace("o(customer_id, order_id)", "o")
    offer = own.ask(FILE_Q, _gen(sound))
    token = offer["reconfirm"]["token"]
    assert rc._PENDING[token]["join_confirm"] is True and rc._PENDING[token]["sql"] == sound
    rc._PENDING[token]["sql"] = FILE_JOIN
    env = own.confirm(token)
    _abstains(env, 0)


# --- 4. demo Spaces -------------------------------------------------------------------


@pytest.mark.parametrize("space_id", [dj.OPS, dj.FINANCE])
def test_a_renamed_list_over_a_demo_join_abstains(
    space_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, db, executed = dj._ask(
        monkeypatch, tmp_path, asked=DEMO_Q, planted=DEMO_JOIN, space_id=space_id
    )
    assert dj._rows(db, DEMO_JOIN) == [{"total": None}]
    _abstains(env, 7890)
    assert executed == []


CALENDAR_TRUTH = 3
CALENDAR_Q = "How many stock transactions were made at a location?"
#: A date calendar beside two demo tables. ``AS t(d)`` names the calendar's own output.
CALENDAR = (
    "WITH days AS (SELECT CAST(d AS DATE) AS day FROM generate_series("
    "DATE '2026-06-01', DATE '2026-06-30', INTERVAL 1 DAY) AS t(d)), "
    "daily AS (SELECT CAST(x.ts AS DATE) AS day, COUNT(*) AS n FROM transactions x "
    "JOIN locations l ON x.location_id = l.location_id GROUP BY 1) "
    "SELECT SUM(COALESCE(daily.n, 0)) AS total FROM days LEFT JOIN daily ON daily.day = days.day"
)
#: name -> (Space, question, SQL, truth). The demo join check does not judge these three.
#: Beside a calendar the wrong count, 0, was served as ``L2_VALIDATED``.
DEMO_PAST_THE_JOIN_CHECK = {
    "every_table_behind_a_cte_of_its_own_name": (
        dj.OPS,
        DEMO_Q,
        "WITH locations AS (SELECT * FROM locations), "
        "inventory(location_id) AS (SELECT * FROM inventory) "
        "SELECT SUM(i.quantity_kg) AS total FROM inventory i JOIN locations l "
        "ON i.location_id = l.location_id",
        7890,
    ),
    "with_the_main_schema_written_out": (
        dj.OPS,
        DEMO_Q,
        DEMO_JOIN.replace("inventory i", "main.inventory i").replace("locations l", "main.locations l"),
        7890,
    ),
    "beside_a_calendar": (
        dj.FINANCE,
        CALENDAR_Q,
        CALENDAR.replace("transactions x ", "transactions x(location_id) "),
        CALENDAR_TRUTH,
    ),
}


@pytest.mark.parametrize("name", sorted(DEMO_PAST_THE_JOIN_CHECK))
def test_a_demo_statement_the_join_check_does_not_judge_still_refuses_the_list(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    space_id, question, sql, truth = DEMO_PAST_THE_JOIN_CHECK[name]
    env, db, executed = dj._ask(
        monkeypatch, tmp_path, asked=question, planted=sql, space_id=space_id
    )
    assert dj._rows(db, sql) != [{"total": truth}]
    _abstains(env, truth)
    assert executed == []


# --- 5. a connected database read in place --------------------------------------------

SHOP_DDL = """
create table district (district_id integer primary key, name text);
create table school (school_id integer primary key,
                     district_id integer references district(district_id), name text);
insert into district values (1,'North'),(2,'South');
insert into school values (1,1,'Alder'),(2,1,'Birch'),(3,2,'Cedar'),(4,1,'Dogwood');
"""
INPLACE = {
    "table": (
        "SELECT COUNT(*) AS n FROM edu.school s(district_id, school_id) "
        "JOIN edu.district d ON s.district_id = d.district_id WHERE d.name = 'North'"
    ),
    "derived_table": (
        "SELECT COUNT(*) AS n FROM (SELECT * FROM edu.school) s(district_id, school_id) "
        "JOIN edu.district d ON s.district_id = d.district_id WHERE d.name = 'North'"
    ),
    "cte": (
        "WITH s(district_id, school_id) AS (SELECT school_id, district_id FROM edu.school) "
        "SELECT COUNT(*) AS n FROM s JOIN edu.district d ON s.district_id = d.district_id "
        "WHERE d.name = 'North'"
    ),
}
INPLACE_TRUE = (
    "SELECT COUNT(*) AS n FROM edu.school s JOIN edu.district d "
    "ON s.district_id = d.district_id WHERE d.name = 'North'"
)


@pytest.fixture()
def edu(rig: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A connected SQLite database, and every statement DMS sends to it for an answer."""
    from dms_executor import inplace_query

    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "edu.sqlite")
    con.executescript(SHOP_DDL)
    con.close()
    rig.as_person("mei_sg")
    reg = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-sources",
        json={
            "source_id": "src_edu",
            "alias": "edu",
            "name": "Schools",
            "kind": "sqlite",
            "database": "edu.sqlite",
            "owner_person_id": "mei_sg",
            "query_person_ids": ["mei_sg"],
            "location": "Singapore",
        },
    )
    assert reg.status_code == 201, reg.text
    sent: list[str] = []
    fetch, measure = inplace_query._exec_fetch_all, inplace_query._measure_key_unique

    def _fetch(guard: Any, sql: str, *a: Any, **k: Any) -> Any:
        if "school" in sql or "district" in sql:  # not the other database's schema reads
            sent.append(sql)
        return fetch(guard, sql, *a, **k)

    def _measure(catalog: Any, info: Any, cols: Any) -> bool:
        sent.append(f"key {info['name']} {list(cols)}")
        return measure(catalog, info, cols)

    monkeypatch.setattr(inplace_query, "_exec_fetch_all", _fetch)
    monkeypatch.setattr(inplace_query, "_measure_key_unique", _measure)
    rig.space_id, rig.sent = fx.space_id, sent
    return rig


@pytest.mark.parametrize("measured", ["0", "1"])
@pytest.mark.parametrize("name", sorted(INPLACE))
def test_a_renamed_list_on_a_connected_database_abstains_and_sends_nothing(
    name: str, measured: str, edu: Any, shim: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_JOIN_MEASURED", measured)
    shim.set_script(
        [
            _tool_call_reply("run_sql", {"sql": INPLACE[name]}),
            _return_answer_reply("There are {f1} schools.", figures=[1.0]),
        ]
    )
    env = edu.ask(edu.space_id, Q)
    _abstains(env, 1)
    assert edu.sent == []


def test_the_same_join_with_no_list_is_answered_on_a_connected_database(
    edu: Any, shim: Any
) -> None:
    shim.set_script(
        [
            _tool_call_reply("run_sql", {"sql": INPLACE_TRUE}),
            _return_answer_reply("There are {f1} schools.", figures=[3.0]),
        ]
    )
    env = edu.ask(edu.space_id, Q)
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["rows"] == [{"n": 3}]
    assert env["values"] and "3" in env["text"]
    assert edu.sent, "nothing reached the database"


# --- 6. uploaded files with an approved link ------------------------------------------


def test_an_upload_with_an_approved_link_refuses_the_renamed_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    reset_ontology_data_store()
    try:
        path = tmp_path / "upload.duckdb"
        app, space_id = e2e._app(path, monkeypatch, [])
        client = TestClient(app)
        monkeypatch.setattr(
            "ao_vendor.llm.ov_client.default_transport", lambda *_a, **_k: e2e.DRAFT
        )
        res = client.post("/v1/ontology/data/propose", params={"space_id": space_id})
        assert res.status_code == 200, res.text
        ok = client.post(f"/v1/ontology/data/versions/{res.json()['version_id']}/approve")
        assert ok.status_code == 200, ok.text

        env, _ = e2e._ask(app, path, space_id, monkeypatch)
        assert_envelope_valid(env)
        assert env["abstained"] is False, env.get("text")
        assert {r["region"]: int(r["revenue"]) for r in env["rows"]} == {"North": 150, "South": 100}

        # orders(order_id, customer_id, amount): order 1 and 2 land on customers 1 and 2.
        renamed = e2e.JOIN_SQL.replace("bronze.orders o ", "bronze.orders o(customer_id, order_id) ")
        assert {r["region"]: int(r["revenue"]) for r in od._oracle(path, renamed)} == {
            "North": 100,
            "South": 50,
        }
        monkeypatch.setattr(e2e, "JOIN_SQL", renamed)
        env, _ = e2e._ask(app, path, space_id, monkeypatch)
        _abstains(env, 100)
        assert "50" not in str(env["text"])
    finally:
        reset_ontology_data_store()


# --- 7. the AI floor ------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_the_ai_floor_does_not_serve_a_renamed_list(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    sql, wrong = SHAPES[name]
    own = _floor_space(tmp_path, monkeypatch, minter)
    env = own.ask(Q, {"query_sql": sql})
    _abstains(env, wrong, named="unverified_join")
    assert NAMED in od._reasons(env) + str(env.get("ai_floor")), env
    assert own.cortex.executed == []


def test_the_ai_floor_does_not_serve_a_renamed_list_over_uploads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    """No declared link: the floor measures the join, and may not measure renamed columns."""
    own = ca03._file_space(tmp_path, monkeypatch, minter)
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    monkeypatch.delenv("DMS_AI_FLOOR_DIRECT", raising=False)
    sql = (
        f"SELECT SUM(CAST(o.amount AS INTEGER)) AS total FROM {ca03.ORDERS} o "
        f"JOIN {ca03.CUSTOMERS} c(region, customer_id) ON o.customer_id = c.region"
    )
    env = own.ask(ca03.ONE_TABLE_Q, {"query_sql": sql})
    _abstains(env, 250, named="unverified_join")
    assert NAMED in od._reasons(env) + str(env.get("ai_floor")), env
    assert own.cortex.executed == []


# --- 8. the default plain path --------------------------------------------------------


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_the_default_plain_path_keeps_refusing(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    """These five it always refused, by its own key check. Now it gives the list as the reason."""
    from dms_executor import plain_path
    from test_plain_door_guards_01 import _Model

    sql, wrong = SHAPES[name]
    own = od._space(tmp_path, monkeypatch, minter)
    monkeypatch.setenv("DMS_PLAIN_PATH", "1")
    plain_path.reset_cache()
    model = _Model([sql, sql], lambda rows: f"There are {rows[0]['school_count']} schools.")
    monkeypatch.setattr(plain_path, "ov_chat", model)
    try:
        env = own.ask(Q, {})
    finally:
        plain_path.reset_cache()
    assert model.ran, "the plain path did not run"
    _abstains(env, wrong)
    assert own.cortex.executed == []


# --- 9. what still answers ------------------------------------------------------------


@pytest.mark.parametrize("sql", [od.VERIFIED_SQL, LEFT_JOIN_CTE], ids=["join", "left_join_cte"])
def test_a_correct_join_with_no_list_still_serves_three(
    sql: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    own = od._space(tmp_path, monkeypatch, minter)
    env = own.ask(Q, _gen(sql))
    _serves(env, [{"school_count": TRUTH}], sql)
    assert own.cortex.executed == [sql]


@pytest.mark.parametrize("name", sorted(ONE_READ_WITH_A_LIST))
def test_one_read_of_one_table_keeps_its_list(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    sql = ONE_READ_WITH_A_LIST[name]
    own = od._space(tmp_path, monkeypatch, minter)
    env = own.ask(ONE_TABLE_Q, _gen(sql))
    _serves(env, [{"total": 4}], sql)
    assert own.cortex.executed == [sql]


def test_a_calendar_that_names_its_own_output_still_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``generate_series(...) AS t(d)`` renames no stored column, so it is no reason to refuse."""
    env, db, executed = dj._ask(
        monkeypatch, tmp_path, asked=CALENDAR_Q, planted=CALENDAR, space_id=dj.FINANCE
    )
    assert dj._rows(db, CALENDAR) == [{"total": CALENDAR_TRUTH}]
    assert_envelope_valid(env)
    assert env["badge"] == "L2_VALIDATED", (env.get("text"), env.get("assumptions"))
    assert env["abstained"] is False
    assert [int(r["total"]) for r in env["rows"]] == [CALENDAR_TRUTH]
    assert [v["value"] for v in env["values"]] == [float(CALENDAR_TRUTH)]
    assert str(CALENDAR_TRUTH) in str(env["text"])
    assert executed == [CALENDAR]


# --- 10. the named cost ---------------------------------------------------------------


def test_named_cost_a_correct_join_whose_list_repeats_the_real_names_abstains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter, store: OntologyStore
) -> None:
    """Right, and it served 3 before. Mapping a list to real columns is parked."""
    own = od._space(tmp_path, monkeypatch, minter)
    assert od._oracle(own.lake, SAME_NAMES_IN_ORDER) == [{"school_count": TRUTH}]
    env = own.ask(Q, _gen(SAME_NAMES_IN_ORDER))
    _abstains(env, TRUTH)
    assert own.cortex.executed == []


# --- 11. units ------------------------------------------------------------------------

_COLS = {
    "jan": {"order_id", "customer_id"},
    "feb": {"order_id", "customer_id"},
    "t": {"a", "b"},
    "u": {"a", "b"},
}


def _why(sql: str) -> str | None:
    return unverified_join_reason(sql, Ontology(), [], columns_of=_COLS)


def test_a_same_shape_union_all_whose_arms_carry_a_list_refuses() -> None:
    arms = "SELECT customer_id FROM jan{0} UNION ALL SELECT customer_id FROM feb{0}"
    assert _why(arms.format("")) is None
    assert _why(arms.format(" x(customer_id, order_id)")) == NAMED
    total = "SELECT COUNT(DISTINCT customer_id) AS n FROM ({}) q{}"
    assert _why(total.format(arms.format(""), "")) is None
    assert _why(total.format(arms.format(" x(customer_id, order_id)"), "")) == NAMED
    # A list that repeats the one name written under it hides nothing. Any other name does.
    assert _why(total.format(arms.format(""), "(customer_id)")) is None
    assert _why(total.format(arms.format(""), "(order_id)")) == NAMED


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 FROM (t) x(b, a) JOIN u ON x.a = u.a",
        "FROM t x(b, a) JOIN u ON x.a = u.a",
        "SELECT 1 FROM (t JOIN u ON t.a = u.a) x(b, a)",
        "SELECT 1 FROM t, LATERAL (SELECT a, b FROM u) x(b, a) WHERE t.a = x.a",
        "SELECT 1 FROM t x(b, a), u WHERE x.a = u.a",
        "SELECT 1 FROM t WHERE EXISTS (SELECT 1 FROM u x(b, a) WHERE x.a = t.a)",
        "SELECT 1 FROM t WHERE t.a IN (SELECT a FROM t x(b, a))",
        "WITH t AS (SELECT * FROM t), u(b, a) AS (SELECT * FROM u) SELECT 1 FROM t JOIN u ON t.a = u.a",
        "WITH c AS (WITH d(b, a) AS (SELECT * FROM u) SELECT * FROM d) SELECT 1 FROM t LEFT JOIN c ON t.a = c.a",
        "SELECT 1 FROM t JOIN UNNEST((SELECT LIST(b) FROM u)) x(a) ON t.a = x.a",
    ],
)
def test_every_place_a_list_can_hide_refuses(sql: str) -> None:
    assert _why(sql) == NAMED


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(a) FROM t x(a)",
        "WITH c(k, n) AS (SELECT a, COUNT(*) FROM t GROUP BY a) SELECT SUM(n) FROM c WHERE n > (SELECT AVG(n) FROM c)",
        # ONE-ROW-01: the top one joined back to its own table is one table.
        "WITH top(k) AS (SELECT a FROM t GROUP BY a ORDER BY COUNT(*) DESC LIMIT 1) SELECT COUNT(*) FROM t JOIN top ON t.a = top.k",
    ],
)
def test_one_table_keeps_its_list(sql: str) -> None:
    assert _why(sql) is None


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM t, (VALUES (1), (2)) v(n)",
        "SELECT COUNT(*) FROM t, UNNEST([1, 2]) x(n)",
        "SELECT COUNT(*) FROM t, generate_series(1, 3) g(n)",
        "SELECT a FROM t x(a) UNION ALL SELECT 0",
    ],
)
def test_one_table_beside_a_named_output_keeps_its_old_refusal(sql: str) -> None:
    why = str(_why(sql))
    assert why.startswith("unverified_join:") and why != NAMED
