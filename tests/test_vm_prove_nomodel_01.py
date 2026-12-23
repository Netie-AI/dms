"""VM-PROVE-NOMODEL-01: ``vm_prove.py --no-model`` proves the no-model boxes, and only those.

The Monday checklist forbids a live model call without a founder GO, and the full prove
runs the live 52 and ESTATE-10. ``--no-model`` runs the DEPLOY.md acceptance boxes that
need no model: three health routes, the connect-auth 401, scale_smoke and the listener
scan. Each check is exercised over real HTTP against a throwaway loopback server; a
failed or unreachable check is a failure, never a pass. The report never claims a full
prove.
"""

from __future__ import annotations

import importlib.util
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40


def _load():
    spec = importlib.util.spec_from_file_location(
        "vm_prove_nomodel", ROOT / "scripts/verify/vm_prove.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


vp = _load()

HEALTHY = {"status": "ok", "build": {"sha": SHA, "dirty": False}, "backend": "postgres"}
SCALE_OK = {
    1: {"p50_ms": 20.0, "p95_ms": 47.0},
    5: {"p50_ms": 50.0, "p95_ms": 112.0},
    20: {"p50_ms": 200.0, "p95_ms": 379.0},
}
LOOP = [{"host": "0.0.0.0", "port": 443, "process": "nginx"}]


class Stack:
    """One loopback server standing in for DMS, Cortex and OpenVault."""

    def __init__(self) -> None:
        self.health: dict[str, Any] = dict(HEALTHY)
        self.connect: tuple[int, Any] = (401, {"detail": {"code": "connect_auth_required"}})
        self.posts: list[dict[str, Any]] = []
        self.headers: list[str | None] = []


@pytest.fixture
def stack() -> Iterator[tuple[Stack, str]]:
    state = Stack()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: Any) -> None:
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._send(200, state.health)
            elif self.path == "/api/healthz":
                self._send(200, {"ok": True})
            else:
                self._send(404, {})

        def do_POST(self) -> None:  # noqa: N802
            n = int(self.headers.get("Content-Length") or 0)
            state.posts.append(json.loads(self.rfile.read(n)))
            state.headers.append(self.headers.get("Authorization"))
            self._send(*state.connect)

        def log_message(self, *_a: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _checks(url: str, expect: str | None = SHA) -> dict[str, list[str]]:
    return vp.run_no_model_checks(url, url, url, expect)


def test_a_healthy_stack_passes_every_no_model_check(stack: tuple[Stack, str]) -> None:
    state, url = stack
    checks = _checks(url)
    assert checks == {
        "dms_health": [],
        "cortex_health": [],
        "openvault_health": [],
        "connect_auth": [],
    }
    # The probe is the DEPLOY.md one: a documentation host, anonymous, nothing else.
    assert state.posts == [vp.CONNECT_PROBE_BODY]
    assert state.posts[0]["host"] == "192.0.2.1"
    assert state.headers == [None]


@pytest.mark.parametrize(
    ("change", "needle"),
    [
        ({"backend": "memory"}, "backend 'memory'"),
        ({"status": "degraded"}, "status 'degraded'"),
        ({"build": {"sha": "unknown", "dirty": False}}, "not a 40-hex"),
        ({"build": {"sha": "b" * 40, "dirty": False}}, "is not the deployed"),
        ({"build": {"sha": SHA, "dirty": True}}, "dirty is not false"),
        ({"build": {"sha": SHA}}, "dirty is not false"),
    ],
)
def test_each_dms_health_box_fails_by_name(
    stack: tuple[Stack, str], change: dict[str, Any], needle: str
) -> None:
    state, url = stack
    state.health.update(change)
    found = _checks(url)["dms_health"]
    assert any(needle in line for line in found), found


@pytest.mark.parametrize(
    "answer",
    [
        (502, {"detail": {"code": "source_unreachable"}}),  # the switch is off: it connected
        (200, {"tables": []}),
        (401, {"detail": "bearer_denied"}),
    ],
)
def test_a_connect_that_is_not_refused_401_fails(
    stack: tuple[Stack, str], answer: tuple[int, Any]
) -> None:
    state, url = stack
    state.connect = answer
    found = _checks(url)["connect_auth"]
    assert found and "not 401 connect_auth_required" in found[0], found


def test_nothing_listening_is_a_failure_never_a_pass() -> None:
    dead = "http://127.0.0.1:9"
    checks = vp.run_no_model_checks(dead, dead, dead, SHA)
    assert checks["dms_health"] == ["dms health: unreachable"]
    assert checks["cortex_health"] == ["cortex health: unreachable"]
    assert checks["openvault_health"] == ["openvault health: unreachable"]
    assert checks["connect_auth"] == ["connect-auth probe: DMS unreachable"]
    report = vp.build_no_model_report(checks=checks, scale=SCALE_OK, listeners=LOOP)
    assert report["ok"] is False


def test_the_report_never_claims_a_full_prove() -> None:
    clean = {"dms_health": [], "connect_auth": []}
    report = vp.build_no_model_report(checks=clean, scale=SCALE_OK, listeners=LOOP)
    assert report["ok"] is True
    assert report["mode"] == "no_model"
    assert report["live52"] == "not run (--no-model)"
    assert report["estate10"] == "not run (--no-model)"
    assert "not a full VM prove" in report["ok_covers"]
    assert "wrong" not in report and "correct" not in report


def test_scale_and_ports_are_measured_or_fail() -> None:
    clean: dict[str, list[str]] = {}
    report = vp.build_no_model_report(checks=clean, scale=None, listeners=None)
    assert "scale_smoke: not measured" in report["failures"]
    assert "port check: not measured" in report["failures"]
    exposed = [{"host": "0.0.0.0", "port": 8090, "process": "python"}]
    report = vp.build_no_model_report(checks=clean, scale=SCALE_OK, listeners=exposed)
    assert report["ok"] is False


def test_main_no_model_writes_its_own_file_and_needs_no_pack(
    stack: tuple[Stack, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _state, url = stack
    monkeypatch.setattr(vp, "run_scale", lambda _rows: SCALE_OK)
    monkeypatch.setattr(vp, "scan_listeners", lambda: LOOP)
    monkeypatch.setattr(vp, "run_grade", lambda *_a: pytest.fail("a model pack ran"))
    rc = vp.main(
        [
            "--out", str(tmp_path), "--no-model", "--dms-url", url, "--cortex-url", url,
            "--openvault-url", url, "--expect-sha", SHA,
        ]
    )  # fmt: skip
    assert rc == 0
    assert not (tmp_path / "vm_prove.json").exists()  # never mistaken for a full prove
    report = json.loads((tmp_path / "vm_prove.no_model.json").read_text(encoding="utf-8"))
    assert report["ok"] is True and report["mode"] == "no_model"
    assert report["expected_dms_sha"] == SHA


@pytest.mark.parametrize("sha", [None, "", "unknown", "abc123", "g" * 40])
def test_main_no_model_refuses_without_a_deployed_sha(tmp_path: Path, sha: str | None) -> None:
    """``build.sha`` must be the commit deployed, so ``ok`` never means "any commit"."""
    argv = ["--out", str(tmp_path / "out"), "--no-model"]
    if sha is not None:
        argv += ["--expect-sha", sha]
    with pytest.raises(SystemExit) as exc:
        vp.main(argv)
    assert exc.value.code == 2
    assert not (tmp_path / "out").exists()  # refused before anything ran or was written


def test_main_no_model_exits_1_on_a_failed_box(
    stack: tuple[Stack, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, url = stack
    state.health["backend"] = "memory"
    monkeypatch.setattr(vp, "run_scale", lambda _rows: SCALE_OK)
    monkeypatch.setattr(vp, "scan_listeners", lambda: LOOP)
    rc = vp.main(
        [
            "--out", str(tmp_path), "--no-model", "--dms-url", url, "--cortex-url", url,
            "--openvault-url", url, "--expect-sha", SHA,
        ]
    )  # fmt: skip
    assert rc == 1


def test_the_full_prove_still_requires_the_estate_pack(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        vp.main(["--out", str(tmp_path)])
    assert exc.value.code == 2
