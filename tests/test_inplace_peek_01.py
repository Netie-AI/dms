"""INPLACE-PEEK-01: a lookup on a connected database is not served as the answer.

The system prompt tells the model to look things up with ``peek_sql``. The
in-place path did not offer it, so a lookup went through ``run_sql``, ended the
loop and reached the person as the answer.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor.inplace_ask import run_inplace_ask
from fixtures.trading_company import build_trading_company_space
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"c_{name}",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ],
                }
            }
        ]
    }


def test_peek_informs_and_only_run_sql_is_served(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "tariffs.sqlite")
    con.execute("create table sku_tariffs (sku_code text primary key, tariff_band text)")
    con.executemany(
        "insert into sku_tariffs values (?, ?)",
        [("A", "ASEAN-ZERO"), ("B", "STAPLE"), ("C", "ASEAN-ZERO")],
    )
    con.commit()
    con.close()
    rig.as_person("mei_sg")
    reg = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-sources",
        json={
            "source_id": "src_tariffs",
            "alias": "tariffs_db",
            "name": "Tariffs",
            "kind": "sqlite",
            "database": "tariffs.sqlite",
            "owner_person_id": "mei_sg",
            "query_person_ids": ["mei_sg"],
            "location": "Singapore",
        },
    )
    assert reg.status_code == 201, reg.text

    seen: list[dict[str, Any]] = []
    offered: list[str] = []
    script = [
        _call("peek_sql", {"sql": "SELECT DISTINCT tariff_band FROM tariffs_db.sku_tariffs"}),
        _call(
            "run_sql",
            {
                "sql": "SELECT COUNT(*) AS n FROM tariffs_db.sku_tariffs "
                "WHERE tariff_band = 'ASEAN-ZERO'",
                "measures": "items in the zero tariff band",
                "answers_question": True,
                "sentence": "{f1} items are in the zero band.",
            },
        ),
    ]

    def chat(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        seen[:] = messages
        offered.extend(t["function"]["name"] for t in kwargs.get("tools") or [])
        if script:
            return script.pop(0)
        return _call(
            "return_answer",
            {"direct_answer": "{f1} items are in the zero band.", "figures": [2]},
        )

    out = run_inplace_ask(
        "how many items are in the zero tariff band",
        warehouse=rig.lake,
        grantable=set(),
        dialect="duckdb",
        space_id=fx.space_id,
        asker="mei_sg",
        chat=chat,
    )
    assert "peek_sql" in offered
    peeked = next(m for m in seen if m.get("role") == "tool")
    assert "STAPLE" in json.dumps(peeked)
    assert out["rows"] == [{"n": 2}]
    assert "2" in out["text"] and not out["abstained"]
