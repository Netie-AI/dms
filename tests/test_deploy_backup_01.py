"""DEPLOY-BACKUP-01: the team backup never leaks, never loses the good copy, never half-restores."""

from __future__ import annotations

import os
import stat
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "install"))

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Linux server tool")


@pytest.fixture
def box(tmp_path, monkeypatch):
    import netie
    import server
    import server_backup as sb

    for name in (*sb.STATE_DIRS, "openvault-home"):
        (tmp_path / "state" / name).mkdir(parents=True)
    (tmp_path / "state" / "warehouse" / "x").write_text("live", encoding="utf-8")
    (tmp_path / "etc").mkdir()
    calls: list[tuple] = []
    seen: list[tuple[int, int, Path]] = []

    def pg(*cmd, stdout=None, stdin=None):
        calls.append(cmd)
        if stdout is not None:
            stdout.write(b"rows")
        if cmd[0] == "pg_restore":
            path = Path(stdin.name)
            mode = stat.S_IMODE(path.stat().st_mode)
            seen.append((mode, stat.S_IMODE(path.parent.stat().st_mode), path))

    monkeypatch.setattr(sb, "STATE", tmp_path / "state")
    monkeypatch.setattr(sb, "ETC", tmp_path / "etc")
    monkeypatch.setattr(sb, "CORTEX", tmp_path / "cx")
    monkeypatch.setattr(sb, "sh", lambda cmd, stdout=None, stdin=None: calls.append(tuple(cmd)))
    monkeypatch.setattr(sb, "as_postgres", pg)
    monkeypatch.setattr(sb, "count_tables", lambda db: 65)
    monkeypatch.setattr(sb, "open_data_files", lambda files: None)
    monkeypatch.setattr(server, "preflight", lambda: None)
    old = os.umask(0o027)
    yield type("Box", (), {"sb": sb, "server": server, "netie": netie, "path": tmp_path,
                           "calls": calls, "seen": seen})  # fmt: skip
    os.umask(old)


def archive(path: Path, names: tuple[str, ...]) -> Path:
    stage = path / "stage"
    for name in names:
        (stage / name).parent.mkdir(parents=True, exist_ok=True)
        if name == "dms.dump":
            (stage / name).write_text("rows", encoding="utf-8")
        else:
            (stage / name).mkdir(exist_ok=True)
    made = path / "given.tar.gz"
    with tarfile.open(made, "w:gz") as out:
        for item in stage.iterdir():
            out.add(item, arcname=item.name)
    return made


FULL = ("dms.dump", "etc", "openvault-home", "state/warehouse", "state/sources", "state/results")


@pytest.mark.parametrize("fails", [False, True])
def test_the_dump_is_private_and_is_removed(box, fails):
    left = box.path / "state" / "netie-work-old"
    left.mkdir()
    (left / "dms.dump").write_text("rows", encoding="utf-8")
    if fails:
        box.sb.open_data_files = lambda files: (_ for _ in ()).throw(box.netie.Stop("bad"))
    try:
        box.sb.check(archive(box.path, FULL))
    except box.netie.Stop:
        assert fails
    ((file_mode, dir_mode, path),) = box.seen
    assert (file_mode, dir_mode) == (0o600, 0o700)
    assert path.is_relative_to(box.path / "state")
    assert not path.exists()
    assert not list((box.path / "state").glob("netie-work-*"))


def test_a_failed_check_keeps_the_good_backup(box, monkeypatch):
    dest = box.path / "bk"
    dest.mkdir()
    good = dest / "netie-backup-20250101-000000.tar.gz"
    good.write_bytes(b"GOOD")

    def bad(path):
        raise box.netie.Stop("restore check failed")

    monkeypatch.setattr(box.sb, "check", bad)
    assert box.server.main(["backup", "--dir", str(dest), "--keep", "1", "--check"]) == 1
    assert good.read_bytes() == b"GOOD"
    assert [p.name for p in dest.iterdir() if box.sb.NAME.fullmatch(p.name)] == [good.name]


def test_a_checked_backup_is_private_and_prunes(box, monkeypatch):
    dest = box.path / "bk"
    dest.mkdir()
    old = dest / "netie-backup-20250101-000000.tar.gz"
    old.write_bytes(b"OLD")
    assert box.server.main(["backup", "--dir", str(dest), "--keep", "1"]) == 0
    assert old.exists(), "an unchecked backup never removes another"
    monkeypatch.setattr(box.sb, "check", lambda path: None)
    assert box.server.main(["backup", "--dir", str(dest), "--keep", "1", "--check"]) == 0
    (left,) = dest.iterdir()
    assert left != old
    assert stat.S_IMODE(left.stat().st_mode) == 0o600


def test_an_incomplete_backup_changes_nothing(box):
    with pytest.raises(box.netie.Stop, match="incomplete"):
        box.sb.restore(archive(box.path, ("dms.dump", "etc", "state/warehouse")))
    assert not any("stop" in call for call in box.calls)
    assert (box.path / "state" / "warehouse" / "x").read_text(encoding="utf-8") == "live"


def test_a_restore_that_fails_half_way_puts_the_data_back(box, monkeypatch):
    real = box.sb.shutil.copytree

    def broken(source, target, **kwargs):
        if Path(target).name == "sources" and "before-restore" not in str(source):
            raise OSError("disk full")
        return real(source, target, **kwargs)

    monkeypatch.setattr(box.sb.shutil, "copytree", broken)
    with pytest.raises(OSError):
        box.sb.restore(archive(box.path, FULL))
    state = box.path / "state"
    assert (state / "warehouse" / "x").read_text(encoding="utf-8") == "live"
    assert all((state / n).is_dir() for n in (*box.sb.STATE_DIRS, "openvault-home"))
    started = [i for i, c in enumerate(box.calls) if "start" in c]
    stopped = [i for i, c in enumerate(box.calls) if "stop" in c]
    assert started and started[-1] > stopped[-1]
    assert not any("RENAME" in str(c) for c in box.calls), "the database was not swapped"
