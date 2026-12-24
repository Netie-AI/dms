"""TEXT-MONEY-01 (dms#947) on a database queried where it is.

The writer's DuckDB SQL is sent to the source in the source's own dialect. SQLite has no
``TRY_CAST``: it reads ``'RM 5000'`` as 0 and ``'1,200'`` as 1 without an error, so nothing is
NULL and the total is 301 for 6,500. The probe goes through the same door and sees it.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.inplace_ask import run_inplace_ask
from fixtures.trading_company import build_trading_company_space
from test_text_money_947 import _Writer
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

_READS = "TRY_CAST(REPLACE(REPLACE(cost, 'RM ', ''), ',', '') AS DOUBLE)"


@pytest.mark.parametrize(
    ("plan", "rows", "said"),
    [
        # 1200 + 5000 + 300 = 6500, and TBC in the other site.
        (["TRY_CAST(cost AS DOUBLE)"], None, "2 of the 3 filled cells in cost"),
        (["TRY_CAST(cost AS DOUBLE)", _READS], [{"total": 6500.0}], "6500"),
    ],
    ids=["held", "repaired"],
)
def test_a_total_over_text_in_a_connected_database(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    plan: list[str],
    rows: list[dict[str, Any]] | None,
    said: str,
) -> None:
    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "jobs.sqlite")
    con.execute("create table site_jobs (job text primary key, site text, cost text)")
    con.executemany(
        "insert into site_jobs values (?, ?, ?)",
        [("A", "KL", "1,200"), ("B", "KL", "RM 5000"), ("C", "KL", "300"), ("D", "JB", "TBC")],
    )
    con.commit()
    con.close()
    rig.as_person("mei_sg")
    reg = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-sources",
        json={
            "source_id": "src_jobs",
            "alias": "jobs_db",
            "name": "Jobs",
            "kind": "sqlite",
            "database": "jobs.sqlite",
            "owner_person_id": "mei_sg",
            "query_person_ids": ["mei_sg"],
            "location": "Singapore",
        },
    )
    assert reg.status_code == 201, reg.text
    model = _Writer()
    model.plan = [
        f"SELECT SUM({read}) AS total FROM jobs_db.site_jobs WHERE site = 'KL'" for read in plan
    ]
    env = run_inplace_ask(
        "what is the total cost in KL",
        warehouse=rig.lake,
        grantable=set(),
        dialect="duckdb",
        space_id=fx.space_id,
        asker="mei_sg",
        chat=model,
    )["envelope"]
    assert_envelope_valid(env)
    assert said in env["text"].replace(",", "") or said in env["text"], env["text"]
    if rows is None:
        assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
        assert "301" not in env["text"]
        return
    assert env["abstained"] is False and env["rows"] == rows
