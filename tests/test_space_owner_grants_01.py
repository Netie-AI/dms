"""TEAM-2: a Space's steward grants its tables and approves its definitions.

"Owner" is a signed-in steward or admin who is a member of that Space. Pinned on
what the person receives, on who the gate and the audit name, and on a revoke
that holds from the next call.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from cortex_client.gate import ComplianceDecision
from dms_core.control_plane import connect_grants
from dms_core.control_plane.onto_data import ontology_data_store

from tests.test_space_access_01 import Rig, rig  # noqa: F401 - the signed-in company

GATED: list[tuple[str, str]] = []
DENY: set[str] = set()


def _gate(*, action: str, actor: str = "", **_: Any) -> ComplianceDecision:
    GATED.append((action, str(actor)))
    return ComplianceDecision(allowed=action not in DENY, reason="test", action=action)


@pytest.fixture
def flags(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in ("DMS_SQL_SOURCE_BIND", "DMS_SPACE_KNOWLEDGE", "DMS_ONTO_SPACE_SCOPE",
                 "DMS_ONTO_CONFIRM"):
        monkeypatch.setenv(name, "1")
    GATED.clear()
    DENY.clear()
    connect_grants.reset()
    yield
    connect_grants.reset()


@pytest.fixture
def owner(flags: None, rig: Rig, monkeypatch: pytest.MonkeyPatch) -> Rig:  # noqa: F811
    from dms_api.routes import ontology, studio_knowledge, studio_sql_bind

    for module in (ontology, studio_knowledge, studio_sql_bind):
        monkeypatch.setattr(module, "compliance_gate", _gate)
    for who in ("stu", "ana", "vic"):
        rig.join(who, rig.payroll)
    connect_grants.register_source(
        source_id="src-pay", space_id=rig.payroll, connector_id="pg",
        exposed=["pay_runs", "pay_staff"], actor="deployment", token_id="t",
    )
    return rig


def _me(rig: Rig, headers: dict[str, str]) -> str:  # noqa: F811
    return str(rig.client.get("/v1/auth/me", headers=headers).json()["user_id"])


def _grant(rig: Rig, headers: dict[str, str], verb: str = "grants", source: str = "src-pay"):  # noqa: ANN202, F811
    return rig.client.post(
        f"/v1/studio/sources/{source}/{verb}", json={"tables": ["pay_runs"]}, headers=headers
    )


def test_a_member_steward_grants_and_revokes_and_is_named(owner: Rig) -> None:
    stu = owner.sign_in("stu")
    me = _me(owner, stu)
    res = _grant(owner, stu)
    assert res.status_code == 200, res.text
    assert res.json()["granted_tables"] == ["pay_runs"]
    assert connect_grants.granted_tables(owner.payroll) == ("pay_runs",)
    res = _grant(owner, stu, "revoke")
    assert res.status_code == 200, res.text
    assert connect_grants.granted_tables(owner.payroll) == ()
    assert [g for g in GATED if g[0].startswith("studio.sql_source")] == [
        ("studio.sql_source.grant", me), ("studio.sql_source.revoke", me)]
    named = [(r["action"], r["actor"]) for r in connect_grants.audit_rows()]
    assert ("grant", me) in named and ("revoke", me) in named


@pytest.mark.parametrize("verb", ["grants", "revoke"])
def test_nobody_else_grants_or_revokes(owner: Rig, verb: str) -> None:
    for who, code in (("ana", 403), ("vic", 403)):
        assert _grant(owner, owner.sign_in(who), verb).status_code == code
    ada = owner.sign_in("ada")  # an admin, not a member of Payroll
    res = _grant(owner, ada, verb)
    unknown = _grant(owner, ada, verb, source="src-none")
    assert (res.status_code, res.content) == (404, unknown.content)
    assert connect_grants.granted_tables(owner.payroll) == ()


def test_the_gate_refusing_changes_nothing(owner: Rig) -> None:
    DENY.add("studio.sql_source.grant")
    assert _grant(owner, owner.sign_in("stu")).status_code == 403
    assert connect_grants.granted_tables(owner.payroll) == ()


def _item(space_id: str | None) -> str:
    row = ontology_data_store().store_tag(
        {"table": "pay_runs", "column": "note"}, actor="deployment", space_id=space_id
    )
    row.status = "proposed"
    row.approved_by = None
    return row.id


def test_a_member_steward_approves_and_revokes_a_definition(owner: Rig) -> None:
    stu = owner.sign_in("stu")
    me = _me(owner, stu)
    item = _item(owner.payroll)
    res = owner.client.post(f"/v1/ontology/data/items/{item}/approve", headers=stu)
    assert res.status_code == 200, res.text
    assert ontology_data_store().get_item(item).approved_by == me
    res = owner.client.post(f"/v1/ontology/data/items/{item}/revoke", headers=stu)
    assert res.status_code == 200, res.text
    assert ontology_data_store().get_item(item).status == "revoked"
    assert ("ontology.approve", me) in GATED and ("ontology.revoke", me) in GATED
    version = ontology_data_store().get_item(_item(owner.payroll)).version_id
    res = owner.client.post(f"/v1/ontology/data/versions/{version}/approve", headers=stu)
    assert res.status_code == 200 and res.json()["approved"] == 1, res.text


@pytest.mark.parametrize("space", ["stores", None])
def test_a_definition_of_another_space_or_of_the_company_is_unknown(
    owner: Rig, space: str | None
) -> None:
    stu = owner.sign_in("stu")
    item = _item(getattr(owner, space) if space else None)
    for verb in ("approve", "revoke"):
        res = owner.client.post(f"/v1/ontology/data/items/{item}/{verb}", headers=stu)
        unknown = owner.client.post(f"/v1/ontology/data/items/nope/{verb}", headers=stu)
        assert (res.status_code, res.content) == (404, unknown.content), res.text
    assert ontology_data_store().get_item(item).status == "proposed"


def test_without_space_scope_a_person_cannot_approve_by_id(
    owner: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Off, an approved item is read by every Space, so one Space's steward may not.
    item = _item(owner.payroll)
    monkeypatch.setenv("DMS_ONTO_SPACE_SCOPE", "0")
    res = owner.client.post(
        f"/v1/ontology/data/items/{item}/approve", headers=owner.sign_in("stu")
    )
    assert res.status_code == 409 and res.json()["detail"] == "onto_space_scope_required"
    assert ontology_data_store().get_item(item).status == "proposed"


def test_a_member_steward_writes_and_approves_a_written_definition(owner: Rig) -> None:
    stu = owner.sign_in("stu")
    me = _me(owner, stu)
    made = owner.client.post(
        "/v1/studio/knowledge",
        json={"space_id": owner.payroll, "body": "Net pay is gross less deductions."},
        headers=stu,
    )
    assert made.status_code == 200, made.text
    note = made.json()["note_id"]
    res = owner.client.post(f"/v1/studio/knowledge/{note}/approve", headers=stu)
    assert res.status_code == 200 and res.json()["status"] == "approved", res.text
    res = owner.client.post(
        f"/v1/studio/knowledge/{note}/revise",
        json={"body": "Net pay is gross less deductions and tax."}, headers=stu,
    )
    assert res.status_code == 200, res.text
    assert ("studio.knowledge_approve", me) in GATED
    assert ("studio.knowledge_revise", me) in GATED
    ada = owner.sign_in("ada")
    res = owner.client.post(f"/v1/studio/knowledge/{note}/approve", headers=ada)
    unknown = owner.client.post("/v1/studio/knowledge/kn_none/approve", headers=ada)
    assert (res.status_code, res.content) == (404, unknown.content)
