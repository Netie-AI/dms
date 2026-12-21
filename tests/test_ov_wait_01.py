"""DMS-OV-WAIT-01 (dms#692): every model call survives a busy OpenVault.

One helper (``dms_core.ov_chat.post_chat``) sends every DMS model call. It
sends ``X-OpenVault-Max-Wait-S`` from the ask deadline, never sends without
a timeout, retries a busy answer only when ``Retry-After`` fits the time
left, and types busy as ``ov_busy`` with its retry seconds. No real model
call and no real key: OpenVault is a stand-in ``post`` or a patched
``httpx.post``.
"""

from __future__ import annotations

import ast
import json
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from dms_core import ov_chat
from dms_core.ov_chat import (
    ASK_BUDGET_HEADER,
    ASK_ID_HEADER,
    ESCALATE_HEADER,
    MAX_WAIT_HEADER,
    Egress,
    OvBudgetStop,
    OvBusy,
    OvCallError,
    Sends,
    post_chat,
)

ROOT = Path(__file__).resolve().parents[1]
FAKE_KEY = "ov_test_wait_01"
FAKE_URL = "http://ov.invalid"
#: EGRESS-GATE-01: every call declares its role and what it sends.
EG = Egress(role="sql", sends=frozenset({Sends.QUESTION}))
_BUSY = {"error": {"type": "openvault_all_hops_busy", "message": "all hops busy"}}


def _reply(content: str = '{"ok": true}') -> dict[str, Any]:
    return {"choices": [{"message": {"content": content}}]}


class _OV:
    """Stand-in OpenVault. Each answer is (status, json, headers)."""

    def __init__(self, answers: list[tuple[int, Any, dict[str, str]]]) -> None:
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        with self._lock:
            self.calls.append({"url": url, **kwargs})
            index = min(len(self.calls) - 1, len(self.answers) - 1)
            status, payload, headers = self.answers[index]
        return httpx.Response(status, json=payload, headers=headers)


@pytest.fixture(autouse=True)
def _no_real_waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """A busy retry would really sleep. Record the wait instead."""
    naps: list[float] = []
    monkeypatch.setattr(ov_chat, "_sleep", naps.append)
    return naps


def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENVAULT_API_KEY", FAKE_KEY)
    monkeypatch.setenv("OPENVAULT_URL", FAKE_URL)
    monkeypatch.delenv("CORTEX_API_KEY", raising=False)


# ------------------------------------------------------------------ helper
def test_busy_retry_after_30_with_24s_left_is_typed_busy_and_no_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _env(monkeypatch)
    ov = _OV([(429, _BUSY, {"Retry-After": "30"})])
    naps: list[float] = []
    started = time.monotonic()
    with pytest.raises(OvBusy) as info:
        post_chat(
            {"role": "sql", "messages": []},
            egress=EG,
            upstream_s=8.0,
            deadline=started + 24.0,
            post=ov,
            sleep=naps.append,
        )
    assert time.monotonic() - started < 2.0
    assert len(ov.calls) == 1
    assert naps == []
    exc = info.value
    assert exc.code == "ov_busy"
    assert exc.status == 429
    assert exc.error_type == "openvault_all_hops_busy"
    assert exc.retry_after_s == 30.0
    assert exc.text() == "The AI service is busy, retry in 30 s. No figure was returned."
    sent = ov.calls[0]
    wait = int(sent["headers"][MAX_WAIT_HEADER])
    assert 22 <= wait <= 24
    timeout = sent["timeout"]
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.read == pytest.approx(wait + 8.0)
    assert timeout.connect == 5.0
    assert sent["headers"]["Authorization"] == f"Bearer {FAKE_KEY}"


def test_busy_retry_after_2_retries_once_then_serves(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    ov = _OV(
        [
            (429, _BUSY, {"Retry-After": "2"}),
            (200, _reply(), {}),
        ]
    )
    naps: list[float] = []
    out = post_chat(
        {"role": "sql", "messages": []},
        egress=EG,
        deadline=time.monotonic() + 24.0,
        post=ov,
        sleep=naps.append,
    )
    assert out == _reply()
    assert len(ov.calls) == 2
    assert len(naps) == 1
    assert 2.0 <= naps[0] <= 2.4


def test_busy_retries_at_most_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    ov = _OV([(429, _BUSY, {"Retry-After": "0.1"})])
    naps: list[float] = []
    with pytest.raises(OvBusy) as info:
        post_chat(
            {"role": "sql"}, egress=EG, deadline=time.monotonic() + 60, post=ov, sleep=naps.append
        )
    assert len(ov.calls) == 3
    assert len(naps) == 2
    assert info.value.attempts == 3


def test_busy_with_no_retry_after_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    ov = _OV([(429, {"error": {"type": "rate_limited", "limited_by": "in_flight"}}, {})])
    with pytest.raises(OvBusy) as info:
        post_chat(
            {"role": "sql"},
            egress=EG,
            deadline=time.monotonic() + 60,
            post=ov,
            sleep=lambda _s: None,
        )
    assert len(ov.calls) == 1
    assert info.value.limited_by == "in_flight"
    assert info.value.retry_after_s is None


def test_parked_503_with_retry_after_is_busy_not_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _env(monkeypatch)
    ov = _OV([(503, {"error": {"type": "openvault_queue_full"}}, {"Retry-After": "40"})])
    with pytest.raises(OvBusy) as info:
        post_chat({"role": "sql"}, egress=EG, deadline=time.monotonic() + 10, post=ov)
    assert info.value.code == "ov_busy"
    assert len(ov.calls) == 1
    plain = _OV([(503, {"detail": "down"}, {})])
    with pytest.raises(OvCallError) as other:
        post_chat({"role": "sql"}, egress=EG, deadline=time.monotonic() + 10, post=plain)
    assert other.value.code == "ov_http_503"
    assert not isinstance(other.value, OvBusy)


@pytest.mark.parametrize("status", [400, 401, 402, 403, 422])
def test_caller_errors_are_never_retried(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    _env(monkeypatch)
    ov = _OV([(status, {"error": {"type": "x"}}, {"Retry-After": "1"})])
    naps: list[float] = []
    with pytest.raises(OvCallError) as info:
        post_chat(
            {"role": "sql"}, egress=EG, deadline=time.monotonic() + 60, post=ov, sleep=naps.append
        )
    assert len(ov.calls) == 1
    assert naps == []
    assert not isinstance(info.value, OvBusy)


def test_ask_budget_402_is_a_typed_budget_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    ov = _OV([(402, {"error": {"type": "openvault_ask_budget_exceeded"}}, {})])
    with pytest.raises(OvBudgetStop) as info:
        post_chat({"role": "sql"}, egress=EG, post=ov)
    assert info.value.code == "ov_ask_budget_exceeded"
    assert not isinstance(info.value, OvBusy)
    assert len(ov.calls) == 1


def test_per_ask_headers_only_when_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    ov = _OV([(200, _reply(), {})])
    post_chat({"role": "sql"}, egress=EG, post=ov)
    plain = ov.calls[0]["headers"]
    for name in (ASK_ID_HEADER, ASK_BUDGET_HEADER, ESCALATE_HEADER):
        assert name not in plain
    post_chat(
        {"role": "sql"},
        egress=EG,
        post=ov,
        ask_id="ask_01.a:b-c",
        ask_budget_usd=0.25,
        escalate="retry_heavier",
    )
    sent = ov.calls[1]["headers"]
    assert sent[ASK_ID_HEADER] == "ask_01.a:b-c"
    assert sent[ASK_BUDGET_HEADER] == "0.25"
    assert sent[ESCALATE_HEADER] == "retry_heavier"
    for bad in ("", "x" * 65, "has space", "semi;colon"):
        with pytest.raises(ValueError):
            post_chat({"role": "sql"}, egress=EG, post=ov, ask_id=bad)
    with pytest.raises(ValueError):
        post_chat({"role": "sql"}, egress=EG, post=ov, escalate="anything")
    with pytest.raises(ValueError):
        post_chat({"role": "sql"}, egress=EG, post=ov, ask_budget_usd=0)
    assert len(ov.calls) == 2


def test_no_deadline_still_sends_a_bounded_wait_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _env(monkeypatch)
    ov = _OV([(200, _reply(), {})])
    post_chat({"role": "sql"}, egress=EG, upstream_s=60.0, post=ov)
    sent = ov.calls[0]
    assert sent["headers"][MAX_WAIT_HEADER] in {"119", "120"}
    assert sent["timeout"].read == pytest.approx(int(sent["headers"][MAX_WAIT_HEADER]) + 60.0)


def test_bound_ask_deadline_is_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    ov = _OV([(200, _reply(), {})])
    token = ov_chat.bind_deadline(time.monotonic() + 10.5)
    try:
        post_chat({"role": "sql"}, egress=EG, post=ov)
    finally:
        ov_chat.reset_deadline(token)
    assert ov.calls[0]["headers"][MAX_WAIT_HEADER] in {"9", "10"}


def test_a_long_deadline_still_caps_the_wait_at_openvaults_120_s(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # AO compile binds 300 s. OpenVault clamps the queue wait at 120 s, so DMS
    # says 120 and never lets one send run past the caller's own deadline.
    _env(monkeypatch)
    ov = _OV([(200, _reply(), {})])
    token = ov_chat.bind_deadline(time.monotonic() + 300.0)
    try:
        post_chat({"role": "sql"}, egress=EG, upstream_s=60.0, post=ov)
    finally:
        ov_chat.reset_deadline(token)
    assert ov.calls[0]["headers"][MAX_WAIT_HEADER] == "120"
    assert ov.calls[0]["timeout"].read == pytest.approx(180.0)


def test_spent_deadline_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    ov = _OV([(200, _reply(), {})])
    with pytest.raises(OvCallError) as info:
        post_chat({"role": "sql"}, egress=EG, deadline=time.monotonic() - 1, post=ov)
    assert info.value.code == "ov_deadline_spent"
    assert ov.calls == []


# ------------------------------------------------------------------ call sites
_SITES = {
    "packages/executor/dms_executor/grain_ai.py": "default_transport",
    "packages/executor/dms_executor/qualifier_ai.py": "default_transport",
    "packages/executor/dms_executor/shape_check.py": "default_transport",
    "packages/executor/dms_executor/chart_spec.py": "default_transport",
    "packages/executor/dms_executor/join_repair.py": "_default_transport",
    "packages/executor/dms_executor/ai_floor_direct.py": "ov_chat",
    "packages/core/dms_core/create_generator.py": "default_transport",
    "packages/core/dms_core/control_plane/ready_flow.py": "default_questions_transport",
    "packages/ao_vendor/ao_vendor/llm/ov_client.py": "default_transport",
}


def _function(path: Path, name: str) -> ast.FunctionDef:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{path} has no {name}")


@pytest.mark.parametrize(("rel", "name"), sorted(_SITES.items()))
def test_every_call_site_goes_through_the_helper(rel: str, name: str) -> None:
    func = _function(ROOT / rel, name)
    calls = {
        node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        for node in ast.walk(func)
        if isinstance(node, ast.Call)
    }
    assert "post_chat" in calls, f"{rel}:{name} does not send through dms_core.ov_chat"
    text = ast.unparse(func)
    for banned in ("httpx.post", "urlopen", "httpx.Client"):
        assert banned not in text, f"{rel}:{name} still sends with {banned}"


def _chat_senders() -> list[str]:
    """Files that name the chat path and send an HTTP POST themselves."""
    found: list[str] = []
    for base in ("packages", "apps"):
        for path in sorted((ROOT / base).rglob("*.py")):
            if "generated" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            if "/v1/chat/completions" not in text:
                continue
            if "httpx.post(" in text or "urlopen(" in text or ".post(" in text:
                found.append(path.relative_to(ROOT).as_posix())
    return found


def test_no_other_module_posts_to_the_chat_path() -> None:
    allowed = {
        "packages/core/dms_core/ov_chat.py",
        # The strict-pin probe (cortex_client.strict_pin) checks the pin
        # contract; it is not a model call site of this card.
        "packages/cortex_client/cortex_client/strict_pin.py",
    }
    stray = [name for name in _chat_senders() if name not in allowed]
    assert stray == [], stray


def test_no_model_call_has_timeout_none() -> None:
    offenders: list[str] = []
    for base in ("packages", "apps"):
        for path in sorted((ROOT / base).rglob("*.py")):
            if "generated" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            if "None" not in text or "timeout" not in text:
                continue
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                for kw in node.keywords:
                    if (
                        kw.arg == "timeout"
                        and isinstance(kw.value, ast.Constant)
                        and kw.value.value is None
                    ):
                        offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert offenders == [], offenders


def test_ready_flow_busy_is_ov_busy_not_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.control_plane.ready_flow import ReadyError, default_questions_transport

    _env(monkeypatch)
    ov = _OV([(429, _BUSY, {"Retry-After": "30"})])
    monkeypatch.setattr(httpx, "post", ov)
    with pytest.raises(ReadyError) as info:
        default_questions_transport({"role": "sql", "messages": []})
    assert info.value.code == "ov_busy"
    assert info.value.status == 503
    assert info.value.retry_after_s == 30.0
    assert len(ov.calls) == 1


def test_create_generator_busy_is_503_with_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.routes.studio_create import _http
    from dms_core.create_generator import GeneratorError, default_transport
    from dms_executor.create_surface import CreateProblem

    _env(monkeypatch)
    ov = _OV([(429, _BUSY, {"Retry-After": "30"})])
    monkeypatch.setattr(httpx, "post", ov)
    with pytest.raises(GeneratorError) as info:
        default_transport({"role": "reason", "messages": []}, FAKE_KEY)
    assert info.value.code == "ov_busy"
    assert info.value.retry_after_s == 30.0
    # Create has no ask deadline: OpenVault may queue it for 120 s, so a
    # 30 s Retry-After is waited out twice before the typed busy answer.
    assert len(ov.calls) == 3
    http = _http(CreateProblem(info.value.code, retry_after_s=info.value.retry_after_s))
    assert http.status_code == 503
    assert http.detail == "ov_busy"
    assert http.headers == {"Retry-After": "30"}


def test_grain_busy_abstain_says_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.grain_ai import _refused

    env = _refused(
        "Revenue by region?", "ov_busy", space_id=None, session_id=None, retry_after_s=30.0
    )
    assert_envelope_valid(env)
    assert env["abstained"] is True
    assert env["values"] == [] and env["rows"] == []
    assert env["text"] == "The AI service is busy, retry in 30 s. No figure was returned."


def test_qualifier_busy_reconfirm_says_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor import qualifier_ai

    _env(monkeypatch)
    monkeypatch.setenv("DMS_QUALIFIER_AI", "1")
    ov = _OV([(429, _BUSY, {"Retry-After": "30"})])
    monkeypatch.setattr(httpx, "post", ov)
    # The ask binds its deadline: 24 s left, so a 30 s Retry-After cannot fit.
    token = ov_chat.bind_deadline(time.monotonic() + 24.0)
    try:
        out = qualifier_ai.review_candidate(
            "How many SKUs?",
            "SELECT COUNT(*) AS n FROM inventory",
            hint="",
            warehouse=None,
            grantable=None,
            space_id=None,
            session_id=None,
        )
    finally:
        ov_chat.reset_deadline(token)
    assert out["action"] == "reconfirm"
    assert out["reason"] == "ov_busy:30"
    assert len(ov.calls) == 1
    env = out["envelope"]
    assert env["abstained"] is True
    assert env["values"] == [] and env["rows"] == []
    assert "busy, retry in 30 s" in json.dumps(env)


# ------------------------------------------------------------------ the ask path
_SPACE = "cccccccc-cccc-cccc-cccc-cccccccccccc"
_QUESTION = "How many SKUs do we have in inventory?"


class _Cortex:
    """The ask must not reach Cortex in this lane. Any call is recorded."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def compute_insights(self, question: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("compute_insights")
        return {"ontology": {"metrics": []}}

    def submit(self, req: Any) -> Any:
        from cortex_contract.execution import QueryResult

        self.calls.append("submit")
        return QueryResult(ok=True, status="ok", run_id="run_wait", output={"rows": []})

    def ledger_append(self, req: Any) -> Any:
        from cortex_client.models import LedgerAppendResponse

        self.calls.append("ledger_append")
        return LedgerAppendResponse(entry_id="led_wait", hash="hash_wait")

    def ask(self, req: Any) -> Any:
        self.calls.append("ask")
        raise AssertionError("contract ask must not run")


def _ask_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cortex: _Cortex) -> Any:
    import dms_api.app as app_mod
    from dms_executor import Executor
    from dms_executor.demo_warehouse import ensure_demo_warehouse
    from fastapi.testclient import TestClient
    from test_ai_floor_01 import _minter

    db = ensure_demo_warehouse(tmp_path / "ov_wait.duckdb")
    _env(monkeypatch)
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    monkeypatch.setenv("DMS_AI_FLOOR_DIRECT", "1")
    monkeypatch.setenv("DMS_SERVING_DEADLINE_S", "24")
    monkeypatch.setenv("DMS_ASK_MODE", "live")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(db))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    from dms_api import settings as settings_mod

    settings_mod.get_settings.cache_clear()

    @asynccontextmanager
    async def _quiet(_app: Any):
        yield

    monkeypatch.setattr(app_mod, "lifespan", _quiet)
    app = app_mod.create_app()
    app.state.cortex = cortex
    app.state.ask_service = Executor(cortex=cortex, minter=_minter(), warehouse_path=db)  # type: ignore[arg-type]
    return TestClient(app)


def _post_ask(client: Any) -> Any:
    return client.post(
        "/v1/chat/ask",
        json={"question": _QUESTION, "space_id": _SPACE, "session_id": "ses_ov_wait"},
    )


def test_ask_with_24s_left_and_retry_after_30_abstains_busy_with_no_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    cortex = _Cortex()
    ov = _OV([(429, _BUSY, {"Retry-After": "30"})])
    monkeypatch.setattr(httpx, "post", ov)
    client = _ask_client(tmp_path, monkeypatch, cortex)
    try:
        started = time.monotonic()
        resp = _post_ask(client)
        spent = time.monotonic() - started
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert_envelope_valid(body)
    assert spent < 24.0
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["values"] == []
    assert body["rows"] == []
    assert body["sql_used"] is None
    assert body["text"] == "The AI service is busy, retry in 30 s. No figure was returned."
    blob = " ".join(str(item) for item in body.get("assumptions") or [])
    assert "ov_busy:30" in blob
    assert "ov_unreachable" not in json.dumps(body)
    # One send, no retry, and no second model attempt on top of it.
    assert len(ov.calls) == 1
    wait = int(ov.calls[0]["headers"][MAX_WAIT_HEADER])
    assert 0 < wait <= 24
    assert ov.calls[0]["json"]["role"] == "sql"
    assert "submit" not in cortex.calls


def test_ask_with_retry_after_2_retries_once_then_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    cortex = _Cortex()
    ov = _OV(
        [
            (429, _BUSY, {"Retry-After": "2"}),
            (200, _reply("```sql\nSELECT COUNT(*) AS n FROM inventory\n```"), {}),
        ]
    )
    monkeypatch.setattr(httpx, "post", ov)
    naps: list[float] = []
    monkeypatch.setattr(ov_chat, "_sleep", naps.append)

    def _submit(req: Any) -> Any:
        from cortex_contract.execution import QueryResult

        cortex.calls.append("submit")
        return QueryResult(ok=True, status="ok", run_id="run_wait", output={"rows": [{"n": 4}]})

    cortex.submit = _submit  # type: ignore[method-assign]
    client = _ask_client(tmp_path, monkeypatch, cortex)
    try:
        resp = _post_ask(client)
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert_envelope_valid(body)
    assert len(ov.calls) == 2
    assert len(naps) == 1 and 2.0 <= naps[0] <= 2.4
    assert body["abstained"] is False, body["text"]
    assert body["sql_used"] == "SELECT COUNT(*) AS n FROM inventory"
    assert body["rows"] == [{"n": 4}]
    assert "4" in body["text"]
    assert "busy" not in body["text"]


# ------------------------------------------------------------------ threads
def test_fifty_busy_asks_leave_the_thread_count_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """50 refused asks at once, OpenVault busy for every gap drain."""
    from dms_executor import onto_gap

    _env(monkeypatch)
    monkeypatch.setenv("DMS_ONTO_GAP_PROPOSE", "1")
    monkeypatch.setenv("DMS_ONTO_GAP_ASYNC", "1")
    release = threading.Event()
    drained: list[str] = []

    def _slow_busy_drain(gap_id: str) -> None:
        # Each drain holds its worker the way a queued OpenVault call would.
        release.wait(10)
        drained.append(gap_id)

    monkeypatch.setattr(onto_gap, "_safe_drain", _slow_busy_drain)
    monkeypatch.setattr(onto_gap, "gap_propose_enabled", lambda: True)
    monkeypatch.setattr(onto_gap, "_gap_reason", lambda env: "unknown_measure:undeclared")
    monkeypatch.setattr(onto_gap, "_context_for", lambda q: {})
    monkeypatch.setattr(onto_gap, "_append", lambda record: None)
    before = threading.active_count()
    asks = [
        threading.Thread(
            target=onto_gap.note_reconfirm,
            args=({"abstained": True, "text": "busy"},),
            kwargs={"question": f"q{i}", "space_id": None, "session_id": None},
        )
        for i in range(50)
    ]
    for ask in asks:
        ask.start()
    for ask in asks:
        ask.join(10)
    during = threading.active_count()
    release.set()
    assert during - before <= onto_gap.DRAIN_WORKERS
    deadline = time.monotonic() + 10
    while len(drained) < 50 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(drained) == 50
    assert threading.active_count() - before <= onto_gap.DRAIN_WORKERS
