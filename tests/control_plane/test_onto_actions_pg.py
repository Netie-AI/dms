"""The action engine on Postgres: the same cases as memory, plus what only a database shows."""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest
from dms_core.control_plane import onto_actions as oa
from dms_core.control_plane.onto_data import PostgresOntologyDataStore

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_onto_actions_01 as cases  # noqa: E402
from test_onto_actions_01 import ACTOR, SPACE, Bench, box, item  # noqa: E402


@pytest.fixture()
def tenant() -> str:
    return str(uuid.uuid4())


@pytest.fixture()
def bench(migrated_db: str, tenant: str) -> Bench:
    return Bench(oa.PostgresThings(migrated_db, tenant_id=tenant))


@pytest.mark.parametrize(
    "case",
    [
        cases.test_look_then_approve_then_undo,
        cases.test_create_rules,
        cases.test_change_rules,
        cases.test_link_rules,
        cases.test_all_or_nothing,
        cases.test_a_change_in_between_is_seen,
        cases.test_undoing_a_create_removes_it_and_the_key_is_free,
        cases.test_another_space_sees_nothing,
        cases.test_a_function_changes_a_thing_and_its_parts,
        cases.test_a_function_is_whole_or_nothing,
    ],
    ids=lambda f: f.__name__,
)
def test_same_as_memory(case: Any, bench: Bench) -> None:
    case(bench)


def _count(url: str, tenant: str, table: str) -> int:
    with psycopg.connect(url) as conn:
        got = conn.execute(f"SELECT COUNT(*) FROM dms.{table} WHERE tenant_id = %s", (tenant,))
        return int(got.fetchone()[0])  # type: ignore[index]


def test_one_audit_row_a_commit_and_none_for_a_refusal(
    bench: Bench, migrated_db: str, tenant: str
) -> None:
    bench.do(box(1, label="A"), item(1, note="x"))
    assert _count(migrated_db, tenant, "onto_audit") == 1
    assert _count(migrated_db, tenant, "onto_things") == 2
    bench.refused(item(2, min_stock=60))
    run = bench.propose(item(2, note="y"))
    bench.fail = True
    with pytest.raises(RuntimeError):
        bench.apply(run)
    assert _count(migrated_db, tenant, "onto_audit") == 1
    assert _count(migrated_db, tenant, "onto_things") == 2


def test_another_tenant_sees_nothing(bench: Bench, migrated_db: str) -> None:
    run = bench.do(item(note="x"))
    other = oa.PostgresThings(migrated_db, tenant_id=str(uuid.uuid4()))
    assert other.run(SPACE, run.id) is None and other.all(SPACE, "items") == []


def test_items_are_scoped_and_reworded(migrated_db: str, tenant: str) -> None:
    store = PostgresOntologyDataStore(migrated_db, tenant_id=tenant)
    with psycopg.connect(migrated_db) as conn:
        conn.execute(
            "INSERT INTO dms.tenants (id, slug, name) VALUES (%s, %s, 't')", (tenant, tenant)
        )
        conn.execute(
            "INSERT INTO dms.spaces (id, tenant_id, name) VALUES (%s, %s, 's')", (tenant, tenant)
        )
    got = store.store_proposal(
        {"status": "proposed", "import_items": [{"kind": "object", "payload": {"name": "a"}}]},
        created_by=ACTOR,
        space_id=tenant,
    )
    [row] = got["items"]
    assert [i["id"] for i in store.space_items(tenant, "proposed")] == [row["id"]]
    store.approve(row["id"], actor=ACTOR, payload={"name": "a", "title": "Customer"})
    [kept] = store.space_items(tenant, "approved")
    assert kept["payload"] == {"name": "a", "title": "Customer"}
    assert store.space_items(str(uuid.uuid4()), "approved") == []
