"""Workflow caller SQL must pass rule 16 before figures can reach a card.

``run_gated_sql`` used to stop at grants and EXPLAIN. A comma self-join on
the demo lake then returned a fanned-out count. The same statement now
raises ``unverified_join:<why>`` and recommend abstains.
"""

from __future__ import annotations

from typing import Any

import pytest
from cortex_client.gate import ComplianceDecision
from dms_executor.demo_warehouse import ensure_demo_warehouse, warehouse_path
from dms_executor.verified_queries import run_gated_sql

FLAG = "DMS_STUDIO_WORKFLOWS"
OPS = "dddddddd-dddd-dddd-dddd-dddddddddddd"
# One table, five rows. The comma self-join fans the count to 25.
FAN_OUT_SQL = "select count(*) as n from shipments a, shipments b"


def _flag(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    if on:
        monkeypatch.setenv(FLAG, "1")
    else:
        monkeypatch.delenv(FLAG, raising=False)
    from dms_api import settings as settings_mod

    settings_mod.get_settings.cache_clear()


def _allow(monkeypatch: pytest.MonkeyPatch) -> None:
    def allow(*, action: str, actor: str | None = None, **_: Any) -> ComplianceDecision:
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    monkeypatch.setattr("dms_api.routes.studio_workflows.compliance_gate", allow)


def test_gated_sql_refuses_a_comma_self_join(monkeypatch: pytest.MonkeyPatch) -> None:
    ensure_demo_warehouse()
    path = warehouse_path()
    with pytest.raises(ValueError) as caught:
        run_gated_sql(sql=FAN_OUT_SQL, space_id=OPS, path=path, dialect="duckdb")
    assert str(caught.value).startswith("unverified_join:")


def test_recommend_abstains_on_fan_out_sql(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi")
    from dms_api.app import create_app
    from fastapi.testclient import TestClient

    _flag(monkeypatch, True)
    _allow(monkeypatch)
    ensure_demo_warehouse()
    client = TestClient(create_app())
    posted = client.post(
        "/v1/studio/workflows/recommend",
        json={
            "space_id": OPS,
            "question": "what should I do with this count?",
            "verified_sql": FAN_OUT_SQL,
            "rows": [{"n": 25}],
        },
    )
    assert posted.status_code == 200
    body = posted.json()
    assert body["status"] == "insufficient_evidence"
    assert str(body.get("reason") or "").startswith("unverified_join:")
    assert body["cards"] == []
