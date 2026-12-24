#!/usr/bin/env python3
"""Team install on one Linux server: systemd services behind nginx with TLS.

    sudo python3 scripts/install/server.py install --host studio.example.com \\
        --cert fullchain.pem --key privkey.pem
    sudo python3 scripts/install/server.py unseal      # a person, after every restart

It does the steps of docs/DEPLOY.md "Host install": the netie user, the pinned
Cortex and OpenVault, three Python environments, Studio as static files, the
database, settings, units that start at boot, and nginx as the only listener off
loopback. Sign-in is on. Without --cert and --key it makes a self-signed
certificate, for a trial only. Running it again is safe.
"""

from __future__ import annotations

import argparse
import shutil
import ssl
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import netie  # noqa: E402 - sibling file, stdlib only
import server_backup  # noqa: E402
import server_people  # noqa: E402

SOURCE = Path(__file__).resolve().parents[2]
PREFIX = Path("/opt/netie")
DMS = PREFIX / "dms"
ETC = Path("/etc/netie")
STATE = Path("/var/lib/netie")
WWW = Path("/var/www/netie-studio")
TLS = Path("/etc/ssl/netie")
USER = "netie"
UNITS = ("netie-openvault", "netie-cortex", "netie-dms", "netie-crew")
CREW_HTTPS = 8443
TOOLS = ("git", "uv", "node", "npm", "psql", "nginx", "openssl", "systemctl", "runuser")


class Server(netie.Install):
    """The installer's vault and key steps, with the server's folders."""

    def __init__(self) -> None:
        super().__init__(STATE)
        self.secrets = ETC
        self.config_path = ETC / "server.json"
        self.cfg = (
            netie.json.loads(self.config_path.read_text(encoding="utf-8"))
            if self.config_path.is_file()
            else {}
        )
        self.cfg["ports"] = {"openvault": 5080, "cortex": 8010, "dms": 8090, "crew": 8020}

    def mint_keys(self, tier: str = "service") -> None:
        """A team shares one OpenVault key: the shared serving tier, 120 model calls
        a minute. The one-person tier allows 20 and refuses a team at once."""
        if self.cfg.get("ov_tier") != tier:
            (self.secrets / "dms_cortex_api_key").unlink(missing_ok=True)
        super().mint_keys(tier)
        if self.cfg.get("ov_tier") != tier:
            self.cfg["ov_tier"] = tier
            netie.write_private(self.config_path, netie.json.dumps(self.cfg, indent=2) + "\n")

    def protect(self, path: Path) -> None:
        own(path, 0o600)

    def alive(self, name: str) -> int | None:
        done = subprocess.run(
            ["systemctl", "is-active", "-q", f"netie-{name}"], check=False, timeout=30
        )
        return 1 if done.returncode == 0 else None

    def hash_password(self, password: str) -> str:
        # As the service user: importing the app as root leaves files it cannot replace.
        return as_netie(".venv/bin/python scripts/ops/hash_sso_password.py", DMS, password).strip()

    def restart_dms(self) -> None:
        run(["systemctl", "restart", "netie-dms"])
        wait_for("http://127.0.0.1:8090/health", "netie-dms")


def run(cmd: list[str], stdin: str | None = None, cwd: Path | None = None) -> str:
    done = subprocess.run(
        cmd, input=stdin, cwd=cwd, text=True, capture_output=True, check=False, timeout=1800
    )
    if done.returncode:
        tail = "\n".join((done.stdout + done.stderr).splitlines()[-10:])
        raise netie.Stop(f"Step failed: {' '.join(cmd[:4])}\n{tail}")
    return done.stdout


def as_netie(script: str, cwd: Path = PREFIX, stdin: str | None = None) -> str:
    as_user = ["runuser", "-u", USER, "--", "env", f"HOME={STATE}"]
    return run([*as_user, "bash", "-c", f"set -e; {script}"], stdin, cwd)


def own(path: Path, mode: int) -> None:
    shutil.chown(path, USER, USER)
    path.chmod(mode)


def folder(path: Path, mode: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    own(path, mode)


def preflight() -> None:
    if netie.os.geteuid() != 0:
        raise netie.Stop("Run it with sudo: it creates a user and system services.")
    missing = [t for t in TOOLS if not shutil.which(t)]
    if not netie.find_pg_bin(None):
        missing.append("postgresql")
    if missing:
        raise netie.Stop(
            "Missing: " + ", ".join(missing) + ". Ubuntu 24.04: apt-get install -y "
            "postgresql nginx openssl git; then Node 22 from nodejs.org, and uv into "
            "/usr/local/bin (docs/DEPLOY.md, Host install step 1)."
        )


def code() -> set[str]:
    """Put the pinned code in place. Returns the pinned checkouts that changed."""
    changed: set[str] = set()
    if subprocess.run(["id", USER], capture_output=True, check=False, timeout=30).returncode:
        run(["useradd", "--system", "--create-home", "--home-dir", str(STATE),
             "--shell", "/usr/sbin/nologin", USER])  # fmt: skip
    for path, mode in (
        (PREFIX, 0o755), (PREFIX / "bin", 0o750), (ETC, 0o700), (STATE, 0o700),
        (STATE / "openvault-home", 0o700), (STATE / "warehouse", 0o700),
        (STATE / "sources", 0o700), (STATE / "results", 0o700), (STATE / "crew", 0o700),
        (Path("/var/log/netie"), 0o750),
    ):  # fmt: skip
        folder(path, mode)
    head = run(["git", "-c", f"safe.directory={SOURCE}", "-C", str(SOURCE), "rev-parse", "HEAD"])
    if netie.pinned_head_as(USER, DMS) != head.strip():
        netie.say("  DMS code")
        if DMS.exists():
            # A running DMS writes into its own tree while it is being removed.
            for unit in server_backup.units("netie-dms"):
                run(["systemctl", "stop", unit])
            shutil.rmtree(DMS)
        run(["git", "-c", "safe.directory=*", "clone", "-q", "--no-hardlinks",
             str(SOURCE), str(DMS)])  # fmt: skip
        run(["chown", "-R", f"{USER}:{USER}", str(DMS)])
    for name, url in netie.REPOS.items():
        path = PREFIX / name
        if netie.pinned_head_as(USER, path) != netie.REPO_REFS[name]:
            netie.say(f"  fetching {name} at {netie.REPO_REFS[name][:8]}")
            changed.add(name)
            folder(path, 0o755)
            as_netie(
                f"git init -q && git fetch -q --depth 1 {url} {netie.REPO_REFS[name]}"
                " && git checkout -q FETCH_HEAD",
                path,
            )
    return changed


def upgrading() -> bool:
    """A working install whose DMS code is about to change."""
    have = netie.pinned_head_as(USER, DMS) if (ETC / "db.env").is_file() else ""
    want = run(["git", "-c", f"safe.directory={SOURCE}", "-C", str(SOURCE), "rev-parse", "HEAD"])
    return bool(have) and have != want.strip()


def environments() -> None:
    netie.say("  Python environments (a few minutes on the first run)")
    as_netie("uv sync --frozen -q --python 3.11", PREFIX / "cortex")
    as_netie("uv sync --frozen -q --python 3.11", PREFIX / "openvault" / "OpenMW")
    packages = " ".join(f"-e packages/{p}" for p in netie.PACKAGES)
    as_netie(
        "test -x .venv/bin/python || uv venv -q --python 3.11 .venv; "
        "uv pip install -q --python .venv/bin/python ../cortex/packages/cortex_contract "
        f"{packages} -e .",
        DMS,
    )


def studio() -> None:
    netie.say("  Studio (static files for nginx)")
    as_netie("npm ci --no-audit --no-fund --silent && npm run build --silent", DMS / "apps" / "ui")
    if WWW.exists():
        shutil.rmtree(WWW)
    shutil.copytree(DMS / "apps" / "ui" / "dist", WWW)
    for path in (WWW, *WWW.rglob("*")):
        path.chmod(0o755 if path.is_dir() else 0o644)


def database(server: Server) -> None:
    netie.say("  database")
    run(["systemctl", "enable", "--now", "postgresql", "-q"])
    env_file = ETC / "db.env"
    if not env_file.is_file():
        netie.write_private(env_file, f"DMS_DB_PASSWORD={netie.secrets.token_hex(24)}\n")
    password = env_file.read_text(encoding="utf-8").strip().split("=", 1)[1]
    own(env_file, 0o600)
    roles = "".join(
        f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{r}') "
        f"THEN CREATE ROLE {r} NOLOGIN; END IF; END $$;\n"
        for r in ("dms_viewer", "dms_steward", "dms_admin")
    )
    sql = (
        f"\\set pw '{password}'\n"
        "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='dms') "
        "THEN CREATE ROLE dms LOGIN; END IF; END $$;\n"
        "ALTER ROLE dms WITH CREATEROLE PASSWORD :'pw';\n"
        + roles
        + "GRANT dms_viewer, dms_steward, dms_admin TO dms;\n"
        "SELECT 'CREATE DATABASE dms OWNER dms' WHERE NOT EXISTS "
        "(SELECT 1 FROM pg_database WHERE datname='dms')\\gexec\n"
    )
    for _ in range(30):
        ready = subprocess.run(["pg_isready", "-q"], check=False, timeout=30).returncode
        if ready == 0:
            break
        time.sleep(1)
    run(["runuser", "-u", "postgres", "--", "psql", "-q", "-v", "ON_ERROR_STOP=1"], sql)


def settings(server: Server, host: str, company: str) -> None:
    cfg = server.cfg
    cfg.setdefault("tenant_id", str(uuid.uuid4()))
    cfg.setdefault("steward_id", str(uuid.uuid4()))
    cfg.setdefault("company", " ".join(company.split()) or "My Company")
    cfg["host"] = host
    netie.write_private(server.config_path, netie.json.dumps(cfg, indent=2) + "\n")
    serving = STATE / "warehouse" / "serving.duckdb"
    password_file = ETC / "admin_password"
    password = netie.secret_file(password_file, lambda: netie.secrets.token_urlsafe(18))
    users = ETC / "sso_users.txt"
    if not users.is_file():
        hashed = server.hash_password(password)
        netie.write_private(
            users,
            f"tenant {cfg['tenant_id']} {cfg['company']}\n"
            f"user {netie.ADMIN_EMAIL} admin {cfg['tenant_id']} {hashed}\n",
        )
    own(users, 0o600)
    lines = {
        "CORTEX_URL": "http://127.0.0.1:8010",
        "OPENVAULT_URL": "http://127.0.0.1:5080",
        "DMS_OV_SERVICE_TOKEN_FILE": ETC / "dms_ov_service_token",
        "DMS_ASK_MODE": "live",
        "DMS_DEMO_FALLBACK": "0",
        "DMS_ONTO_PG": "1",
        "DMS_HARNESS_SEC": "1",
        "DMS_CONNECT_AUTH": "1",
        "DMS_SSO": "1",
        "DMS_SSO_BOOTSTRAP_FILE": users,
        "DMS_TENANT_ID": cfg["tenant_id"],
        "DMS_ACTOR_USER_ID": cfg["steward_id"],
        "DMS_WAREHOUSE_DB": STATE / "warehouse" / "dms.duckdb",
        "CORTEX_WAREHOUSE_DB": serving,
        "DMS_ASK_ENGINE_LAKE": "1",
        "DMS_RESULT_STORE": STATE / "results",
        "DMS_SQLITE_SOURCE_ROOT": STATE / "sources",
        "CORS_ORIGINS": f"https://{host}",
    }
    dms_env = ETC / "dms.env"
    if not dms_env.is_file():
        netie.write_private(dms_env, "".join(f"{k}={v}\n" for k, v in lines.items()))
    netie.write_private(ETC / "cortex.env", f"DMS_WAREHOUSE_DB={serving}\n")
    policy = ETC / "route_policy.json"
    if not policy.is_file():
        shutil.copy(PREFIX / "openvault" / "config" / "route_policy.claude.json", policy)
    for path in (ETC, dms_env, ETC / "cortex.env", policy):
        own(path, 0o700 if path.is_dir() else 0o600)
    if not serving.is_file():
        make = "import duckdb,sys; duckdb.connect(sys.argv[1]).close()"
        as_netie(f".venv/bin/python -c '{make}' {serving}", DMS)


#: Model calls a person may make in a day: about 50 questions.
CALLS_PER_PERSON = 150
DEFAULT_PEOPLE = 12
#: How long an ask waits in line when OpenVault is busy.
BUSY_WAIT_S = 90
#: A real model can take longer than the app's 3 s first try, and three calls under a
#: team's load longer than its 24.55 s whole ask.
WAITS = {
    "DMS_PLAIN_FIRST_CALL_S": "30",
    "DMS_SERVING_DEADLINE_S": "120",
    # As many as the API takes in hand, so none is told the data queue is full.
    "DMS_LAKE_SERVING_LEASE_QUEUE_MAX": "60",
}


def set_limits(env: Path, people: int | None) -> None:
    """The daily model-call limit and the busy wait in dms.env. A limit already there
    is changed only when ``people`` is given. The money cap is not touched."""
    lines = env.read_text(encoding="utf-8").splitlines()
    have = dict(line.split("=", 1) for line in lines if "=" in line)
    want = {}
    if people is not None or "DMS_BUDGET_CALLS_PER_DAY" not in have:
        calls = str((people or DEFAULT_PEOPLE) * CALLS_PER_PERSON)
        if have.get("DMS_BUDGET_CALLS_PER_DAY", calls) != calls:
            old = have["DMS_BUDGET_CALLS_PER_DAY"]
            netie.say(f"  daily model-call limit: {old} -> {calls} (--people {people})")
        want["DMS_BUDGET_CALLS_PER_DAY"] = calls
    fresh = {"DMS_BUSY_WAIT_S": str(BUSY_WAIT_S), **WAITS}
    want |= {key: value for key, value in fresh.items() if key not in have}
    lines = [line for line in lines if line.split("=", 1)[0] not in want]
    lines += [f"{key}={value}" for key, value in want.items()]
    netie.write_private(env, "".join(f"{line}\n" for line in lines))


def people_count(text: str) -> int:
    if not text.isdigit() or not 1 <= int(text) <= 500:
        raise argparse.ArgumentTypeError("--people takes a number from 1 to 500")
    return int(text)


def certificate(host: str, cert: str | None, key: str | None) -> None:
    folder_mode = 0o750
    TLS.mkdir(parents=True, exist_ok=True)
    TLS.chmod(folder_mode)
    if cert and key:
        shutil.copy(cert, TLS / "tls.crt")
        shutil.copy(key, TLS / "tls.key")
    elif not (TLS / "tls.crt").is_file():
        netie.say("  WARNING: self-signed certificate. For a customer pass --cert and --key.")
        alt = f"IP:{host}" if host.replace(".", "").isdigit() else f"DNS:{host}"
        run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "90",
             "-keyout", str(TLS / "tls.key"), "-out", str(TLS / "tls.crt"),
             "-subj", f"/CN={host}", "-addext", f"subjectAltName={alt}"])  # fmt: skip
    (TLS / "tls.key").chmod(0o600)


def nginx(host: str) -> None:
    conf = (DMS / "deploy/nginx/netie-studio.conf").read_text(encoding="utf-8")
    Path("/etc/nginx/sites-available/netie-studio").write_text(
        conf.replace("@STUDIO_HOST@", host), encoding="utf-8"
    )
    link = Path("/etc/nginx/sites-enabled/netie-studio")
    link.unlink(missing_ok=True)
    link.symlink_to("/etc/nginx/sites-available/netie-studio")
    Path("/etc/nginx/sites-enabled/default").unlink(missing_ok=True)
    run(["nginx", "-t"])
    run(["systemctl", "enable", "-q", "nginx"])
    run(["systemctl", "restart", "nginx"])


def wait_for(url: str, unit: str) -> None:
    for _ in range(240):
        try:
            netie._HTTP.open(url, timeout=5).read()
            return
        except urllib.error.HTTPError as exc:
            if exc.code == 401:  # up, and asking who is there (Crew, sign-in on)
                return
            time.sleep(0.5)
        except OSError:
            time.sleep(0.5)
    log = run(["journalctl", "-u", unit, "-n", "15", "--no-pager"])
    raise netie.Stop(f"{unit} did not start:\n{log}")


def start_all(server: Server, changed: set[str]) -> bool:
    """Start the units. False when a person still has to unseal the vault."""
    run(["systemctl", "enable", "-q", *UNITS])
    # A new OpenVault commit needs a restart, which seals the vault again.
    run(["systemctl", "restart" if "openvault" in changed else "start", "netie-openvault"])
    wait_for("http://127.0.0.1:5080/api/healthz", "netie-openvault")
    if server.vault_state() != "open":
        if not sys.stdin.isatty():
            netie.say("The vault is locked. Run this, then the install again:")
            netie.say(f"  sudo python3 {Path(__file__).resolve()} unseal")
            return False
        server.unseal()
    server.mint_keys()
    for path in ETC.iterdir():
        if path.name not in ("admin_password", "server.json"):
            own(path, 0o600)
    run(["systemctl", "restart", "netie-cortex"])
    wait_for("http://127.0.0.1:8010/health", "netie-cortex")
    run(["systemctl", "restart", "netie-dms"])
    wait_for("http://127.0.0.1:8090/health", "netie-dms")
    return True


def start_crew() -> None:
    run(["systemctl", "restart", "netie-crew"])
    wait_for("http://127.0.0.1:8020/health", "netie-crew")


def tenant(server: Server) -> None:
    name = server.cfg["company"].replace("'", "")
    as_netie(
        'set -a; . /etc/netie/db.env; set +a; export DATABASE_URL="postgresql://dms:'
        '${DMS_DB_PASSWORD}@127.0.0.1:5432/dms" DMS_TENANT_PROVISION=1; '
        "export PYTHONPATH=$PWD/apps/api:$PWD/packages/core:$PWD/packages/cortex_client:"
        "$PWD/packages/executor:$PWD/packages/ledger; "
        f".venv/bin/python scripts/ops/provision_tenant.py "
        f"--tenant-id {server.cfg['tenant_id']} --name '{name}'",
        DMS,
    )
    run(["runuser", "-u", "postgres", "--", "psql", "-qc", "ALTER ROLE dms NOCREATEROLE;"])


def prove(host: str) -> None:
    """Through nginx and TLS: health answers, and nothing else without sign-in."""
    context = ssl.create_default_context(cafile=str(TLS / "tls.crt"))
    context.check_hostname = False  # asked over loopback
    context.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context)
    )
    checks = {
        (443, "/health"): 200,
        (443, "/api/v1/spaces"): 401,
        (443, "/"): 200,
        (CREW_HTTPS, "/api/spaces"): 401,
    }
    for (port, path), want in checks.items():
        url = f"https://127.0.0.1:{port}{path}"
        request = urllib.request.Request(url, headers={"Host": f"{host}:{port}"})
        try:
            status = opener.open(request, timeout=30).status
        except urllib.error.HTTPError as exc:
            status = exc.code
        netie.say(f"  {'OK  ' if status == want else 'FAIL'} https :{port}{path} -> {status}")
        if status != want:
            unit = "netie-crew" if port == CREW_HTTPS else "netie-dms"
            raise netie.Stop(f"{path} should answer {want}. See journalctl -u {unit}.")


def install(args: argparse.Namespace) -> int:
    preflight()
    if upgrading():
        netie.say("Upgrade: backing up first, so there is a way back.")
        server_backup.backup(Path(args.backup_dir))
    netie.say("1/4 code and Python")
    changed = code()
    environments()
    studio()
    server = Server()
    netie.say("2/4 database and settings")
    database(server)
    host = args.host or server.cfg.get("host")
    if not host:
        raise netie.Stop("Give the name people will type: --host studio.example.com")
    settings(server, host, args.company)
    set_limits(ETC / "dms.env", args.people)
    own(ETC / "dms.env", 0o600)
    certificate(host, args.cert, args.key)
    netie.say("3/4 services")
    run(["bash", str(DMS / "deploy/systemd/render.sh"), str(PREFIX), USER])
    nginx(host)
    if args.restore:
        netie.say("Roll back: putting the backup in place before this release starts.")
        server_backup.restore(Path(args.restore).resolve())
    if not start_all(server, changed):
        return 3
    tenant(server)
    # Before anything else can fail: an older install now shows an empty Space list.
    if server.old_admin():
        server_people.offer_open_spaces(server, args.open_spaces, sys.stdin.isatty())
    start_crew()
    netie.say("4/4 check")
    prove(host)
    server_backup.schedule(Path(args.backup_dir), args.keep)
    netie.say(f"  daily backup 02:30 into {args.backup_dir}, newest {args.keep} kept")
    netie.say("")
    netie.say(
        f"Open https://{host}. Sign-in: {netie.ADMIN_EMAIL}, password in {ETC}/admin_password"
    )
    netie.say(f"Crew: https://{host}:{CREW_HTTPS}. First owner: the setup code is in")
    netie.say(f"  {STATE / 'crew' / 'signin-setup-code.txt'}")
    netie.say("After every restart a person runs: server.py unseal")
    if server.old_admin():
        netie.say("People still see no Spaces made before this: run server.py open-spaces")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="server.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("install", help="install or repair")
    add.add_argument("--host", help="the DNS name (or IPv4 address) people type")
    add.add_argument("--company", default="My Company")
    add.add_argument("--cert", help="certificate chain, PEM")
    add.add_argument("--key", help="private key, PEM")
    add.add_argument("--backup-dir", default="/var/backups/netie")
    add.add_argument("--keep", type=int, default=server_backup.KEEP, help="backups kept")
    add.add_argument(
        "--open-spaces", action="store_true", help="after an upgrade: yes to open-spaces"
    )
    add.add_argument(
        "--restore", metavar="FILE", help="roll back: restore this backup before starting"
    )
    add.add_argument(
        "--people",
        type=people_count,
        help=f"how many will use it (1 to 500), sets the daily limit; new: {DEFAULT_PEOPLE}",
    )
    server_people.add_commands(sub)
    sub.add_parser("unseal", help="type the vault passphrase")
    make = sub.add_parser("backup", help="write one backup file, then drop old ones")
    make.add_argument("--dir", default="/var/backups/netie")
    make.add_argument("--keep", type=int, default=server_backup.KEEP)
    make.add_argument("--check", action="store_true", help="restore it into a scratch database")
    sub.add_parser("restore-check", help="prove a backup file restores").add_argument("file")
    back = sub.add_parser("restore", help="put a backup over this install")
    back.add_argument("file")
    back.add_argument("--yes", action="store_true", help="really replace the data")
    args = parser.parse_args(argv)
    netie.os.umask(0o027)
    try:
        if args.command == "install":
            return install(args)
        preflight()
        if args.command in server_people.COMMANDS:
            return server_people.run(Server(), args)
        if args.command == "unseal":
            Server().unseal()
        elif args.command == "backup":
            made = server_backup.backup(Path(args.dir))
            # Old backups go only after the new one has restored.
            if args.check:
                try:
                    server_backup.check(made)
                except BaseException:
                    netie.say(f"  kept as {server_backup.set_aside(made).name}; none removed")
                    raise
                for path in server_backup.prune(made.parent, args.keep):
                    netie.say(f"  removed old backup {path.name}")
        elif args.command == "restore-check":
            server_backup.check(Path(args.file).resolve())
        elif not args.yes:
            raise netie.Stop("This replaces the data on this server. Add --yes to do it.")
        else:
            server_backup.restore(Path(args.file).resolve())
        return 0
    except netie.Stop as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
