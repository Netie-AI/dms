"""INPLACE-ASK-01: a connected database offers ask_person, as the shared prompt says.

The system prompt tells the model to call ``ask_person`` when a question has two
honest readings. The in-place path has its own tool list and did not offer it.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.inplace_ask import run_inplace_ask
from fixtures.trading_company import build_trading_company_space
from test_inplace_peek_01 import _call
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures


def test_model_can_ask_back_on_a_connected_database(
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

    offered: list[str] = []

    def chat(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        offered.extend(t["function"]["name"] for t in kwargs.get("tools") or [])
        return _call(
            "ask_person",
            {
                "why": "several_readings",
                "message": "Do you mean the best band by count or by value?",
                "readings": ["the band with most items", "the band with most value"],
            },
        )

    out = run_inplace_ask(
        "which is the best tariff band",
        warehouse=rig.lake,
        grantable=set(),
        dialect="duckdb",
        space_id=fx.space_id,
        asker="mei_sg",
        chat=chat,
    )
    assert "ask_person" in offered
    assert out["abstained"] is True and out["rows"] == []
    assert out["text"] == "Do you mean the best band by count or by value?"
    readings = [r["text"] for r in out["envelope"]["clarify"]["readings"]]
    assert readings == ["the band with most items", "the band with most value"]
    assert_envelope_valid(out["envelope"])
