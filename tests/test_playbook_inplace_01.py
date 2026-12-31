"""Playbook agent must read a Space's in-place tables, not only the warehouse file.

The warehouse lake does not hold these tables. A schema built from the warehouse
alone cannot answer. Invented mill tables only.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.playbook_agent import take_playbook
from fixtures.trading_company import build_trading_company_space
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "playbook_mill"


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ]
                }
            }
        ]
    }


class Script:
    def __init__(self, steps: list[Any]) -> None:
        self.steps = list(steps)
        self.seen: list[list[dict[str, Any]]] = []

    def __call__(self, messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        self.seen.append(messages)
        if not self.steps:
            raise AssertionError("script exhausted")
        step = self.steps.pop(0)
        return step(messages) if callable(step) else step


def test_inplace_space_tables_are_visible_and_answer(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    monkeypatch.setenv("DMS_PLAYBOOK_AGENT", "1")
    monkeypatch.setenv("DMS_PLAYBOOK_DIR", str(FIXTURE_DIR))
    con = sqlite3.connect(root / "mill.sqlite")
    con.executescript(
        """
        CREATE TABLE orders (
            order_id INTEGER, customer_id INTEGER, status TEXT, ordered_on TEXT
        );
        INSERT INTO orders VALUES
            (10, 1, 'shipped', '2026-01-04'),
            (11, 1, 'cancelled', '2026-01-05'),
            (12, 2, 'shipped', '2026-02-01');
        """
    )
    con.commit()
    con.close()
    rig.as_person("mei_sg")
    reg = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-sources",
        json={
            "source_id": "src_mill",
            "alias": "mill_db",
            "name": "Millbrook",
            "kind": "sqlite",
            "database": "mill.sqlite",
            "owner_person_id": "mei_sg",
            "query_person_ids": ["mei_sg"],
            "location": "Johor",
        },
    )
    assert reg.status_code == 201, reg.text

    sql = "SELECT COUNT(*) AS n FROM mill_db.orders WHERE status = 'shipped'"
    chat = Script(
        [_call("run_sql", {"sql": sql}), _call("return_answer", {"text": "2"})]
    )
    env = take_playbook(
        "How many orders have shipped?",
        warehouse=rig.lake,
        grantable=set(),
        dialect="duckdb",
        space_id=fx.space_id,
        session_id="s",
        chat=chat,
        asker="mei_sg",
    )
    assert env is not None
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert env["playbook_agent"] is True
    assert env["plan_origin"] == "playbook_agent"
    assert env["rows"][0]["n"] == 2
    assert "2" in str(env["text"])
    prefix = chat.seen[0][0]["content"][0]["text"]
    assert "mill_db.orders" in prefix
    assert "shipped" in prefix
