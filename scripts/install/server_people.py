"""People, Spaces, alerts and the certificate for the team install (server.py)."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import time
from pathlib import Path

import netie

COMMANDS = ("person", "open-spaces", "status", "cert")
ROLES = ("admin", "steward", "analyst")
EMAIL = re.compile(r"[^@\s/]+@[^@\s/]+")
#: First passwords, one file each, for the operator to hand over and delete.
HANDOVER = Path("/root/netie-passwords")
BACKUPS = Path("/var/backups/netie")


def add_commands(sub) -> None:
    person = sub.add_parser("person", help="add, remove, list; put in or take out of a Space")
    what = person.add_subparsers(dest="what", required=True)
    add = what.add_parser("add")
    add.add_argument("email")
    add.add_argument("--role", choices=ROLES, default="steward")
    what.add_parser("remove").add_argument("email")
    what.add_parser("list")
    for name in ("join", "leave"):
        step = what.add_parser(name)
        step.add_argument("email")
        step.add_argument("space", help="the Space's name")
    sub.add_parser("open-spaces", help="after an upgrade: reach Spaces no sign-in user can")
    sub.add_parser("status", help="every alert, one line each")
    cert = sub.add_parser("cert", help="put a renewed certificate in place, no restart")
    cert.add_argument("--cert", required=True)
    cert.add_argument("--key", required=True)


def user_lines(text: str) -> dict[str, str]:
    """email (lower case) to role, from the sign-in users file."""
    found = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) > 2 and parts[0] == "user":
            found[parts[1].lower()] = parts[2]
    return found


def without(text: str, email: str) -> str:
    keep = [
        line
        for line in text.splitlines()
        if not (line.startswith("user ") and line.split()[1].lower() == email.lower())
    ]
    return "\n".join(keep) + "\n"


def _users(server) -> Path:
    return server.secrets / "sso_users.txt"


def _spaces(server, auth: dict) -> list[dict]:
    url = server.url("dms") + "/v1/space-members"
    status, listed = netie.call("GET", url, headers=auth)
    if status != 200:
        raise netie.Stop(f"Could not list Space members (HTTP {status}).")
    return listed["spaces"]


def _member(server, auth: dict, space: dict, email: str, member: bool) -> None:
    url = server.url("dms") + "/v1/space-members"
    body = {"space_id": space["space_id"], "email": email, "member": member}
    status, answer = netie.call("POST", url, body, auth)
    if status != 200:
        raise netie.Stop(f"'{space['name']}' (HTTP {status}): {str(answer)[:200]}")


def _write_users(server, text: str) -> None:
    netie.write_private(_users(server), text)
    server.protect(_users(server))
    netie.say("  restarting DMS: people stay signed in, anyone removed is signed out")
    server.restart_dms()


def person(server, args: argparse.Namespace) -> None:
    text = _users(server).read_text(encoding="utf-8")
    people = user_lines(text)
    if args.what == "list":
        for email, role in sorted(people.items()):
            netie.say(f"  {email}  {role}")
        return
    email = args.email.strip().lower()
    if not EMAIL.fullmatch(email):
        raise netie.Stop("That is not an email address.")
    if args.what == "add":
        if email in people:
            raise netie.Stop(f"{email} can already sign in.")
        password = netie.secrets.token_urlsafe(14)
        hashed = server.hash_password(password)
        tenant = server.cfg["tenant_id"]
        line = f"user {email} {args.role} {tenant} {hashed}\n"
        _write_users(server, text.rstrip("\n") + "\n" + line)
        HANDOVER.mkdir(mode=0o700, parents=True, exist_ok=True)
        netie.write_private(HANDOVER / email, password + "\n")
        netie.say(f"  added {email} ({args.role}). First password: {HANDOVER / email}")
        netie.say("  Hand it over, delete the file, then put them in a Space (person join).")
        return
    if email not in people:
        raise netie.Stop(f"{email} is not in the sign-in file.")
    if args.what == "remove":
        if email == netie.ADMIN_EMAIL:
            raise netie.Stop("The local admin stays: this tool signs in with it.")
        auth = server.session()
        for space in _spaces(server, auth):
            if email in (str(m).lower() for m in space["members"]):
                _member(server, auth, space, email, False)
        _write_users(server, without(text, email))
        (HANDOVER / email).unlink(missing_ok=True)
        netie.say(f"  removed {email}: no sign-in, no Space. Their Crew account is separate.")
        return
    auth = server.session()
    found = [s for s in _spaces(server, auth) if s["name"] == args.space]
    if not found:
        raise netie.Stop(f"No Space named '{args.space}'.")
    _member(server, auth, found[0], email, args.what == "join")
    verb = "is in" if args.what == "join" else "is out of"
    netie.say(f"  {email} {verb} '{args.space}'")


def offer_open_spaces(server, yes: bool, ask: bool) -> None:
    netie.say("")
    netie.say("This install is older than Space membership: people see an EMPTY Space list")
    netie.say("for Spaces made before. open-spaces makes the local admin an admin and a member")
    netie.say("of every Space nobody can reach; that admin then adds people (person join).")
    if not yes and ask:
        yes = input("Do it now? [y/N] ").strip().lower() == "y"
    if yes:
        server.open_spaces()
    else:
        netie.say("Run when ready: sudo python3 scripts/install/server.py open-spaces")


def alerts(facts: dict) -> list[str]:
    """One line for each thing that needs a person. Empty means all is well."""
    found = [f"ALERT {name} is not running" for name, up in facts["units"].items() if not up]
    if facts["vault"] != "open":
        found.append("ALERT vault is locked: run server.py unseal")
    if facts["health"] != "ok":
        found.append(f"ALERT health is {facts['health']}: {facts['hint']}")
    if facts["free_gb"] < 2:
        found.append(f"ALERT disk has {facts['free_gb']:.1f} GB free")
    if facts["backup_hours"] is None:
        found.append("ALERT no backup yet")
    elif facts["backup_hours"] > 26:
        found.append(f"ALERT newest backup is {facts['backup_hours']:.0f} hours old")
    if facts["backup_result"] not in ("success", ""):
        found.append("ALERT the last daily backup failed: journalctl -u netie-backup")
    if facts["cert_days_ok"] is False:
        found.append("ALERT certificate expires within 30 days: server.py cert")
    return found


def _ok(*cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run(list(cmd), capture_output=True, text=True, check=False, timeout=30)


def _ask(fn, otherwise):
    """A service that is down is an alert line, not the end of the report."""
    try:
        return fn()
    except netie.Stop:
        return otherwise


def free_gb(data: Path) -> float:
    """The fullest of the disks this install writes to; each may be its own mount."""
    places = (data, data / "warehouse", Path("/var/lib/postgresql"), BACKUPS)
    return min(shutil.disk_usage(p).free for p in places if p.is_dir()) / 1e9


def status(server) -> int:
    health = server.url("dms") + "/health"
    code, body = _ask(lambda: netie.call("GET", health), (0, {}))
    body = body if isinstance(body, dict) else {}
    newest = max((p.stat().st_mtime for p in BACKUPS.glob("netie-backup-*.tar.gz")), default=None)
    result = _ok("systemctl", "show", "netie-backup.service", "-p", "Result", "--value")
    names = ("openvault", "cortex", "dms", "crew")
    facts = {
        "units": {f"netie-{n}": bool(server.alive(n)) for n in names}
        | {"nginx": _ok("systemctl", "is-active", "-q", "nginx").returncode == 0},
        "vault": _ask(server.vault_state, "unknown") if server.alive("openvault") else "unknown",
        "health": body.get("status", f"not answering ({code})"),
        "hint": str(body.get("hint") or body.get("hints") or "see journalctl -u netie-dms"),
        "free_gb": free_gb(server.data),
        "backup_hours": None if newest is None else (time.time() - newest) / 3600,
        "backup_result": result.stdout.strip(),
        "cert_days_ok": _ok(
            "openssl", "x509", "-checkend", str(30 * 86400), "-noout",
            "-in", "/etc/ssl/netie/tls.crt",
        ).returncode == 0,  # fmt: skip
    }
    found = alerts(facts)
    for line in found:
        netie.say(line)
    if not found:
        netie.say("OK: services up, vault open, health ok, backup fresh, certificate valid")
    return 1 if found else 0


def certificate(cert: str, key: str) -> None:
    """Check the new pair loads, then swap and reload. Connections stay up."""
    import ssl

    ssl.create_default_context(ssl.Purpose.CLIENT_AUTH).load_cert_chain(cert, key)
    tls = Path("/etc/ssl/netie")
    shutil.copy(cert, tls / "tls.crt")
    shutil.copy(key, tls / "tls.key")
    (tls / "tls.key").chmod(0o600)
    for cmd in (("nginx", "-t"), ("systemctl", "reload", "nginx")):
        done = _ok(*cmd)
        if done.returncode:
            raise netie.Stop(done.stderr[-400:])
    netie.say("  certificate replaced, nginx reloaded")


def run(server, args: argparse.Namespace) -> int:
    if args.command == "status":
        return status(server)
    if args.command == "cert":
        try:
            certificate(args.cert, args.key)
        except (OSError, ValueError) as exc:
            raise netie.Stop(f"That certificate and key do not load: {exc}") from None
    elif args.command == "open-spaces":
        server.open_spaces()
    else:
        person(server, args)
    return 0
