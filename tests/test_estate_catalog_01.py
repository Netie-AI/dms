"""ESTATE-CATALOG-01 (dms#632): one catalog, model-proposed clusters, steward confirm.

The connect store is a fake with the real store's read and write shape, so
these run in every shard. The Postgres read (``catalog_rows``) runs in the
connect-v2 job (``test_connect_v2.py``).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from cortex_client.gate import ComplianceDecision
from fastapi.testclient import TestClient

STEWARD = "aaaaaaaa-0000-0000-0000-000000000632"
CRED = "dms/estate-kid"


def _row(
    i: int, *, kind: str = "postgresql", tables: list[str], granted: list[str]
) -> dict[str, Any]:
    return {
        "source_id": f"00000000-0000-0000-0000-{i:012d}",
        "space_id": f"space-{i}",
        "connector_id": f"conn-{i}",
        "kind": kind,
        "host": f"db{i}.internal",
        "port": 5432,
        "db": f"db_{i}",
        "cred_ref": CRED,
        "mode": "live",
        "read_only": True,
        "server_version": "16",
        "exposed_tables": list(tables),
        "granted_tables": list(granted),
        "connected_at": f"2026-11-{(i % 28) + 1:02d}T00:00:00+00:00",
        "last_activity_at": "2026-12-01T00:00:00+00:00",
        "owner": f"steward-{i}",
    }


class _FakeConnect:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.saved: list[dict[str, Any]] = []

    def list_sources(self) -> list[dict[str, Any]]:
        return [
            {k: v for k, v in r.items() if k not in {"connected_at", "last_activity_at", "owner"}}
            for r in self.rows
        ]

    def catalog_rows(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.rows]

    def save_source(self, **kw: Any) -> dict[str, Any]:
        self.saved.append(kw)
        return {"source_id": kw["source_id"], "onto_job_id": "job"}


class _Model:
    def __init__(self, reply: dict[str, Any] | Exception) -> None:
        self.reply = reply
        self.seen: list[str] = []

    def complete_structured(self, messages: list[Any], schema: Any) -> Any:
        self.seen.extend(m.content for m in messages)
        if isinstance(self.reply, Exception):
            raise self.reply
        return schema.model_validate(self.reply)


def _estate() -> list[dict[str, Any]]:
    return [
        _row(
            1,
            tables=["public.invoices", "public.vendors", "public.payroll"],
            granted=["public.invoices", "public.vendors"],
        ),
        _row(
            2,
            kind="mysql",
            tables=["sales.orders", "sales.customers"],
            granted=["sales.orders", "sales.customers"],
        ),
    ]


def _allow(*, action: str, **_: Any) -> ComplianceDecision:
    return ComplianceDecision(allowed=True, reason="test_allow", action=action)


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Any:
    import ao_vendor.llm.ov_client as ov
    import dms_api.app as app_mod
    from dms_api import settings as settings_mod
    from dms_api import wiring
    from dms_api.routes import catalog as catalog_routes
    from dms_api.settings import get_settings
    from dms_core.control_plane.connect_grants import reset as reset_grants
    from dms_executor import estate_catalog

    monkeypatch.setenv("DMS_ESTATE_CATALOG", "1")
    monkeypatch.setenv("DMS_CONNECT_V2", "1")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.setenv("DMS_ACTOR_USER_ID", STEWARD)
    monkeypatch.setenv("DMS_ACTOR_ROLE", "steward")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    settings_mod.get_settings.cache_clear()
    reset_grants()
    estate_catalog.reset()

    class Rig:
        connect = _FakeConnect(_estate())
        model = _Model({"clusters": []})

    monkeypatch.setattr(wiring, "_estate_store", lambda _url, _tenant: Rig.connect)
    monkeypatch.setattr(ov, "get_llm_client", lambda **_k: Rig.model)
    monkeypatch.setattr(catalog_routes, "compliance_gate", _allow)
    app = app_mod.create_app()
    # The connect store is faked; the route only needs a database to be named.
    named = get_settings().model_copy(update={"database_url": "postgresql://estate-fake/db"})
    app.dependency_overrides[get_settings] = lambda: named
    with TestClient(app) as client:
        Rig.client = client
        yield Rig
    reset_grants()
    estate_catalog.reset()
    settings_mod.get_settings.cache_clear()


def test_flag_off_mounts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    import dms_api.app as app_mod
    from dms_api import settings as settings_mod

    monkeypatch.delenv("DMS_ESTATE_CATALOG", raising=False)
    settings_mod.get_settings.cache_clear()
    for value in (None, "true", "on", "yes"):
        if value is not None:
            monkeypatch.setenv("DMS_ESTATE_CATALOG", value)
        app = app_mod.create_app()
        paths = {getattr(r, "path", "") for r in app.routes}
        assert not any(p.startswith("/v1/catalog") for p in paths), value
        with TestClient(app) as client:
            assert client.get("/v1/catalog").status_code == 404
            assert "/v1/catalog" not in json.dumps(client.get("/openapi.json").json())
    settings_mod.get_settings.cache_clear()


def test_catalog_pages_every_source_with_no_cap(rig: Any) -> None:
    rig.connect.rows = [
        _row(i, tables=[f"s.t{i}_{j}" for j in range(3)], granted=[f"s.t{i}_0"]) for i in range(250)
    ]
    seen: list[dict[str, Any]] = []
    offset: int | None = 0
    while offset is not None:
        page = rig.client.get("/v1/catalog", params={"offset": offset, "limit": 100})
        assert page.status_code == 200, page.text
        body = page.json()
        assert body["total"] == 250 and body["object_total"] == 750
        seen.extend(body["sources"])
        offset = body["next_offset"]
    assert len(seen) == 250
    assert len({s["source_id"] for s in seen}) == 250
    first = seen[0]
    assert first["object_count"] == 3 and first["granted_count"] == 1
    assert first["owner"] == "steward-0"
    assert first["connected_at"] and first["last_activity_at"]
    assert {o["name"]: o["granted"] for o in first["objects"]} == {
        "s.t0_0": True,
        "s.t0_1": False,
        "s.t0_2": False,
    }
    # One page as big as the estate is allowed: the size is the caller's.
    whole = rig.client.get("/v1/catalog", params={"limit": 1000}).json()
    assert len(whole["sources"]) == 250 and whole["next_offset"] is None
    assert CRED not in json.dumps(whole)


def test_catalog_search_and_bad_page(rig: Any) -> None:
    body = rig.client.get("/v1/catalog", params={"q": "ORDERS"}).json()
    assert [s["db"] for s in body["sources"]] == ["db_2"]
    assert rig.client.get("/v1/catalog", params={"limit": 0}).json()["detail"] == "bad_page"
    assert rig.client.get("/v1/catalog", params={"offset": -1}).status_code == 400


def test_every_route_needs_the_steward_grant(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.settings import get_settings

    member = get_settings().model_copy(
        update={"dms_actor_role": "member", "database_url": "postgresql://estate-fake/db"}
    )
    rig.client.app.dependency_overrides[get_settings] = lambda: member
    for method, path in (
        ("get", "/v1/catalog"),
        ("get", "/v1/catalog/clusters"),
        ("post", "/v1/catalog/clusters/propose"),
        ("post", "/v1/catalog/clusters/x/confirm"),
        ("post", "/v1/catalog/clusters/x/reject"),
    ):
        res = getattr(rig.client, method)(path)
        assert res.status_code == 403 and res.json()["detail"] == "steward_grant_required", path
    assert rig.model.seen == []


def _propose(rig: Any, reply: dict[str, Any]) -> dict[str, Any]:
    rig.model.reply = reply
    res = rig.client.post("/v1/catalog/clusters/propose")
    assert res.status_code == 200, res.text
    return res.json()


_AP = {
    "name": "Finance  AP",
    "tables": [
        {"source_id": "00000000-0000-0000-0000-000000000001", "table": "public.invoices"},
        {"source_id": "00000000-0000-0000-0000-000000000001", "table": "public.vendors"},
        # Exposed but not granted at its source: the check drops it.
        {"source_id": "00000000-0000-0000-0000-000000000001", "table": "public.payroll"},
        # A source the estate does not have.
        {"source_id": "00000000-0000-0000-0000-000000000099", "table": "public.ghost"},
    ],
    "evidence": [
        {"kind": "shared_key", "detail": "invoices.vendor_id and vendors.id"},
        {"kind": "astrology", "detail": "not an evidence kind"},
    ],
}


def test_model_proposes_dms_checks_and_nothing_ungranted_reaches_the_model(rig: Any) -> None:
    body = _propose(rig, {"clusters": [_AP]})
    assert body["ok"] is True
    [p] = body["proposals"]
    assert p["status"] == "proposed" and p["name"] == "Finance AP"
    assert [t["table"] for t in p["tables"]] == ["public.invoices", "public.vendors"]
    assert {(d["table"], d["reason"]) for d in p["dropped"]} == {
        ("public.payroll", "not_granted_at_source"),
        ("public.ghost", "not_granted_at_source"),
    }
    assert [e["kind"] for e in p["evidence"]] == ["shared_key"]
    assert p["evidence"][0]["stated_by"] == "model"
    sent = "\n".join(rig.model.seen)
    assert "public.invoices" in sent and "sales.orders" in sent
    assert "public.payroll" not in sent, "an ungranted table reached the model"
    assert CRED not in sent and "db1.internal" not in sent
    listed = rig.client.get("/v1/catalog/clusters").json()["proposals"]
    assert [x["proposal_id"] for x in listed] == [p["proposal_id"]]


def test_a_failed_or_empty_proposal_stores_nothing(rig: Any) -> None:
    from ao_vendor.llm.ov_client import AoLlmError

    rig.model.reply = AoLlmError("ov_unreachable")
    body = rig.client.post("/v1/catalog/clusters/propose").json()
    assert body["ok"] is False and body["proposals"] == []
    body = _propose(rig, {"clusters": [{"name": "Ghosts", "tables": _AP["tables"][3:]}]})
    assert body == {"ok": False, "reason": "no_cluster_survived_check", "proposals": []}
    assert rig.client.get("/v1/catalog/clusters").json()["proposals"] == []


def test_confirm_makes_a_space_granting_exactly_the_confirmed_tables(rig: Any) -> None:
    from dms_core.control_plane.connect_grants import granted_tables

    [p] = _propose(rig, {"clusters": [_AP]})["proposals"]
    res = rig.client.post(
        f"/v1/catalog/clusters/{p['proposal_id']}/confirm",
        json={
            "space_name": "Finance AP",
            "tables": [
                {"source_id": "00000000-0000-0000-0000-000000000001", "table": "public.invoices"}
            ],
        },
    )
    assert res.status_code == 201, res.text
    body = res.json()
    space_id = body["space"]["id"]
    assert body["space"]["name"] == "Finance AP"
    assert body["proposal"]["status"] == "confirmed"
    assert body["proposal"]["space_id"] == space_id
    [saved] = rig.connect.saved
    assert saved["space_id"] == space_id
    assert saved["exposed"] == ["public.invoices"] and saved["chosen"] == ["public.invoices"]
    assert saved["cred_ref"] == CRED and saved["kind"] == "postgresql"
    assert granted_tables(space_id) == ("public.invoices",)
    names = [s["name"] for s in rig.client.get("/v1/spaces").json()["spaces"]]
    assert "Finance AP" in names
    again = rig.client.post(f"/v1/catalog/clusters/{p['proposal_id']}/confirm")
    assert again.status_code == 409 and again.json()["detail"] == "proposal_not_open"


def test_confirm_never_adds_or_widens(rig: Any) -> None:
    [p] = _propose(rig, {"clusters": [_AP]})["proposals"]
    pid = p["proposal_id"]
    added = rig.client.post(
        f"/v1/catalog/clusters/{pid}/confirm",
        json={
            "tables": [
                {"source_id": "00000000-0000-0000-0000-000000000002", "table": "sales.orders"}
            ]
        },
    )
    assert added.status_code == 400 and added.json()["detail"] == "table_not_in_proposal"
    # The source revoked a table after the proposal: the confirm is refused whole.
    rig.connect.rows[0]["granted_tables"] = ["public.vendors"]
    revoked = rig.client.post(f"/v1/catalog/clusters/{pid}/confirm")
    assert revoked.status_code == 409 and revoked.json()["detail"] == "table_not_granted"
    assert rig.connect.saved == []
    state = rig.client.get("/v1/catalog/clusters").json()["proposals"][0]
    assert state["status"] == "proposed"
    rejected = rig.client.post(f"/v1/catalog/clusters/{pid}/reject")
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    assert rig.client.post(f"/v1/catalog/clusters/{pid}/confirm").status_code == 409
    assert rig.client.post("/v1/catalog/clusters/nope/confirm").status_code == 404


def test_a_denied_gate_stops_the_model_call(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.routes import catalog as catalog_routes

    def _deny(*, action: str, **_: Any) -> ComplianceDecision:
        return ComplianceDecision(allowed=False, reason="test_deny", action=action)

    monkeypatch.setattr(catalog_routes, "compliance_gate", _deny)
    res = rig.client.post("/v1/catalog/clusters/propose")
    assert res.status_code >= 400
    assert rig.model.seen == []
    assert rig.client.get("/v1/catalog/clusters").json()["proposals"] == []


def test_clusters_ask_for_an_output_budget_and_are_not_cut_off(rig: Any) -> None:
    """F-TBD-89: a fake model that fails a reply longer than ~4 chars a token.

    With no budget OpenVault holds 1024, and these clusters with their
    evidence (~4.7k characters) are cut and refused ``output_invalid``.
    Inside ``CATALOG_MAX_TOKENS`` the steward gets the proposal.
    """
    from dms_core.ov_chat import current_output_budget
    from dms_executor.estate_catalog import CATALOG_MAX_TOKENS

    detail = "d" * 1500
    reply = {
        "clusters": [
            {
                "name": "Finance AP",
                "tables": _AP["tables"][:2],
                "evidence": [{"kind": "shared_key", "detail": detail}] * 3,
            }
        ]
    }
    budgets: list[int | None] = []

    class Capped(_Model):
        def complete_structured(self, messages: list[Any], schema: Any) -> Any:
            budgets.append(current_output_budget())
            if len(json.dumps(self.reply)) > 4 * (budgets[-1] or 1024):
                raise ValueError("finish_reason=length")
            return super().complete_structured(messages, schema)

    rig.model = Capped(reply)
    res = rig.client.post("/v1/catalog/clusters/propose")
    assert res.status_code == 200, res.text
    body = res.json()
    assert budgets == [CATALOG_MAX_TOKENS]
    assert body["ok"] is True, body
    [p] = body["proposals"]
    assert p["name"] == "Finance AP"
    assert [t["table"] for t in p["tables"]] == ["public.invoices", "public.vendors"]
    assert current_output_budget() is None
