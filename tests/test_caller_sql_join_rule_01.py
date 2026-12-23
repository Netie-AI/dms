"""RULE-16-CALLER-SQL-01. SQL a Studio caller or a skill hands in runs the model-SQL checks.

``wiring.run_gated_sql`` serves the skill runner (#1044) and the workflow cards (#1045).
It checked grants and EXPLAIN only, so a join on no verified link returned fanned-out rows.
"""

from __future__ import annotations

import pytest
from dms_api import wiring
from dms_executor.demo_warehouse import ensure_demo_warehouse


def test_a_cross_join_is_refused() -> None:
    ensure_demo_warehouse()
    with pytest.raises(ValueError, match="join"):
        sql = "select count(*) as n from shipments a, shipments b"
        wiring.run_gated_sql(space_id=None, sql=sql)


def test_a_one_table_count_still_runs() -> None:
    ensure_demo_warehouse()
    out = wiring.run_gated_sql(space_id=None, sql="select count(*) as n from shipments")
    assert out["ok"] is True and out["rows"] == [{"n": 5}]


def test_an_ungranted_read_is_still_refused() -> None:
    ensure_demo_warehouse()
    with pytest.raises(ValueError, match="ungranted"):
        wiring.run_gated_sql(space_id=None, sql="select * from query_table('suppliers')")
