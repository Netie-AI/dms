"""DEPLOY-READY-01: what a customer sees when Postgres or the disk fails."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from dms_api.app import create_app
from dms_api.routes import health
from fastapi.testclient import TestClient


def test_database_probe_is_false_when_nothing_listens() -> None:
    assert health._database_reachable("postgresql://u:p@127.0.0.1:1/x") is False


def test_a_dead_database_answers_503_with_a_name() -> None:
    app = create_app()

    @app.get("/_boom")
    def boom() -> None:
        raise psycopg.OperationalError("connection refused")

    res = TestClient(app, raise_server_exceptions=False).get("/_boom")
    assert res.status_code == 503
    assert res.json() == {"detail": "database_unavailable"}


def test_a_full_disk_is_not_called_a_used_up_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from dms_core import call_budget, harness_sec, ov_chat

    monkeypatch.setenv("DMS_HARNESS_SEC", "1")
    blocked = tmp_path / "file"
    blocked.write_text("")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(blocked / "dms.duckdb"))
    harness_sec.set_budget_probe(call_budget.reserve)
    try:
        with pytest.raises(ov_chat.CallCountUnwritable):
            ov_chat._require_budget()
    finally:
        harness_sec.reset_for_tests()
