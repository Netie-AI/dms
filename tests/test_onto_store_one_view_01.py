"""ONTO-STORE-01 follow-on: one ontology view on the ask path, and version confirm.

Two gaps the harness critic named (lane B, 2026-12-01):

1. ``DMS_ONTO_FROM_DATA=1`` read approved onto_data items only, so a Space's
   derived SQL-source ontology was never loaded and its verified join
   abstained. ``DMS_ONTO_ONE_VIEW=1`` loads the derived ontology as the base
   and lays the approved items over it.
2. A changed schema fingerprint made a ``proposed`` version that nothing could
   confirm. ``POST /v1/spaces/{id}/ontology/versions/{vid}/activate``
   (``DMS_ONTO_ACTIVATE``) supersedes the old one.

Answer-path cases assert the envelope, the rows and the rendered text
(CLAUDE.md rule 10 / 10a) on the SQL-source rig of ``test_onto_derive_01``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from dms_core.control_plane.onto_activate import ActivateRefused, activate_version
from dms_core.control_plane.onto_data import reset_ontology_data_store
from dms_core.control_plane.onto_store import OntologyStore, SourceIdentity
from dms_executor.ontology import Ontology
from dms_executor.space_ontology import set_ontology_store
from test_onto_derive_01 import (
    DISTRICTS,
    SCHOOLS,
    VERIFIED_Q,
    VERIFIED_SQL,
    _multiset,
    _oracle,
    _space,
    make_minter,
)


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> Any:
    return make_minter(monkeypatch)


@pytest.fixture()
def store() -> Iterator[OntologyStore]:
    fresh = OntologyStore()
    prev = set_ontology_store(fresh)
    reset_ontology_data_store()
    try:
        yield fresh
    finally:
        set_ontology_store(prev)
        reset_ontology_data_store()


def _ask(rig: Any) -> dict[str, Any]:
    return rig.ask(VERIFIED_Q, {"query_sql": VERIFIED_SQL, "plan_source": "ontology_plan"})


def test_from_data_alone_loses_the_derived_join_and_one_view_restores_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: Any,
    store: OntologyStore,
) -> None:
    rig = _space(tmp_path, monkeypatch, minter)
    oracle = _oracle(rig.lake, VERIFIED_SQL)
    assert oracle == [{"school_count": 3}]

    # The two stores are exclusive: approved items only, the derived link unseen.
    monkeypatch.setenv("DMS_ONTO_FROM_DATA", "1")
    monkeypatch.delenv("DMS_ONTO_ONE_VIEW", raising=False)
    before = _ask(rig)
    assert before["abstained"] is True, before.get("text")
    assert before["rows"] == []
    assert "school_count=3" not in str(before.get("text") or "")

    # One view: the derived ontology is the base, and the same ask answers.
    monkeypatch.setenv("DMS_ONTO_ONE_VIEW", "1")
    env = _ask(rig)
    assert env["abstained"] is False, (env["badge"], env.get("text"))
    assert env["badge"] == "L2_VALIDATED"
    assert _multiset(env["rows"]) == _multiset(oracle)
    assert "school_count=3" in str(env.get("text") or ""), env.get("text")


def test_an_approved_item_lays_over_the_derived_base() -> None:
    base = Ontology()
    base.add_object(SCHOOLS, SCHOOLS, ["school_id"])
    base.add_object(DISTRICTS, DISTRICTS, ["district_id"])
    items = [
        {
            "id": "item-1",
            "kind": "measure",
            "status": "approved",
            "payload": {
                "name": "school_count",
                "grain": SCHOOLS,
                "expression": "COUNT(*)",
                "additive": True,
            },
        },
        {
            "id": "item-2",
            "kind": "measure",
            "status": "proposed",
            "payload": {"name": "pending", "grain": SCHOOLS, "expression": "COUNT(*)"},
        },
    ]
    merged = Ontology.from_store(items, base=base)
    assert set(merged.objects) == {SCHOOLS, DISTRICTS}  # the derived base
    assert set(merged.measures) == {"school_count"}  # approved only
    assert merged.verified is False
    assert set(base.measures) == set()  # the base is copied, not changed
    alone = Ontology.from_store(items)
    assert alone.objects == {}  # without a base: approved items only, as before


def _identity() -> SourceIdentity:
    return SourceIdentity(kind="postgresql", host="db.example.net", database="d", schema="public")


def _measured(store: OntologyStore, version_id: UUID) -> None:
    store.record_snapshot(version_id, body={"catalog": {}}, violations=[], verified=True)


def test_activate_supersedes_the_old_version_with_one_audit_row() -> None:
    store = OntologyStore()
    space = uuid4()
    old = store.reconnect(space_id=space, identity=_identity(), fingerprint="fp1")
    new = store.reconnect(space_id=space, identity=_identity(), fingerprint="fp2")
    assert (old.status, new.status) == ("active", "proposed")

    with pytest.raises(ActivateRefused) as unmeasured:
        activate_version(store, space_id=space, version_id=new.id, actor="steward-1")
    assert unmeasured.value.code == "not_measured"

    _measured(store, new.id)
    with pytest.raises(ActivateRefused) as other:
        activate_version(store, space_id=uuid4(), version_id=new.id, actor="steward-1")
    assert other.value.code == "version_not_found"

    out = activate_version(store, space_id=space, version_id=new.id, actor="steward-1")
    assert out == {"version_id": str(new.id), "status": "active", "superseded": [str(old.id)]}
    assert [v.id for v in store.active_for_space(space)] == [new.id]
    assert store.load_by_version(old.id).status == "superseded"  # type: ignore[union-attr]
    audit = [a for a in store._audit if a.action_type == "activate"]
    assert len(audit) == 1 and audit[0].inputs["actor"] == "steward-1"

    for vid, code in ((new.id, "already_active"), (old.id, "superseded")):
        with pytest.raises(ActivateRefused) as again:
            activate_version(store, space_id=space, version_id=vid, actor="steward-1")
        assert again.value.code == code
    # Reconnecting the old fingerprint reuses the superseded row; it does not revive it.
    back = store.reconnect(space_id=space, identity=_identity(), fingerprint="fp1")
    assert back.id == old.id and back.status == "superseded"


def test_activate_route_is_flagged_gated_and_names_refusals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: Any,
    store: OntologyStore,
) -> None:
    rig = _space(tmp_path, monkeypatch, minter)
    space = UUID(rig.space_id)
    current = store.active_for_space(space)
    assert len(current) == 1
    proposed = store.reconnect(space_id=space, identity=current[0].identity, fingerprint="changed")
    assert proposed.status == "proposed"
    url = f"/v1/spaces/{rig.space_id}/ontology/versions/{proposed.id}/activate"

    monkeypatch.delenv("DMS_ONTO_ACTIVATE", raising=False)
    assert rig.client.post(url).status_code == 404

    monkeypatch.setenv("DMS_ONTO_ACTIVATE", "1")
    seen: list[str] = []
    from cortex_client.gate import ComplianceDecision

    def allow(*, action: str, **_: Any) -> ComplianceDecision:
        seen.append(action)
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    monkeypatch.setattr("dms_api.routes.spaces.compliance_gate", allow)
    refused = rig.client.post(url)
    assert refused.status_code == 409 and refused.json()["detail"] == "not_measured"
    assert seen == ["spaces.ontology.activate"]

    _measured(store, proposed.id)
    ok = rig.client.post(url)
    assert ok.status_code == 200, ok.text
    assert ok.json()["superseded"] == [str(current[0].id)]
    assert [v.id for v in store.active_for_space(space)] == [proposed.id]
    missing = rig.client.post(f"/v1/spaces/{rig.space_id}/ontology/versions/{uuid4()}/activate")
    assert missing.status_code == 404 and missing.json()["detail"] == "version_not_found"
