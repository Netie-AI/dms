"""Non-steward callers are refused on existing approve, revoke, knowledge, and join-confirm routes.

The route behaviour already exists. This file asserts it. It does not weaken it.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from dms_api.app import create_app
from dms_api.settings import get_settings
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store


def _viewer(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("DMS_ACTOR_ROLE", "viewer")
    monkeypatch.setenv("DMS_SPACE_KNOWLEDGE", "1")
    monkeypatch.setenv("DMS_READY_JOINS", "1")
    get_settings.cache_clear()
    reset_ontology_data_store()
    return TestClient(create_app())


def test_viewer_is_refused_on_ontology_item_approve_and_revoke(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _viewer(monkeypatch)
    store = ontology_data_store()
    before = {row["id"] for row in store.diff()["proposed_only"]}
    approve = client.post("/v1/ontology/data/items/missing/approve")
    revoke = client.post("/v1/ontology/data/items/missing/revoke")
    assert approve.status_code == 403, approve.text
    assert approve.json()["detail"] == "steward_grant_required"
    assert revoke.status_code == 403, revoke.text
    assert revoke.json()["detail"] == "steward_grant_required"
    assert {row["id"] for row in store.diff()["proposed_only"]} == before


def test_viewer_is_refused_on_knowledge_propose_and_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _viewer(monkeypatch)
    propose = client.post(
        "/v1/studio/knowledge",
        json={"space_id": "space-k", "body": "revenue is line amount after returns"},
    )
    listed = client.get("/v1/studio/knowledge", params={"space_id": "space-k"})
    assert propose.status_code == 403, propose.text
    assert propose.json()["detail"] == "steward_grant_required"
    assert listed.status_code == 403, listed.text
    assert listed.json()["detail"] == "steward_grant_required"


def test_viewer_is_refused_on_ready_join_confirm(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _viewer(monkeypatch)
    res = client.post("/v1/ready/joins/confirm", json={"ids": ["join-1"]})
    assert res.status_code == 403, res.text
    assert res.json()["detail"] == "steward_grant_required"
