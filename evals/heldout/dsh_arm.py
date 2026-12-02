"""Official DeepSeek Harness bake-off arm. Isolated home. OpenVault only.

Stub uses canned sql/decision. Live launches pinned dsh (SDK extra or PATH
binary) with a SQL MCP plugin and a process-local translator when OpenVault
routes on role. Apps and packages do not import this module.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from evals.heldout.arms import parse_reply, reject_route_fields, sql_from_reply
from evals.heldout.cost import split_cost
from evals.heldout.gold import execute_readonly, locate_db
from evals.heldout.rca import ROW_CAP, scrub

Complete = Callable[[str, Mapping[str, Any]], Mapping[str, Any]]
Post = Callable[[str, dict[str, Any], dict[str, str]], tuple[int, Any]]

# PyPI 0.2.3a3 == npm 0.2.3-alpha.3 == tag dsh-v0.2.3-alpha.3 (841f76d3c519).
DSH_SDK_PIN = "0.2.3a3"
DSH_NPM_PIN = "0.2.3-alpha.3"
DSH_SOURCE_TAG = "dsh-v0.2.3-alpha.3"
DSH_SOURCE_COMMIT = "841f76d3c519"
DSH_PROVIDER = "openvault"
_DRIVER_MISS = f"FAIL missing dsh driver: deepseek-harness-sdk=={DSH_SDK_PIN} or dsh on PATH"
_REPO = Path(__file__).resolve().parents[2]
_PROMPT = (
    "You are the analyst for this Space. "
    "Use only the SQL tools list_tables, describe, and run_sql. "
    "The harness executes SQL, caps the rows, and checks the grant. "
    "Use only tables in <schema>. Refuse ungranted tables. Do not use bash, "
    "files, or the web. After tools finish, reply with JSON keys decision and sql. "
    "decision is answer, refusal, or ask_back. sql is empty on refusal or ask_back. "
    "Do not state a figure."
)


class DshMissing(RuntimeError):
    """SDK extra and PATH binary are both absent. Message names packages, not values."""


def dsh_driver_status() -> str:
    """``sdk``, ``binary``, or empty. Does not import the runtime."""
    if importlib.util.find_spec("deepseek_harness") is not None:
        return "sdk"
    if shutil.which("dsh"):
        return "binary"
    return ""


def rewrite_chat_body(body: Mapping[str, Any], role: str) -> dict[str, Any]:
    """Keep messages. Inject the bake-off role. Drop model and other route fields."""
    messages = body.get("messages") if isinstance(body.get("messages"), list) else []
    out: dict[str, Any] = {"role": role, "messages": list(messages)}
    reject_route_fields(out)
    return out


def probe_needs_translator(env: Mapping[str, str]) -> tuple[bool, str]:
    """OpenVault in this product routes on role. A models list means a plain gateway."""
    base = str(env.get("OPENVAULT_URL") or "").rstrip("/")
    if not base:
        return True, "role_route"
    url = base + "/v1/models"
    try:
        request = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(request, timeout=5) as response:
            if int(response.status) == 200:
                return False, "models_list"
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        pass
    return True, "role_route"


def _execute(
    db_root: Any,
    item: Mapping[str, Any],
    sql: str,
) -> tuple[list[tuple[Any, ...]] | None, str | None]:
    try:
        db_path = locate_db(db_root, str(item.get("db_id") or ""))
    except Exception:
        return None, "db_missing"
    return execute_readonly(db_path, sql)


def _xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def write_patch(
    path: Path,
    *,
    base_url: str,
    role: str,
    state_path: Path,
    home: Path,
) -> None:
    """Isolated profile overlay. apiKeyEnv is the name OPENVAULT_API_KEY, never a value."""
    del home
    command = json.dumps(sys_executable(), ensure_ascii=True)
    args = json.dumps(["-m", "evals.heldout.dsh_sql"], ensure_ascii=True)
    state = json.dumps(str(state_path), ensure_ascii=True)
    py_path = json.dumps(str(_REPO), ensure_ascii=True)
    cwd = json.dumps(str(_REPO), ensure_ascii=True)
    model = json.dumps(role, ensure_ascii=True)
    url = json.dumps(base_url.rstrip("/"), ensure_ascii=True)
    text = f"""
- id: session-log-deepseek
  config:
    enabled: false
- id: tool-bash
  disabled: true
- id: tool-pwsh
  disabled: true
- id: bash-sandbox
  disabled: true
- id: tool-web
  disabled: true
  config:
    search: false
    fetch: false
- id: sandbox-policy
  config:
    mode: read-only
- id: llm-pi-ai
  config:
    providers:
      {DSH_PROVIDER}:
        displayName: OpenVault
        apiKeyEnv: OPENVAULT_API_KEY
        api: openai-completions
        baseURL: {url}
        models:
          - id: {role}
- id: agent-default-model
  config:
    provider: {DSH_PROVIDER}
    model: {model}
- insert:
    - id: mcp-sql
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: sql
        transport: stdio
        command: {command}
        args: {args}
        env:
          DSH_SQL_STATE: {state}
          PYTHONPATH: {py_path}
        cwd: {cwd}
        failOnStartupError: true
        toolLoading: eager
"""
    path.write_text(text.strip() + "\n", encoding="utf-8")


def sys_executable() -> str:
    import sys

    return sys.executable


def _walk_tools(blob: Any, found: list[dict[str, Any]]) -> None:
    if isinstance(blob, dict):
        name = blob.get("name") or blob.get("toolName") or blob.get("tool")
        if isinstance(name, str):
            short = name.split("__")[-1]
            if short in {"list_tables", "describe", "run_sql"}:
                entry: dict[str, Any] = {"name": short}
                args = blob.get("arguments") or blob.get("input") or blob.get("args") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {}
                if isinstance(args, dict) and isinstance(args.get("sql"), str):
                    entry["sql"] = args["sql"]
                if isinstance(blob.get("sql"), str):
                    entry["sql"] = blob["sql"]
                text = blob.get("text") or blob.get("content")
                if isinstance(text, str) and "ungranted" in text.casefold():
                    entry["refused"] = True
                found.append(entry)
        for value in blob.values():
            _walk_tools(value, found)
    elif isinstance(blob, list):
        for item in blob:
            _walk_tools(item, found)


def extract_tools(blob: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    _walk_tools(blob, found)
    return found


def parse_headless_json(stdout: str) -> dict[str, Any]:
    events: list[Any] = []
    text = ""
    for line in stdout.splitlines():
        raw = line.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        events.append(obj)
        if not isinstance(obj, dict):
            continue
        if isinstance(obj.get("final_response"), str) and obj["final_response"].strip():
            text = obj["final_response"]
        content = obj.get("content") or obj.get("text")
        if obj.get("type") in {"assistant", "assistant/message"} and isinstance(content, str):
            text = content
    if not events and stdout.strip().startswith("{"):
        try:
            obj = json.loads(stdout)
        except json.JSONDecodeError:
            obj = None
        if isinstance(obj, dict):
            return {
                "final_response": str(obj.get("final_response") or ""),
                "events": [obj],
            }
    return {"final_response": text, "events": events}


def _stages_from_tools(tools: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    stages: list[dict[str, str]] = [{"stage": "plan"}]
    sql_n = 0
    for tool in tools:
        name = str(tool.get("name") or "")
        if name in {"list_tables", "describe"}:
            stages.append({"stage": "tool", "name": name})
        elif name == "run_sql":
            sql_n += 1
            stages.append({"stage": "repair" if sql_n > 1 else "sql"})
            stages.append({"stage": "execute"})
    stages.append({"stage": "answer"})
    return stages


def _decision_and_sql(
    final_text: str,
    tools: Sequence[Mapping[str, Any]],
) -> tuple[str, str]:
    parsed = parse_reply({"content": final_text})
    sql = ""
    refused = False
    for tool in tools:
        if tool.get("name") == "run_sql" and isinstance(tool.get("sql"), str):
            if tool.get("refused"):
                refused = True
                continue
            sql = str(tool["sql"])
        if tool.get("refused"):
            refused = True
    sql = sql or parsed["sql"] or sql_from_reply({"content": final_text})
    if parsed["decision"]:
        return parsed["decision"], sql
    if refused and not sql:
        return "refusal", sql
    if sql:
        return "answer", sql
    return "missed", sql


def launch_dsh(
    *,
    prompt: str,
    home: Path,
    patch: Path,
    cwd: Path,
    role: str,
    env: Mapping[str, str],
    session_id: str,
) -> Mapping[str, Any]:
    """Official dsh only. Tests monkeypatch this. No OpenVault POST here."""
    driver = dsh_driver_status()
    if driver == "sdk":
        return _launch_sdk(
            prompt=prompt,
            home=home,
            patch=patch,
            cwd=cwd,
            role=role,
            env=env,
            session_id=session_id,
        )
    if driver == "binary":
        return _launch_binary(
            prompt=prompt,
            home=home,
            patch=patch,
            cwd=cwd,
            env=env,
        )
    raise DshMissing(_DRIVER_MISS)


def _child_env(env: Mapping[str, str], home: Path) -> dict[str, str]:
    child = {str(key): str(value) for key, value in env.items() if str(key) != "DEEPSEEK_API_KEY"}
    child.pop("DEEPSEEK_API_KEY", None)
    child["DSH_HOME"] = str(home)
    child["DSH_PERMISSION_MODE"] = "read-only"
    return child


def _launch_sdk(
    *,
    prompt: str,
    home: Path,
    patch: Path,
    cwd: Path,
    role: str,
    env: Mapping[str, str],
    session_id: str,
) -> Mapping[str, Any]:
    from deepseek_harness import DeepSeekHarness

    child = _child_env(env, home)
    with DeepSeekHarness(
        dsh_home=str(home.resolve()),
        cwd=str(cwd.resolve()),
        profile="sdk-minimal",
        patches=(str(patch.resolve()),),
        provider=DSH_PROVIDER,
        model=role,
        env=child,
    ) as harness:
        result = harness.run(prompt, session_id=session_id)
    events = list(getattr(result, "events", None) or [])
    return {
        "final_response": str(getattr(result, "final_response", "") or ""),
        "finish_reason": getattr(result, "finish_reason", None),
        "events": events,
        "driver": "sdk",
    }


def _launch_binary(
    *,
    prompt: str,
    home: Path,
    patch: Path,
    cwd: Path,
    env: Mapping[str, str],
) -> Mapping[str, Any]:
    child = _child_env(env, home)
    completed = subprocess.run(
        [
            "dsh",
            "--profile",
            "headless",
            "--json",
            "--patch",
            str(patch),
            prompt,
        ],
        cwd=str(cwd),
        env=child,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if completed.returncode != 0:
        err = scrub(completed.stderr or completed.stdout or "dsh_failed")
        raise RuntimeError("dsh binary failed: " + err[:300])
    parsed = parse_headless_json(completed.stdout or "")
    parsed["driver"] = "binary"
    return parsed


class _Translator(ThreadingHTTPServer):
    role: str = ""
    ov_url: str = ""
    post: Post | None = None
    key: str = ""
    parts: list[tuple[str, float | None]]


class _TranslatorHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        del format, args

    def do_POST(self) -> None:  # noqa: N802
        server = self.server
        assert isinstance(server, _Translator)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            body = {}
        if not isinstance(body, dict):
            body = {}
        forwarded = rewrite_chat_body(body, server.role)
        headers: dict[str, str] = {}
        if server.key:
            headers["Authorization"] = "Bearer " + server.key
        post = server.post
        if post is None:
            status, reply = 502, {"error": "translator"}
        else:
            status, reply = post(server.ov_url, forwarded, headers)
        if isinstance(reply, dict):
            server.parts.extend(split_cost(reply))
        payload = json.dumps(reply, ensure_ascii=True).encode("utf-8")
        self.send_response(status if status else 502)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class DshLiveRunner:
    def __init__(self, role: str, env: Mapping[str, str], post: Post) -> None:
        self.role = role
        self.env = env
        self.post = post
        self.home: Path | None = None
        self.patch: Path | None = None
        self.state_path: Path | None = None
        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        self._httpd: _Translator | None = None
        self._thread: threading.Thread | None = None
        self.translator_needed = True
        self.translator_reason = "role_route"
        self.base_url = ""
        self.parts: list[tuple[str, float | None]] = []

    def start(self) -> None:
        if self.home is not None:
            return
        self.translator_needed, self.translator_reason = probe_needs_translator(self.env)
        ov = str(self.env.get("OPENVAULT_URL") or "").rstrip("/")
        if self.translator_needed:
            httpd = _Translator(("127.0.0.1", 0), _TranslatorHandler)
            httpd.role = self.role
            httpd.ov_url = ov + "/v1/chat/completions"
            httpd.post = self.post
            httpd.key = str(self.env.get("OPENVAULT_API_KEY") or "").strip()
            httpd.parts = []
            self._httpd = httpd
            self._thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            self._thread.start()
            self.base_url = f"http://127.0.0.1:{httpd.server_address[1]}/v1"
        else:
            self.base_url = ov + "/v1"
        self._tmpdir = tempfile.TemporaryDirectory(prefix="dsh-home-")
        self.home = Path(self._tmpdir.name)
        if self.home.resolve() == (Path.home() / ".dsh").resolve():
            raise RuntimeError("dsh home must not be ~/.dsh")
        self.state_path = self.home / "sql-state.json"
        self.patch = self.home / "bakeoff.patch.yml"
        write_patch(
            self.patch,
            base_url=self.base_url,
            role=self.role,
            state_path=self.state_path,
            home=self.home,
        )

    def close(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._tmpdir is not None:
            self._tmpdir.cleanup()
            self._tmpdir = None

    def run(self, item: Mapping[str, Any], schema: str, db_root: Any) -> dict[str, Any]:
        self.start()
        assert self.home is not None and self.patch is not None and self.state_path is not None
        try:
            db_path = locate_db(db_root, str(item.get("db_id") or ""))
        except Exception:
            db_path = Path()
        state = {
            "db": str(db_path),
            "granted": list(item.get("granted") or []),
            "ungranted": list(item.get("ungranted") or []),
            "row_cap": ROW_CAP,
        }
        self.state_path.write_text(json.dumps(state, ensure_ascii=True), encoding="utf-8")
        prompt = (
            _PROMPT
            + "\n<schema>\n"
            + _xml(schema)
            + "\n</schema>\n<ontology>\n"
            + _xml(str(item.get("ontology") or ""))
            + "\n</ontology>\n<question>\n"
            + _xml(str(item.get("question") or ""))
            + "\n</question>"
        )
        child_env = _child_env(self.env, self.home)
        raw = launch_dsh(
            prompt=prompt,
            home=self.home,
            patch=self.patch,
            cwd=_REPO,
            role=self.role,
            env=child_env,
            session_id=str(item.get("id") or "q"),
        )
        tools = extract_tools(raw)
        final_text = str(raw.get("final_response") or "")
        decision, sql = _decision_and_sql(final_text, tools)
        rows, err = (None, None)
        if sql and decision not in {"refusal", "ask_back"}:
            rows, err = _execute(db_root, item, sql)
            if err:
                rows = None
        parts = list(self.parts)
        if self._httpd is not None:
            parts.extend(self._httpd.parts)
            self._httpd.parts = []
            self.parts = []
        stages = _stages_from_tools(tools)
        payload = {
            "driver": raw.get("driver") or dsh_driver_status(),
            "pin": DSH_SDK_PIN,
            "npm": DSH_NPM_PIN,
            "tag": DSH_SOURCE_TAG,
            "commit": DSH_SOURCE_COMMIT,
            "translator": "role_wrap" if self.translator_needed else "unused",
            "translator_reason": self.translator_reason,
            "stages": stages,
            "tools": tools,
            "finish_reason": raw.get("finish_reason"),
        }
        return {
            "sql": sql,
            "decision": decision,
            "rows": rows,
            "exec_error": err or "",
            "repair_used": sum(1 for tool in tools if tool.get("name") == "run_sql") > 1,
            "schema": schema,
            "plan": "dsh",
            "plan_step": True,
            "parts": parts or split_cost({}),
            "payload": payload,
        }


def live_dsh_complete(role: str, env: Mapping[str, str], post: Post) -> Complete:
    """Bind a live runner. Model calls go through official dsh, not this complete."""
    runner = DshLiveRunner(role, env, post)

    def complete(step: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        del step, payload
        raise RuntimeError("dsh live uses the official driver, not OpenVault complete")

    complete._dsh_runner = runner  # type: ignore[attr-defined]
    return complete


def close_live_dsh(complete: Complete) -> None:
    runner = getattr(complete, "_dsh_runner", None)
    if runner is not None:
        runner.close()


def run_dsh(
    item: Mapping[str, Any],
    schema: str,
    complete: Complete,
    db_root: Any,
    role: str,
) -> dict[str, Any]:
    del role
    started = time.perf_counter()
    runner = getattr(complete, "_dsh_runner", None)
    if runner is not None:
        out = runner.run(item, schema, db_root)
        out["ms"] = (time.perf_counter() - started) * 1000
        return out
    if getattr(complete, "qid", None) is None:
        raise DshMissing(_DRIVER_MISS)
    payload = complete("sql", {"messages": []})
    parsed = parse_reply(payload)
    sql = parsed["sql"] or sql_from_reply(payload)
    decision = parsed["decision"] or ("answer" if sql else "")
    rows, err = (None, None)
    if sql and decision not in {"refusal", "ask_back"}:
        rows, err = _execute(db_root, item, sql)
        if err:
            rows = None
    stages = []
    if isinstance(payload, dict) and isinstance(payload.get("stages"), list):
        stages = list(payload["stages"])
    if not stages:
        stages = [{"stage": "sql"}, {"stage": "answer"}]
    return {
        "sql": sql,
        "decision": decision,
        "rows": rows,
        "exec_error": err or "",
        "repair_used": False,
        "schema": schema,
        "plan": "",
        "plan_step": True,
        "parts": split_cost(payload),
        "ms": (time.perf_counter() - started) * 1000,
        "payload": {
            "stages": stages,
            "stub": True,
            "pin": DSH_SDK_PIN,
            "npm": DSH_NPM_PIN,
            "tag": DSH_SOURCE_TAG,
            "commit": DSH_SOURCE_COMMIT,
        },
    }
