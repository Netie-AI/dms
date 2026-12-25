"""PROVEN-JOIN-01: DMS_PROVEN_JOINS lets the data prove a join nobody declared.

Proof: the parent column is unique and non-null, every child value is in it, the
types match, the child column is not the child's own key, and an integer child
column is written like a pointer to that table. Anything short of that keeps the
rule 16 refusal. Flag off: unchanged. The fan-trap rule still applies on top.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.inplace_ask import run_inplace_ask
from fixtures.trading_company import build_trading_company_space
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

FLAG = "DMS_PROVEN_JOINS"

SCHEMA = """
create table depots (code text primary key, region text, capacity integer);
create table bins (id integer primary key, zone text);
create table loose (code text, region text);
create table runs (
    id integer primary key, dest text, orphan_dest text, qty integer,
    dest_no integer, bin_ref integer
);
insert into depots values ('KL','central',100), ('PG','north',200);
insert into bins values (1,'a'), (2,'b'), (3,'c');
insert into loose values ('KL','central'), ('KL','south'), ('PG','north');
insert into runs values
    (1,'KL','KL',1,1,1), (2,'KL','JB',2,1,2), (3,'PG','PG',3,2,1);
"""


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    fn = {"name": name, "arguments": json.dumps(args)}
    calls = [{"id": f"c_{name}", "type": "function", "function": fn}]
    return {"choices": [{"message": {"role": "assistant", "tool_calls": calls}}]}


@pytest.fixture
def ask(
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

    def run(sql: str, figure: int) -> dict[str, Any]:
        script = [_call("run_sql", {"sql": sql})]

        def chat(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            names = [t["function"]["name"] for t in kwargs.get("tools") or []]
            if names == ["list_quantities"]:
                return _call("list_quantities", {"quantities": [figure]})
            if "run_sql" in names and script:
                return script.pop(0)
            return _call(
                "return_answer",
                {"direct_answer": "The total is {f1}.", "figures": [figure]},
            )

        out = run_inplace_ask(
            "what is the total quantity",
            warehouse=rig.lake,
            grantable=set(),
            dialect="duckdb",
            space_id=fx.space_id,
            asker="mei_sg",
            chat=chat,
        )
        env = out["envelope"]
        assert_envelope_valid(env)
        return env

    return run


def _join(child_col: str, parent: str, parent_col: str, agg: str = "SUM(r.qty)") -> str:
    return (
        f"SELECT {agg} AS n FROM ops.runs r JOIN ops.{parent} p ON r.{child_col} = p.{parent_col}"
    )


CENTRAL = _join("dest", "depots", "code") + " WHERE p.region = 'central'"


def test_flag_off_still_refuses(ask: Any) -> None:
    out = ask(CENTRAL, 3)
    assert out["abstained"] is True and out["rows"] == []


def test_a_join_the_data_proves_is_served(ask: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLAG, "1")
    out = ask(CENTRAL, 3)
    assert out["abstained"] is False, out["text"]
    assert out["rows"] == [{"n": 3}]
    assert "3" in out["text"]


@pytest.mark.parametrize(
    "sql",
    [
        # parent not unique: central and south both claim KL, the total doubles
        _join("dest", "loose", "code"),
        # JB has no depot: an inner join silently drops its quantity
        _join("orphan_dest", "depots", "code"),
        # a quantity 1..3 sits inside bin ids 1..3 by accident
        _join("qty", "bins", "id"),
        # two surrogate id ranges contain each other by accident
        _join("id", "bins", "id"),
        # integer against text
        _join("dest_no", "depots", "code"),
        # proven many-to-one, but a parent column summed over child rows fans out
        _join("dest", "depots", "code", agg="SUM(p.capacity)"),
    ],
    ids=["not_unique", "orphan", "count_column", "two_ids", "types", "fan_trap"],
)
def test_adversaries_stay_refused(ask: Any, monkeypatch: pytest.MonkeyPatch, sql: str) -> None:
    monkeypatch.setenv(FLAG, "1")
    out = ask(sql, 6)
    assert out["abstained"] is True, out["rows"]
    assert out["rows"] == [] and out["values"] == []


def test_an_integer_pointer_named_for_the_table_is_proven(
    ask: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FLAG, "1")
    out = ask(_join("bin_ref", "bins", "id") + " WHERE p.zone = 'a'", 4)
    assert out["rows"] == [{"n": 4}], out["text"]
