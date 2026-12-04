"""LATENCY-585 (dms#585, F-TBD-24): ask timing coverage, and asks at the time limit.

Phase 1. A loopback Cortex delays every hop by a scripted amount (gate,
generate, ontology GET, session bind, submit, ledger append, contract ask,
suggestion). Through ``POST /v1/chat/ask`` the named steps add up to the
total within 1 s, and each delayed hop lands in its own step. Before this
change the bind, the ledger append and the contract ask had no span of their
own, and on the served path a submit nested in a same-name ``submit_execute``
span (which also held the bind) was counted twice.

Phase 2. No model is called. The stub stands at the deepest seam DMS owns
in this sandbox: the HTTP socket to Cortex ``/v1/insights`` (the query step;
Cortex calls OpenVault behind it) and the HTTP socket to OpenVault
``/v1/chat/completions`` (the judge). It replays one fixed reply after a
scripted delay. Delays and the configured limits are scaled down by the
same factor, so the file runs in seconds. What the user receives is
asserted on the ``POST /v1/chat/ask`` envelope (rule 10a).

Synthetic demo warehouse only. No pack content.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
import uvicorn
from cortex_client.ask_clock import (
    STAGE_NAMES,
    UNATTRIBUTED,
    ensure_clock,
    exclusive_ms,
    release_clock,
    span,
)
from cortex_client.client import CortexClient
from cortex_contract.execution import Manifest
from dms_api.app import create_app
from dms_api.settings import Settings, get_settings
from dms_executor import Executor
from dms_executor.demo_warehouse import ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter, SessionAcl

_COLD = "SELECT location_code FROM locations WHERE is_cold_storage = TRUE"
_ASK = "which locations are cold storage"
#: A viewer key for the loopback only. Not a credential.
_VIEWER = "latency-585-loopback"
#: Shape of an ``ov_`` key so the judge transport sends. Not a credential.
_OV_PLACEHOLDER = "ov_latency585_placeholder"
_STEPS = tuple(name for name in STAGE_NAMES if name != "total")


# --------------------------------------------------------------- loopback
class _Loopback:
    """Cortex and OpenVault on one loopback port. Each route sleeps ``delays[name]``."""

    def __init__(self, lake: Path, delays: dict[str, float]) -> None:
        self.lake = lake
        self.delays = delays
        self.calls: list[str] = []
        self.judge_status = 200
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host!s}:{port}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def route(self, method: str, path: str, body: dict[str, Any]) -> tuple[str, int, Any]:
        if method == "POST" and path == "/dms/tasks/choose":
            return "gate", 200, {"verdict": {"status": "ok", "executable": True}}
        if method == "GET" and path == "/v1/insights/ontology":
            return "ontology", 200, {"ok": True, "phase": "ontology", "ontology": {}}
        if method == "POST" and path == "/v1/insights":
            if body.get("ask") is False and "ontology" not in body:
                # CortexClient.complete: the reconfirm suggestion.
                return (
                    "suggest",
                    200,
                    {
                        "ok": True,
                        "status": "ABSTAIN",
                        "phase": "generate",
                        "answer": "Which storage class should I use",
                        "values": [],
                    },
                )
            return (
                "generate",
                200,
                {
                    "ok": True,
                    "status": "CERTIFIED",
                    "phase": "generate",
                    "query_sql": _COLD,
                    "served_model": "stub-model",
                    "served_provider": "stub-provider",
                    "model_called": True,
                },
            )
        if method == "POST" and path == "/v1/contract/submit":
            plan = body.get("plan") or {}
            if plan.get("kind") == "session_bind":
                return "bind", 200, {"ok": True, "status": "bound"}
            sql = str((body.get("body") or {}).get("sql") or "")
            con = duckdb.connect(str(self.lake), read_only=True)
            try:
                cur = con.execute(sql)
                cols = [str(c[0]) for c in (cur.description or [])]
                rows = [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
            finally:
                con.close()
            return (
                "submit",
                200,
                {
                    "ok": True,
                    "status": "ok",
                    "run_id": "run_585",
                    "output": {"rows": rows},
                },
            )
        if method == "POST" and path == "/v1/contract/ledger/append":
            return (
                "ledger",
                200,
                {
                    "id": "led_585",
                    "entry_hash": "a" * 64,
                    "prev_hash": "0" * 64,
                    "seq": 1,
                    "actor": "dms",
                    "created_at": "2026-12-04T00:00:00Z",
                    "event_type": str(body.get("event_type") or "ask"),
                    "payload": {},
                },
            )
        if method == "POST" and path == "/v1/contract/ask":
            return (
                "contract_ask",
                200,
                {
                    "answer": "No governed figure for that question.",
                    "badge": "abstain",
                    "abstained": True,
                    "assumptions": "loopback abstain",
                    "audit_id": "aud_585",
                    "route": "abstain",
                    "contributing_sources": [],
                    "memory_reads": [],
                    "reused": False,
                    "served_local": False,
                    "provenance": {"badge": "abstain", "layer": "loopback"},
                },
            )
        if method == "POST" and path == "/v1/chat/completions":
            verdict = {
                "requirements": [{"requirement": "cold storage only", "verdict": "honored"}],
                "suggested_question": None,
                "fixed_sql": None,
            }
            status = self.judge_status
            if status != 200:
                return "judge", status, {"error": {"type": "upstream_error"}}
            return (
                "judge",
                200,
                {
                    "choices": [{"message": {"content": json.dumps(verdict)}}],
                    # OpenVault's served stamp on a chat reply (attach_served_fields).
                    "served_provider": "stub-judge-provider",
                    "served_model": "stub-judge-model",
                },
            )
        return "other", 404, {"detail": "not modelled"}

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        fake = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_a: Any) -> None:
                return None

            def _do(self, method: str) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(size) if size else b"{}"
                try:
                    body = json.loads(raw.decode("utf-8") or "{}")
                except ValueError:
                    body = {}
                path = self.path.split("?", 1)[0].rstrip("/")
                name, status, payload = fake.route(
                    method, path, body if isinstance(body, dict) else {}
                )
                time.sleep(fake.delays.get(name, 0.0))
                with fake._lock:
                    fake.calls.append(name)
                data = json.dumps(payload, default=str).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    return

            def do_POST(self) -> None:  # noqa: N802 -- http.server API
                self._do("POST")

            def do_GET(self) -> None:  # noqa: N802 -- http.server API
                self._do("GET")

        return _Handler


def _minter() -> ManifestMinter:
    minter = ManifestMinter()

    def _mint(acl: SessionAcl) -> Manifest:
        return Manifest(
            session_id=acl.session_id,
            org_id=acl.org_id,
            space_id=acl.space_id,
            pool_id=acl.pool_id,
            issuer_key_id="test-kid",
            allowed_paths=list(acl.allowed_paths),
            row_predicates=dict(acl.row_predicates),
            issued_at="2026-12-04T00:00:00+00:00",
            expires_at="2026-12-04T23:00:00+00:00",
            signature="dGVzdA",
        )

    minter.mint_manifest = _mint  # type: ignore[method-assign]
    minter.fetch_intermediate = lambda: None  # type: ignore[method-assign]
    minter.close = lambda: None  # type: ignore[method-assign]
    minter.invalidate = lambda *_a, **_k: None  # type: ignore[method-assign]
    return minter


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


class _Stack:
    def __init__(self, port: int, loop: _Loopback) -> None:
        self.port = port
        self.loop = loop

    def ask(self, session: str, **extra: Any) -> tuple[int, dict[str, Any]]:
        body = {"question": _ASK, "session_id": session, **extra}
        got = httpx.post(f"http://127.0.0.1:{self.port}/v1/chat/ask", json=body, timeout=120.0)
        return got.status_code, got.json()

    def burst(self, n: int, tag: str) -> list[tuple[int, dict[str, Any]]]:
        barrier = threading.Barrier(n)
        out: list[tuple[int, dict[str, Any]] | None] = [None] * n
        errors: list[BaseException] = []

        def one(i: int) -> None:
            try:
                barrier.wait(timeout=10)
                out[i] = self.ask(f"ses_585_{tag}_{i}")
            except BaseException as exc:  # noqa: BLE001 - re-raised below
                errors.append(exc)

        threads = [threading.Thread(target=one, args=(i,)) for i in range(n)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert not errors, errors[0]
        return [item for item in out if item is not None]


@pytest.fixture
def stack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[_Stack, dict[str, float]]]:
    """Real app on uvicorn, real CortexClient, loopback Cortex and OpenVault."""
    lake = tmp_path / "latency585.duckdb"
    ensure_demo_warehouse(lake)
    # The loopback stands for Cortex, which reads the lake in its own process,
    # so it reads its own copy. DuckDB keeps one database instance per file in
    # a process. A loopback connection on the DMS file kept the serving
    # instance, and its locked config, alive past the registry's close, and
    # the next serving open failed its SET, so some runs got HTTP 503.
    assert not Path(f"{lake}.wal").exists(), "the seeded lake must be checkpointed"
    cortex_lake = tmp_path / "latency585_cortex.duckdb"
    shutil.copyfile(lake, cortex_lake)
    delays: dict[str, float] = {}
    loop = _Loopback(cortex_lake, delays)
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(lake))
    monkeypatch.setenv("DMS_ASK_MODE", "live")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.setenv("DMS_ASK_TIMINGS", "1")
    monkeypatch.setenv("OPENVAULT_URL", loop.url)
    monkeypatch.setenv("DMS_PIPELINE_FAILURE_JSONL", str(tmp_path / "failures.jsonl"))
    for name in ("DATABASE_URL", "DMS_QUALIFIER_AI", "OPENVAULT_API_KEY", "CORTEX_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    monkeypatch.setattr("dms_executor.probe_openvault", lambda **_k: (None, "off"))
    cortex = CortexClient(loop.url, timeout=120.0, api_key=_VIEWER)
    exe = Executor(cortex=cortex, minter=_minter(), warehouse_path=lake)
    monkeypatch.setattr("dms_api.app.build_ask_service", lambda *_a, **_k: exe)
    monkeypatch.setattr("dms_api.wiring.build_ask_service", lambda *_a, **_k: exe)
    monkeypatch.setattr("dms_api.app.CortexClient", lambda *_a, **_k: cortex)
    app = create_app()
    app.state.ask_service = exe
    app.state.cortex = cortex
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        dms_ask_mode="live",
        dms_demo_fallback=False,
        dms_harness_ask_paths=False,
        dms_mcp=False,
    )
    app.dependency_overrides[get_settings] = lambda: settings
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    )
    thread = threading.Thread(target=server.run, name="latency-585-api", daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.0).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.05)
    try:
        yield _Stack(port, loop), delays
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        loop.close()
        get_settings.cache_clear()


def _spans(env: dict[str, Any]) -> dict[str, float]:
    timings = env.get("timings")
    assert isinstance(timings, dict), "DMS_ASK_TIMINGS=1 must put timings on the envelope"
    spans = timings.get("spans_ms")
    assert isinstance(spans, dict)
    return {str(k): float(v) for k, v in spans.items()}


def _assert_steps_cover_the_total(spans: dict[str, float]) -> None:
    total = spans["total"]
    named = sum(value for name, value in spans.items() if name not in {"total", UNATTRIBUTED})
    assert named <= total + 1.0, spans
    assert total - named < 1000.0, f"untimed {total - named:.0f} ms: {spans}"
    assert spans[UNATTRIBUTED] < 1000.0, spans
    assert abs(named + spans[UNATTRIBUTED] - total) < 1.0, spans


# --------------------------------------------------------------- phase 1
def test_exclusive_ms_counts_each_instant_once() -> None:
    intervals = [
        ("submit_execute", 100.0, 900.0),
        ("session_bind", 150.0, 550.0),
        ("submit_execute", 560.0, 900.0),  # same name nested: not counted twice
        ("insights_generate", 1000.0, 1400.0),
        ("insights_generate", 1200.0, 1500.0),  # a parallel leg
    ]
    own, covered = exclusive_ms(intervals, 2000.0)
    assert own["session_bind"] == pytest.approx(400.0)
    assert own["submit_execute"] == pytest.approx(400.0)
    assert own["insights_generate"] == pytest.approx(500.0)
    assert covered == pytest.approx(1300.0)
    assert sum(own.values()) == pytest.approx(covered)


def test_snapshot_steps_plus_unattributed_equal_total(monkeypatch: pytest.MonkeyPatch) -> None:
    ticks = {"t": 0.0}
    monkeypatch.setattr("cortex_client.ask_clock.time.perf_counter", lambda: ticks["t"])
    token = ensure_clock()
    try:
        with span("submit_execute"):
            ticks["t"] = 0.1
            with span("session_bind"):
                ticks["t"] = 0.5
            with span("submit_execute"):
                ticks["t"] = 0.8
        ticks["t"] = 1.0  # 200 ms with no span
        with span("ledger_append"):
            ticks["t"] = 1.3
        from cortex_client.ask_clock import current_clock

        clock = current_clock()
        assert clock is not None
        snap = clock.snapshot()
    finally:
        release_clock(token)
    spans = snap["spans_ms"]
    assert spans["session_bind"] == pytest.approx(400.0)
    assert spans["submit_execute"] == pytest.approx(400.0)
    assert spans["ledger_append"] == pytest.approx(300.0)
    assert spans[UNATTRIBUTED] == pytest.approx(200.0)
    assert spans["total"] == pytest.approx(1300.0)
    assert set(_STEPS) <= set(spans)


_HOP_S = 0.4
#: Long enough that a hop with no span, or a span counted twice, moves the sum
#: by more than the 1 s tolerance.
_SLOW_S = 1.2


def test_every_hop_of_a_served_ask_is_in_a_named_step(
    stack: tuple[_Stack, dict[str, float]],
) -> None:
    api, delays = stack
    delays.update({name: _HOP_S for name in ("gate", "generate", "ontology", "bind", "ledger")})
    # A slow submit: before this change it was counted twice (outer and inner span).
    delays["submit"] = _SLOW_S
    status, env = api.ask("ses_585_served")
    assert status == 200, env
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert [row.get("location_code") for row in env["rows"]] == ["WH-C"]
    assert "WH-C" in str(env["text"])
    assert env["sql_used"] == _COLD
    spans = _spans(env)
    _assert_steps_cover_the_total(spans)
    hop_ms = _HOP_S * 1000.0
    assert spans["tasks_choose"] >= hop_ms
    assert spans["insights_generate"] >= 2 * hop_ms  # generate POST plus ontology GET
    assert spans["session_bind"] >= hop_ms
    assert spans["ledger_append"] >= hop_ms
    # The bind sits inside the outer submit_execute span. Neither is counted twice.
    assert _SLOW_S * 1000.0 <= spans["submit_execute"] < _SLOW_S * 1000.0 + hop_ms


def test_every_hop_of_a_contract_ask_is_in_a_named_step(
    stack: tuple[_Stack, dict[str, float]],
) -> None:
    api, delays = stack
    delays.update({name: _HOP_S for name in ("gate", "suggest")})
    delays.update({"bind": _SLOW_S / 2, "contract_ask": _SLOW_S / 2})
    status, env = api.ask("ses_585_contract", grounded_tables=["locations"])
    assert status == 200, env
    assert_envelope_valid(env)
    assert env["abstained"] is True
    assert env["rows"] == []
    assert env["values"] == []
    assert env["text"] == "No governed figure for that question."
    spans = _spans(env)
    _assert_steps_cover_the_total(spans)
    hop_ms = _HOP_S * 1000.0
    assert spans["session_bind"] >= _SLOW_S * 500.0
    assert spans["contract_ask"] >= _SLOW_S * 500.0
    assert spans["reconfirm_build"] >= hop_ms


def test_flag_off_envelope_has_no_timings(
    stack: tuple[_Stack, dict[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    api, _delays = stack
    monkeypatch.delenv("DMS_ASK_TIMINGS", raising=False)
    status, env = api.ask("ses_585_off")
    assert status == 200, env
    assert_envelope_valid(env)
    assert "timings" not in env
    assert [row.get("location_code") for row in env["rows"]] == ["WH-C"]
    assert "WH-C" in str(env["text"])


# --------------------------------------------------------------- phase 2
#: Nominal limits (seconds) as they stand with every DMS_* flag unset.
_LEG_S = 8.0  # cortex_client.compute.INSIGHTS_ASK_TIMEOUT_SECONDS
_DEADLINE_S = 24.55  # lake_registry.default_serving_deadline_s()
_LEASE_RESERVE_S = 0.55
_DELIVER_S = 0.90
_LEASE_WAIT_S = 2.0
#: Every reason a cut-off may carry. A figure is never served beside one.
_TIME_REASONS = (
    "insights_timeout",
    "serving_deadline_exceeded",
    "serving_deadline_reserve",
    "judge_unavailable",
)


def _scale_limits(monkeypatch: pytest.MonkeyPatch, scale: float) -> None:
    """The ask limits, times ``scale``. The judge's own 60 s upstream is not scaled."""
    monkeypatch.setenv("DMS_INSIGHTS_TIMEOUT_S", str(_LEG_S * scale))
    monkeypatch.setenv("DMS_SERVING_DEADLINE_S", str(_DEADLINE_S * scale))
    monkeypatch.setenv("DMS_LAKE_SERVING_LEASE_RESERVE_S", str(_LEASE_RESERVE_S * scale))
    monkeypatch.setenv("DMS_LAKE_SERVING_DEADLINE_DELIVER_S", str(_DELIVER_S * scale))
    monkeypatch.setenv("DMS_LAKE_SERVING_LEASE_WAIT_S", str(_LEASE_WAIT_S * scale))
    monkeypatch.setenv("DMS_QUALIFIER_AI", "1")
    monkeypatch.setenv("OPENVAULT_API_KEY", _OV_PLACEHOLDER)


def _named_reason(env: dict[str, Any]) -> str:
    """Every place the envelope can name why it stopped, joined."""
    offer = env.get("reconfirm") if isinstance(env.get("reconfirm"), dict) else {}
    parts = [
        str(env.get("abstain_reason") or ""),
        str(env.get("insights_fail") or ""),
        str(offer.get("reason_code") or ""),
        str(env.get("text") or ""),
    ]
    return " ".join(parts)


def _assert_no_figure(env: dict[str, Any]) -> None:
    assert env["abstained"] is True, env.get("text")
    assert env["rows"] == []
    assert env["values"] == []
    assert env.get("sql_used") in (None, "")
    assert str(env.get("badge") or "").upper() == "ABSTAIN"


def test_query_step_cut_is_a_labelled_timeout_at_three_asks(
    stack: tuple[_Stack, dict[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Query step at 20 s against the 8 s leg, three asks at a time, scaled by 0.1."""
    api, delays = stack
    _scale_limits(monkeypatch, 0.1)
    delays["generate"] = 20.0 * 0.1
    for status, env in api.burst(3, "cut"):
        assert status == 200, env
        assert_envelope_valid(env)
        _assert_no_figure(env)
        assert "insights_timeout" in _named_reason(env)
        # The cut call never answered, so no provider is credited, and the
        # envelope says a model may have been called without a stamp.
        assert env["served_attribution"] == "missing"
        assert "served_provider" not in env
        assert "judge_served" not in env  # no SQL, so the judge never ran
        spans = _spans(env)
        _assert_steps_cover_the_total(spans)
        assert spans["insights_generate"] >= _LEG_S * 0.1 * 1000.0


def test_slow_judge_ends_in_a_named_deadline_abstain(
    stack: tuple[_Stack, dict[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Judge at 30 s against the 24.55 s ask deadline, scaled by 0.1.

    The judge is not cut at the ask deadline (its HTTP timeout is the time
    left plus 60 s), so the ask waits for it, then stops before the submit.
    """
    api, delays = stack
    _scale_limits(monkeypatch, 0.1)
    delays.update({"generate": 0.05, "judge": 30.0 * 0.1})
    status, env = api.ask("ses_585_judge_slow")
    assert status == 200, env
    assert_envelope_valid(env)
    _assert_no_figure(env)
    assert env["abstain_reason"] in {"serving_deadline_reserve", "serving_deadline_exceeded"}
    assert env["abstain_reason"] in str(env["text"])
    assert "No figure was returned." in str(env["text"])
    assert str(env.get("served_route") or "").startswith("abstain")
    # The judge that used up the time is named.
    assert env["judge_served"] == [
        {"served_provider": "stub-judge-provider", "served_model": "stub-judge-model"}
    ]
    spans = _spans(env)
    _assert_steps_cover_the_total(spans)
    assert spans["judge"] >= 30.0 * 0.1 * 1000.0
    assert spans["total"] > _DEADLINE_S * 0.1 * 1000.0


def test_timely_judge_serves_and_names_both_providers(
    stack: tuple[_Stack, dict[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Query step at 1 s and judge at 2 s, three asks at a time, scaled by 0.1."""
    api, delays = stack
    _scale_limits(monkeypatch, 0.1)
    delays.update({"generate": 1.0 * 0.1, "judge": 2.0 * 0.1})
    for status, env in api.burst(3, "timely"):
        assert status == 200, env
        assert_envelope_valid(env)
        assert env["abstained"] is False
        assert [row.get("location_code") for row in env["rows"]] == ["WH-C"]
        assert "WH-C" in str(env["text"])
        assert not any(reason in _named_reason(env) for reason in _TIME_REASONS)
        assert env["served_provider"] == "stub-provider"
        assert env["served_model"] == "stub-model"
        assert env["served_attribution"] == "reported"
        assert env["judge_served"] == [
            {"served_provider": "stub-judge-provider", "served_model": "stub-judge-model"}
        ]
        _assert_steps_cover_the_total(_spans(env))


def test_judge_with_no_reply_is_named_and_serves_no_figure(
    stack: tuple[_Stack, dict[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    api, delays = stack
    _scale_limits(monkeypatch, 0.2)
    delays["generate"] = 0.05
    api.loop.judge_status = 500
    status, env = api.ask("ses_585_judge_down")
    assert status == 200, env
    assert_envelope_valid(env)
    _assert_no_figure(env)
    assert "judge_unavailable" in _named_reason(env)
    assert env["judge_served"] == [
        {"served_provider": None, "served_model": None, "failed": "ov_http_500"}
    ]


def test_judge_label_is_absent_with_the_judge_off(
    stack: tuple[_Stack, dict[str, float]],
) -> None:
    api, _delays = stack
    status, env = api.ask("ses_585_judge_off")
    assert status == 200, env
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert [row.get("location_code") for row in env["rows"]] == ["WH-C"]
    assert "WH-C" in str(env["text"])
    assert "judge_served" not in env
    assert "judge" not in api.loop.calls


#: The 27 cells: query step x judge x asks at a time, in nominal seconds.
_QUERY_S = (5.0, 9.0, 20.0)
_JUDGE_S = (10.0, 30.0, 50.0)
_AT_ONCE = (1, 3, 5)


@pytest.mark.skipif(
    os.environ.get("DMS_LATENCY_MATRIX", "") != "1",
    reason="the 27-cell matrix takes minutes; set DMS_LATENCY_MATRIX=1 to run it",
)
def test_matrix_never_serves_a_figure_past_a_cut(
    stack: tuple[_Stack, dict[str, float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every cell: a figure carries no cut-off reason, and a cut-off carries no figure.

    ``DMS_LATENCY_MATRIX_SCALE`` (default 0.2) scales delays and limits.
    ``DMS_LATENCY_MATRIX_OUT`` names a JSONL file for one line per response.
    """
    api, delays = stack
    scale = float(os.environ.get("DMS_LATENCY_MATRIX_SCALE", "0.2"))
    out_path = os.environ.get("DMS_LATENCY_MATRIX_OUT", "")
    _scale_limits(monkeypatch, scale)
    lines: list[dict[str, Any]] = []
    for query in _QUERY_S:
        for judge in _JUDGE_S:
            for at_once in _AT_ONCE:
                delays.clear()
                delays.update({"generate": query * scale, "judge": judge * scale})
                started = time.perf_counter()
                for status, env in api.burst(at_once, f"m{query}_{judge}_{at_once}"):
                    assert status == 200, env
                    assert_envelope_valid(env)
                    reason = _named_reason(env)
                    cut = any(name in reason for name in _TIME_REASONS)
                    if env["rows"]:
                        assert env["abstained"] is False and not cut, reason
                        assert env.get("served_provider"), "a served figure names its provider"
                        assert [row.get("location_code") for row in env["rows"]] == ["WH-C"]
                        assert "WH-C" in str(env["text"])
                    else:
                        _assert_no_figure(env)
                        assert cut, reason
                    lines.append(
                        {
                            "query_s": query,
                            "judge_s": judge,
                            "at_once": at_once,
                            "scale": scale,
                            "served": bool(env["rows"]),
                            "reason": str(
                                env.get("abstain_reason") or env.get("insights_fail") or ""
                            ),
                            "served_route": env.get("served_route"),
                            "served_provider": env.get("served_provider"),
                            "served_attribution": env.get("served_attribution"),
                            "judge_served": env.get("judge_served"),
                            "wall_s": round(time.perf_counter() - started, 3),
                            "spans_ms": _spans(env),
                        }
                    )
    if out_path:
        Path(out_path).write_text(
            "".join(json.dumps(line, default=str) + "\n" for line in lines), encoding="utf-8"
        )
    assert len(lines) == sum(_AT_ONCE) * len(_QUERY_S) * len(_JUDGE_S)
