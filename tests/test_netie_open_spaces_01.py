"""SPACE-ACCESS-01 upgrade: the installer's account and Spaces made before membership."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "install"))
import netie  # noqa: E402

USERS = "tenant t1 Co\nuser {} {} t1 hash\nuser other@co.example steward t1 hash2\n"


def _install(tmp_path: Path, role: str) -> netie.Install:
    inst = netie.Install(tmp_path)
    inst.secrets.mkdir(parents=True)
    (inst.secrets / "sso_users.txt").write_text(USERS.format(netie.ADMIN_EMAIL, role))
    inst.cfg = {"ports": dict(netie.DEFAULT_PORTS)}
    return inst


def test_a_taken_name_that_cannot_be_seen_does_not_fail_the_upgrade(tmp_path, monkeypatch, capsys):
    inst = _install(tmp_path, "steward")

    def call(method, url, body=None, headers=None, raw=None):
        if method == "GET":
            return 200, {"spaces": []}
        return 409, {"detail": "space_name_taken"}

    monkeypatch.setattr(netie, "call", call)
    monkeypatch.setattr(inst, "session", lambda: {})
    inst.land("First Space", None)
    assert "open-spaces" in capsys.readouterr().out


def test_another_create_failure_still_stops(tmp_path, monkeypatch):
    inst = _install(tmp_path, "admin")
    monkeypatch.setattr(
        netie, "call", lambda m, *a, **k: (200, {"spaces": []}) if m == "GET" else (503, "down")
    )
    monkeypatch.setattr(inst, "session", lambda: {})
    with pytest.raises(netie.Stop):
        inst.land("First Space", None)


def test_open_spaces_adds_only_where_no_sign_in_user_is_a_member(tmp_path, monkeypatch):
    inst = _install(tmp_path, "steward")
    listed = {
        "spaces": [
            {"space_id": "old", "name": "Old", "members": ["steward@demo.local"]},
            {"space_id": "empty", "name": "Empty", "members": []},
            {"space_id": "theirs", "name": "Theirs", "members": ["Other@co.example"]},
            {"space_id": "mine", "name": "Mine", "members": [netie.ADMIN_EMAIL]},
        ]
    }
    added: list[str] = []
    restarted: list[bool] = []

    def call(method, url, body=None, headers=None, raw=None):
        if method == "GET":
            return 200, listed
        assert body["email"] == netie.ADMIN_EMAIL and body["member"] is True
        added.append(body["space_id"])
        return 200, {}

    monkeypatch.setattr(netie, "call", call)
    monkeypatch.setattr(inst, "session", lambda: {})
    monkeypatch.setattr(inst, "alive", lambda name: 1)
    monkeypatch.setattr(inst, "restart_dms", lambda: restarted.append(True))
    inst.open_spaces()
    assert added == ["old", "empty"]
    assert restarted == [True]
    text = (inst.secrets / "sso_users.txt").read_text()
    assert f"user {netie.ADMIN_EMAIL} admin t1 hash\n" in text
    assert "user other@co.example steward t1 hash2\n" in text
