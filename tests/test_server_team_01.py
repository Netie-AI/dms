"""Team install: people, alerts, the upgrade question and backups from before Crew."""

from __future__ import annotations

import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "install"))
import netie  # noqa: E402
import server_backup  # noqa: E402
import server_people  # noqa: E402

GOOD = {
    "units": {"netie-dms": True},
    "vault": "open",
    "health": "ok",
    "hint": "",
    "free_gb": 20.0,
    "backup_hours": 3.0,
    "backup_result": "success",
    "cert_days_ok": True,
}


def test_nothing_wrong_means_no_alert():
    assert server_people.alerts(GOOD) == []


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"units": {"netie-crew": False}}, "netie-crew is not running"),
        ({"vault": "locked"}, "vault is locked"),
        ({"health": "degraded", "hint": "database"}, "health is degraded"),
        ({"free_gb": 0.4}, "0.4 GB free"),
        ({"backup_hours": None}, "no backup yet"),
        ({"backup_hours": 30.0}, "30 hours old"),
        ({"backup_result": "exit-code"}, "daily backup failed"),
        ({"cert_days_ok": False}, "certificate expires"),
    ],
)
def test_each_fault_is_one_line(change, says):
    found = server_people.alerts(GOOD | change)
    assert len(found) == 1 and says in found[0]


def test_removing_a_person_keeps_everyone_else():
    text = "tenant t Co\nuser A@x.co steward t h1\nuser b@x.co analyst t h2\n"
    left = server_people.without(text, "a@x.co")
    assert left == "tenant t Co\nuser b@x.co analyst t h2\n"
    assert server_people.user_lines(left) == {"b@x.co": "analyst"}


@pytest.mark.parametrize(("yes", "answer", "opened"), [(True, "", 1), (False, "y", 1),
                                                      (False, "", 0), (False, "n", 0)])
def test_an_upgrade_opens_spaces_only_after_a_clear_yes(monkeypatch, capsys, yes, answer, opened):
    ran: list[bool] = []
    box = type("Box", (), {"open_spaces": lambda self: ran.append(True)})()
    monkeypatch.setattr("builtins.input", lambda prompt: answer)
    server_people.offer_open_spaces(box, yes, ask=True)
    assert len(ran) == opened
    assert "EMPTY Space list" in capsys.readouterr().out


def test_unattended_upgrade_says_what_to_run(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail("asked with no one there"))
    server_people.offer_open_spaces(object(), False, ask=False)
    assert "server.py open-spaces" in capsys.readouterr().out


def test_a_backup_made_before_crew_still_unpacks(tmp_path):
    made = tmp_path / "old"
    for name in ("etc", "openvault-home", "state/warehouse", "state/sources", "state/results"):
        (made / name).mkdir(parents=True)
    (made / "dms.dump").write_bytes(b"x")
    archive = tmp_path / "old.tar.gz"
    with tarfile.open(archive, "w:gz") as out:
        for item in made.iterdir():
            out.add(item, arcname=item.name)
    (tmp_path / "into").mkdir()
    server_backup.unpack(archive, tmp_path / "into")


def test_the_proxy_in_front_of_crew_is_the_one_crew_trusts():
    conf = (ROOT / "deploy/nginx/netie-studio.conf").read_text(encoding="utf-8")
    start = (ROOT / "deploy/systemd/bin/start-crew.sh").read_text(encoding="utf-8")
    assert "listen 8443 ssl" in conf and "proxy_pass http://127.0.0.1:8020;" in conf
    assert "CREW_SIGNIN=1 CREW_TRUSTED_PROXY=127.0.0.1" in start
    assert "crew" in server_backup.STATE_DIRS
    assert netie.DEFAULT_PORTS["crew"] == 8020


def test_crew_asking_for_sign_in_counts_as_up(monkeypatch):
    import urllib.error

    import server

    def refuse(url, timeout):
        raise urllib.error.HTTPError(url, 401, "sign in", {}, None)

    monkeypatch.setattr(server.netie._HTTP, "open", refuse)
    monkeypatch.setattr(server.time, "sleep", lambda s: pytest.fail("kept waiting"))
    server.wait_for("http://127.0.0.1:8020/health", "netie-crew")


def test_status_reports_a_service_that_is_down_instead_of_stopping(monkeypatch, capsys):
    def down(*a, **k):
        raise netie.Stop("Could not reach it")

    monkeypatch.setattr(netie, "call", down)
    monkeypatch.setattr(server_people, "_ok", lambda *c: type("R", (), {"returncode": 1,
                                                                    "stdout": ""})())
    box = type(
        "Box",
        (),
        {"url": lambda s, n: "u", "alive": lambda s, n: None, "data": ROOT,
         "vault_state": lambda s: down()},
    )()
    assert server_people.status(box) == 1
    assert "health is not answering" in capsys.readouterr().out


def test_a_full_data_mount_counts_even_when_the_root_disk_has_room(tmp_path, monkeypatch):
    (tmp_path / "warehouse").mkdir()
    free = {tmp_path: 30e9, tmp_path / "warehouse": 0}
    monkeypatch.setattr(
        server_people.shutil,
        "disk_usage",
        lambda p: type("U", (), {"free": free.get(Path(p), 30e9)})(),
    )
    assert server_people.free_gb(tmp_path) == 0


def test_a_roll_back_restores_the_database_before_the_old_code_starts(monkeypatch, tmp_path):
    """A newer release may have migrated the database; the old code cannot start on it."""
    import argparse

    import server

    ran: list[str] = []
    for name in ("preflight", "environments", "studio", "database", "settings", "certificate",
                 "nginx", "run"):
        monkeypatch.setattr(server, name, lambda *a, _n=name, **k: ran.append(_n))
    monkeypatch.setattr(server, "upgrading", lambda: False)
    monkeypatch.setattr(server, "set_limits", lambda *a: None)
    monkeypatch.setattr(server, "own", lambda *a: None)
    monkeypatch.setattr(server, "code", lambda: ran.append("code") or set())
    box = type("Box", (), {"cfg": {"host": "h"}})()
    monkeypatch.setattr(server, "Server", lambda: box)
    monkeypatch.setattr(server.server_backup, "restore", lambda p: ran.append(f"restore {p.name}"))
    monkeypatch.setattr(server, "start_all", lambda s, c: ran.append("start") or False)
    args = argparse.Namespace(
        backup_dir=str(tmp_path), keep=7, host=None, company="c", cert=None, key=None,
        open_spaces=False, restore=str(tmp_path / "b.tar.gz"), people=None,
    )  # fmt: skip
    assert server.install(args) == 3
    assert ran.index("code") < ran.index("restore b.tar.gz") < ran.index("start")


def test_the_team_key_gets_the_shared_serving_tier_once(tmp_path, monkeypatch):
    import server

    box = server.Server.__new__(server.Server)
    box.secrets, box.cfg, box.config_path = tmp_path, {}, tmp_path / "server.json"
    (tmp_path / "dms_cortex_api_key").write_text("old-free-key")
    tiers: list[str] = []

    def mint(self, tier="free"):
        if not (self.secrets / "dms_cortex_api_key").is_file():
            tiers.append(tier)
            (self.secrets / "dms_cortex_api_key").write_text("new")

    monkeypatch.setattr(server.netie.Install, "mint_keys", mint)
    box.mint_keys()
    box.mint_keys()
    assert tiers == ["service"]


def test_limits_follow_the_number_of_people_and_keep_other_settings(tmp_path):
    import server

    env = tmp_path / "dms.env"
    env.write_text("DMS_SSO=1\nDMS_BUDGET_CALLS_PER_DAY=200\n")
    server.set_limits(env, 12)
    assert env.read_text().splitlines() == [
        "DMS_SSO=1", "DMS_BUDGET_CALLS_PER_DAY=1800", "DMS_BUSY_WAIT_S=90",
        "DMS_PLAIN_FIRST_CALL_S=30", "DMS_SERVING_DEADLINE_S=120",
        "DMS_LAKE_SERVING_LEASE_QUEUE_MAX=60",
    ]  # fmt: skip
    server.set_limits(env, None)
    assert "DMS_BUDGET_CALLS_PER_DAY=1800" in env.read_text()
    env.write_text("DMS_SSO=1\n")
    server.set_limits(env, None)
    assert "DMS_BUDGET_CALLS_PER_DAY=1800" in env.read_text()


def test_dms_is_stopped_before_its_code_is_replaced(tmp_path, monkeypatch):
    """A running DMS writes __pycache__ into the tree while it is being removed."""
    import server

    ran: list[str] = []
    (tmp_path / "dms").mkdir()
    monkeypatch.setattr(server, "DMS", tmp_path / "dms")
    monkeypatch.setattr(server, "PREFIX", tmp_path)
    monkeypatch.setattr(server, "folder", lambda *a: None)
    monkeypatch.setattr(server.server_backup, "units", lambda *n: list(n))
    monkeypatch.setattr(server.netie, "REPOS", {})
    monkeypatch.setattr(server.netie, "pinned_head_as", lambda *a: "old")
    done = type("R", (), {"returncode": 0})()
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: done)
    monkeypatch.setattr(server, "run", lambda cmd, *a, **k: ran.append(" ".join(cmd)) or "new\n")
    monkeypatch.setattr(server.shutil, "rmtree", lambda p: ran.append("rmtree"))
    server.code()
    assert ran.index("systemctl stop netie-dms") < ran.index("rmtree")
