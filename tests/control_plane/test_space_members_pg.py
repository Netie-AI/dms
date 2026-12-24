"""SPACE-ACCESS-01 (dms#268): membership in Postgres, under RLS, by sign-in email."""

from __future__ import annotations

import uuid

import psycopg
import pytest
from dms_core.control_plane.pg_spaces import PostgresSpaceStore
from dms_core.control_plane.proposals import create_proposal_version, proposal_space
from dms_core.control_plane.session import set_tenant_context
from dms_core.control_plane.spaces import SpaceMembersPort

pytestmark = pytest.mark.usefixtures("migrated_db")


@pytest.fixture
def store(migrated_db: str, conn: psycopg.Connection, two_tenants: dict) -> PostgresSpaceStore:
    conn.commit()
    return PostgresSpaceStore(migrated_db, tenant_id=two_tenants["alpha"], role="steward")


def _name() -> str:
    return f"Members {uuid.uuid4().hex[:8]}"


def test_the_store_satisfies_the_port(store: PostgresSpaceStore) -> None:
    assert isinstance(store, SpaceMembersPort)


def test_the_person_who_makes_a_space_is_its_only_member(store: PostgresSpaceStore) -> None:
    email = f"Ada.{uuid.uuid4().hex[:6]}@Example.com"
    made = store.create(_name(), email)
    assert made.member_count == 1
    assert store.list_members(made.id) == [email.lower()]
    assert store.is_member(made.id, email.upper())


def test_adding_and_removing_a_person_survives_a_new_connection(
    migrated_db: str, two_tenants: dict, store: PostgresSpaceStore
) -> None:
    space = store.create(_name(), "maker@example.com").id
    again = PostgresSpaceStore(migrated_db, tenant_id=two_tenants["alpha"], role="viewer")
    assert not again.is_member(space, "vic@example.com")
    assert store.set_member(space, "Vic@example.com", True)
    assert store.set_member(space, "vic@example.com", True), "adding twice is the same"
    assert again.is_member(space, "vic@example.com")
    assert again.get(space).member_count == 2  # type: ignore[union-attr]
    assert store.set_member(space, "VIC@example.com", False)
    assert not again.is_member(space, "vic@example.com")
    assert again.list_members(space) == ["maker@example.com"]


def test_another_company_neither_sees_nor_changes_the_members(
    migrated_db: str, two_tenants: dict, store: PostgresSpaceStore
) -> None:
    space = store.create(_name(), "maker@example.com").id
    beta = PostgresSpaceStore(migrated_db, tenant_id=two_tenants["beta"], role="steward")
    assert not beta.is_member(space, "maker@example.com")
    assert beta.list_members(space) == []
    assert beta.set_member(space, "maker@example.com", False) is False
    assert beta.set_member(space, "spy@example.com", True) is False
    assert store.list_members(space) == ["maker@example.com"]


def test_a_space_that_is_not_there_has_no_members(store: PostgresSpaceStore) -> None:
    for space in (str(uuid.uuid4()), "not-a-uuid", ""):
        assert not store.is_member(space, "maker@example.com")
        assert store.set_member(space, "maker@example.com", True) is False


def test_a_confirm_token_names_the_space_of_its_own_proposal_only(
    migrated_db: str, conn: psycopg.Connection, two_tenants: dict, store: PostgresSpaceStore
) -> None:
    tenant = two_tenants["alpha"]
    made: list[tuple[str, str, str]] = []
    for _ in range(2):
        space, proposal = store.create(_name(), "maker@example.com").id, uuid.uuid4()
        set_tenant_context(conn, tenant, role="steward")
        conn.execute(
            "INSERT INTO dms.proposals (id, tenant_id, space_id) VALUES (%s, %s, %s)",
            (proposal, tenant, space),
        )
        version = create_proposal_version(
            conn, tenant_id=tenant, proposal_id=proposal, diff={"a": str(proposal)}
        )
        conn.commit()
        made.append((space, str(proposal), str(version["idempotency_token"])))

    def found(proposal: str, token: str, company: uuid.UUID = tenant) -> str | None:
        return proposal_space(
            migrated_db, tenant_id=str(company), proposal_id=proposal, idempotency_token=token
        )

    (space_a, prop_a, token_a), (_, prop_b, token_b) = made
    assert found(prop_a, token_a) == space_a
    assert found(prop_a, token_b) is None
    assert found(prop_b, token_a) is None
    assert found(prop_a, "") is None
    assert found("x", token_a) is None
    assert found(prop_a, token_a, two_tenants["beta"]) is None
