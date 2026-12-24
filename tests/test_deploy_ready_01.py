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


def test_locked_vault_is_said_in_the_answer(monkeypatch):
    from dms_executor import plain_path

    monkeypatch.setattr("dms_core.ov_chat.vault_locked", lambda base="": True)
    env = plain_path._abstain_env(
        "How many units?", "OvCallError", space_id=None, session_id=None, ask_back=False
    )
    assert env["abstained"] is True
    assert env["rows"] == []
    assert "vault is locked" in env["text"]
    assert "administrator" in env["text"]


def test_vault_locked_is_false_without_openvault(monkeypatch):
    from dms_core.ov_chat import vault_locked

    monkeypatch.delenv("OPENVAULT_URL", raising=False)
    assert vault_locked() is False
    assert vault_locked("http://127.0.0.1:1") is False


def test_old_result_files_are_removed_and_nothing_else(tmp_path, monkeypatch):
    import os

    from dms_executor import result_store

    monkeypatch.setenv("DMS_RESULT_STORE", str(tmp_path))
    monkeypatch.delenv("DMS_RESULT_RETENTION_DAYS", raising=False)
    old = result_store.store_rows(["a"], [[1]])
    other = tmp_path / "notes.json"
    other.write_text("keep", encoding="utf-8")
    long_ago = 1_000_000.0
    for path in tmp_path.iterdir():
        os.utime(path, (long_ago, long_ago))
    fresh = result_store.store_rows(["a"], [[2]])

    monkeypatch.setenv("DMS_RESULT_RETENTION_DAYS", "0")
    assert result_store.purge_expired(tmp_path) == 0
    monkeypatch.setenv("DMS_RESULT_RETENTION_DAYS", "30")
    assert result_store.purge_expired(tmp_path) == 2
    assert not old.parquet_path.exists()
    assert fresh.parquet_path.exists()
    assert other.read_text(encoding="utf-8") == "keep"


def test_backup_pruning_removes_only_its_own_oldest_files(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts" / "install"))
    sys.modules.pop("server_backup", None)
    import server_backup

    names = [f"netie-backup-2026010{i}-000000.tar.gz" for i in range(1, 5)]
    for name in [*names, "my-own.tar.gz"]:
        (tmp_path / name).write_text("x", encoding="utf-8")
    server_backup.prune(tmp_path, 2)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["my-own.tar.gz", *names[2:]]
