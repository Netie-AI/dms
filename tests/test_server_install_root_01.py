"""Root must not run app code from the netie-owned venv: the files it leaves
(``__pycache__``, a demo database) make the next install fail."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "install"))
import netie  # noqa: E402
import server  # noqa: E402


def test_the_password_is_hashed_as_the_service_user(tmp_path, monkeypatch):
    etc, state = tmp_path / "etc", tmp_path / "state"
    etc.mkdir()
    (state / "warehouse").mkdir(parents=True)
    monkeypatch.setattr(server, "ETC", etc)
    monkeypatch.setattr(server, "STATE", state)
    monkeypatch.setattr(server, "own", lambda path, mode: None)
    as_root: list[list[str]] = []
    as_user: list[tuple[str, str | None]] = []

    def run(cmd, stdin=None, cwd=None):
        as_root.append(cmd)
        return ""

    def as_netie(script, cwd=None, stdin=None):
        as_user.append((script, stdin))
        return "pbkdf2$hash\n"

    monkeypatch.setattr(server, "run", run)
    monkeypatch.setattr(server, "as_netie", as_netie)
    monkeypatch.setattr(server.netie, "write_private", server.netie.write_private)
    box = server.Server.__new__(server.Server)
    box.cfg, box.config_path = {}, etc / "server.json"
    try:
        server.settings(box, "netie.test", "Co")
    except (OSError, netie.Stop, AttributeError, KeyError):
        pass  # later steps need a real host
    assert not [c for c in as_root if ".venv" in " ".join(c)]
    hashing = [(s, i) for s, i in as_user if "hash_sso_password.py" in s]
    assert len(hashing) == 1
    assert hashing[0][1] == (etc / "admin_password").read_text().strip()
    assert f"user {netie.ADMIN_EMAIL} admin " in (etc / "sso_users.txt").read_text()
