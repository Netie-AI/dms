#!/usr/bin/env python3
"""Single-machine DMS install on Linux: one command from a clone to a first table.

    python3 scripts/install/netie.py install --sample

Runs Postgres (a private cluster), OpenVault, Cortex, DMS and Studio (the web
page) as your user, all on 127.0.0.1. No root, no Docker, no model key.
Everything it creates lives in one data folder (default ~/netie). Secrets are
mode-600 files there and are never printed. The vault passphrase is typed by a
person and is never stored.

Commands: install, unseal, start, stop, status, doctor, land, backup, restore,
uninstall.
Stdlib only, so the system python3 (3.10 or newer) can run it.
"""

from __future__ import annotations

import argparse
import getpass
import glob
import hashlib
import json
import os
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MARKER = ".netie-install"
REPOS = {
    "cortex": "https://github.com/Netie-AI/Cortex.git",
    "openvault": "https://github.com/Netie-AI/OpenVault.git",
}
# Cortex refuses 5000 for its key-verify URL, so the one OpenVault listens elsewhere.
DEFAULT_PORTS = {
    "postgres": 54329,
    "openvault": 5080,
    "cortex": 8010,
    "dms": 8090,
    "studio": 8088,
    "crew": 8020,
}
# Model calls DMS allows per tenant per day (DMS_BUDGET_CALLS_PER_DAY, HARNESS-BUDGET-01).
DEFAULT_CALLS_PER_DAY = 200
REFUSED_OV_PORT = 5000
OPEN_SPACES_HINT = "Spaces made before this version stay hidden until you run: open-spaces"
# The exact commits this release was proven with. An install never follows a moving
# branch; upgrading Cortex or OpenVault is a new pin in a new DMS release.
REPO_REFS = {
    "cortex": "a419d6d5c3cf29cf0634bedc909a8061548bfd41",
    "openvault": "57c8cde3fa532a702a1491ee958686833f5ee959",
}
# What Cortex writes inside its own checkout. A backup must carry it.
CORTEX_STATE = ("data/engine", "packs/data")
BACKUP_PARTS = (
    MARKER, "config.json", "route_policy.json", "secrets", "openvault-home",
    "warehouse", "sources", "results", "pgdata", "crew",
)  # fmt: skip
PACKAGES = ("core", "cortex_client", "executor", "ledger", "ao_vendor", "create_docs")
ADMIN_EMAIL = "admin@netie.local"
SAMPLE_CSV = (
    "warehouse,sku,qty\nKL1,SKU-ALPHA,120\nKL1,SKU-BETA,80\nSHA,SKU-ALPHA,45\n"
    "SHA,SKU-GAMMA,200\nJHB,SKU-BETA,15\n"
)
_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Stop(Exception):
    """A plain message for the person installing."""


def say(text: str) -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, 0o600)


def secret_file(path: Path, make) -> str:
    if not path.is_file() or not path.stat().st_size:
        write_private(path, make())
    return path.read_text(encoding="utf-8").strip()


class Install:
    def __init__(self, data: Path) -> None:
        self.data = data
        self.secrets = data / "secrets"
        self.logs = data / "logs"
        self.run_dir = data / "run"
        self.config_path = data / "config.json"
        self.cfg: dict = {}
        if self.config_path.is_file():
            self.cfg = json.loads(self.config_path.read_text(encoding="utf-8"))

    def save(self) -> None:
        write_private(self.config_path, json.dumps(self.cfg, indent=2) + "\n")

    def port(self, name: str) -> int:
        return int(self.cfg["ports"][name])

    def url(self, name: str) -> str:
        return f"http://127.0.0.1:{self.port(name)}"

    def pg(self, tool: str) -> str:
        return str(Path(self.cfg["pg_bin"]) / tool)

    # -- requirements -----------------------------------------------------

    def check_requirements(self, pg_bin: str | None) -> None:
        problems = []
        if not sys.platform.startswith("linux"):
            problems.append("This installer runs on Linux only.")
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            problems.append("Run it as a normal user, not root (Postgres refuses root).")
        hints = {
            "git": "sudo apt-get install -y git",
            "uv": "curl -LsSf https://astral.sh/uv/install.sh | sh",
            "node": "install Node.js 22 from https://nodejs.org (Studio is built with it)",
            "npm": "it comes with Node.js 22 from https://nodejs.org",
        }
        for tool, hint in hints.items():
            if not shutil.which(tool):
                problems.append(f"'{tool}' is not installed. Install it: {hint}")
        found = find_pg_bin(pg_bin or self.cfg.get("pg_bin"))
        if not found:
            problems.append(
                "PostgreSQL programs (initdb, pg_ctl, psql) were not found. Install them: "
                "sudo apt-get install -y postgresql   (or pass --pg-bin DIR)"
            )
        if not (self.data / "venv").exists():
            free = shutil.disk_usage(self.data).free / 1e9
            if free < 2.5:
                problems.append(f"Need about 2.5 GB free in {self.data}; only {free:.1f} GB.")
        if problems:
            raise Stop("Cannot install yet:\n  - " + "\n  - ".join(problems))
        self.cfg["pg_bin"] = found

    # -- code and Python environments -------------------------------------

    def fetch_and_build(self, overrides: dict[str, str | None]) -> None:
        src = self.data / "src"
        for name, url in REPOS.items():
            given = overrides.get(name) or self.cfg.get(f"{name}_dir")
            if given and Path(given).resolve() == src / name:
                given = None
            path = Path(given).resolve() if given else src / name
            if not given and pinned_head(path) != REPO_REFS[name]:
                # A new install, or a release that pins another commit.
                say(f"  fetching {name} at {REPO_REFS[name][:8]}")
                path.mkdir(parents=True, exist_ok=True)
                git = ["git", "-C", str(path)]
                self.sh([*git, "init", "-q"], f"clone-{name}")
                self.sh(
                    [*git, "fetch", "-q", "--depth", "1", url, REPO_REFS[name]], f"fetch-{name}"
                )
                self.sh([*git, "checkout", "-q", "FETCH_HEAD"], f"checkout-{name}")
            self.cfg[f"{name}_dir"] = str(path)
        self.save()
        restored = self.data / "cortex-state"
        if restored.is_dir():
            shutil.copytree(restored, self.cfg["cortex_dir"], dirs_exist_ok=True)
            shutil.rmtree(restored)
        say("  Python environments (a few minutes on the first run)")
        sync = ["uv", "sync", "--frozen", "--python", "3.11"]
        self.sh(sync, "sync-cortex", cwd=Path(self.cfg["cortex_dir"]))
        self.sh(sync, "sync-openvault", cwd=Path(self.cfg["openvault_dir"]) / "OpenMW")
        venv = self.data / "venv"
        if not (venv / "bin" / "python").exists():
            self.sh(["uv", "venv", "--python", "3.11", str(venv)], "venv-dms")
        cmd = ["uv", "pip", "install", "--python", str(venv / "bin" / "python")]
        cmd.append(str(Path(self.cfg["cortex_dir"]) / "packages" / "cortex_contract"))
        for package in PACKAGES:
            cmd += ["-e", str(REPO / "packages" / package)]
        cmd += ["-e", str(REPO)]
        self.sh(cmd, "install-dms")
        self.build_studio()

    def build_studio(self) -> None:
        """Build the web page in the data folder, and again when its source changes."""
        ui = self.data / "ui"
        source = tree_digest(REPO / "apps" / "ui")
        built = ui / ".built-from"
        if (ui / "dist" / "index.html").is_file() and built.is_file():
            if built.read_text(encoding="utf-8") == source:
                return
        say("  Studio (the web page)")
        shutil.rmtree(ui, ignore_errors=True)
        shutil.copytree(REPO / "apps" / "ui", ui, ignore=shutil.ignore_patterns(*UI_SKIP))
        self.sh(["npm", "ci", "--no-audit", "--no-fund"], "studio-packages", cwd=ui)
        self.sh(["npm", "run", "build"], "studio-build", cwd=ui)
        write_private(built, source)

    def sh(self, cmd: list[str], log: str, cwd: Path | None = None, env=None, stdin=None) -> None:
        path = self.logs / f"{log}.log"
        with open(path, "w", encoding="utf-8") as out:
            done = subprocess.run(
                cmd,
                cwd=cwd,
                env=env,
                input=stdin,
                text=True,
                stdout=out,
                stderr=subprocess.STDOUT,
                check=False,
                timeout=1800,
            )
        if done.returncode:
            tail = "\n".join(path.read_text(encoding="utf-8").splitlines()[-8:])
            raise Stop(f"Step '{log}' failed. Last lines of {path}:\n{tail}")

    # -- processes ---------------------------------------------------------

    def alive(self, name: str) -> int | None:
        """The pid of our own running service, or None. A reused pid does not count."""
        pid_file = self.run_dir / f"{name}.pid"
        if not pid_file.is_file():
            return None
        pid = int(pid_file.read_text().strip() or 0)
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode()
        except OSError:
            return None
        marker = {
            "openvault": "openmw",
            "cortex": "CortexOS.api.main",
            "dms": "dms_api.app",
            "studio": "vite",
            "crew": "CortexOS.crew",
        }
        return pid if marker[name] in cmdline else None

    def spawn(self, name: str, cmd: list[str], cwd: Path, env: dict, health: str) -> None:
        if self.alive(name):
            return
        if port_busy(self.port(name)):
            raise Stop(f"Port {self.port(name)} is taken by another program ({name} needs it).")
        log = self.logs / f"{name}.log"
        with open(log, "a", encoding="utf-8") as out:
            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        write_private(self.run_dir / f"{name}.pid", str(proc.pid))
        for _ in range(240):
            if proc.poll() is not None:
                break
            try:
                _HTTP.open(self.url(name) + health, timeout=5).read()
                return
            except urllib.error.HTTPError as exc:
                if exc.code == 401:  # up, and asking for sign-in
                    return
                time.sleep(0.25)
            except OSError:
                time.sleep(0.25)
        tail = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-8:])
        raise Stop(f"{name} did not start. Last lines of {log}:\n{tail}")

    def base_env(self) -> dict[str, str]:
        env = dict(os.environ)
        for key in ("ANTHROPIC_API_KEY", "CURSOR_API_KEY", "DATABASE_URL", "PYTHONPATH"):
            env.pop(key, None)
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
        return env

    def start_postgres(self) -> None:
        cluster = self.data / "pgdata"
        if not (cluster / "PG_VERSION").is_file():
            self.sh(
                [self.pg("initdb"), "-D", str(cluster), "-U", "postgres", "-E", "UTF8",
                 "--auth-local=trust", "--auth-host=scram-sha-256"],
                "initdb",
            )  # fmt: skip
        status = subprocess.run(
            [self.pg("pg_ctl"), "-D", str(cluster), "status"],
            capture_output=True,
            check=False,
            timeout=30,
        )
        if status.returncode == 0:
            return
        if port_busy(self.port("postgres")):
            raise Stop(f"Port {self.port('postgres')} is taken (Postgres needs it).")
        options = f"-p {self.port('postgres')} -k {self.run_dir} -c listen_addresses=127.0.0.1"
        # pg_ctl's own output must not be a pipe: the server would keep it open.
        with open(self.logs / "pg_ctl.log", "w", encoding="utf-8") as out:
            done = subprocess.run(
                [self.pg("pg_ctl"), "-D", str(cluster), "-l", str(self.logs / "postgres.log"),
                 "-w", "-o", options, "start"],
                stdout=out,
                stderr=subprocess.STDOUT,
                check=False,
                timeout=120,
            )  # fmt: skip
        if done.returncode:
            raise Stop(f"Postgres did not start. See {self.logs / 'postgres.log'}")

    def psql(self, sql: str, database: str = "postgres") -> None:
        self.sh(
            [self.pg("psql"), "-h", str(self.run_dir), "-p", str(self.port("postgres")),
             "-U", "postgres", "-d", database, "-q", "-v", "ON_ERROR_STOP=1"],
            "psql",
            stdin=sql,
        )  # fmt: skip

    def prepare_database(self) -> None:
        if self.cfg.get("database_ready"):
            return
        password = secret_file(self.secrets / "db_password", lambda: secrets.token_hex(24))
        roles = "".join(
            f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{r}') "
            f"THEN CREATE ROLE {r} NOLOGIN; END IF; END $$;\n"
            for r in ("dms_viewer", "dms_steward", "dms_admin")
        )
        self.psql(
            f"\\set pw '{password}'\n"
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='dms') "
            "THEN CREATE ROLE dms LOGIN; END IF; END $$;\n"
            "ALTER ROLE dms WITH CREATEROLE PASSWORD :'pw';\n"
            + roles
            + "GRANT dms_viewer, dms_steward, dms_admin TO dms;\n"
            "SELECT 'CREATE DATABASE dms OWNER dms' WHERE NOT EXISTS "
            "(SELECT 1 FROM pg_database WHERE datname='dms')\\gexec\n"
        )
        env = self.dms_env()
        python = str(self.data / "venv" / "bin" / "python")
        migrate = "from dms_api.migrate import run_migrations; import os; "
        migrate += "run_migrations(os.environ['DATABASE_URL'])"
        self.sh([python, "-c", migrate], "migrate", cwd=REPO, env=env)
        env["DMS_TENANT_PROVISION"] = "1"
        self.sh(
            [python, str(REPO / "scripts" / "ops" / "provision_tenant.py"),
             "--tenant-id", self.cfg["tenant_id"], "--name", self.cfg["company"]],
            "provision-tenant",
            cwd=REPO,
            env=env,
        )  # fmt: skip
        self.psql("ALTER ROLE dms NOCREATEROLE;")
        self.cfg["database_ready"] = True
        self.save()

    def dms_env(self) -> dict[str, str]:
        env = self.base_env()
        password = (self.secrets / "db_password").read_text(encoding="utf-8").strip()
        warehouse = self.data / "warehouse"
        env.update(
            CORTEX_URL=self.url("cortex"),
            OPENVAULT_URL=self.url("openvault"),
            DMS_OV_SERVICE_TOKEN_FILE=str(self.secrets / "dms_ov_service_token"),
            DMS_ASK_MODE="live",
            DMS_DEMO_FALLBACK="0",
            DMS_ONTO_PG="1",
            DMS_HARNESS_SEC="1",
            DMS_BUDGET_CALLS_PER_DAY=str(self.cfg.get("calls_per_day", DEFAULT_CALLS_PER_DAY)),
            DMS_CONNECT_AUTH="1",
            DMS_TENANT_ID=self.cfg["tenant_id"],
            DMS_ACTOR_USER_ID=self.cfg["steward_id"],
            DMS_WAREHOUSE_DB=str(warehouse / "dms.duckdb"),
            CORTEX_WAREHOUSE_DB=str(warehouse / "serving.duckdb"),
            DMS_ASK_ENGINE_LAKE="1",
            DMS_SSO="1",
            DMS_SSO_BOOTSTRAP_FILE=str(self.secrets / "sso_users.txt"),
            DMS_SQLITE_SOURCE_ROOT=str(self.data / "sources"),
            # Result files hold customer rows. In the data folder, not shared /tmp.
            DMS_RESULT_STORE=str(self.data / "results"),
            DATABASE_URL=f"postgresql://dms:{password}@127.0.0.1:{self.port('postgres')}/dms",
            PYTHONPATH=os.pathsep.join(
                [str(REPO / "apps" / "api")]
                + [str(REPO / "packages" / p) for p in ("core", "cortex_client", "executor")]
                + [str(REPO / "packages" / "ledger")]
            ),
        )
        key = self.secrets / "dms_cortex_api_key"
        if key.is_file():
            env["CORTEX_API_KEY"] = key.read_text(encoding="utf-8").strip()
        return env

    def make_admin(self) -> None:
        users = self.secrets / "sso_users.txt"
        if users.is_file():
            return
        password = secret_file(self.secrets / "admin_password", lambda: secrets.token_urlsafe(18))
        hashed = subprocess.run(
            [str(self.data / "venv" / "bin" / "python"),
             str(REPO / "scripts" / "ops" / "hash_sso_password.py")],
            input=password,
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        ).stdout.strip()  # fmt: skip
        tenant = self.cfg["tenant_id"]
        write_private(
            users,
            f"tenant {tenant} {self.cfg['company']}\n"
            f"user {ADMIN_EMAIL} admin {tenant} {hashed}\n",
        )

    def old_admin(self) -> bool:
        """An install made before Space membership: its account is still a steward."""
        users = self.secrets / "sso_users.txt"
        return users.is_file() and f"user {ADMIN_EMAIL} steward " in users.read_text("utf-8")

    def protect(self, path: Path) -> None:
        """Who may read a file this tool rewrote. The same user here; the server differs."""

    def open_spaces(self) -> None:
        """Run by the operator: make the local account an admin and a member of
        every Space that no sign-in user can reach."""
        if not self.alive("dms"):
            raise Stop("DMS is not running. Run 'start' first.")
        users = self.secrets / "sso_users.txt"
        if self.old_admin():
            old = f"user {ADMIN_EMAIL} steward "
            new = f"user {ADMIN_EMAIL} admin "
            write_private(users, users.read_text("utf-8").replace(old, new))
            self.protect(users)
            self.restart_dms()
        people = {
            line.split()[1].lower()
            for line in users.read_text("utf-8").splitlines()
            if line.startswith("user ")
        }
        auth = self.session()
        url = self.url("dms") + "/v1/space-members"
        status, listed = call("GET", url, headers=auth)
        if status != 200:
            raise Stop(f"Could not list Space members (HTTP {status}).")
        opened = 0
        for space in listed["spaces"]:
            if any(str(m).lower() in people for m in space["members"]):
                continue
            body = {"space_id": space["space_id"], "email": ADMIN_EMAIL, "member": True}
            status, answer = call("POST", url, body, auth)
            if status != 200:
                why = str(answer)[:200]
                raise Stop(f"Could not add to '{space['name']}' (HTTP {status}): {why}")
            say(f"  {ADMIN_EMAIL} added to '{space['name']}'")
            opened += 1
        say(f"  {opened} Space(s) opened")

    # -- OpenVault and the vault -------------------------------------------

    def start_openvault(self) -> None:
        home = self.data / "openvault-home"
        policy = self.data / "route_policy.json"
        root = Path(self.cfg["openvault_dir"])
        if not policy.is_file():
            shutil.copy(root / "config" / "route_policy.claude.json", policy)
        env = self.base_env()
        env.update(
            OPENVAULT_HOME=str(home),
            OPENVAULT_ROUTE_POLICY=str(policy),
            OPENVAULT_VERIFY_SERVICES="cortex",
        )
        self.spawn(
            "openvault",
            [str(root / "OpenMW" / ".venv" / "bin" / "openmw"), "console", "--host", "127.0.0.1",
             "--port", str(self.port("openvault")), "--cortex-url", self.url("cortex"),
             "--no-open-browser"],
            root / "OpenMW",
            env,
            "/api/healthz",
        )  # fmt: skip

    def vault(self, method: str, path: str, body: dict | None = None, extra=None) -> dict:
        token = (self.data / "openvault-home" / "admin_token").read_text(encoding="utf-8").strip()
        headers = {"X-OpenVault-Admin": token, **(extra or {})}
        status, payload = call(method, self.url("openvault") + path, body, headers)
        if status >= 300:
            detail = payload.get("detail") if isinstance(payload, dict) else ""
            raise Stop(f"OpenVault refused {path} (HTTP {status}). {str(detail)[:160]}")
        return payload

    def vault_state(self) -> str:
        """'new' (no passphrase yet), 'sealed' or 'open'."""
        status = self.vault("GET", "/api/vault/status")
        if not status.get("passphrase_configured"):
            return "new"
        return "sealed" if status.get("sealed") else "open"

    def unseal(self) -> None:
        """A person types the passphrase. It is sent to loopback and not stored."""
        state = self.vault_state()
        if state == "open":
            say("  vault is already unsealed")
            return
        if state == "new":
            say("  Choose a vault passphrase. Keep it safe: it is not stored, and without it")
            say("  the saved provider keys cannot be read again.")
            first = ask_passphrase("  New passphrase: ")
            if len(first) < 12:
                raise Stop("Use at least 12 characters.")
            if sys.stdin.isatty() and ask_passphrase("  Type it again: ") != first:
                raise Stop("The two passphrases differ.")
            self.vault("POST", "/api/vault/passphrase", {"passphrase": first})
        else:
            first = ask_passphrase("  Vault passphrase: ")
        self.vault("POST", "/api/vault/unseal", {"passphrase": first})
        say("  vault unsealed")

    def mint_keys(self, tier: str = "free") -> None:
        key_file = self.secrets / "dms_cortex_api_key"
        if not key_file.is_file():
            body = {"label": "dms-cortex", "tier": tier}
            write_private(key_file, self.vault("POST", "/api/apikeys", body)["token"])
        bearer = self.secrets / "cortex_ov_service_token"
        if not bearer.is_file():
            minted = self.vault(
                "POST",
                "/keys/services",
                {"service_id": "cortex"},
                {"X-OpenVault-Reveal": "intentional"},
            )
            write_private(bearer, minted["token"])
        # DMS's own bearer. It would mint one at its first manifest, but the budget
        # check reads it before that, and refuses the call when it is missing.
        own = self.secrets / "dms_ov_service_token"
        if not own.is_file():
            minted = self.vault(
                "POST",
                "/keys/services",
                {"service_id": "dms"},
                {"X-OpenVault-Reveal": "intentional"},
            )
            write_private(own, minted["token"])

    # -- Cortex and DMS ------------------------------------------------------

    def start_cortex(self) -> None:
        root = Path(self.cfg["cortex_dir"])
        env = self.base_env()
        env.update(
            CORTEX_PROFILE="core",
            PACK="dms",
            DMS_REFUSE_DEMO_KEYS="1",
            OPENVAULT_BASE_URL=self.url("openvault"),
            CORTEX_OV_VERIFY_URL=self.url("openvault"),
            CORTEX_OV_SERVICE_TOKEN_FILE=str(self.secrets / "cortex_ov_service_token"),
            DMS_WAREHOUSE_DB=str(self.data / "warehouse" / "serving.duckdb"),
        )
        python = str(root / ".venv" / "bin" / "python")
        self.spawn(
            "cortex",
            [python, "-m", "uvicorn", "CortexOS.api.main:app", "--host", "127.0.0.1",
             "--port", str(self.port("cortex"))],
            root,
            env,
            "/health",
        )  # fmt: skip

    def start_dms(self) -> None:
        python = str(self.data / "venv" / "bin" / "python")
        serving = self.data / "warehouse" / "serving.duckdb"
        if not serving.is_file():
            make = "import duckdb,sys; duckdb.connect(sys.argv[1]).close()"
            self.sh([python, "-c", make, str(serving)], "serving-file")
        self.spawn(
            "dms",
            [python, "-m", "uvicorn", "dms_api.app:app", "--host", "127.0.0.1",
             "--port", str(self.port("dms"))],
            REPO,
            self.dms_env(),
            "/health",
        )  # fmt: skip

    def restart_dms(self) -> None:
        self.stop_one("dms")
        self.start_dms()

    def start_studio(self) -> None:
        self.build_studio()
        ui = self.data / "ui"
        env = self.base_env()
        env["VITE_API_TARGET"] = self.url("dms")
        self.spawn(
            "studio",
            [str(ui / "node_modules" / ".bin" / "vite"), "preview", "--host", "127.0.0.1",
             "--port", str(self.port("studio")), "--strictPort"],
            ui,
            env,
            "/",
        )  # fmt: skip

    def start_crew(self) -> None:
        """Netie Crew, from the same pinned Cortex checkout. Sign-in is on."""
        if not self.cfg.get("crew"):
            return
        root = Path(self.cfg["cortex_dir"])
        env = self.base_env()
        env.update(
            CREW_SIGNIN="1",
            CREW_DATA_DIR=str(self.data / "crew"),
            CREW_PORT=str(self.port("crew")),
            CREW_ENGINE_URL=self.url("cortex"),
            OPENVAULT_BASE_URL=self.url("openvault"),
        )
        (self.data / "crew").mkdir(mode=0o700, exist_ok=True)
        self.spawn(
            "crew",
            [str(root / ".venv" / "bin" / "python"), "-m", "CortexOS.crew",
             "--port", str(self.port("crew"))],
            root,
            env,
            "/health",
        )  # fmt: skip

    def services(self) -> tuple[str, ...]:
        base = ("openvault", "cortex", "dms", "studio")
        return (*base, "crew") if self.cfg.get("crew") else base

    def prove_health(self) -> None:
        status, body = call("GET", self.url("studio") + "/api/health")
        deps = body.get("dependencies", {}) if isinstance(body, dict) else {}
        checks = {
            "Studio reaches DMS": status == 200,
            "database is Postgres": body.get("backend") == "postgres"
            and body.get("database", {}).get("reachable") is not False,
            "Cortex reachable": bool(deps.get("cortex", {}).get("ok")),
            "OpenVault reachable": bool(deps.get("openvault", {}).get("ok")),
        }
        for label, ok in checks.items():
            say(f"  {'OK  ' if ok else 'FAIL'} {label}")
        if not all(checks.values()):
            raise Stop(f"Health check failed. See the logs in {self.logs}")

    # -- first Space and first table ------------------------------------------

    def session(self) -> dict[str, str]:
        password = (self.secrets / "admin_password").read_text(encoding="utf-8").strip()
        status, body = call(
            "POST", self.url("dms") + "/v1/auth/login",
            {"email": ADMIN_EMAIL, "password": password},
        )  # fmt: skip
        if status != 200:
            raise Stop(f"Sign-in failed (HTTP {status}).")
        return {"Authorization": f"Bearer {body['token']}"}

    def land(self, space: str, file: Path | None) -> None:
        auth = self.session()
        status, listed = call("GET", self.url("dms") + "/v1/spaces", headers=auth)
        if status != 200:
            raise Stop(f"Could not list Spaces (HTTP {status}).")
        spaces = listed if isinstance(listed, list) else listed.get("spaces", [])
        found = next((s for s in spaces if s.get("name") == space), None)
        if found is None:
            status, made = call("POST", self.url("dms") + "/v1/spaces", {"name": space}, auth)
            if status == 409:
                say(f"  A Space named '{space}' exists, and {ADMIN_EMAIL} is not a member of it.")
                say(f"  {OPEN_SPACES_HINT}")
                return
            if status != 201:
                raise Stop(f"Could not create the Space (HTTP {status}): {str(made)[:200]}")
            found = made["space"]
            say(f"  Space '{space}' created")
        else:
            say(f"  Space '{space}' already exists")
        if file is None:
            say("  no table landed (pass --file your.csv or --sample)")
            return
        landed = self.data / f"landed-{found['id']}.json"
        done = json.loads(landed.read_text()) if landed.is_file() else []
        if file.name in done:
            say(f"  '{file.name}' is already in this Space, not loading it twice")
            return
        data, content_type = multipart({"space_id": found["id"]}, file)
        status, receipt = call(
            "POST", self.url("dms") + "/v1/studio/ingest",
            headers={**auth, "Content-Type": content_type}, raw=data,
        )  # fmt: skip
        if status != 200 or not receipt.get("ingested"):
            raise Stop(f"The file did not load (HTTP {status}): {str(receipt)[:300]}")
        if receipt.get("chat_can_see_it") is False:
            raise Stop(f"Loaded, but not visible to asks: {receipt.get('serving_sync_detail')}")
        write_private(landed, json.dumps(done + [file.name]))
        say(f"  table landed: {receipt.get('table')}")

    # -- commands ------------------------------------------------------------

    def bring_up(self) -> bool:
        """Start everything. False when a person still has to unseal the vault."""
        # The users file comes first: importing the API reads it, migrations included.
        self.make_admin()
        self.start_postgres()
        self.prepare_database()
        self.start_openvault()
        if self.vault_state() != "open":
            if not sys.stdin.isatty():
                say("The vault is locked. Run this, then run your command again:")
                say(f"  python3 {Path(__file__).resolve()} --data {self.data} unseal")
                return False
            self.unseal()
        self.mint_keys()
        self.start_cortex()
        self.start_dms()
        self.start_studio()
        self.start_crew()
        return True

    def stop_one(self, name: str) -> None:
        pid = self.alive(name)
        if not pid:
            return
        os.killpg(pid, signal.SIGTERM)
        for _ in range(60):
            if not self.alive(name):
                break
            time.sleep(0.25)
        if self.alive(name):
            os.killpg(pid, signal.SIGKILL)
        say(f"  stopped {name}")

    def stop(self) -> None:
        for name in ("crew", "studio", "dms", "cortex", "openvault"):
            self.stop_one(name)
        if self.cfg.get("pg_bin") and (self.data / "pgdata" / "postmaster.pid").is_file():
            subprocess.run(
                [self.pg("pg_ctl"), "-D", str(self.data / "pgdata"), "-m", "fast", "-w", "stop"],
                capture_output=True,
                check=False,
                timeout=120,
            )
            say("  stopped postgres")

    # -- doctor ---------------------------------------------------------------

    def doctor(self) -> bool:
        """Say in plain words what is missing. True when nothing is."""
        problems: list[str] = []
        ok = lambda text: say(f"  OK       {text}")  # noqa: E731

        def bad(text: str, fix: str) -> None:
            say(f"  PROBLEM  {text}")
            say(f"           Fix: {fix}")
            problems.append(text)

        this = f"python3 {Path(__file__).resolve()} --data {self.data}"
        if self.cfg.get("pg_bin") and (self.data / "pgdata" / "postmaster.pid").is_file():
            ok("database is running")
        else:
            bad("The database is not running.", f"{this} start")
        for name in self.services():
            port = self.port(name)
            if self.alive(name) and port_busy(port):
                ok(f"{name} is running on port {port}")
            elif port_busy(port):
                bad(
                    f"Port {port} is taken by another program, so {name} cannot start.",
                    f"stop that program, or change the {name} port in {self.config_path}",
                )
            else:
                bad(f"{name} is not running.", f"{this} start (logs: {self.logs})")
        free = shutil.disk_usage(self.data).free / 1e9
        if free >= 1:
            ok(f"{free:.0f} GB of disk free")
        else:
            bad(
                f"The disk is nearly full ({free * 1000:.0f} MB free). Questions will be refused.",
                f"free space on the disk holding {self.data}",
            )
        if not self.alive("openvault"):
            return False
        state = self.vault_state()
        if state != "open":
            bad(
                "The vault is sealed (locked), so no model can be called.",
                f"{this} unseal, then {this} start",
            )
            return False
        ok("vault is unsealed")
        add = (
            f"OPENVAULT_HOME={self.data / 'openvault-home'} python3 "
            f"{Path(self.cfg['openvault_dir']) / 'scripts' / 'add_key.py'} "
            f"--api {self.url('openvault')} --provider <provider>"
        )
        keys = self.vault("GET", "/api/keys").get("keys", [])
        if any(key.get("enabled", True) for key in keys):
            ok("a model provider key is saved")
            self._check_answer(ok, bad, add)
        else:
            bad("No model provider key is saved, so questions cannot be answered.", add)
        limit = int(self.cfg.get("calls_per_day", DEFAULT_CALLS_PER_DAY))
        used = self.calls_today()
        if used < limit:
            ok(f"{used} of {limit} model calls used today (resets 00:00 UTC)")
        else:
            bad(
                f"Today's limit of {limit} model calls is used up.",
                f"wait until 00:00 UTC, or raise it: {this} install --calls-per-day N, "
                "then stop and start",
            )
        return not problems

    def _check_answer(self, ok, bad, add: str) -> None:
        """One very small completion through OpenVault, to see that a model answers."""
        key = (self.secrets / "dms_cortex_api_key").read_text(encoding="utf-8").strip()
        body = {"role": "sql", "messages": [{"role": "user", "content": "Reply: ok"}]}
        body["max_tokens"] = 8
        try:
            status, reply = call(
                "POST", self.url("openvault") + "/v1/chat/completions", body,
                {"Authorization": f"Bearer {key}"},
            )  # fmt: skip
        except Stop:
            status, reply = 0, {}
        if status == 200 and reply.get("choices"):
            ok("the AI model answered a test message")
            return
        bad(
            f"No AI answer: the saved key did not get a reply (HTTP {status}).",
            f"check the provider account and network, or add another key: {add}",
        )

    def calls_today(self) -> int:
        """Model calls DMS has counted today (dms_core.call_budget writes the file)."""
        store = self.data / "warehouse" / "model_calls.sqlite"
        if not store.is_file():
            return 0
        day = datetime.now(timezone.utc).date().isoformat()  # noqa: UP017 - python 3.10
        with closing(sqlite3.connect(store)) as con:
            row = con.execute(
                "SELECT used FROM model_calls WHERE tenant = ? AND day = ?",
                (self.cfg["tenant_id"], day),
            ).fetchone()
        return int(row[0]) if row else 0


UI_SKIP = ("node_modules", "dist", "test-results")


def tree_digest(root: Path) -> str:
    """One hash over the files of a source folder, build output left out."""
    digest = hashlib.sha256()
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in UI_SKIP)
        for name in sorted(files):
            path = Path(folder) / name
            digest.update(str(path.relative_to(root)).encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()


def backup(inst: Install, target: Path) -> None:
    """Stop, then write everything a restore needs into one private tar file."""
    if target.exists():
        raise Stop(f"{target} already exists. Pick a new file name.")
    inst.stop()
    cortex = Path(inst.cfg["cortex_dir"])
    with tarfile.open(target, "w:gz") as out:
        for part in BACKUP_PARTS:
            if (inst.data / part).exists():
                out.add(inst.data / part, arcname=part)
        for landed in inst.data.glob("landed-*.json"):
            out.add(landed, arcname=landed.name)
        for part in CORTEX_STATE:
            if (cortex / part).is_dir():
                out.add(cortex / part, arcname=f"cortex-state/{part}")
    os.chmod(target, 0o600)
    say(f"Backup written to {target}. It holds passwords, keys and customer data:")
    say("keep it encrypted and off this machine. The vault passphrase is not in it.")
    say("Services are stopped. Run 'start' to bring them back.")


def restore(inst: Install, source: Path) -> None:
    """Unpack a backup into an empty data folder. 'install' then rebuilds the code."""
    if inst.data.exists() and any(inst.data.iterdir()):
        raise Stop(f"{inst.data} is not empty. Restore only into a new folder.")
    inst.data.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tarfile.open(source) as tar:
        if hasattr(tarfile, "data_filter"):
            tar.extractall(inst.data, filter="data")
        else:
            raise Stop("This python3 cannot unpack a backup safely. Use 3.10.12 or newer.")
    os.chmod(inst.data / "pgdata", 0o700)
    cfg = json.loads(inst.config_path.read_text(encoding="utf-8"))
    for key in ("cortex_dir", "openvault_dir"):
        # The code is fetched again at the pinned commit, under the new folder.
        if Path(cfg.get(key, "")).parent.name == "src":
            cfg.pop(key)
    write_private(inst.config_path, json.dumps(cfg, indent=2) + "\n")
    say(f"Restored into {inst.data}. Now run 'install' to fetch the code and start it.")


def pinned_head(path: Path) -> str:
    """The commit a checkout is on, or empty when there is none."""
    if not (path / ".git").is_dir():
        return ""
    done = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=False, timeout=30,
    )  # fmt: skip
    return done.stdout.strip() if done.returncode == 0 else ""


def pinned_head_as(user: str, path: Path) -> str:
    """``pinned_head`` for a checkout another user owns (git refuses it to root)."""
    if not (path / ".git").is_dir():
        return ""
    done = subprocess.run(
        ["runuser", "-u", user, "--", "git", "-C", str(path), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=False, timeout=30,
    )  # fmt: skip
    return done.stdout.strip() if done.returncode == 0 else ""


def find_pg_bin(explicit: str | None) -> str | None:
    candidates = [explicit, os.environ.get("NETIE_PG_BIN")]
    on_path = shutil.which("initdb")
    candidates.append(str(Path(on_path).parent) if on_path else None)
    candidates += sorted(
        glob.glob("/usr/lib/postgresql/*/bin"),
        key=lambda p: int(p.split("/")[4]) if p.split("/")[4].isdigit() else 0,
        reverse=True,
    )
    for folder in candidates:
        if folder and all((Path(folder) / t).is_file() for t in ("initdb", "pg_ctl", "psql")):
            return str(Path(folder).resolve())
    return None


def port_busy(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(1)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def ask_passphrase(prompt: str) -> str:
    if sys.stdin.isatty():
        return getpass.getpass(prompt)
    return sys.stdin.readline().rstrip("\n")


def call(method: str, url: str, body=None, headers=None, raw: bytes | None = None):
    headers = dict(headers or {})
    data = raw
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _HTTP.open(request, timeout=300) as response:
            status, text = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, text = exc.code, exc.read()
    except OSError as exc:
        raise Stop(f"Could not reach {url}: {exc}") from None
    try:
        return status, json.loads(text)
    except ValueError:
        return status, {"detail": text[:200].decode(errors="replace")}


def multipart(fields: dict[str, str], file: Path) -> tuple[bytes, str]:
    boundary = "netie" + uuid.uuid4().hex
    name = file.name.replace('"', "_")
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
        for k, v in fields.items()
    ]
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    )
    parts.append(head.encode() + file.read_bytes() + f"\r\n--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def uninstall(inst: Install, yes: bool) -> None:
    data = inst.data
    if not (data / MARKER).is_file() or data in (Path.home(), Path("/")):
        raise Stop(f"{data} was not made by this installer. Nothing removed.")
    say(f"This stops the services and DELETES {data}: the database, landed data, saved")
    say("provider keys and secrets. It cannot be undone.")
    if not yes and (not sys.stdin.isatty() or input("Type yes to delete: ").strip() != "yes"):
        raise Stop("Nothing removed.")
    inst.stop()
    shutil.rmtree(data)
    say(f"Removed {data}. Your code checkout {REPO} is untouched.")


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="netie.py", description=__doc__.splitlines()[0])
    parser.add_argument("--data", default=str(Path.home() / "netie"), help="data folder")
    sub = parser.add_subparsers(dest="command", required=True)
    install = sub.add_parser("install", help="install, start, check, create the first Space")
    install.add_argument("--company", default="My Company")
    install.add_argument("--crew", action="store_true", help="also run Netie Crew, sign-in on")
    install.add_argument(
        "--calls-per-day", type=int, help=f"model calls allowed per day, {DEFAULT_CALLS_PER_DAY}"
    )
    install.add_argument("--pg-bin", help="folder holding initdb, pg_ctl and psql")
    install.add_argument("--cortex-dir", help="use an existing Cortex checkout")
    install.add_argument("--openvault-dir", help="use an existing OpenVault checkout")
    for name, value in DEFAULT_PORTS.items():
        install.add_argument(f"--{name}-port", type=int, help=f"default {value}")
    land = sub.add_parser("land", help="load a CSV or Excel file into a Space")
    for command in (install, land):
        command.add_argument("--space", default="First Space")
        which = command.add_mutually_exclusive_group()
        which.add_argument("--file", help="CSV or Excel file to load")
        which.add_argument("--sample", action="store_true", help="load a 5-row sample table")
    for name in ("unseal", "start", "stop", "status", "doctor"):
        sub.add_parser(name)
    sub.add_parser(
        "open-spaces", help="after an upgrade: reach Spaces made before Space membership"
    )
    sub.add_parser("uninstall").add_argument("--yes", action="store_true")
    for name in ("backup", "restore"):
        sub.add_parser(name, help=f"{name} from or to one file").add_argument("path")
    return parser.parse_args(argv)


def chosen_file(args: argparse.Namespace, inst: Install) -> Path | None:
    if args.sample:
        path = inst.data / "netie_sample_stock.csv"
        path.write_text(SAMPLE_CSV, encoding="utf-8")
        return path
    if not args.file:
        return None
    path = Path(args.file).expanduser().resolve()
    if not path.is_file():
        raise Stop(f"No such file: {path}")
    return path


def run(args: argparse.Namespace) -> int:
    inst = Install(Path(args.data).expanduser().resolve())
    if args.command == "restore":
        restore(inst, Path(args.path).expanduser().resolve())
        return 0
    if args.command == "install":
        inst.data.mkdir(mode=0o700, parents=True, exist_ok=True)
        if any(inst.data.iterdir()) and not (inst.data / MARKER).is_file():
            raise Stop(f"{inst.data} is not empty. Pick another folder with --data.")
        os.chmod(inst.data, 0o700)
        (inst.data / MARKER).touch()
        for folder in (inst.secrets, inst.logs, inst.run_dir, inst.data / "warehouse",
                       inst.data / "sources", inst.data / "src"):  # fmt: skip
            folder.mkdir(mode=0o700, exist_ok=True)
        ports = inst.cfg.setdefault("ports", dict(DEFAULT_PORTS))
        for name, value in DEFAULT_PORTS.items():
            ports.setdefault(name, value)
        for name in DEFAULT_PORTS:
            ports[name] = getattr(args, f"{name}_port") or ports[name]
        if ports["openvault"] == REFUSED_OV_PORT:
            raise Stop("Cortex refuses port 5000 for key checks. Pick another --openvault-port.")
        inst.cfg.setdefault("tenant_id", str(uuid.uuid4()))
        inst.cfg.setdefault("steward_id", str(uuid.uuid4()))
        inst.cfg.setdefault("company", " ".join(args.company.split()) or "My Company")
        if args.calls_per_day is not None:
            inst.cfg["calls_per_day"] = max(0, args.calls_per_day)
        if args.crew:
            inst.cfg["crew"] = True
        say("1/4 checking requirements")
        inst.check_requirements(args.pg_bin)
        inst.save()
        say("2/4 code and Python")
        inst.fetch_and_build(
            {"cortex": args.cortex_dir, "openvault": args.openvault_dir},
        )
        say("3/4 starting services")
        if not inst.bring_up():
            return 3
        inst.prove_health()
        say("4/4 first Space")
        inst.land(args.space, chosen_file(args, inst))
        say("")
        say(f"Open {inst.url('studio')} in a browser on this machine.")
        if inst.old_admin():
            say(f"Upgraded install. {OPEN_SPACES_HINT}")
        say(f"Sign-in: {ADMIN_EMAIL}, password in {inst.secrets / 'admin_password'}")
        say("After a restart: run 'start', then type the vault passphrase.")
        if inst.cfg.get("crew"):
            say(f"Crew: {inst.url('crew')}. First owner: use the setup code in")
            say(f"  {inst.data / 'crew' / 'signin-setup-code.txt'}")
        say("Questions need a model provider key in OpenVault. See what is missing with:")
        say(f"  python3 {Path(__file__).resolve()} --data {inst.data} doctor")
        return 0
    if not inst.cfg:
        raise Stop(f"Nothing installed in {inst.data}. Run 'install' first.")
    for name in ("studio", "crew"):
        inst.cfg["ports"].setdefault(name, DEFAULT_PORTS[name])
    if args.command == "unseal":
        inst.start_openvault()
        inst.unseal()
    elif args.command == "start":
        if not inst.bring_up():
            return 3
        inst.prove_health()
        say(f"Open {inst.url('studio')} in a browser on this machine.")
    elif args.command == "stop":
        inst.stop()
    elif args.command == "status":
        for name in inst.services():
            say(f"  {name}: {'running' if inst.alive(name) else 'stopped'}")
        if inst.alive("openvault"):
            say(f"  vault: {inst.vault_state()}")
    elif args.command == "backup":
        backup(inst, Path(args.path).expanduser().resolve())
    elif args.command == "doctor":
        return 0 if inst.doctor() else 1
    elif args.command == "open-spaces":
        inst.open_spaces()
    elif args.command == "land":
        inst.land(args.space, chosen_file(args, inst))
    else:
        uninstall(inst, args.yes)
    return 0


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    try:
        return run(parse(argv))
    except Stop as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
