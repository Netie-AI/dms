"""A refused join names the uploaded files, not the lake's stored table names."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
from dms_executor.plain_path import reset_cache, run_plain


def _ask(tmp_path: Path, left: str, right: str) -> dict[str, Any]:
    db = tmp_path / "lake.duckdb"
    con = duckdb.connect(str(db))
    con.execute("create schema bronze")
    con.execute(f"create table bronze.{left} as select * from (values (1, 'a')) t(x, note)")
    con.execute(f"create table bronze.{right} as select * from (values (7, 'b')) t(y, memo)")
    con.close()
    reset_cache()
    sql = f"select l.x from bronze.{left} l join bronze.{right} r on l.note = r.memo"
    call = {"name": "run_sql", "arguments": json.dumps({"sql": sql})}
    message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": "1", "type": "function", "function": call}],
    }
    reply = {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}
    env: dict[str, Any] = run_plain(
        "which orders did each shipper carry",
        warehouse=db,
        grantable={f"bronze.{left}", f"bronze.{right}"},
        dialect="duckdb",
        space_id="sp-names",
        chat=lambda *_a, **_k: reply,
    )["envelope"]
    assert env["abstained"] is True
    assert env["rows"] == []
    return env


def test_a_refused_join_reads_in_file_names(tmp_path: Path) -> None:
    text = _ask(tmp_path, "shippers_7061394f", "orders_334908b5")["text"]
    assert "shippers and orders" in text or "orders and shippers" in text
    assert "bronze" not in text
    assert "7061394f" not in text


def test_two_uploads_of_one_file_stay_apart(tmp_path: Path) -> None:
    text = _ask(tmp_path, "orders_11111111", "orders_22222222")["text"]
    assert "11111111" in text
    assert "22222222" in text
