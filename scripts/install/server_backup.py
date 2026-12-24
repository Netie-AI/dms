"""Backup, restore check and restore for the team install (server.py).

The database is dumped while it runs. DMS and Cortex stop for the few seconds their
files are copied. OpenVault keeps running, so the vault stays unlocked overnight;
its databases are copied with SQLite's own backup call.
"""

from __future__ import annotations

import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

import netie

ETC = Path("/etc/netie")
STATE = Path("/var/lib/netie")
CORTEX = Path("/opt/netie/cortex")
DMS = Path("/opt/netie/dms")
NAME = re.compile(r"netie-backup-\d{8}-\d{6}\.tar\.gz")
KEEP = 7
CHECK_DB = "dms_restore_check"
STATE_DIRS = ("warehouse", "sources", "results")


def sh(cmd: list[str], stdout=None, stdin=None) -> None:
    done = subprocess.run(
        cmd, stdin=stdin, stdout=stdout or subprocess.PIPE, stderr=subprocess.PIPE,
        check=False, timeout=3600,
    )  # fmt: skip
    if done.returncode:
        tail = done.stderr.decode(errors="replace")[-600:]
        raise netie.Stop(f"Step failed: {' '.join(cmd[:5])}\n{tail}")


def as_postgres(*cmd: str, stdout=None, stdin=None) -> None:
    sh(["runuser", "-u", "postgres", "--", *cmd], stdout, stdin)


def load_dump(database: str, dump: Path) -> None:
    """Root opens the dump and hands it over, so no other user of the server can read it."""
    with open(dump, "rb") as data:
        as_postgres("pg_restore", "--exit-on-error", "-d", database, stdin=data)


def copy_vault(source: Path, target: Path) -> None:
    target.mkdir(mode=0o700)
    for path in source.iterdir():
        if path.suffix == ".db":
            with closing(sqlite3.connect(path)) as src, closing(
                sqlite3.connect(target / path.name)
            ) as dst:
                src.backup(dst)
        elif path.is_file() and path.suffix not in (".db-wal", ".db-shm"):
            shutil.copy2(path, target / path.name)


def prune(folder: Path, keep: int) -> list[Path]:
    """Remove all but the newest ``keep`` backups. Only files this tool named."""
    mine = sorted(p for p in folder.iterdir() if NAME.fullmatch(p.name))
    old = mine[: max(0, len(mine) - max(1, keep))]
    for path in old:
        path.unlink()
    return old


def backup(folder: Path, keep: int = KEEP) -> Path:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / f"netie-backup-{datetime.now():%Y%m%d-%H%M%S}.tar.gz"
    with tempfile.TemporaryDirectory(dir=folder) as staging:
        stage = Path(staging)
        with open(stage / "dms.dump", "wb") as out:
            as_postgres("pg_dump", "-Fc", "dms", stdout=out)
        try:
            sh(["systemctl", "stop", "netie-dms", "netie-cortex"])
            for name in STATE_DIRS:
                shutil.copytree(STATE / name, stage / "state" / name)
            for name in netie.CORTEX_STATE:
                if (CORTEX / name).is_dir():
                    shutil.copytree(CORTEX / name, stage / "cortex-state" / name)
        finally:
            sh(["systemctl", "start", "netie-cortex", "netie-dms"])
        copy_vault(STATE / "openvault-home", stage / "openvault-home")
        shutil.copytree(ETC, stage / "etc")
        with tarfile.open(target, "w:gz") as out:
            for item in sorted(stage.iterdir()):
                out.add(item, arcname=item.name)
    target.chmod(0o600)
    for path in prune(folder, keep):
        netie.say(f"  removed old backup {path.name}")
    netie.say(f"Backup written: {target} ({target.stat().st_size // 1024} KB)")
    return target


def unpack(source: Path, into: Path) -> None:
    with tarfile.open(source) as tar:
        tar.extractall(into, filter="data")


def check(source: Path) -> None:
    """Restore into a scratch database and folder and open everything."""
    with tempfile.TemporaryDirectory() as staging:
        stage = Path(staging)
        unpack(source, stage)
        as_postgres("dropdb", "--if-exists", CHECK_DB)
        as_postgres("createdb", "-O", "dms", CHECK_DB)
        try:
            load_dump(CHECK_DB, stage / "dms.dump")
            tables = subprocess.run(
                ["runuser", "-u", "postgres", "--", "psql", "-tAc",
                 "SELECT count(*) FROM information_schema.tables WHERE table_schema='dms'",
                 CHECK_DB],
                capture_output=True, text=True, check=True, timeout=60,
            ).stdout.strip()  # fmt: skip
            if not int(tables or 0):
                raise netie.Stop("The restored database has no DMS tables.")
        finally:
            as_postgres("dropdb", "--if-exists", CHECK_DB)
        for path in (stage / "openvault-home").glob("*.db"):
            with closing(sqlite3.connect(path)) as con:
                if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise netie.Stop(f"Vault file {path.name} is damaged in this backup.")
        files = [str(p) for p in (stage / "state" / "warehouse").glob("*.duckdb")]
        count = "import duckdb,sys\nfor f in sys.argv[1:]:\n c=duckdb.connect(f,read_only=True)\n"
        count += " c.execute('select count(*) from information_schema.tables').fetchone()"
        sh([str(DMS / ".venv/bin/python"), "-c", count, *files])
    netie.say(f"Restore check passed: {tables} database tables, {len(files)} data files opened.")


def restore(source: Path) -> None:
    """Put a backup over this install. What was there is kept beside it."""
    aside = STATE / f"before-restore-{datetime.now():%Y%m%d-%H%M%S}"
    with tempfile.TemporaryDirectory() as staging:
        stage = Path(staging)
        unpack(source, stage)
        sh(["systemctl", "stop", "netie-dms", "netie-cortex", "netie-openvault"])
        aside.mkdir(mode=0o700)
        with open(aside / "dms.dump", "wb") as out:
            as_postgres("pg_dump", "-Fc", "dms", stdout=out)
        for name in (*STATE_DIRS, "openvault-home"):
            (STATE / name).rename(aside / name)
            inside = name if name == "openvault-home" else f"state/{name}"
            origin = stage / inside
            shutil.copytree(origin, STATE / name)
        for name in netie.CORTEX_STATE:
            origin = stage / "cortex-state" / name
            if origin.is_dir():
                shutil.copytree(origin, CORTEX / name, dirs_exist_ok=True)
        for path in (stage / "etc").iterdir():
            # db.env is this machine's database password; the backup's would not work.
            if path.is_file() and path.name != "db.env":
                shutil.copy2(path, ETC / path.name)
                if path.name not in ("admin_password", "server.json"):
                    shutil.chown(ETC / path.name, "netie", "netie")
        as_postgres("dropdb", "dms")
        as_postgres("createdb", "-O", "dms", "dms")
        load_dump("dms", stage / "dms.dump")
    sh(["chown", "-R", "netie:netie", str(STATE), str(CORTEX / "data"), str(CORTEX / "packs")])
    sh(["systemctl", "start", "netie-openvault", "netie-cortex", "netie-dms"])
    netie.say(f"Restored {source.name}. The previous data is in {aside}.")
    netie.say("The vault is locked: run server.py unseal with the backup's passphrase.")


SERVICE = """[Unit]
Description=Netie daily backup and restore check

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 {script} backup --check --dir {folder} --keep {keep}
"""
TIMER = """[Unit]
Description=Netie daily backup

[Timer]
OnCalendar=*-*-* 02:30
Persistent=true
RandomizedDelaySec=600

[Install]
WantedBy=timers.target
"""


def schedule(folder: Path, keep: int) -> None:
    units = Path("/etc/systemd/system")
    script = DMS / "scripts/install/server.py"
    (units / "netie-backup.service").write_text(
        SERVICE.format(script=script, folder=folder, keep=keep), encoding="utf-8"
    )
    (units / "netie-backup.timer").write_text(TIMER, encoding="utf-8")
    sh(["systemctl", "daemon-reload"])
    sh(["systemctl", "enable", "-q", "--now", "netie-backup.timer"])
