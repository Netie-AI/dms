"""PEOPLE-MAP-GRANT-01: people-map entries are not a data grant.

A Space that knows who works there but has no granted table and no connected
source refuses. It reads nothing, not even the directory tables.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from dms_core.control_plane import connect_grants
from dms_core.people_map import reset_space_maps, space_map_store
from dms_executor import Executor
from dms_executor import demo_warehouse as dw
from dms_executor.envelope import assert_envelope_valid


class _NoCortex:
    """Any engine call here is the defect."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"cortex.{name} was called for an ungranted Space")


@pytest.fixture()
def space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, Executor]]:
    lake = tmp_path / "l.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(lake))
    monkeypatch.setenv("DMS_SQL_SOURCE_BIND", "1")
    dw._SEEDED.clear()
    dw.ensure_demo_warehouse(lake)
    reset_space_maps()
    connect_grants.reset()
    sid = str(uuid.uuid4())
    connect_grants.register_source(
        source_id="src_pm",
        space_id=sid,
        connector_id="postgres",
        exposed=["sales"],
        actor="steward",
        token_id="t",
    )
    space_map_store().upsert_person(
        space_id=sid, person_id="p1", name="Ann Lee", job_role="ops", team="a", location="KL"
    )
    yield sid, Executor(cortex=_NoCortex(), warehouse_path=lake)
    connect_grants.reset()
    reset_space_maps()


@pytest.mark.parametrize("question", ["who works here?", "what did we sell last month?"])
def test_people_entries_without_a_grant_refuse(
    space: tuple[str, Executor], question: str
) -> None:
    sid, executor = space
    assert executor.grantable_tables(space_id=sid) == []
    env = executor.live_ask(question, space_id=sid)
    assert_envelope_valid(env)
    assert env["abstained"] is True
    assert env["rows"] == [] and env["values"] == []
    assert env.get("sql_used") in (None, "")
    assert "Ann Lee" not in str(env)
