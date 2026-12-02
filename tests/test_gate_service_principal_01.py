"""F-TBD-70 follow-up: the F5 event says which service bearer called /v1/connect.

GATE-CARRY-01 (dms#766) drops secret-named metadata keys before the gate call.
connect.py passed the matched bearer's id as ``token_id``, which the secret rule
drops, so the event lost which bearer called. The id is a hash prefix of the
bearer, never the bearer itself; it is now sent as ``service_principal``. These
tests run the REAL ``compliance_gate`` over an ``httpx.MockTransport`` and read
the body that reaches Cortex.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cortex_client import gate as gate_mod
from cortex_client.gate import compliance_gate, is_secret_key
from fastapi.testclient import TestClient

TOKEN = "gsp-harness-bearer-0123456789"


class _Cortex:
    base_url = "http://cortex.test"
    api_key = None


@pytest.fixture()
def wire_client(monkeypatch: pytest.MonkeyPatch, tmp_path):
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        verdict = {"status": "pass", "violations": [], "executable": True, "event_id": "ev"}
        return httpx.Response(200, json={"ok": True, "event_id": "ev", "verdict": verdict})

    real_client = httpx.Client

    def _client(*args: Any, **kwargs: Any) -> httpx.Client:
        return real_client(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(
        gate_mod, "httpx", SimpleNamespace(Client=_client, HTTPError=httpx.HTTPError)
    )
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(tmp_path / "gsp.duckdb"))
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", TOKEN)
    monkeypatch.setenv("DMS_CONNECT_API", "1")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    import dms_api.app as app_mod
    from dms_api import settings as settings_mod
    from dms_api.routes import connect as connect_routes

    settings_mod.get_settings.cache_clear()

    def _real_gate(**kwargs: Any) -> Any:
        kwargs["client"] = _Cortex()
        return compliance_gate(**kwargs)

    monkeypatch.setattr(connect_routes, "compliance_gate", _real_gate)
    with TestClient(app_mod.create_app()) as client:
        yield client, bodies
    settings_mod.get_settings.cache_clear()


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def test_the_event_names_the_service_principal(wire_client) -> None:
    """GET /v1/connect/audit is the route that runs without a Postgres store."""
    client, bodies = wire_client
    task = "connect.audit.read"
    res = client.get("/v1/connect/audit", headers=_auth())
    assert res.status_code == 200, res.text
    sent = [b for b in bodies if b["task_id"] == task]
    assert len(sent) == 1, bodies
    template = sent[0]["filled_template"]
    principal = template.get("service_principal")
    assert isinstance(principal, str) and principal, template
    # An id, never the bearer: the token itself appears nowhere on the wire.
    assert TOKEN not in json.dumps(sent[0])
    assert "token_id" not in template


def _gate_metadata_keys(source: str) -> list[tuple[int, str]]:
    """Every literal key of a ``metadata={...}`` passed to ``compliance_gate``."""
    out: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "compliance_gate"):
            continue
        for kw in node.keywords:
            if kw.arg == "metadata" and isinstance(kw.value, ast.Dict):
                for key in kw.value.keys:
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        out.append((node.lineno, key.value))
    return out


def test_no_connect_gate_metadata_key_is_dropped_as_a_secret() -> None:
    """Every connect gate call (v1 and the v2 routes that need Postgres) sends
    the bearer's id under a key the secret rule keeps, so no event loses it."""
    root = Path(__file__).resolve().parents[1]
    source = (root / "apps/api/dms_api/routes/connect.py").read_text(encoding="utf-8")
    keys = _gate_metadata_keys(source)
    assert keys, "no compliance_gate metadata found in connect.py"
    dropped = [(line, key) for line, key in keys if is_secret_key(key)]
    assert dropped == [], dropped
    principals = [line for line, key in keys if key == "service_principal"]
    assert len(principals) >= 5, keys
