"""FAN-HELP-01: DMS_FAN_HELP tells the writer how to rewrite a row-repeating join.

The join rule is unchanged. Each refused shape gets a rewrite, the rewritten
form passes the rule with the right figure, and rewrites that would give a wrong
figure are still refused.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.inplace_ask import run_inplace_ask
from dms_executor.inplace_query import InplaceQueryError, build_space_catalog, execute_space_sql
from dms_executor.plain_askback import fan_help
from fixtures.trading_company import build_trading_company_space
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

FLAG = "DMS_FAN_HELP"

SCHEMA = """
create table depots (depot_id integer primary key, region text, capacity integer);
create table runs (run_id integer primary key, depot_id integer references depots, qty integer);
create table visits (visit_id integer primary key, depot_id integer references depots,
    fee integer);
insert into depots values (1,'central',100), (2,'central',100), (3,'north',200);
insert into runs values (1,1,5), (2,1,7), (3,2,11);
insert into visits values (1,1,2), (2,1,3), (3,2,4);
"""

J_RUNS = "ops.depots d JOIN ops.runs r ON r.depot_id = d.depot_id"
CHASM = (
    f"SELECT SUM(r.qty) AS q, SUM(v.fee) AS f FROM {J_RUNS} "
    "JOIN ops.visits v ON v.depot_id = d.depot_id"
)
IN_RUNS = "d.depot_id IN (SELECT r.depot_id FROM ops.runs r WHERE r.qty > 0)"

#: kind -> (refused statement, rewrite the hint asks for, its right rows)
CASES: dict[str, tuple[str, str, list[dict[str, Any]]]] = {
    "fan_trap": (
        f"SELECT SUM(d.capacity) AS n FROM {J_RUNS}",
        f"SELECT SUM(d.capacity) AS n FROM ops.depots d WHERE {IN_RUNS}",
        [{"n": 200}],
    ),
    "fan_count": (
        f"SELECT COUNT(d.depot_id) AS n FROM {J_RUNS}",
        f"SELECT COUNT(DISTINCT d.depot_id) AS n FROM {J_RUNS}",
        [{"n": 2}],
    ),
    "fan_both_sides": (
        f"SELECT SUM(d.capacity) AS c, SUM(r.qty) AS q FROM {J_RUNS}",
        "SELECT d.depot_id, d.capacity, a.q FROM ops.depots d LEFT JOIN (SELECT depot_id, "
        "SUM(qty) AS q FROM ops.runs GROUP BY depot_id) a ON a.depot_id = d.depot_id",
        [
            {"depot_id": 1, "capacity": 100, "q": 12},
            {"depot_id": 2, "capacity": 100, "q": 11},
            {"depot_id": 3, "capacity": 200, "q": None},
        ],
    ),
    "chasm_trap": (
        CHASM,
        "SELECT d.depot_id, a.q, b.f FROM ops.depots d "
        "LEFT JOIN (SELECT depot_id, SUM(qty) AS q FROM ops.runs GROUP BY depot_id) a "
        "ON a.depot_id = d.depot_id "
        "LEFT JOIN (SELECT depot_id, SUM(fee) AS f FROM ops.visits GROUP BY depot_id) b "
        "ON b.depot_id = d.depot_id",
        [
            {"depot_id": 1, "q": 12, "f": 5},
            {"depot_id": 2, "q": 11, "f": 4},
            {"depot_id": 3, "q": None, "f": None},
        ],
    ),
    "parent_rows_repeat": (
        f"SELECT d.region FROM {J_RUNS}",
        f"SELECT d.region FROM ops.depots d WHERE {IN_RUNS}",
        [{"region": "central"}, {"region": "central"}],
    ),
    "parent_distinct_key": (
        f"SELECT d.region FROM {J_RUNS}",
        f"SELECT DISTINCT d.depot_id, d.region FROM {J_RUNS}",
        [{"depot_id": 1, "region": "central"}, {"depot_id": 2, "region": "central"}],
    ),
}

#: Rewrites that look like the hint and give a wrong figure.
WRONG = {
    "sum_distinct_value": f"SELECT SUM(DISTINCT d.capacity) AS n FROM {J_RUNS}",
    "count_distinct_non_key": f"SELECT COUNT(DISTINCT d.region) AS n, SUM(d.capacity) AS c "
    f"FROM {J_RUNS}",
    "grouped_but_still_joined": f"SELECT d.region, SUM(d.capacity) AS n FROM {J_RUNS} "
    "GROUP BY d.region",
    "distinct_then_sum": f"SELECT DISTINCT d.region, SUM(d.capacity) AS n FROM {J_RUNS} "
    "GROUP BY d.region",
    "chasm_grouped": f"{CHASM} GROUP BY d.region",
    "chasm_derived_summed_again": (
        "SELECT SUM(a.q) AS q, SUM(d.capacity) AS c FROM ops.depots d "
        "JOIN ops.visits v ON v.depot_id = d.depot_id "
        "JOIN (SELECT depot_id, SUM(qty) AS q FROM ops.runs GROUP BY depot_id) a "
        "ON a.depot_id = d.depot_id"
    ),
    "derived_not_one_row_per_key": (
        "SELECT SUM(d.capacity) AS n FROM ops.depots d JOIN "
        "(SELECT depot_id, qty, COUNT(*) AS c FROM ops.runs GROUP BY depot_id, qty) a "
        "ON a.depot_id = d.depot_id"
    ),
}


@pytest.fixture
def space(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    monkeypatch.delenv(FLAG, raising=False)
    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "ops.sqlite")
    con.executescript(SCHEMA)
    con.commit()
    con.close()
    rig.as_person("mei_sg")
    reg = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-sources",
        json={
            "source_id": "src_ops",
            "alias": "ops",
            "name": "Ops",
            "kind": "sqlite",
            "database": "ops.sqlite",
            "owner_person_id": "mei_sg",
            "query_person_ids": ["mei_sg"],
            "location": "Singapore",
        },
    )
    assert reg.status_code == 201, reg.text
    return rig, fx.space_id


def _catalog(space: Any) -> Any:
    rig_, space_id = space
    return build_space_catalog(
        space_id=space_id, warehouse=rig_.lake, lake_grantable=set(), caller_person_id="mei_sg"
    )


def _refusal(sql: str, catalog: Any) -> str:
    with pytest.raises(InplaceQueryError) as caught:
        execute_space_sql(sql, catalog)
    return str(caught.value.code)


@pytest.mark.parametrize("case", list(CASES))
def test_refused_shape_has_a_hint_and_the_rewrite_is_right(
    space: Any, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    refused, rewrite, rows = CASES[case]
    catalog = _catalog(space)
    reason = _refusal(refused, catalog)
    assert fan_help(reason, refused) == "", "flag off: no hint"
    monkeypatch.setenv(FLAG, "1")
    hint = fan_help(reason, refused)
    assert "ops.depots" in hint and "depot_id" in hint, (reason, hint)
    got = execute_space_sql(rewrite, catalog).rows
    assert sorted(got, key=str) == sorted(rows, key=str)


@pytest.mark.parametrize("name", list(WRONG))
def test_wrong_rewrites_stay_refused(
    space: Any, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(FLAG, "1")
    assert _refusal(WRONG[name], _catalog(space)).startswith(
        ("unverified_join:", "fanout", "repeated_input")
    )


def test_the_writer_is_told_and_the_rewrite_is_served(
    space: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FLAG, "1")
    rig_, space_id = space
    refused, rewrite, _rows = CASES["fan_trap"]
    script = [refused, rewrite]
    told: list[str] = []

    def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
        fn = {"name": name, "arguments": json.dumps(args)}
        calls = [{"id": f"c{len(script)}", "type": "function", "function": fn}]
        return {"choices": [{"message": {"role": "assistant", "tool_calls": calls}}]}

    def chat(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        names = [t["function"]["name"] for t in kwargs.get("tools") or []]
        if names == ["list_quantities"]:
            return call("list_quantities", {"quantities": [200]})
        told.extend(str(m["content"]) for m in messages if m.get("role") == "tool")
        if "run_sql" in names and script:
            return call("run_sql", {"sql": script.pop(0)})
        return call("return_answer", {"direct_answer": "It is {f1}.", "figures": [200]})

    out = run_inplace_ask(
        "what is the total capacity",
        warehouse=rig_.lake,
        grantable=set(),
        dialect="duckdb",
        space_id=space_id,
        asker="mei_sg",
        chat=chat,
    )
    env = out["envelope"]
    assert_envelope_valid(env)
    assert any("how_to_fix" in text and "ops.depots" in text for text in told), told
    assert env["rows"] == [{"n": 200}] and "200" in env["text"]
