"""KEEP-NONE-01: "which suppliers are late, and which open orders does that hit?"

Four suppliers were late. One had no open order, so an inner join dropped it and the answer
said "three suppliers are running late". The prompt now asks for a LEFT JOIN with the order's
conditions in ON. This checks that such a statement is served whole: the late supplier with no
open order is in the rows and in the text.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import reset_cache, run_plain, system_prompt

SUP, ORD = "bronze.suppliers", "bronze.sales_orders"
SQL = (
    "SELECT s.supplier_name, o.order_id FROM bronze.suppliers s LEFT JOIN bronze.sales_orders o "
    "ON o.supplier_id = s.supplier_id AND o.status = 'Open' "
    "WHERE s.actual_days > 1.2 * s.contract_days ORDER BY 1, 2"
)


def _lake(tmp_path: Path) -> Path:
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA bronze")
    con.execute(
        f"CREATE TABLE {SUP} (supplier_id VARCHAR PRIMARY KEY, supplier_name VARCHAR, "
        "contract_days INTEGER, actual_days INTEGER)"
    )
    con.execute(
        f"CREATE TABLE {ORD} (order_id VARCHAR PRIMARY KEY, "
        f"supplier_id VARCHAR REFERENCES {SUP}(supplier_id), status VARCHAR)"
    )
    con.execute(f"INSERT INTO {SUP} VALUES ('S1','Aldi',10,20), ('S2','Boron',10,20), "
                "('S3','Cobalt',10,10)")
    con.execute(f"INSERT INTO {ORD} VALUES ('O1','S1','Open'), ('O2','S2','Shipped'), "
                "('O3','S3','Open')")
    con.close()
    return db


def test_a_late_supplier_with_no_open_order_is_still_listed(tmp_path: Path) -> None:
    reset_cache()

    def chat(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        call = {"name": "run_sql", "arguments": json.dumps({"sql": SQL})}
        if [t["function"]["name"] for t in tools] == ["list_quantities"]:
            call = {"name": "list_quantities", "arguments": json.dumps({"quantities": []})}
        elif any(m.get("role") == "tool" for m in messages):
            answer = {
                "answers_question": True,
                "direct_answer": "Late suppliers are Aldi and Boron. Boron has no open order.",
                "figures": [],
            }
            call = {"name": "return_answer", "arguments": json.dumps(answer)}
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "1", "type": "function", "function": call}],
        }
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}

    env = run_plain(
        "Which suppliers are late, and which open orders does that hit?",
        warehouse=_lake(tmp_path),
        grantable={SUP, ORD},
        dialect="duckdb",
        space_id="0b8f9a52-6c3e-4f0a-9d59-0f4f3a1c2d11",
        chat=chat,
    )["envelope"]
    reset_cache()
    assert_envelope_valid(env)
    assert env["abstained"] is False, env["text"]
    assert [(r["supplier_name"], r["order_id"]) for r in env["rows"]] == [
        ("Aldi", "O1"),
        ("Boron", None),
    ]
    assert "Aldi" in env["text"] and "Boron" in env["text"]


def test_the_prompt_asks_for_records_that_touch_nothing() -> None:
    assert "also one that touches nothing" in system_prompt()
