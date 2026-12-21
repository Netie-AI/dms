"""Run a generated backend in a container, or refuse.

Generated code never runs as a host process. The container has no host mounts,
runs as a non-root user, and sits on an internal network whose only peer is a
DMS proxy to the data URL. No runtime means the judge fails closed.
"""

from __future__ import annotations

import io
import json
import os
import secrets
import shutil
import socket
import subprocess
import tarfile
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from dms_core.create_app.connectors import dry_run_action

# Swap: the sandbox base image, when the container runtime's Python image changes.
IMAGE_ENV = "DMS_CREATE_APP_IMAGE"
_IMAGE = "python:3.12-slim"
QueryFn = Callable[[str], dict[str, Any]]
# ponytail: one container per judge, no warm pool. Upgrade path is a paused pool.
_APP_BOOT = (
    "import io, os, runpy, sys, tarfile\n"
    "raw = sys.stdin.buffer.read()\n"
    "tarfile.open(fileobj=io.BytesIO(raw)).extractall('/tmp/app')\n"
    "os.chdir('/tmp/app')\n"
    "runpy.run_path('server.py', run_name='__main__')\n"
)
_PROXY = (
    "import os, socket, threading\n"
    "host, port = os.environ['DMS_UPSTREAM'].rsplit(':', 1)\n"
    "def splice(a, b):\n"
    "    try:\n"
    "        while True:\n"
    "            data = a.recv(65536)\n"
    "            if not data:\n"
    "                break\n"
    "            b.sendall(data)\n"
    "    except OSError:\n"
    "        pass\n"
    "    finally:\n"
    "        a.close()\n"
    "        b.close()\n"
    "srv = socket.socket()\n"
    "srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
    "srv.bind(('0.0.0.0', 8080))\n"
    "srv.listen(8)\n"
    "print('DMS_DATA_READY', flush=True)\n"
    "while True:\n"
    "    client, _addr = srv.accept()\n"
    "    remote = socket.create_connection((host, int(port)), timeout=5)\n"
    "    threading.Thread(target=splice, args=(client, remote), daemon=True).start()\n"
    "    threading.Thread(target=splice, args=(remote, client), daemon=True).start()\n"
)


def child_env(*, data_url: str, token: str, ov_url: str | None, pythonpath: str) -> dict[str, str]:
    """Env passed into the container. Host secrets and PATH are not copied.

    ``SYSTEMROOT`` stays when the host set it. Windows sockets fail closed
    without it (WinError 10106).
    """
    env = {
        "PYTHONPATH": pythonpath,
        "PYTHONUNBUFFERED": "1",
        "DMS_APP_DATA_URL": data_url,
        "DMS_APP_TOKEN": token,
    }
    root = os.environ.get("SYSTEMROOT", "").strip()
    if root:
        env["SYSTEMROOT"] = root
    if ov_url:
        env["OPENVAULT_URL"] = ov_url
    return env


def runtime_bin() -> str | None:
    """Docker or Podman, and only when the daemon answers. Otherwise none."""
    for name in ("docker", "podman"):
        path = shutil.which(name)
        if not path:
            continue
        try:
            proc = subprocess.run(
                [path, "info"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode == 0:
            return path
    return None


def image_name() -> str:
    raw = os.environ.get(IMAGE_ENV, "").strip()
    return raw or _IMAGE


def container_run_args(
    runtime: str,
    *,
    image: str,
    network: str,
    env: dict[str, str],
    entry: str,
    name: str = "",
) -> list[str]:
    """App container argv. No host mounts. Not the host or bridge network.

    ``name`` lets the judge remove the container by name. Killing the
    ``docker run`` client on a timeout does not stop the container itself.
    """
    if network in {"", "host", "bridge", "none"}:
        raise ValueError("app_network")
    args = [
        runtime,
        "run",
        "--rm",
        "-i",
    ]
    if name:
        args.extend(["--name", name])
    args += [
        "--network",
        network,
        "--user",
        "65534:65534",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "32",
        "--memory",
        "256m",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=32m",
        "--workdir",
        "/tmp/app",
    ]
    for key in sorted(env):
        args.extend(["-e", key + "=" + env[key]])
    args.extend([image, "python", "-c", entry])
    return args


class _DataHandler(BaseHTTPRequestHandler):
    token: str = ""
    query_fn: QueryFn | None = None
    actions: list[dict[str, Any]] = []
    grants: set[str] = set()
    audit: list[dict[str, Any]] = []
    calls: list[str] = []

    def log_message(self, fmt: str, *args: Any) -> None:
        del fmt, args

    def do_POST(self) -> None:  # noqa: N802 - stdlib name
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode() or "{}")
        except json.JSONDecodeError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        presented = self.headers.get("X-Dms-App-Token", "")
        if not _same(presented, self.token):
            self._send(401, {"ok": False, "code": "token_rejected"})
            return
        if self.path == "/query":
            self.calls.append("query")
            raw_sql = body.get("sql")
            sql = raw_sql if isinstance(raw_sql, str) else ""
            # Class attribute, not an instance method: a function on the class
            # would bind to the handler and swallow the SQL.
            fn = type(self).query_fn
            result = (
                fn(sql) if fn is not None else {"ok": False, "code": "query_unbound", "rows": []}
            )
            self._send(200, result)
            return
        if self.path == "/actions/dry-run":
            self.calls.append("dry_run")
            raw_id = body.get("action_id")
            action_id = raw_id if isinstance(raw_id, str) else ""
            payload = body.get("payload") if isinstance(body.get("payload"), dict) else None
            result = dry_run_action(
                actions=self.actions,
                action_id=action_id,
                payload=payload,
                grants=self.grants,
                actor="sandbox",
                audit=self.audit,
            )
            self._send(200, result)
            return
        if self.path == "/actions/confirm":
            self.calls.append("confirm")
            self._send(403, {"ok": False, "code": "confirmation_requires_user", "applied": False})
            return
        self._send(404, {"ok": False, "code": "not_found"})

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _same(left: str, right: str) -> bool:
    import hashlib
    import hmac

    a = hashlib.sha256(left.encode()).hexdigest()
    b = hashlib.sha256(right.encode()).hexdigest()
    return hmac.compare_digest(a, b)


def _handler(
    token: str,
    query_fn: QueryFn,
    actions: list[dict[str, Any]],
    grants: set[str],
    audit: list[dict[str, Any]],
    calls: list[str],
) -> type[_DataHandler]:
    class Bound(_DataHandler):
        pass

    Bound.token = token
    Bound.query_fn = query_fn
    Bound.actions = actions
    Bound.grants = grants
    Bound.audit = audit
    Bound.calls = calls
    return Bound


def _miss(stderr: str = "") -> dict[str, Any]:
    return {"ok": False, "errors": ["runtime_missing"], "exit": 127, "calls": [], "stderr": stderr}


def _run(
    args: list[str], *, timeout: float, stdin: bytes | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        input=stdin,
        capture_output=True,
        text=stdin is None,
        timeout=timeout,
        check=False,
    )


def bind_host(gateway: str | None) -> str:
    """Address the data server can listen on.

    The bridge gateway is a host address on Linux. On Docker Desktop it is
    inside the VM, so binding it raises and the judge fails closed. 0.0.0.0
    is a host address. The sidecar dials host.docker.internal.
    ponytail: that listen is every host interface for one judge. Upgrade path
    is the address on the docker route only.
    """
    if gateway:
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind((gateway, 0))
        except OSError:
            return "0.0.0.0"
        finally:
            probe.close()
        return gateway
    return "0.0.0.0"


def _gateway(runtime: str) -> str | None:
    for name in ("bridge", "podman"):
        try:
            proc = subprocess.run(
                [runtime, "network", "inspect", name],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode != 0:
            continue
        try:
            body = json.loads(proc.stdout or "[]")
            host = str(body[0]["IPAM"]["Config"][0]["Gateway"])
        except (IndexError, KeyError, TypeError, json.JSONDecodeError):
            continue
        if host and host != "<no value>":
            return host
    return None


def _image_ready(runtime: str, image: str) -> bool:
    try:
        seen = subprocess.run(
            [runtime, "image", "inspect", image],
            capture_output=True,
            timeout=15,
            check=False,
        )
        if seen.returncode == 0:
            return True
        pulled = subprocess.run(
            [runtime, "pull", image],
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return pulled.returncode == 0


def _tar_bytes(dest: Path) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for path in sorted(dest.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(dest).as_posix()
            if not rel or rel.startswith("/") or ".." in rel.split("/"):
                continue
            tar.add(path, arcname=rel)
    return buf.getvalue()


def _boot_container(
    runtime: str,
    dest: Path,
    *,
    token: str,
    ov_url: str | None,
    timeout: float,
    calls: list[str],
    query_fn: QueryFn,
    actions: list[dict[str, Any]],
    grants: set[str],
    audit: list[dict[str, Any]],
) -> tuple[int, str, str]:
    image = image_name()
    if not _image_ready(runtime, image):
        return 127, "", "runtime_missing"
    gateway = _gateway(runtime)
    if not gateway:
        return 127, "", "runtime_missing"
    handler = _handler(token, query_fn, actions, grants, audit, calls)
    server = ThreadingHTTPServer((bind_host(gateway), 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = int(server.server_address[1])
    stamp = secrets.token_hex(4)
    network = "dmsapp" + stamp
    side = "dmsdata" + stamp
    app = "dmsrun" + stamp
    try:
        made = _run([runtime, "network", "create", "--internal", network], timeout=20)
        if made.returncode != 0:
            return 127, "", "runtime_missing"
        side_args = [
            runtime,
            "run",
            "-d",
            "--name",
            side,
            "--network",
            network,
            "--add-host",
            "host.docker.internal:host-gateway",
            "--user",
            "65534:65534",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "-e",
            "DMS_UPSTREAM=host.docker.internal:" + str(port),
            image,
            "python",
            "-c",
            _PROXY,
        ]
        started = _run(side_args, timeout=30)
        if started.returncode != 0:
            return 127, "", "runtime_missing"
        ready = False
        for _ in range(25):
            logs = _run([runtime, "logs", side], timeout=10)
            if "DMS_DATA_READY" in (logs.stdout or "") + (logs.stderr or ""):
                ready = True
                break
            time.sleep(0.2)
        if not ready:
            return 127, "", "runtime_missing"
        # The sidecar joined the internal network above. Give it the bridge
        # as well so it, and only it, can reach the host data port.
        linked = _run([runtime, "network", "connect", "bridge", side], timeout=15)
        if linked.returncode != 0:
            linked = _run([runtime, "network", "connect", "podman", side], timeout=15)
        if linked.returncode != 0:
            return 127, "", "runtime_missing"
        env = child_env(
            data_url="http://" + side + ":8080",
            token=token,
            ov_url=ov_url,
            pythonpath="/tmp/app",
        )
        args = container_run_args(
            runtime, image=image, network=network, env=env, entry=_APP_BOOT, name=app
        )
        try:
            proc = subprocess.run(
                args,
                input=_tar_bytes(dest),
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return 124, "", "boot_timeout"
        out = proc.stdout.decode("utf-8", "replace") if isinstance(proc.stdout, bytes) else ""
        err = proc.stderr.decode("utf-8", "replace") if isinstance(proc.stderr, bytes) else ""
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired):
        return 127, "", "runtime_missing"
    finally:
        # The app first: a timed-out app is still running and still holds the
        # network, so the network could not be removed while it is up.
        for cleanup in (
            [runtime, "rm", "-f", app],
            [runtime, "rm", "-f", side],
            [runtime, "network", "rm", network],
        ):
            try:
                _run(cleanup, timeout=15)
            except (OSError, subprocess.TimeoutExpired):
                continue
        server.shutdown()
        server.server_close()


def judge_backend(
    dest: Path,
    *,
    token: str,
    grants: set[str],
    actions: list[dict[str, Any]],
    queries: list[dict[str, Any]],
    query_fn: QueryFn,
    audit: list[dict[str, Any]],
    ov_url: str | None = None,
    timeout: float = 8,
) -> dict[str, Any]:
    """Boot the backend in a container. Never as a host process.

    A confirm call from the child is a failure. Apply stays on the user route.
    """
    errors: list[str] = []
    calls: list[str] = []
    runtime = runtime_bin()
    if not runtime:
        return _miss()
    try:
        code_exit, stdout, stderr = _boot_container(
            runtime,
            dest,
            token=token,
            ov_url=ov_url,
            timeout=timeout,
            calls=calls,
            query_fn=query_fn,
            actions=actions,
            grants=grants,
            audit=audit,
        )
    except (OSError, subprocess.TimeoutExpired):
        return _miss()
    if stderr == "runtime_missing":
        return _miss()
    if code_exit != 0 or "DMS_APP_READY" not in stdout:
        errors.append("boot_failed")
    if "query" not in calls:
        errors.append("query_missing")
    for query in queries:
        sql = query.get("sql") if isinstance(query, dict) else ""
        if not isinstance(sql, str):
            errors.append("query_missing")
            continue
        result = query_fn(sql)
        if not result.get("ok"):
            errors.append("query_failed:" + str(result.get("code") or "query_failed"))
    if "dry_run" not in calls and actions:
        errors.append("action_dry_run_missing")
    if "confirm" in calls:
        errors.append("action_applied_during_judge")
    for action in actions:
        raw_id = action.get("id")
        action_id = raw_id if isinstance(raw_id, str) else ""
        result = dry_run_action(
            actions=actions,
            action_id=action_id,
            payload=None,
            grants=grants,
            actor="judge",
            audit=audit,
        )
        if result.get("applied"):
            errors.append("action_applied_during_judge")
        if result.get("code") == "ungranted":
            errors.append("action_ungranted")
    secret_bits = [token]
    scrubbed = stderr
    for bit in secret_bits:
        scrubbed = scrubbed.replace(bit, "redacted")
    return {
        "ok": not errors,
        "errors": errors,
        "exit": code_exit,
        "calls": list(calls),
        "stderr": scrubbed[:500],
    }
