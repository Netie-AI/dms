"""DEPLOY-CONNECT-PATH-01: the documented host-install settings can land a customer database.

``docs/DEPLOY.md`` step 5 writes ``dms.env`` with ``DMS_CONNECT_AUTH=1`` and
``DMS_HARNESS_SEC=1``. This file still covers the service-bearer connect path
with ``DMS_SSO`` unset (pytest and a loopback process), which is not the
appliance or host-launcher install. The only route that lands a SQL source is
``POST /v1/studio/sources/sql`` called with the OpenVault service bearer that
``DMS_OV_SERVICE_TOKEN_FILE`` names (``docs/fde/RUNBOOK.md`` section 1). This
file proves that path end to end, on public routes, with no live stack:

1. Without the bearer the connect is refused 401 ``connect_auth_required``
   before the gate and before any connection, and nothing lands.
2. With the bearer read from the token file, the source lands in the Space.
3. ``POST /v1/connect/sources`` is absent under these settings, so the RUNBOOK
   grant step (``/v1/connect/sources/{id}/grants``) is not part of this path.
4. The Studio chat ask (no ``ask_path``) is answered from the landed rows with
   ``DMS_HARNESS_SEC`` on and off, even when OpenVault has no tenant budget
   route (OpenVault main today): the chat answer leg does not ask for the
   budget. Asserted on the ``/v1/chat/ask`` envelope (rule 10a).
5. With the flag on and no budget route, the API-only ``POST /v1/insights``
   route is refused ``tenant_budget_denied`` with no values.

Parts 4 and 5 are what ``docs/DEPLOY.md`` (Keys and OpenVault) and the Monday
checklist state. They record founder decision F23 (dms#771) as it stands; when
F23 is decided, they change on purpose.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_onto_propose_e2e_01 as e2e
from dms_core import harness_sec
from dms_core.control_plane.onto_data import reset_ontology_data_store
from dms_executor import auto_onto
from dms_executor.envelope import assert_envelope_valid
from fastapi.testclient import TestClient

SERVICE_TOKEN = "deploy-connect-path-service-bearer"
ORDERS = "bronze.main_orders"
QUESTION = "What is the total order amount?"
TOTAL_SQL = f"SELECT SUM(amount) AS total_amount FROM {ORDERS}"


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    reset_ontology_data_store()
    auto_onto.clear_jobs()
    yield
    auto_onto.clear_jobs()
    reset_ontology_data_store()


def _source(root: Path) -> str:
    name = "customer_shop.sqlite"
    con = sqlite3.connect(root / name)
    con.executescript(
        """
        CREATE TABLE orders (order_id INTEGER PRIMARY KEY, amount INTEGER);
        INSERT INTO orders VALUES (1, 100), (2, 50), (3, 70), (4, 30);
        """
    )
    con.commit()
    con.close()
    return name


def _deploy_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, harness: bool) -> None:
    """The ``dms.env`` lines from docs/DEPLOY.md step 5 that touch this path."""
    token_file = tmp_path / "dms_ov_service_token"
    token_file.write_text(SERVICE_TOKEN + "\n", encoding="utf-8")
    token_file.chmod(0o600)
    for name in ("DMS_SSO", "DMS_CONNECT_API", "DMS_CONNECT_V2", "DMS_OV_SERVICE_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("DMS_ASK_MODE", "live")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.setenv("DMS_CONNECT_AUTH", "1")
    if harness:
        monkeypatch.setenv("DMS_HARNESS_SEC", "1")
    else:
        monkeypatch.delenv("DMS_HARNESS_SEC", raising=False)


def _land(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, harness: bool
) -> tuple[Any, Path, str, list[str]]:
    path = tmp_path / "deploy.duckdb"
    seen: list[str] = []
    _deploy_env(tmp_path, monkeypatch, harness=harness)
    app, space_id = e2e._app(path, monkeypatch, seen, ingest=False)
    src = tmp_path / "sources"
    src.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(src))
    body = {
        "kind": "sqlite",
        "host": "localhost",
        "database": _source(src),
        "user": "",
        "password": "",
        "space_id": space_id,
    }
    client = TestClient(app)

    refused = client.post("/v1/studio/sources/sql", json=body)
    assert refused.status_code == 401, refused.text
    assert refused.json()["detail"] == {"code": "connect_auth_required"}
    assert "studio.sql_source" not in seen  # refused before the gate

    landed = client.post(
        "/v1/studio/sources/sql",
        json=body,
        headers={"Authorization": f"Bearer {SERVICE_TOKEN}"},
    )
    assert landed.status_code == 200, landed.text
    assert [t["bronze_table"] for t in landed.json()["tables"]] == [ORDERS]
    assert "studio.sql_source" in seen
    return app, path, space_id, seen


def _ask(app: Any, path: Path, space_id: str, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The Studio ask as the deploy sends it: no ``ask_path``, deploy settings."""
    from cortex_client.client import CortexClient
    from dms_api.settings import get_settings
    from dms_executor import Executor

    monkeypatch.setattr(e2e, "QUESTION", QUESTION)
    monkeypatch.setattr(e2e, "JOIN_SQL", TOTAL_SQL)
    stub = e2e._Insights()
    monkeypatch.setattr("cortex_client.compute.httpx.Client", stub.client())
    inner = CortexClient(e2e._LOOPBACK, api_key=e2e._KEY, timeout=5.0)
    app.state.ask_service = Executor(
        cortex=e2e._Submit(path, inner), minter=e2e._minter(), warehouse_path=path
    )
    app.state.cortex = inner
    get_settings.cache_clear()
    res = TestClient(app).post(
        "/v1/chat/ask",
        json={"question": QUESTION, "session_id": "ses_deploy_connect", "space_id": space_id},
    )
    assert res.status_code == 200, res.text
    env = res.json()
    assert_envelope_valid(env)
    return env


def test_connect_api_is_absent_under_the_deploy_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _path, space_id, _seen = _land(tmp_path, monkeypatch, harness=True)
    got = TestClient(app).post(
        "/v1/connect/sources",
        json={"space_id": space_id},
        headers={"Authorization": f"Bearer {SERVICE_TOKEN}"},
    )
    assert got.status_code == 404, got.text
    assert got.json()["detail"] == "connect_api_disabled"


def _no_budget_route(monkeypatch: pytest.MonkeyPatch, seen: list[str]) -> list[str]:
    """OpenVault main has no ``/v1/tenants/{t}/budget``: the probe answers False."""
    from cortex_client.gate import ComplianceDecision

    probed: list[str] = []

    def no_route(tenant: str, _cost: int) -> bool:
        probed.append(tenant)
        return False  # what ov_remaining returns on OpenVault's 404

    def allow(*, action: str, **_: Any) -> ComplianceDecision:
        seen.append(action)
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    monkeypatch.setattr(harness_sec, "_probe", no_route)  # restored after the test
    monkeypatch.setattr("dms_api.routes.insights.compliance_gate", allow)
    return probed


@pytest.mark.parametrize("harness", [True, False], ids=["harness_sec_on", "harness_sec_off"])
def test_the_chat_ask_answers_from_the_landed_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: bool
) -> None:
    app, path, space_id, seen = _land(tmp_path, monkeypatch, harness=harness)
    probed = _no_budget_route(monkeypatch, seen)
    env = _ask(app, path, space_id, monkeypatch)
    assert env.get("abstained") is not True, env.get("text")
    rows = env.get("rows") or []
    assert [int(r["total_amount"]) for r in rows] == [250], rows
    assert "250" in str(env.get("text") or ""), env.get("text")
    # The chat answer leg does not consult the tenant budget (F23 undecided).
    assert probed == []


def test_harness_on_the_insights_route_is_refused_tenant_budget_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, path, space_id, seen = _land(tmp_path, monkeypatch, harness=True)
    probed = _no_budget_route(monkeypatch, seen)
    _ask(app, path, space_id, monkeypatch)  # binds the stub Cortex client
    got = TestClient(app).post("/v1/insights", json={"question": QUESTION, "space_id": space_id})
    assert got.status_code == 200, got.text
    body = got.json()
    assert body.get("code") == "tenant_budget_denied", body
    assert body.get("status") == "ABSTAIN"
    assert body.get("values") == []
    assert probed, "the insights route never asked for the tenant budget"
