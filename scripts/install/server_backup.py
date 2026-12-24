"""Backup, restore check and restore for the team install (server.py).

The database is dumped while it runs. DMS and Cortex stop for the few seconds their
files are copied. OpenVault keeps running, so the vault stays unlocked overnight;
its databases are copied with SQLite's own backup call.
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

import netie

ETC = Path("/etc/netie")
STATE = Path("/var/lib/netie")
CORTEX = Path("/opt/netie/cortex")
DMS = Path("/opt/netie/dms")
NAME = re.compile(r"netie-backup-\d{8}-\d{6}(-\d{6})?\.tar\.gz")
KEEP = 7
CHECK_DB = "dms_restore_check"
#: Our own scratch folders inside the data folder.
WORK = "netie-work-"
STATE_DIRS = ("warehouse", "sources", "results", "crew")
#: Stopped while files are copied or replaced. An older install has no Crew unit.
APPS = ("netie-crew", "netie-dms", "netie-cortex")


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


def set_aside(made: Path) -> Path:
    """A backup that failed its check is not a backup: rename it, keep only the last one."""
    for path in made.parent.glob("netie-backup-*.tar.gz.failed"):
        path.unlink()
    return made.rename(made.with_name(made.name + ".failed"))


@contextmanager
def scratch() -> Iterator[Path]:
    """A folder only root can open, inside the data folder, gone when the work ends.

    One backup or restore at a time, so a folder left by a killed run is safe to remove.
    """
    import fcntl

    with open(STATE / ".netie-backup.lock", "w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise netie.Stop("Another backup or restore is running.") from None
        for left in STATE.glob(WORK + "*"):
            shutil.rmtree(left)
        with tempfile.TemporaryDirectory(prefix=WORK, dir=STATE) as made:
            yield Path(made)


def units(*names: str) -> list[str]:
    return [n for n in names if Path(f"/etc/systemd/system/{n}.service").is_file()]


def present() -> list[str]:
    return [n for n in STATE_DIRS if (STATE / n).is_dir()]


def backup(folder: Path) -> Path:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / f"netie-backup-{datetime.now():%Y%m%d-%H%M%S-%f}.tar.gz"
    partial = target.with_name(target.name + ".partial")
    with scratch() as stage:
        with open(stage / "dms.dump", "wb", opener=private) as out:
            # Sessions stay out: a restore must not bring back a signed-out one.
                no_sessions = "--exclude-table-data=dms.sso_sessions"
                as_postgres("pg_dump", "-Fc", no_sessions, "dms", stdout=out)
        running = units(*APPS)
        try:
            sh(["systemctl", "stop", *running])
            for name in present():
                shutil.copytree(STATE / name, stage / "state" / name, symlinks=True)
            for name in netie.CORTEX_STATE:
                if (CORTEX / name).is_dir():
                    shutil.copytree(CORTEX / name, stage / "cortex-state" / name, symlinks=True)
        finally:
            sh(["systemctl", "start", *reversed(running)])
        copy_vault(STATE / "openvault-home", stage / "openvault-home")
        shutil.copytree(ETC, stage / "etc")
        try:
            with open(partial, "wb", opener=private) as raw:
                with tarfile.open(fileobj=raw, mode="w:gz") as out:
                    for item in sorted(stage.iterdir()):
                        out.add(item, arcname=item.name)
            partial.rename(target)
        finally:
            partial.unlink(missing_ok=True)
    netie.say(f"Backup written: {target} ({target.stat().st_size // 1024} KB)")
    return target


def private(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


def unpack(source: Path, into: Path) -> None:
    with tarfile.open(source) as tar:
        tar.extractall(into, filter="data")
    # A backup made before Crew was part of the team install has no state/crew.
    needed = [n for n in STATE_DIRS if n != "crew"]
    wanted = ["dms.dump", "etc", "openvault-home", *(f"state/{n}" for n in needed)]
    missing = [name for name in wanted if not (into / name).exists()]
    if missing:
        raise netie.Stop(f"This backup is incomplete, nothing was changed: no {missing}")
    (into / "dms.dump").chmod(0o600)


def count_tables(database: str) -> int:
    done = subprocess.run(
        ["runuser", "-u", "postgres", "--", "psql", "-tAc",
         "SELECT count(*) FROM information_schema.tables WHERE table_schema='dms'", database],
        capture_output=True, text=True, check=True, timeout=60,
    )  # fmt: skip
    return int(done.stdout.strip() or 0)


def open_data_files(files: list[str]) -> None:
    code = "import duckdb,sys\nfor f in sys.argv[1:]:\n c=duckdb.connect(f,read_only=True)\n"
    code += " c.execute('select count(*) from information_schema.tables').fetchone()"
    sh([str(DMS / ".venv/bin/python"), "-c", code, *files])


def check(source: Path) -> None:
    """Restore into a scratch database and folder and open everything."""
    with scratch() as stage:
        unpack(source, stage)
        as_postgres("dropdb", "--if-exists", CHECK_DB)
        as_postgres("createdb", "-O", "dms", CHECK_DB)
        try:
            load_dump(CHECK_DB, stage / "dms.dump")
            tables = count_tables(CHECK_DB)
            if not tables:
                raise netie.Stop("The restored database has no DMS tables.")
        finally:
            as_postgres("dropdb", "--if-exists", CHECK_DB)
        vault = (stage / "openvault-home").glob("*.db")
        for path in [*vault, *(stage / "state" / "crew").glob("*.db")]:
            with closing(sqlite3.connect(path)) as con:
                if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise netie.Stop(f"{path.name} is damaged in this backup.")
        files = [str(p) for p in (stage / "state" / "warehouse").glob("*.duckdb")]
        open_data_files(files)
    netie.say(f"Restore check passed: {tables} database tables, {len(files)} data files opened.")


def swap_files(stage: Path, aside: Path) -> None:
    for name in (*STATE_DIRS, "openvault-home"):
        origin = stage / name if name == "openvault-home" else stage / "state" / name
        if not origin.is_dir():
            continue
        if (STATE / name).is_dir():
            (STATE / name).rename(aside / name)
        shutil.copytree(origin, STATE / name, symlinks=True)
    for name in netie.CORTEX_STATE:
        origin = stage / "cortex-state" / name
        if origin.is_dir():
            if (CORTEX / name).is_dir():
                shutil.copytree(CORTEX / name, aside / "cortex-state" / name, symlinks=True)
            shutil.copytree(origin, CORTEX / name, dirs_exist_ok=True, symlinks=True)
    shutil.copytree(ETC, aside / "etc")
    for path in (stage / "etc").iterdir():
        # db.env is this machine's database password; the backup's would not work.
        if path.is_file() and path.name != "db.env":
            shutil.copy2(path, ETC / path.name)
            if path.name not in ("admin_password", "server.json"):
                shutil.chown(ETC / path.name, "netie", "netie")


def put_back(aside: Path) -> None:
    for name in (*STATE_DIRS, "openvault-home"):
        if (aside / name).is_dir():
            if (STATE / name).exists():
                shutil.rmtree(STATE / name)
            (aside / name).rename(STATE / name)
    for name in netie.CORTEX_STATE:
        if (aside / "cortex-state" / name).is_dir():
            shutil.copytree(aside / "cortex-state" / name, CORTEX / name, dirs_exist_ok=True)
    if (aside / "etc").is_dir():
        for path in (aside / "etc").iterdir():
            if path.is_file():
                shutil.copy2(path, ETC / path.name)


def rename_database(old: str, new: str) -> None:
    as_postgres("psql", "-qc", f"ALTER DATABASE {old} RENAME TO {new}")


def set_aside_note(aside: Path, old: str) -> str:
    return (
        "Changes made after this backup are not in the system now. They are set aside, "
        f"not deleted: files in {aside}, database '{old}' in PostgreSQL."
    )


def restore(source: Path) -> None:
    """Put a backup over this install. What was there is kept beside it.

    Nothing is touched until the backup is complete and its database has loaded
    beside the live one. A failure after that puts the files back.
    """
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    aside = STATE / f"before-restore-{stamp}"
    new, old = "dms_restore_new", f"dms_before_{stamp}"
    with scratch() as stage:
        unpack(source, stage)
        as_postgres("dropdb", "--if-exists", new)
        as_postgres("createdb", "-O", "dms", new)
        load_dump(new, stage / "dms.dump")
        try:
            running = units(*APPS, "netie-openvault")
            sh(["systemctl", "stop", *running])
            aside.mkdir(mode=0o700)
            try:
                swap_files(stage, aside)
                rename_database("dms", old)
                try:
                    rename_database(new, "dms")
                except BaseException:
                    rename_database(old, "dms")
                    raise
            except BaseException:
                put_back(aside)
                netie.say("Restore failed. The data from before it is back in place.")
                raise
        finally:
            sh(["chown", "-R", "netie:netie", str(STATE), str(CORTEX / "data"),
                str(CORTEX / "packs")])  # fmt: skip
            sh(["systemctl", "start", *reversed(units(*APPS, "netie-openvault"))])
    netie.say(f"Restored {source.name}.")
    netie.say(set_aside_note(aside, old))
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
