"""DEMO-JOIN-RULE-01 (part b): the judge's fixed SQL takes the generate path's checks.

Found in the readiness audit of 2026-12-02 (item 2): with the judge on, a
``fixed_sql`` was checked by grants, EXPLAIN and the word rules only. Rule 16,
the no-ontology rule and the total guard never saw it, so a fan-out "fix"
served its inflated total under a green badge. Now ``_structural_reason`` and
the post-judge ``_sql_checks`` run ``rewritten_sql_reason``: the ask's own
checker (``ai_lane_sql_check`` plus ``repeated_input_reason``), bound per ask.
No new gate. Asserted on ``POST /v1/chat/ask`` (rules 10/10a).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_connect_ask_03 as ca3
from dms_executor import qualifier_ai
from dms_executor.manifest import ManifestMinter
from test_onto_derive_01 import _oracle, make_minter

OPS = "dddddddd-dddd-dddd-dddd-dddddddddddd"

#: Each order of a customer is summed once per order that customer has: 400, not 250.
FILE_FAN_OUT = (
    "SELECT SUM(CAST(o.amount AS INTEGER)) AS total FROM bronze.orders o "
    "JOIN bronze.orders o2 ON o.customer_id = o2.customer_id"
)
FILE_ONE_TABLE_FIX = (
    "SELECT SUM(CAST(amount AS INTEGER)) AS total FROM bronze.orders WHERE order_id > 0"
)
CAPACITY_Q = "What is the total warehouse capacity?"
CAPACITY_TRUE = "SELECT SUM(capacity_kg) AS total FROM locations"
#: Each location counted once per stock lot it holds.
DEMO_FAN_OUT = (
    "SELECT SUM(l.capacity_kg) AS total FROM locations l "
    "JOIN inventory i ON i.location_id = l.location_id"
)


def _chat(payload: dict[str, Any]) -> dict[str, Any]:
    content = json.dumps(payload)
    return {
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ]
    }


def _judge(monkeypatch: pytest.MonkeyPatch, fix: str) -> list[str]:
    """Not honored, with ``fix`` as its fixed SQL; the fix itself is honored on review."""
    reviewed: list[str] = []

    def transport(body: dict[str, Any]) -> dict[str, Any]:
        seen = json.dumps(body)
        reviewed.append(seen)
        if json.dumps(fix)[1:-1] in seen:
            return _chat(
                {
                    "requirements": [{"requirement": "the total asked for", "verdict": "honored"}],
                    "suggested_question": None,
                }
            )
        return _chat(
            {
                "requirements": [{"requirement": "the total asked for", "verdict": "not_honored"}],
                "suggested_question": None,
                "fixed_sql": fix,
            }
        )

    monkeypatch.setenv("DMS_QUALIFIER_AI", "1")
    monkeypatch.setattr(qualifier_ai, "default_transport", transport)
    return reviewed


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return make_minter(monkeypatch)


@pytest.fixture(autouse=True)
def _flags(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for name in ("DMS_SCHEMA_CONTEXT", "DMS_AI_FIRST", "DMS_VQ_RAG", "DMS_DEF_VALIDATE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DMS_PIPELINE_FAILURE_JSONL", str(tmp_path / "failures.jsonl"))
    from dms_executor.reconfirm import _reset_reconfirm

    _reset_reconfirm()
    yield


def _not_served(env: dict[str, Any], wrong: float, executed: list[str], fix: str) -> None:
    assert env["abstained"] is True, (env.get("badge"), env.get("text"))
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    text = str(env.get("text") or "")
    for shown in {f"{wrong:.0f}", f"{wrong:,.0f}"}:
        assert not re.search(rf"\b{re.escape(shown)}\b", text), text
    assert fix not in executed, executed


def test_a_fan_out_fix_in_a_file_space_is_not_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    rig = ca3._file_space(tmp_path, monkeypatch, minter)
    wrong = _oracle(rig.lake, FILE_FAN_OUT)[0]["total"]
    assert wrong > ca3.ONE_TABLE_TRUTH, wrong  # the danger is real on this lake
    reviewed = _judge(monkeypatch, FILE_FAN_OUT)
    env = rig.ask(ca3.ONE_TABLE_Q, ca3._gen(ca3.ONE_TABLE_SQL))
    assert reviewed, "the judge was not asked"
    _not_served(env, float(wrong), rig.cortex.executed, FILE_FAN_OUT)


def test_a_fan_out_fix_on_a_demo_space_is_not_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    client, cortex, _app, lake = ca3._app(tmp_path, monkeypatch, minter)
    rig = ca3._Rig(client, cortex, OPS, lake)
    wrong = _oracle(lake, DEMO_FAN_OUT)[0]["total"]
    true = _oracle(lake, CAPACITY_TRUE)[0]["total"]
    assert wrong > true, (wrong, true)
    reviewed = _judge(monkeypatch, DEMO_FAN_OUT)
    env = rig.ask(CAPACITY_Q, ca3._gen(CAPACITY_TRUE))
    assert reviewed, "the judge was not asked"
    _not_served(env, float(wrong), cortex.executed, DEMO_FAN_OUT)


def test_a_one_table_fix_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    rig = ca3._file_space(tmp_path, monkeypatch, minter)
    _judge(monkeypatch, FILE_ONE_TABLE_FIX)
    env = rig.ask(ca3.ONE_TABLE_Q, ca3._gen(ca3.ONE_TABLE_SQL))
    assert env["abstained"] is False, (env.get("badge"), env.get("text"), env.get("assumptions"))
    assert env["rows"] == [{"total": ca3.ONE_TABLE_TRUTH}]
    assert rig.cortex.executed == [FILE_ONE_TABLE_FIX]
    assert str(ca3.ONE_TABLE_TRUTH) in str(env.get("text") or ""), env.get("text")
