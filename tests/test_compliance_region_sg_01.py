"""NL61 Singapore compliance region. Flag default off. Only the digit 1.

The region value ``SG`` tags PII columns, masks answers, logs consent and
purpose, and defaults residency to Singapore. No industry branch.
CI runs this file inside ``pytest tests/``. No Postgres.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from dms_api.app import create_app
from dms_api.settings import get_settings
from dms_core.compliance import region as compliance_region
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
REGION_PY = ROOT / "packages" / "core" / "dms_core" / "compliance" / "region.py"
EMAIL = "ada@example.com"


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_COMPLIANCE_REGION", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    compliance_region.reset_compliance()
    reset_ontology_data_store()
    get_settings.cache_clear()
    yield
    compliance_region.reset_compliance()
    reset_ontology_data_store()
    get_settings.cache_clear()


def _allow(monkeypatch: pytest.MonkeyPatch) -> None:
    from cortex_client.gate import ComplianceDecision

    def allow(*, action: str, **_: Any) -> ComplianceDecision:
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    monkeypatch.setattr("dms_api.routes.compliance.compliance_gate", allow)


def _envelope() -> dict[str, Any]:
    return {
        "answer_id": "ans_sg",
        "text": f"Write to {EMAIL}",
        "badge": "ABSTAIN",
        "abstained": True,
        "assumptions": [],
        "values": [],
        "rows": [{"email": EMAIL}],
    }


def test_flag_accepts_only_the_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    assert compliance_region.enabled() is False
    for value in ("", "0", "true", "yes", "on", " 1", "1 "):
        monkeypatch.setenv("DMS_COMPLIANCE_REGION", value)
        assert compliance_region.enabled() is False
    monkeypatch.setenv("DMS_COMPLIANCE_REGION", "1")
    assert compliance_region.enabled() is True


def test_no_industry_branch_in_the_module() -> None:
    text = REGION_PY.read_text(encoding="utf-8").lower()
    for word in ("finance", "hospital", "government", "mas ", "im8", "hcsa", "pdpa"):
        assert word not in text


def test_flag_off_leaves_the_answer_and_hides_the_routes() -> None:
    tenant = get_settings().dms_tenant_id
    compliance_region.save_setting(
        tenant_id=tenant,
        actor="steward",
        region="SG",
        purpose="Answer questions on granted tables",
        consent=True,
    )
    env = _envelope()
    assert compliance_region.apply_answer_mask(env, tenant_id=tenant) is env
    app = create_app()
    assert "/v1/compliance/settings" not in app.openapi()["paths"]
    assert TestClient(app).get("/v1/compliance/settings").status_code == 404


def test_sg_tags_masks_logs_and_defaults_residency(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_COMPLIANCE_REGION", "1")
    _allow(monkeypatch)
    get_settings.cache_clear()
    client = TestClient(create_app())
    saved = client.put(
        "/v1/compliance/settings",
        json={
            "compliance_region": "sg",
            "purpose": "Answer questions on granted tables",
            "consent": True,
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["compliance_region"] == "SG"
    assert body["data_residency"] == "Singapore"
    assert body["consent_log"][0]["purpose"] == "Answer questions on granted tables"
    assert body["consent_log"][0]["consent"] is True
    assert body["consent_log"][0]["actor"] == get_settings().dms_actor_user_id
    assert body["consent_log"][0]["ts"]
    tagged = client.post(
        "/v1/compliance/pii-tags",
        json={"table": "customers", "columns": [{"name": "email"}, {"name": "quantity"}]},
    )
    assert tagged.status_code == 200, tagged.text
    kinds = {row["column"]: row["kind"] for row in tagged.json()["tagged"]}
    assert kinds == {"email": "email"}
    env = _envelope()
    masked = compliance_region.apply_answer_mask(env, tenant_id=get_settings().dms_tenant_id)
    assert masked is not env
    blob = json.dumps(masked)
    assert EMAIL not in blob
    assert "DMSMASK_email" in blob
    assert masked["badge"] == "ABSTAIN"


def test_other_region_does_not_tag_or_mask_or_assume_singapore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_COMPLIANCE_REGION", "1")
    _allow(monkeypatch)
    get_settings.cache_clear()
    client = TestClient(create_app())
    saved = client.put(
        "/v1/compliance/settings",
        json={
            "compliance_region": "US",
            "purpose": "A recorded purpose",
            "consent": False,
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["compliance_region"] == "US"
    assert body["data_residency"] == ""
    assert body["consent_log"][0]["consent"] is False
    tagged = client.post(
        "/v1/compliance/pii-tags",
        json={"table": "customers", "columns": [{"name": "email"}]},
    )
    assert tagged.status_code == 409
    assert tagged.json()["detail"] == "compliance_region_required"
    env = _envelope()
    assert compliance_region.apply_answer_mask(env, tenant_id=get_settings().dms_tenant_id) is env


def test_explicit_residency_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_COMPLIANCE_REGION", "1")
    _allow(monkeypatch)
    get_settings.cache_clear()
    client = TestClient(create_app())
    saved = client.put(
        "/v1/compliance/settings",
        json={
            "compliance_region": "SG",
            "purpose": "A recorded purpose",
            "consent": True,
            "data_residency": "Frankfurt",
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["data_residency"] == "Frankfurt"
    assert len(saved.json()["consent_log"]) == 1


def test_ask_masks_only_when_sg(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_COMPLIANCE_REGION", "1")
    get_settings.cache_clear()
    app = create_app()
    app.state.cortex = type("C", (), {"base_url": ""})()
    ask = app.state.ask_service

    def live_ask(*_a: Any, **_k: Any) -> dict[str, Any]:
        return json.loads(json.dumps(_envelope()))

    ask.live_ask = live_ask  # type: ignore[method-assign]
    ask.offer_reconfirm = lambda env, **_k: env  # type: ignore[method-assign]
    client = TestClient(app)
    off = client.post("/v1/chat/ask", json={"question": "who"}).json()
    assert EMAIL in json.dumps(off)
    compliance_region.save_setting(
        tenant_id=get_settings().dms_tenant_id,
        actor="steward",
        region="SG",
        purpose="Answer questions on granted tables",
        consent=True,
    )
    on = client.post("/v1/chat/ask", json={"question": "who"}).json()
    assert EMAIL not in json.dumps(on)
    assert "DMSMASK_email" in json.dumps(on)
    assert on["badge"] == "ABSTAIN"


PLAIN = "desk-42"


def _plain_envelope() -> dict[str, Any]:
    return {
        "answer_id": "ans_tag",
        "text": f"badge {PLAIN}",
        "badge": "ABSTAIN",
        "abstained": True,
        "assumptions": [],
        "values": [PLAIN],
        "rows": [{"badge_code": PLAIN}],
    }


def _sg(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Any]:
    monkeypatch.setenv("DMS_COMPLIANCE_REGION", "1")
    get_settings.cache_clear()
    compliance_region.save_setting(
        tenant_id=get_settings().dms_tenant_id,
        actor="steward",
        region="SG",
        purpose="Answer questions on granted tables",
        consent=True,
    )
    compliance_region.remember_tag(
        tenant_id=get_settings().dms_tenant_id,
        actor="steward",
        table="customers",
        column="badge_code",
        kind="account",
    )
    app = create_app()
    app.state.cortex = type("C", (), {"base_url": ""})()
    ask = app.state.ask_service

    def answer(*_a: Any, **_k: Any) -> dict[str, Any]:
        return json.loads(json.dumps(_plain_envelope()))

    ask.live_ask = answer  # type: ignore[method-assign]
    ask.offer_reconfirm = lambda env, **_k: env  # type: ignore[method-assign]
    ask.clarify_pick = answer  # type: ignore[method-assign]
    ask.confirm_reconfirm = answer  # type: ignore[method-assign]
    return TestClient(app), app


def test_tagged_column_masks_a_value_the_scanner_misses(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.pii import fail_closed_mask_envelope

    monkeypatch.setenv("DMS_COMPLIANCE_REGION", "1")
    get_settings.cache_clear()
    raw = _plain_envelope()
    assert PLAIN in json.dumps(fail_closed_mask_envelope(raw))
    compliance_region.save_setting(
        tenant_id=get_settings().dms_tenant_id,
        actor="steward",
        region="SG",
        purpose="Answer questions on granted tables",
        consent=True,
    )
    compliance_region.remember_tag(
        tenant_id=get_settings().dms_tenant_id,
        actor="steward",
        table="customers",
        column="badge_code",
        kind="account",
    )
    masked = compliance_region.apply_answer_mask(raw, tenant_id=get_settings().dms_tenant_id)
    blob = json.dumps(masked)
    assert PLAIN not in blob
    assert "DMSMASK_account" in blob
    assert masked["badge"] == "ABSTAIN"


def test_each_answer_path_masks_the_tagged_column(monkeypatch: pytest.MonkeyPatch) -> None:
    client, app = _sg(monkeypatch)
    ask = client.post("/v1/chat/ask", json={"question": "who"})
    pick = client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": "c1", "reading_id": "r1"},
    )
    yes = client.post("/v1/chat/ask/confirm", json={"token": "t1", "yes": True})
    from dms_api.routes.space_bench import product_ask

    bench = product_ask(app.state.ask_service, "who", "space-1")
    for res in (ask, pick, yes):
        assert res.status_code == 200, res.text
        blob = json.dumps(res.json())
        assert PLAIN not in blob
        assert "DMSMASK_account" in blob
    bench_blob = json.dumps(bench)
    assert PLAIN not in bench_blob
    assert "DMSMASK_account" in bench_blob


def test_stranger_is_403(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_COMPLIANCE_REGION", "1")
    get_settings.cache_clear()
    ontology_data_store().deny_steward(get_settings().dms_actor_user_id)
    client = TestClient(create_app())
    assert client.get("/v1/compliance/settings").status_code == 403
