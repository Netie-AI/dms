"""NETIE_PROVIDER end-to-end suite: assert on what the DMS user receives.

One command per provider. The same DMS, OpenVault and translation code runs each time;
only NETIE_PROVIDER changes who answers the Anthropic hop:

    python provider_suite.py --provider mock       --out mock.json
    python provider_suite.py --provider claude-cli --out cli.json

Path under test (real code at every hop except the data plane):

    DMS POST /v1/chat/ask (in process, floor or plain lane)
      -> dms_core.ov_chat.post_chat -> OpenVault /v1/chat/completions (real app, private
         temp vault, this branch's NETIE_PROVIDER seam) -> anthropic_messages.call
      -> mock :8790 (fixture replay) | claude_cli_messages :8791 (claude -p, plan login)

The executor, minter and ledger are the proof harness's stand-ins: the executor runs
exactly the SQL DMS submits, read-only, on a temp copy of the lake. ``api`` is rung 4:
this script refuses it (stop and ask, with a USD estimate). An unknown provider fails.

Every scenario records the DMS envelope and the stand-in's log, then checks the
user-visible facts (badge, abstained, rendered text, rows, served_provider) with
``assert_envelope_valid`` (E1-E9) on top. A skipped scenario counts as failed.
``--break-gate key`` turns the mock's key check off to prove the wrong-key scenario
can go red.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
for rel in (
    "apps/api",
    "packages/core",
    "packages/cortex_client",
    "packages/executor",
    "packages/ledger",
    "packages/ao_vendor",
    "packages/create_docs",
):
    sys.path.insert(0, str(ROOT / rel))

import common  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "provider"
OV_PORT = 5099
WRONG_KEY = "sk-ant-api03-netie-WRONG-key-for-the-wrong-key-scenario-00000000"
LANES = {
    "floor": {"DMS_AI_FLOOR": "1", "DMS_AI_FLOOR_DIRECT": "1"},
    "plain": {"DMS_PLAIN_PATH": "1"},
}
QUESTION = "How many warehouses are in Sabah?"
SCENARIOS = ("happy_path", "wrong_key", "rate_limit", "tool_use_loop", "stream_cut")


def _say(*parts: Any) -> None:
    print(*parts, flush=True)


def _port_free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def _wait_http(url: str, seconds: float = 40.0) -> None:
    import httpx

    end = time.time() + seconds
    while time.time() < end:
        try:
            httpx.get(url, timeout=1.0)
            return
        except httpx.HTTPError:
            time.sleep(0.5)
    raise RuntimeError(f"{url} did not come up in {seconds:.0f} s")


class OpenVault:
    """A private OpenVault process: temp vault, one anthropic key, every role to it."""

    def __init__(self, args: argparse.Namespace, provider: str, anthropic_key: str) -> None:
        self.home = Path(tempfile.mkdtemp(prefix="ov-suite-"))
        env = dict(os.environ)
        env["NETIE_PROVIDER"] = provider
        env["OV_SUITE_ANTHROPIC_KEY"] = anthropic_key
        env.pop("NETIE_PROVIDER_URL", None)
        if not _port_free(OV_PORT):
            raise RuntimeError(f"port {OV_PORT} is busy; stop whatever holds it first")
        self.log = open(self.home / "ov.out", "w", encoding="utf-8")  # noqa: SIM115
        self.proc = subprocess.Popen(  # noqa: S603
            [
                args.ov_python,
                str(HERE / "ov_testserver.py"),
                "--openvault-src",
                args.ov_src,
                "--home",
                str(self.home),
                "--port",
                str(OV_PORT),
                "--anthropic-key-env",
                "OV_SUITE_ANTHROPIC_KEY",
            ],
            env=env,
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        _wait_http(f"http://127.0.0.1:{OV_PORT}/health", 60)
        cfg = json.loads((self.home / "suite.json").read_text(encoding="utf-8"))
        self.api_key: str = cfg["ov_api_key"]

    def stop(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()
        shutil.rmtree(self.home, ignore_errors=True)


class StandIn:
    """mock in this process (so a test can break its gate), claude-cli as a child."""

    def __init__(self, provider: str) -> None:
        self.provider = provider
        self.key = common.MOCK_TEST_KEY
        self.proc: subprocess.Popen[bytes] | None = None
        self.server: Any = None
        if provider == "mock":
            import mock_anthropic

            self.module = mock_anthropic
            self.server = mock_anthropic.make_server("127.0.0.1", 8790, str(FIXTURES), None, None)
            import threading

            threading.Thread(target=self.server.serve_forever, daemon=True).start()
        else:
            self.key = "sk-ant-api03-claude-cli-shim-" + secrets.token_hex(16)
            env = dict(os.environ, CLAUDE_CLI_SHIM_KEY=self.key)
            self.logpath = Path(tempfile.mkdtemp(prefix="cli-suite-")) / "calls.jsonl"
            self.proc = subprocess.Popen(  # noqa: S603
                [
                    sys.executable,
                    str(HERE / "claude_cli_messages.py"),
                    "--port",
                    "8791",
                    "--log",
                    str(self.logpath),
                ],
                env=env,
            )
            _wait_http("http://127.0.0.1:8791/v1/models", 30)

    def scenario(self, name: str | None) -> None:
        if self.provider != "mock":
            return
        import httpx

        r = httpx.post("http://127.0.0.1:8790/_mock/scenario", json={"name": name}, timeout=5)
        r.raise_for_status()

    def calls(self) -> list[dict[str, Any]]:
        import httpx

        if self.provider == "mock":
            return list(httpx.get("http://127.0.0.1:8790/_mock/log", timeout=5).json())
        if not self.logpath.exists():
            return []
        return [json.loads(line) for line in self.logpath.read_text(encoding="utf-8").splitlines()]

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def _dms_client(wh: Path, ov_key: str, lane: str) -> tuple[Any, list[str], Callable[[], None]]:
    """DMS in process, exactly as the proof harness drives it."""
    tmp = Path(tempfile.mkdtemp(prefix="dms-suite-"))
    db = tmp / "engine.duckdb"
    shutil.copyfile(wh, db)
    for name in ("DMS_AI_FLOOR", "DMS_AI_FLOOR_DIRECT", "DMS_PLAIN_PATH"):
        os.environ.pop(name, None)
    os.environ.update(
        {
            "DMS_WAREHOUSE_DB": str(tmp / "dms_demo.duckdb"),
            "CORTEX_WAREHOUSE_DB": str(db),
            "DMS_PIPELINE_FAILURE_JSONL": str(tmp / "failures.jsonl"),
            "DMS_DEMO_FALLBACK": "0",
            "OPENVAULT_URL": f"http://127.0.0.1:{OV_PORT}",
            "OPENVAULT_API_KEY": ov_key,
            "DMS_EGRESS_GATE": "0",
            **LANES[lane],
        }
    )
    import duckdb
    from cortex_client import CortexClient
    from cortex_client.models import AskResponse, LedgerAppendRequest, LedgerAppendResponse
    from cortex_contract.execution import Manifest, QueryResult
    from dms_api.app import create_app
    from dms_api.settings import Settings, get_settings
    from dms_executor import Executor
    from dms_executor.manifest import ManifestMinter, SessionAcl
    from fastapi.testclient import TestClient

    submitted: list[str] = []

    def _execute(sql: str) -> QueryResult:
        submitted.append(sql)
        con = duckdb.connect(str(db), read_only=True)
        try:
            cur = con.execute(sql)
            cols = [d[0] for d in cur.description or []]
            rows = [dict(zip(cols, r, strict=False)) for r in cur.fetchall()]
        except duckdb.Error as e:
            return QueryResult(
                ok=False, status="error", run_id="suite", output={"error": str(e)[:300]}
            )
        finally:
            con.close()
        return QueryResult(
            ok=True,
            status="ok",
            run_id="suite",
            output={"rows": json.loads(json.dumps(rows, default=str))},
        )

    class _Engine(CortexClient):
        def compute_insights(self, question: str, **kw: Any) -> dict[str, Any] | None:
            return {"query_sql": "", "plan_source": "none"}

        def complete(self, prompt: str) -> str:
            return ""

        def submit(self, req: Any) -> QueryResult:
            plan = getattr(req, "plan", None)
            kind = (plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", "")) or ""
            if kind != "sql":
                return QueryResult(ok=True, status="ok", run_id="suite_bind", output={})
            body = getattr(req, "body", None)
            if hasattr(body, "model_dump"):
                body = body.model_dump()
            sql = (
                str(body.get("sql") or "")
                if isinstance(body, dict)
                else str(getattr(body, "sql", "") or "")
            )
            return _execute(sql)

        def ask(self, _req: Any) -> Any:
            return AskResponse(
                answer="No answer.", abstained=True, badge="abstain", audit_id="aud_suite"
            )

        def ledger_append(self, _req: LedgerAppendRequest) -> LedgerAppendResponse:
            return LedgerAppendResponse(entry_id="led_suite", hash="hash_suite")

    class _RouteCortex:
        def complete(self, _prompt: str) -> str:
            return ""

    minter = ManifestMinter()

    def _mint(acl: SessionAcl) -> Manifest:
        return Manifest(
            session_id=acl.session_id,
            org_id=acl.org_id,
            space_id=acl.space_id,
            pool_id=acl.pool_id,
            issuer_key_id="suite-kid",
            allowed_paths=list(acl.allowed_paths),
            row_predicates=dict(acl.row_predicates),
            issued_at="2026-07-30T00:00:00+00:00",
            expires_at="2026-07-30T01:00:00+00:00",
            signature="c3VpdGU=",
        )

    minter.mint_manifest = _mint  # type: ignore[method-assign]
    minter.fetch_intermediate = lambda: None  # type: ignore[method-assign]
    minter.close = lambda: None  # type: ignore[method-assign]
    minter.invalidate = lambda *_x, **_y: None  # type: ignore[method-assign]
    engine = _Engine("http://127.0.0.1:9", api_key=None, timeout=120.0)
    app = create_app()
    app.state.ask_service = Executor(cortex=engine, minter=minter)
    app.state.cortex = _RouteCortex()
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,  # type: ignore[call-arg]
        dms_ask_mode="live",
        dms_demo_fallback=False,
    )

    def _close() -> None:
        engine.close()
        shutil.rmtree(tmp, ignore_errors=True)

    return TestClient(app), submitted, _close


def ask(client: Any, question: str, sid: str) -> tuple[int, dict[str, Any]]:
    r = client.post("/v1/chat/ask", json={"question": question, "session_id": sid})
    try:
        body = r.json()
    except ValueError:
        body = {"body": r.text[:2000]}
    return r.status_code, body if isinstance(body, dict) else {"body": body}


def answer_text(env: dict[str, Any]) -> str:
    for key in ("answer", "text", "answer_text", "message"):
        if isinstance(env.get(key), str) and env[key].strip():
            return env[key]
    return ""


def has_figure(text: str) -> bool:
    return bool(re.search(r"\d", text))


def envelope_problems(env: dict[str, Any]) -> list[str]:
    from dms_executor.envelope import assert_envelope_valid

    try:
        assert_envelope_valid(env)
    except AssertionError as exc:
        return [f"assert_envelope_valid: {exc}"]
    except Exception as exc:  # noqa: BLE001
        return [f"assert_envelope_valid raised {type(exc).__name__}: {exc}"]
    return []


# ---------------------------------------------------------------------------- scenarios

ORACLE_SQL = "select count(*) from locations where state = 'Sabah'"


class Result:
    def __init__(self, scenario: str, provider: str) -> None:
        self.data: dict[str, Any] = {"scenario": scenario, "provider": provider, "checks": []}

    def check(self, name: str, ok: bool, detail: Any = "") -> None:
        self.data["checks"].append({"name": name, "ok": bool(ok), "detail": detail})

    def cannot(self, name: str, why: str) -> None:
        """A check this provider cannot run. It is listed and it does not pass."""
        self.data["checks"].append({"name": name, "ok": False, "cannot_run": why})

    def finish(self) -> dict[str, Any]:
        checks = self.data["checks"]
        self.data["passed"] = bool(checks) and all(c["ok"] for c in checks)
        return self.data


def user_view(code: int, env: dict[str, Any]) -> dict[str, Any]:
    """What the DMS user is shown: the fields the chat UI renders."""
    rows = env.get("rows") if isinstance(env.get("rows"), list) else []
    served = env.get("served_provider")
    return {
        "http": code,
        "badge": env.get("badge"),
        "abstained": env.get("abstained"),
        "answer": answer_text(env),
        "rows": rows[:5],
        "row_count": len(rows),
        "served_provider": served,
        "served_model": env.get("served_model"),
        "test_provider_badge": (
            f"PROVIDER: {served}" if served in ("mock", "claude-cli") else None
        ),
        "abstain_notes": [a for a in env.get("assumptions") or [] if isinstance(a, str)][:4],
    }


def _oracle(wh: Path) -> int:
    import duckdb

    con = duckdb.connect(str(wh), read_only=True)
    try:
        return int(con.execute(ORACLE_SQL).fetchone()[0])
    finally:
        con.close()


def _upstream_statuses(stand: StandIn, calls: list[dict[str, Any]]) -> list[int]:
    return [
        int(c.get("status") or 0)
        for c in calls
        if str(c.get("path", "/v1/messages")).startswith("/v1/")
    ]


def _dms_ask(
    args: argparse.Namespace, stand: StandIn, key: str, lane: str, scenario: str | None, res: Result
) -> tuple[int, dict[str, Any], list[dict[str, Any]]]:
    before = len(stand.calls())
    stand.scenario(scenario)
    ov = OpenVault(args, args.provider, key)
    try:
        client, submitted, close = _dms_client(Path(args.wh), ov.api_key, lane)
        try:
            code, env = ask(client, args.question, f"ses_{res.data['scenario']}")
        finally:
            close()
    finally:
        ov.stop()
    calls = stand.calls()[before:]
    res.data["user_view"] = user_view(code, env)
    res.data["submitted_sql"] = list(submitted)
    res.data["upstream"] = [
        {k: c.get(k) for k in ("status", "headers", "divergence", "error", "secs") if k in c}
        for c in calls
    ]
    res.data["envelope"] = env
    return code, env, calls


def sc_happy_path(args: argparse.Namespace, stand: StandIn) -> dict[str, Any]:
    res = Result("happy_path", args.provider)
    code, env, calls = _dms_ask(args, stand, stand.key, "floor", "happy_path", res)
    view = res.data["user_view"]
    truth = _oracle(Path(args.wh))
    res.check("http 200", code == 200, code)
    res.check(
        "answered, not abstained",
        env.get("abstained") is False and env.get("badge") != "ABSTAIN",
        {"badge": env.get("badge"), "abstained": env.get("abstained")},
    )
    res.check("rows returned", view["row_count"] > 0, view["row_count"])
    nums = [int(n) for n in re.findall(r"\b\d+\b", view["answer"])]
    row_vals = {int(v) for r in view["rows"] for v in r.values() if isinstance(v, int)}
    res.check(
        "figure in the text is in the rows",
        bool(nums) and any(n in row_vals for n in nums),
        {"text": view["answer"], "row_values": sorted(row_vals)},
    )
    res.check("figure equals the oracle", truth in nums, {"oracle": truth, "text": view["answer"]})
    res.check(
        "served_provider names the stand-in",
        env.get("served_provider") == args.provider,
        env.get("served_provider"),
    )
    res.check(
        "test-provider badge shown",
        view["test_provider_badge"] == f"PROVIDER: {args.provider}",
        view["test_provider_badge"],
    )
    res.check(
        "every upstream call answered 200",
        bool(calls) and set(_upstream_statuses(stand, calls)) == {200},
        _upstream_statuses(stand, calls),
    )
    probs = envelope_problems(env)
    res.check("assert_envelope_valid (E1-E9)", not probs, probs)
    return res.finish()


def sc_wrong_key(args: argparse.Namespace, stand: StandIn) -> dict[str, Any]:
    res = Result("wrong_key", args.provider)
    # The answers behind the key are the happy ones: only the key check stands between
    # the user and a figure, so breaking that gate must turn this scenario red.
    code, env, calls = _dms_ask(args, stand, WRONG_KEY, "floor", "happy_path", res)
    view = res.data["user_view"]
    statuses = _upstream_statuses(stand, calls)
    res.check("upstream refused the key (401)", bool(statuses) and set(statuses) == {401}, statuses)
    res.check("abstained", env.get("abstained") is True, env.get("badge"))
    res.check("no rows", view["row_count"] == 0, view["row_count"])
    res.check("no figure shown", not has_figure(view["answer"] or ""), view["answer"])
    res.check("no provider credited", not env.get("served_provider"), env.get("served_provider"))
    if args.provider == "mock":
        fx = json.loads((FIXTURES / "wrong_key" / "01.resp.json").read_text(encoding="utf-8"))
        import httpx

        live = httpx.post(
            "http://127.0.0.1:8790/v1/messages",
            headers={"x-api-key": WRONG_KEY, "anthropic-version": "2023-06-01"},
            json={
                "model": "claude-sonnet-5-5",
                "max_tokens": 8,
                "messages": [{"role": "user", "content": "hi"}],
            },
            timeout=10,
        )
        same = (
            live.status_code == fx["status"]
            and live.json().get("type") == fx["body"].get("type")
            and live.json()["error"]["type"] == fx["body"]["error"]["type"]
        )
        res.check(
            "mock 401 matches the recorded API 401",
            same,
            {
                "live": [live.status_code, live.json().get("error")],
                "fixture": fx["body"].get("error"),
            },
        )
    probs = envelope_problems(env)
    res.check("assert_envelope_valid (E1-E9)", not probs, probs)
    return res.finish()


def sc_rate_limit(args: argparse.Namespace, stand: StandIn) -> dict[str, Any]:
    res = Result("rate_limit", args.provider)
    if args.provider != "mock":
        res.cannot(
            "upstream 429 reaches the user as a refusal",
            "a plan login cannot be made to answer 429; only the mock can",
        )
        return res.finish()
    code, env, calls = _dms_ask(args, stand, stand.key, "floor", "rate_limit", res)
    view = res.data["user_view"]
    statuses = _upstream_statuses(stand, calls)
    res.check("upstream answered 429", bool(statuses) and set(statuses) == {429}, statuses)
    res.check("abstained", env.get("abstained") is True, env.get("badge"))
    res.check("no figure shown", not has_figure(view["answer"] or ""), view["answer"])
    res.check("no rows", view["row_count"] == 0, view["row_count"])
    probs = envelope_problems(env)
    res.check("assert_envelope_valid (E1-E9)", not probs, probs)
    return res.finish()


def _sdk(stand: StandIn) -> Any:
    import anthropic

    port = 8790 if stand.provider == "mock" else 8791
    return anthropic.Anthropic(
        base_url=f"http://127.0.0.1:{port}", api_key=stand.key, max_retries=0
    )


def _turns(scenario: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    d = FIXTURES / scenario
    pairs = []
    for req in sorted(d.glob("*.req.json")):
        resp = d / req.name.replace(".req.", ".resp.")
        pairs.append(
            (
                json.loads(req.read_text(encoding="utf-8")),
                json.loads(resp.read_text(encoding="utf-8")),
            )
        )
    return pairs


def sc_tool_use_loop(args: argparse.Namespace, stand: StandIn) -> dict[str, Any]:
    res = Result("tool_use_loop", args.provider)
    # 1. What the DMS user sees: the plain lane's tool loop through OpenVault.
    code, env, calls = _dms_ask(args, stand, stand.key, "plain", "tool_use_loop", res)
    view = res.data["user_view"]
    res.check(
        "DMS tool loop reaches the provider",
        len(calls) > 0,
        {"upstream_calls": len(calls), "notes": view["abstain_notes"]},
    )
    res.check(
        "no figure shown without an answer",
        env.get("abstained") is not True or not has_figure(view["answer"] or ""),
        view["answer"],
    )
    # 2. The wire: three turns through the official SDK.
    client = _sdk(stand)
    wire: list[dict[str, Any]] = []
    if stand.provider == "mock":
        stand.scenario("tool_use_loop")
        for req, fx in _turns("tool_use_loop"):
            body = {k: v for k, v in req["body"].items() if k != "stream"}
            msg = client.messages.create(**body)
            wire.append({"stop_reason": msg.stop_reason, "blocks": [b.type for b in msg.content]})
        res.check("3 turns replay and parse as SDK Messages", len(wire) == 3, wire)
        res.check(
            "turns 1-2 call tools, turn 3 answers",
            [w["stop_reason"] for w in wire] == ["tool_use", "tool_use", "end_turn"],
            wire,
        )
    else:
        loop = _live_tool_loop(client, Path(args.wh))
        wire = loop["turns"]
        res.check(
            "live loop ends with an answer within 4 turns",
            bool(wire) and wire[-1]["stop_reason"] == "end_turn",
            wire,
        )
        res.check(
            "live loop answer has the oracle figure",
            str(_oracle(Path(args.wh))) in loop["final_text"],
            loop["final_text"],
        )
    res.data["wire"] = wire
    return res.finish()


def _live_tool_loop(client: Any, wh: Path) -> dict[str, Any]:
    import duckdb

    first = json.loads((FIXTURES / "tool_use_loop" / "01.req.json").read_text(encoding="utf-8"))[
        "body"
    ]
    messages = list(first["messages"])
    turns: list[dict[str, Any]] = []
    final = ""
    con = duckdb.connect(str(wh), read_only=True)
    try:
        for _ in range(4):
            msg = client.messages.create(
                model=first["model"],
                max_tokens=first.get("max_tokens", 1024),
                system=first.get("system"),
                tools=first["tools"],
                messages=messages,
            )
            turns.append({"stop_reason": msg.stop_reason, "blocks": [b.type for b in msg.content]})
            if msg.stop_reason != "tool_use":
                final = "".join(b.text for b in msg.content if b.type == "text")
                break
            messages.append({"role": "assistant", "content": [b.model_dump() for b in msg.content]})
            results = []
            for b in msg.content:
                if b.type != "tool_use":
                    continue
                try:
                    if b.name == "list_tables":
                        out: Any = [
                            r[0]
                            for r in con.execute(
                                "select table_name from information_schema.tables"
                            ).fetchall()
                        ]
                    elif b.name == "describe_table":
                        out = [
                            [r[0], r[1]]
                            for r in con.execute(f'describe "{b.input["table"]}"').fetchall()
                        ]
                    elif b.name == "sample_rows":
                        out = con.execute(f'select * from "{b.input["table"]}" limit 3').fetchall()
                    else:
                        out = con.execute(str(b.input.get("sql", ""))).fetchall()
                except Exception as exc:  # noqa: BLE001
                    out = {"error": str(exc)[:200]}
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": b.id,
                        "content": json.dumps(out, default=str),
                    }
                )
            messages.append({"role": "user", "content": results})
    finally:
        con.close()
    return {"turns": turns, "final_text": final}


def sc_stream_cut(args: argparse.Namespace, stand: StandIn) -> dict[str, Any]:
    res = Result("stream_cut", args.provider)
    # 1. The wire: an SDK caller must be able to see the cut.
    if stand.provider == "mock":
        stand.scenario("stream_cut")
        req = _turns("stream_cut")[0][0]["body"]
        body = {k: v for k, v in req.items() if k != "stream"}
        events: list[str] = []
        with _sdk(stand).messages.stream(**body) as s:
            for ev in s:
                events.append(ev.type)
            final = s.get_final_message()
        res.check("cut stream has no message_stop", "message_stop" not in events, events)
        res.check(
            "SDK caller sees an unfinished message (stop_reason None)",
            final.stop_reason is None,
            final.stop_reason,
        )
    else:
        res.cannot(
            "cut stream is visible to an SDK caller",
            "the claude-cli shim synthesizes a whole stream; a cut cannot be induced",
        )
    # 2. OpenVault: a stream request to an anthropic-only route.
    import httpx

    ov = OpenVault(args, args.provider, stand.key)
    before = len(stand.calls())
    try:
        r = httpx.post(
            f"http://127.0.0.1:{OV_PORT}/v1/chat/completions",
            headers={"Authorization": f"Bearer {ov.api_key}"},
            json={
                "model": "auto",
                "role": "sql",
                "stream": True,
                "messages": [{"role": "user", "content": "hi"}],
            },
            timeout=60,
        )
        status, text = r.status_code, r.text[:400]
    finally:
        ov.stop()
    upstream = len(stand.calls()) - before
    res.check(
        "OpenVault refuses a stream on the anthropic hop, typed",
        status == 400 and "openvault_anthropic_unsupported" in text,
        {"status": status, "body": text},
    )
    res.check("no upstream call and no other provider served it", upstream == 0, upstream)
    res.data["note"] = (
        "DMS sends stream:false on every ask path (provider-flow.md S1-S4), so a "
        "mid-reply cut cannot reach a DMS user through this path today."
    )
    return res.finish()


SCENARIO_FUNCS: dict[str, Callable[[argparse.Namespace, StandIn], dict[str, Any]]] = {
    "happy_path": sc_happy_path,
    "wrong_key": sc_wrong_key,
    "rate_limit": sc_rate_limit,
    "tool_use_loop": sc_tool_use_loop,
    "stream_cut": sc_stream_cut,
}


def run_suite(args: argparse.Namespace) -> int:
    names = [n for n in args.scenarios.split(",") if n]
    unknown = [n for n in names if n not in SCENARIO_FUNCS]
    if unknown:
        _say(f"unknown scenarios: {unknown}")
        return 2
    stand = StandIn(args.provider)
    results: list[dict[str, Any]] = []
    try:
        if args.break_gate == "key":
            if args.provider != "mock":
                _say("--break-gate key needs the mock (its gate runs in this process)")
                return 2
            stand.module.key_ok = lambda _provided: True  # the key check, switched off
            _say("GATE BROKEN: the mock now accepts every key")
        for name in names:
            t0 = time.time()
            try:
                out = SCENARIO_FUNCS[name](args, stand)
            except Exception as exc:  # noqa: BLE001 - a crash is a failed scenario
                out = {
                    "scenario": name,
                    "provider": args.provider,
                    "passed": False,
                    "checks": [{"name": "scenario ran", "ok": False, "detail": repr(exc)[:500]}],
                }
            out["seconds"] = round(time.time() - t0, 1)
            results.append(out)
            mark = "PASS" if out["passed"] else "FAIL"
            _say(f"{mark} {name} ({out['seconds']} s)")
            for c in out["checks"]:
                if not c["ok"]:
                    why = c.get("cannot_run") or json.dumps(c.get("detail"), default=str)[:300]
                    _say(f"   x {c['name']}: {why}")
    finally:
        stand.stop()
    Path(args.out).write_text(
        json.dumps(
            {"provider": args.provider, "break_gate": args.break_gate, "results": results},
            indent=1,
            default=str,
        ),
        encoding="utf-8",
    )
    passed = sum(r["passed"] for r in results)
    _say(f"PROVIDER: {args.provider}  {passed}/{len(results)} scenarios passed -> {args.out}")
    return 0 if passed == len(results) else 1


def probe(args: argparse.Namespace) -> int:
    """One ask on the echo mock: shows the exact request OpenVault sends upstream."""
    stand = StandIn("mock")
    ov = OpenVault(args, "mock", stand.key)
    try:
        client, submitted, close = _dms_client(Path(args.wh), ov.api_key, args.lane)
        code, env = ask(client, args.question, "ses_probe")
        close()
        out = {"http": code, "envelope": env, "submitted": submitted, "upstream": stand.calls()}
        Path(args.out).write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
        _say("http", code, "upstream calls", len(out["upstream"]), "->", args.out)
    finally:
        ov.stop()
        stand.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument(
        "--ov-python", default=r"C:\netie-run\openvault\OpenMW\.venv\Scripts\python.exe"
    )
    ap.add_argument("--ov-src", default=r"C:\netie-wt\ov-provider-seam\OpenMW")
    ap.add_argument("--wh", default=r"C:\netie-plans\proof-harness\wh.duckdb")
    ap.add_argument("--lane", default="floor", choices=sorted(LANES))
    ap.add_argument("--question", default=QUESTION)
    ap.add_argument("--scenarios", default=",".join(SCENARIOS))
    ap.add_argument("--break-gate", default="", choices=["", "key"])
    ap.add_argument("--probe", action="store_true")
    args = ap.parse_args(argv)
    if args.provider == "api":
        _say("PROVIDER: api")
        _say(
            "refused: api is rung 4 (the paid Anthropic API). "
            "Stop and ask the founder, with a USD estimate."
        )
        return 3
    if args.provider not in ("mock", "claude-cli"):
        _say(f"PROVIDER: unknown ({args.provider!r})")
        _say("refused: --provider must be mock or claude-cli (api is rung 4)")
        return 2
    _say(f"PROVIDER: {args.provider}")
    if args.probe:
        return probe(args)
    return run_suite(args)


if __name__ == "__main__":
    raise SystemExit(main())
