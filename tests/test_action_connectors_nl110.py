"""DMS_ACTION_CONNECTORS. Off unless the value is the digit 1.

Generic governed runner: manifest load, policy/spend gate, human confirm,
signed audit receipt. Zero warehouse/retail/locale hardcoding.
"""

from __future__ import annotations

import json
from datetime import UTC
from pathlib import Path
from typing import Any

import pytest
from cortex_client.gate import ComplianceDecision
from dms_core.action_connectors.flag import enabled
from dms_core.action_connectors.loader import load_manifests
from dms_core.action_connectors.runner import reset_runtime
from fastapi.testclient import TestClient

FLAG = "DMS_ACTION_CONNECTORS"
ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packages" / "core" / "dms_core" / "action_connectors"
ROUTE = ROOT / "apps" / "api" / "dms_api" / "routes" / "action_connectors.py"
UI = ROOT / "apps" / "ui" / "src" / "components" / "studio"
BANNED = (
    "warehouse",
    "malaysia",
    "kuala",
    "sku",
    "supplier",
    "northwind",
    "harborline",
    "retail",
)

GENERIC_MANIFEST = {
    "schema_version": "1",
    "connector_id": "generic.notify.v1",
    "display_name": "Generic Notify",
    "description": "Sends a structured action payload to a configured endpoint.",
    "governance": {
        "policy_engine": "standalone",
        "secret_vault": "openvault",
        "openvault_secret_ref": "ov://refs/generic-notify",
        "allowed_roles": ["analyst", "steward", "admin", "manager"],
        "auto_approve_max_amount_usd": 100,
        "require_manager_approval_above_usd": 100,
        "daily_spend_cap_usd": 250,
        "block_if_duplicate_open_po_hours": 24,
        "audit_required": True,
    },
    "input_schema": {
        "type": "object",
        "required": ["reference_id", "quantity", "unit_cost"],
        "additionalProperties": False,
        "properties": {
            "reference_id": {"type": "string", "minLength": 1},
            "quantity": {"type": "number", "minimum": 0},
            "unit_cost": {"type": "number", "minimum": 0},
            "note": {"type": "string"},
        },
    },
    "delivery_endpoints": {
        "sandbox": "http://127.0.0.1:9/sandbox",
        "live": "http://127.0.0.1:9/live",
    },
    "output_schema": {"type": "object", "properties": {"accepted": {"type": "boolean"}}},
}


def _write_manifest(tmp_path: Path, body: dict[str, Any] | None = None) -> Path:
    folder = tmp_path / "connectors"
    folder.mkdir()
    path = folder / "generic.notify.v1.json"
    path.write_text(json.dumps(body or GENERIC_MANIFEST), encoding="utf-8")
    return folder


def _clear_settings() -> None:
    from dms_api.settings import get_settings

    get_settings.cache_clear()


def _client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    from dms_api.app import create_app

    _clear_settings()
    return TestClient(create_app())


def _allow(monkeypatch: pytest.MonkeyPatch) -> None:
    def allow(*, action: str, **_kw: object) -> ComplianceDecision:
        return ComplianceDecision(allowed=True, reason="ok", action=action)

    monkeypatch.setattr("dms_api.routes.action_connectors.compliance_gate", allow)


def _arm(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, role: str = "steward") -> Path:
    folder = _write_manifest(tmp_path)
    audit = tmp_path / "audit.jsonl"
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("DMS_ACTION_CONNECTORS_DIR", str(folder))
    monkeypatch.setenv("DMS_ACTION_CONNECTORS_AUDIT_PATH", str(audit))
    monkeypatch.setenv("DMS_ACTOR_ROLE", role)
    reset_runtime()
    _allow(monkeypatch)
    return folder


def _payload(ref: str, qty: float, cost: float) -> dict[str, Any]:
    return {"reference_id": ref, "quantity": qty, "unit_cost": cost, "note": "ok"}


def _propose(
    client: TestClient, payload: dict[str, Any], *, connector_id: str = "generic.notify.v1"
):
    return client.post(
        "/v1/studio/action-connectors/propose",
        json={
            "connector_id": connector_id,
            "request": "Send a structured notify for this evidence row.",
            "evidence_rows": [{"id": 1, "status": "ready"}],
            "payload": payload,
        },
    )


def test_flag_off_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    assert enabled() is False
    client = _client(monkeypatch)
    paths = {getattr(route, "path", "") for route in client.app.routes}
    assert not any("/action-connectors" in str(path) for path in paths)
    assert client.get("/v1/studio/action-connectors/status").status_code == 404
    assert client.get("/v1/studio/action-connectors/list").status_code == 404
    assert client.get("/v1/studio/action-connectors/audit").status_code == 404
    assert (
        client.post(
            "/v1/studio/action-connectors/propose",
            json={"connector_id": "x", "request": "hello"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/v1/studio/action-connectors/proposals/PRP-x/confirm",
            json={"confirmed": True},
        ).status_code
        == 404
    )


def test_flag_accepts_only_the_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    assert enabled() is False
    for value in ("", "0", "true", "01", "1 ", " 1", "yes"):
        monkeypatch.setenv(FLAG, value)
        assert enabled() is False
    monkeypatch.setenv(FLAG, "1")
    assert enabled() is True


def test_loads_generic_manifest_from_temp_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _write_manifest(tmp_path)
    monkeypatch.setenv("DMS_ACTION_CONNECTORS_DIR", str(folder))
    loaded = load_manifests()
    assert len(loaded) == 1
    assert loaded[0].connector_id == "generic.notify.v1"
    assert loaded[0].display_name == "Generic Notify"
    assert "auto_approve_max_amount_usd" in loaded[0].governance


def test_under_limit_auto_approved_confirm_signed_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _arm(monkeypatch, tmp_path)
    client = _client(monkeypatch)
    proposed = _propose(client, _payload("REF-LOW", 2, 10))
    assert proposed.status_code == 200, proposed.text
    body = proposed.json()
    assert body["decision"] == "auto_approved"
    assert body["amount"] == 20
    assert body["audit_record_id"].startswith("AUD-")
    assert len(body["digest"]) == 64
    assert body["secret_ref_checked"] is True
    names = [step["name"] for step in body["governed_trace"]]
    assert names == [
        "DMS Evidence Check",
        "Policy & Spend Gate",
        "Human Confirmation / Secret Signing",
        "Audit Receipt Logged",
    ]
    confirmed = client.post(
        f"/v1/studio/action-connectors/proposals/{body['proposal_id']}/confirm",
        json={"confirmed": True, "live_dispatch": False},
    )
    assert confirmed.status_code == 200, confirmed.text
    receipt = confirmed.json()
    assert receipt["audit_record_id"].startswith("AUD-")
    assert receipt["dispatch"]["mode"] in {"dry_run", "sandbox"}
    assert receipt["live_dispatch"] is False
    audit = client.get("/v1/studio/action-connectors/audit").json()["records"]
    assert any(row["audit_record_id"] == receipt["audit_record_id"] for row in audit)
    blob = json.dumps(audit).lower()
    assert "password" not in blob
    assert "bearer " not in blob


def test_over_limit_requires_manager_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _arm(monkeypatch, tmp_path)
    client = _client(monkeypatch)
    proposed = _propose(client, _payload("REF-HIGH", 3, 50))
    assert proposed.status_code == 200, proposed.text
    body = proposed.json()
    assert body["decision"] == "awaiting_manager_approval"
    assert body["amount"] == 150
    denied = client.post(
        f"/v1/studio/action-connectors/proposals/{body['proposal_id']}/confirm",
        json={"confirmed": True},
    )
    assert denied.status_code == 403
    assert denied.json()["detail"] == "manager_approval_required"
    self_approve = client.post(
        f"/v1/studio/action-connectors/proposals/{body['proposal_id']}/confirm",
        json={"confirmed": True, "manager_approved": True},
    )
    assert self_approve.status_code == 403
    assert self_approve.json()["detail"] == "manager_role_required"
    manager = _manager_client(monkeypatch)
    approved = manager.post(
        f"/v1/studio/action-connectors/proposals/{body['proposal_id']}/confirm",
        json={"confirmed": True, "manager_approved": True},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["decision"] in {"auto_approved", "awaiting_manager_approval"}


def test_daily_spend_cap_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _arm(monkeypatch, tmp_path)
    client = _client(monkeypatch)
    first = _propose(client, _payload("REF-CAP-1", 4, 50))
    assert first.status_code == 200, first.text
    assert first.json()["amount"] == 200
    manager = _manager_client(monkeypatch)
    ok = manager.post(
        f"/v1/studio/action-connectors/proposals/{first.json()['proposal_id']}/confirm",
        json={"confirmed": True, "manager_approved": True},
    )
    assert ok.status_code == 200, ok.text
    second = _propose(client, _payload("REF-CAP-2", 2, 40))
    assert second.status_code == 200, second.text
    assert second.json()["decision"] == "blocked_by_policy"
    assert "cap" in second.json()["policy_decision_reason"].lower()


def test_duplicate_window_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _arm(monkeypatch, tmp_path)
    client = _client(monkeypatch)
    first = _propose(client, _payload("REF-DUP", 1, 10))
    assert first.status_code == 200, first.text
    assert first.json()["decision"] == "auto_approved"
    second = _propose(client, _payload("REF-DUP", 1, 10))
    assert second.status_code == 200, second.text
    assert second.json()["decision"] == "blocked_by_policy"
    assert "reference" in second.json()["policy_decision_reason"].lower()


def test_unauthorized_role_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _arm(monkeypatch, tmp_path, role="viewer")
    client = _client(monkeypatch)
    proposed = _propose(client, _payload("REF-ROLE", 1, 10))
    assert proposed.status_code == 200, proposed.text
    assert proposed.json()["decision"] == "blocked_by_policy"
    assert "role" in proposed.json()["policy_decision_reason"].lower()
    blocked = client.post(
        f"/v1/studio/action-connectors/proposals/{proposed.json()['proposal_id']}/confirm",
        json={"confirmed": True},
    )
    assert blocked.status_code == 403
    assert blocked.json()["detail"] == "blocked_by_policy"


def test_zero_domain_hardcoding() -> None:
    files = list(PKG.glob("*.py")) + [ROUTE] + list(UI.glob("ActionConnectorsPanel.*"))
    assert files
    hits: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8").lower()
        for word in BANNED:
            if word in text:
                hits.append(f"{path.name}:{word}")
    assert hits == []


def test_cortex_adapter_is_unwired() -> None:
    from datetime import datetime

    from dms_core.action_connectors.policy import (
        CortexPolicyAdapter,
        PolicyAdapterUnwired,
        PolicyRequest,
    )
    from dms_core.action_connectors.schema import parse_manifest

    request = PolicyRequest(
        manifest=parse_manifest(GENERIC_MANIFEST, source_path="mem"),
        payload=_payload("REF-X", 1, 1),
        amount=1.0,
        actor_role="steward",
        reference_id="REF-X",
        now=datetime.now(UTC),
    )
    with pytest.raises(PolicyAdapterUnwired, match="cortex_policy_adapter_unwired"):
        CortexPolicyAdapter().evaluate(request)


def test_drafter_validates_against_input_schema() -> None:
    from dms_core.action_connectors.drafter import draft_payload
    from dms_core.action_connectors.schema import parse_manifest

    manifest = parse_manifest(GENERIC_MANIFEST, source_path="mem")

    def complete(_system: str, _user: str) -> str:
        return json.dumps(_payload("REF-AI", 2, 5))

    payload = draft_payload(
        request="Notify from these rows.",
        evidence_rows=[{"n": 1}],
        manifest=manifest,
        complete=complete,
    )
    assert payload["reference_id"] == "REF-AI"
    assert payload["quantity"] == 2


def test_status_on_lists_connectors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _arm(monkeypatch, tmp_path)
    client = _client(monkeypatch)
    status = client.get("/v1/studio/action-connectors/status")
    assert status.status_code == 200
    assert status.json()["enabled"] is True
    listed = client.get("/v1/studio/action-connectors/list")
    assert listed.status_code == 200
    ids = [item["connector_id"] for item in listed.json()["connectors"]]
    assert ids == ["generic.notify.v1"]


def _manager_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("DMS_ACTOR_USER_ID", "cccccccc-cccc-cccc-cccc-cccccccccccc")
    monkeypatch.setenv("DMS_ACTOR_ROLE", "admin")
    return _client(monkeypatch)


def test_nested_amount_uses_child_max() -> None:
    from dms_core.action_connectors.schema import compute_total_amount

    assert compute_total_amount({"amount": 1, "items": [{"amount": 9999}]}) == 9999
    assert compute_total_amount({"quantity": 2, "unit_cost": 10}) == 20
    assert compute_total_amount({"note": "none"}) is None


def test_unknown_amount_blocks_when_spend_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loose = dict(GENERIC_MANIFEST)
    loose["input_schema"] = {
        "type": "object",
        "required": ["reference_id"],
        "properties": {
            "reference_id": {"type": "string", "minLength": 1},
            "note": {"type": "string"},
        },
    }
    folder = _write_manifest(tmp_path, loose)
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("DMS_ACTION_CONNECTORS_DIR", str(folder))
    monkeypatch.setenv("DMS_ACTION_CONNECTORS_AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("DMS_ACTOR_ROLE", "steward")
    reset_runtime()
    _allow(monkeypatch)
    client = _client(monkeypatch)
    proposed = _propose(client, {"reference_id": "REF-NA", "note": "no numbers"})
    assert proposed.status_code == 200, proposed.text
    assert proposed.json()["decision"] == "blocked_by_policy"
    assert "amount" in proposed.json()["policy_decision_reason"].lower()


def test_default_audit_store_is_durable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_core.action_connectors.audit import (
        JsonlAuditStore,
        MemoryAuditStore,
        open_audit_store,
    )

    monkeypatch.setenv("DMS_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DMS_ACTION_CONNECTORS_AUDIT_PATH", raising=False)
    store = open_audit_store()
    assert isinstance(store, JsonlAuditStore)
    assert not isinstance(store, MemoryAuditStore)
    store.append(
        {
            "audit_record_id": "AUD-DURABLE",
            "event": "proposed",
            "digest": "a" * 64,
            "decision": "auto_approved",
        }
    )
    again = open_audit_store()
    ids = [row["audit_record_id"] for row in again.list()]
    assert "AUD-DURABLE" in ids


def test_same_actor_cannot_manager_approve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _arm(monkeypatch, tmp_path, role="admin")
    client = _client(monkeypatch)
    proposed = _propose(client, _payload("REF-SELF", 3, 50))
    assert proposed.json()["decision"] == "awaiting_manager_approval"
    denied = client.post(
        f"/v1/studio/action-connectors/proposals/{proposed.json()['proposal_id']}/confirm",
        json={"confirmed": True, "manager_approved": True},
    )
    assert denied.status_code == 403
    assert denied.json()["detail"] == "manager_must_be_distinct_actor"


def test_live_dispatch_requires_vault_and_allowlist() -> None:
    from dms_core.action_connectors.runner import ConnectorError, _dispatch, live_url_allowed
    from dms_core.action_connectors.schema import parse_manifest

    assert live_url_allowed("https://example.com/hook") is True
    assert live_url_allowed("http://127.0.0.1:9/live") is True
    assert live_url_allowed("http://evil.example/x") is False
    assert live_url_allowed("http://169.254.169.254/") is False
    assert live_url_allowed("file:///etc/passwd") is False
    manifest = parse_manifest(GENERIC_MANIFEST, source_path="mem")
    payload = _payload("REF-LIVE", 1, 10)
    with pytest.raises(ConnectorError, match="live_vault_required"):
        _dispatch(manifest, payload, live=True, http_post=lambda *_a: 200, secret_loader=None)
    with pytest.raises(ConnectorError, match="live_vault_required"):
        _dispatch(
            manifest,
            payload,
            live=True,
            http_post=lambda *_a: 200,
            secret_loader=lambda _ref: "",
        )
    bad = dict(GENERIC_MANIFEST)
    bad["delivery_endpoints"] = {"live": "http://evil.example/x"}
    with pytest.raises(ConnectorError, match="live_url_not_allowed"):
        _dispatch(
            parse_manifest(bad, source_path="mem"),
            payload,
            live=True,
            http_post=lambda *_a: 200,
            secret_loader=lambda _ref: "tok",
        )
    seen: dict[str, object] = {}

    def post(url: str, body: dict[str, Any], headers: dict[str, str] | None = None) -> int:
        seen["url"] = url
        seen["headers"] = headers
        return 204

    result = _dispatch(
        manifest, payload, live=True, http_post=post, secret_loader=lambda _ref: "tok-value"
    )
    assert result["mode"] == "live"
    assert result["authorized"] is True
    headers = seen["headers"]
    assert isinstance(headers, dict)
    assert headers.get("Authorization") == "Bearer tok-value"
    blob = json.dumps(result)
    assert "tok-value" not in blob
    assert "Bearer " not in blob


def test_evidence_not_labeled_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _arm(monkeypatch, tmp_path)
    client = _client(monkeypatch)
    proposed = _propose(client, _payload("REF-EV", 1, 10))
    assert proposed.status_code == 200, proposed.text
    text = json.dumps(proposed.json()).lower()
    assert "verified evidence" not in text
    assert "not independently verified" in text
