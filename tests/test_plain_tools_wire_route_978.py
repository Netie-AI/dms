"""PLAIN-TOOLS-WIRE-01 (#978), asserted on the ``POST /v1/chat/ask`` envelope.

``tests/test_plain_tools_wire_978.py`` checks the tool wire with ``run_plain`` and a
fake standing at ``post_chat``. This file goes one layer further out on both sides:
the ask enters at the route (CLAUDE.md rule 10a), and the fake stands at
``httpx.post``, so the bytes ``dms_core.ov_chat.post_chat`` really sends are what
gets checked. The fake answers like an OpenAI-compatible OpenVault hop: it returns
HTTP 400 for any request an OpenAI-compatible provider rejects (Anthropic tools,
``tool_choice {"type": "auto"}``, ``tool_use``/``tool_result`` blocks, a tool call
with no tool message) and otherwise replays a recorded OpenAI ``chat.completion``
body from ``tests/fixtures/plain_tools_wire_978/openai_replies.json``.

Two transports are covered, the two the plain path uses:

- OpenVault: ``OPENVAULT_URL`` + an ``ov_`` key, role ``sql`` in the body;
- the CLI shim demo path (``DMS_LLM_DIRECT=1``, #1007): loopback
  ``127.0.0.1:8091/v1/chat/completions``, no key, no ``role``, ``model`` set.

Each served case asserts the badge, the rendered text, the returned rows, the values
and ``sql_used``. Number-not-in-rows and the grant check are asserted on the same
route and wire, unchanged.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
from test_impossible_filter_zero_01 import _ask
from test_plain_tools_wire_978 import _wire_errors

FIXTURE = (
    Path(__file__).resolve().parent / "fixtures" / "plain_tools_wire_978" / "openai_replies.json"
)
OV_URL = "http://127.0.0.1:59978"
#: A placeholder in the ``ov_`` shape the client requires. Not a credential.
OV_KEY = "ov_fixture_978_not_a_key"
SHIM_CHAT = "http://127.0.0.1:8091/v1/chat/completions"
QUESTION = "How many shipments went with DHL MY?"
SQL = "SELECT COUNT(*) AS n FROM shipments WHERE carrier = 'DHL MY'"
LOOP_TOOLS = {"list_tables", "describe_table", "run_sql"}
ANTHROPIC_KEYS = ("input_schema", "tool_use", "tool_result")
#: ``_OpenAiHop.__call__`` takes ``json=`` as httpx does, which shadows the module.
_dumps = json.dumps


def _recorded() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _args(reply: dict[str, Any]) -> dict[str, Any]:
    call = reply["choices"][0]["message"]["tool_calls"][0]
    return json.loads(call["function"]["arguments"])


def _with_args(reply: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(reply)
    out["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = json.dumps(args)
    return out


class _OpenAiHop:
    """A strict OpenAI-compatible chat endpoint standing at ``httpx.post``."""

    def __init__(self, chat_url: str, replies: dict[str, dict[str, Any]]) -> None:
        self.chat_url = chat_url
        self.replies = replies
        self.bodies: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self.stages: list[str] = []
        self.rejected: list[list[str]] = []

    def __call__(self, url: str, *, headers: dict[str, str], json: Any, timeout: Any) -> Any:
        _ = timeout
        request = httpx.Request("POST", url)
        if str(url) != self.chat_url:
            raise httpx.ConnectError("not the chat endpoint under test", request=request)
        body = copy.deepcopy(json)
        self.bodies.append(body)
        self.headers.append(dict(headers))
        errors = _wire_errors(body)
        blob = _dumps(body)
        errors += [f"anthropic_{key}" for key in ANTHROPIC_KEYS if f'"{key}"' in blob]
        if errors:
            self.rejected.append(errors)
            return httpx.Response(
                400,
                json={"error": {"type": "invalid_request_error", "message": ",".join(errors)}},
                request=request,
            )
        names = [tool["function"]["name"] for tool in body.get("tools") or []]
        if LOOP_TOOLS & set(names):
            stage = "tool_loop"
        elif names == ["return_answer"]:
            stage = "compose"
        elif names == ["list_quantities"]:
            stage = "check"
        else:
            raise AssertionError(f"unexpected tool set {names}")
        self.stages.append(stage)
        return httpx.Response(200, json=copy.deepcopy(self.replies[stage]), request=request)


def _openvault(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_LLM_DIRECT", raising=False)
    monkeypatch.delenv("DMS_EGRESS_GATE", raising=False)
    monkeypatch.delenv("CORTEX_API_KEY", raising=False)
    monkeypatch.delenv("DMS_PLAIN_SKIP_COMPOSE", raising=False)
    monkeypatch.setenv("OPENVAULT_URL", OV_URL)
    monkeypatch.setenv("OPENVAULT_API_KEY", OV_KEY)


def _shim(monkeypatch: pytest.MonkeyPatch, *, compose: bool = True) -> None:
    """The CLI shim demo path. ``compose`` False keeps its default.

    Under ``DMS_LLM_DIRECT=1`` a one-cell result skips the compose call by default
    (``plain_path.skip_compose_enabled``). ``compose`` True pins
    ``DMS_PLAIN_SKIP_COMPOSE=0`` so the compose and check calls cross the shim
    wire too.
    """
    from dms_core.ov_chat import reset_direct_pool

    if compose:
        monkeypatch.setenv("DMS_PLAIN_SKIP_COMPOSE", "0")
    else:
        monkeypatch.delenv("DMS_PLAIN_SKIP_COMPOSE", raising=False)

    for name in (
        "OPENVAULT_URL",
        "OPENVAULT_API_KEY",
        "CORTEX_API_KEY",
        "DMS_TENANT_ID",
        "DMS_LLM_DIRECT_HOPS",
        "DMS_SHIM_POOL",
        "DMS_LLM_DIRECT_KEYS_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DMS_LLM_DIRECT", "1")
    reset_direct_pool()


def _plain_ask(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    hop: _OpenAiHop,
    *,
    question: str = QUESTION,
) -> Any:
    from dms_executor import plain_path

    monkeypatch.setenv("DMS_PLAIN_PATH", "1")
    monkeypatch.setattr(httpx, "post", hop)
    plain_path.reset_cache()
    try:
        asked = _ask(monkeypatch, tmp_path, asked=question, planted=[SQL])
    finally:
        plain_path.reset_cache()
    # The plain path answered: no Cortex door ran a statement.
    assert asked.executed == [], asked.executed
    return asked


def _truth(db: Path) -> list[dict[str, Any]]:
    con = duckdb.connect(str(db), read_only=True)
    try:
        cur = con.execute(SQL)
        cols = [str(c[0]) for c in cur.description or []]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    finally:
        con.close()


def _assert_served(asked: Any, hop: _OpenAiHop) -> None:
    env = asked.env
    truth = _truth(asked.db)
    recorded = _args(_recorded()["compose"])
    # The recorded figure is the real count in the demo warehouse; a drift in the
    # warehouse fails here, not as a silent abstain below.
    assert truth == [{"n": int(recorded["figures"][0])}], truth
    assert hop.rejected == [], hop.rejected
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "AI_SQL_RAN", env["badge"]
    assert env["rows"] == truth
    assert env["values"], env
    assert env["sql_used"] == SQL
    # The rendered text is the model's answer then its explanation, nothing else.
    assert env["text"] == f"{recorded['direct_answer']}\n\n{recorded['explanation']}", env["text"]
    assert str(truth[0]["n"]) in env["text"]
    assert hop.stages[0] == "tool_loop"
    assert "compose" in hop.stages


def _assert_openai_wire(hop: _OpenAiHop) -> None:
    first = hop.bodies[0]
    assert first["tool_choice"] == "auto"
    assert first["tools"], first
    for tool in first["tools"]:
        assert tool["type"] == "function"
        assert set(tool["function"]) >= {"name", "description", "parameters"}
        assert "input_schema" not in tool and "name" not in tool
    compose = hop.bodies[hop.stages.index("compose")]
    calls = [
        call["id"]
        for message in compose["messages"]
        if message["role"] == "assistant"
        for call in message.get("tool_calls") or []
    ]
    answered = [m["tool_call_id"] for m in compose["messages"] if m["role"] == "tool"]
    assert calls == answered == ["call_978_sql"], (calls, answered)
    tool_message = next(m for m in compose["messages"] if m["role"] == "tool")
    assert isinstance(tool_message["content"], str)


def test_openvault_hop_serves_the_answer_on_the_openai_wire(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _openvault(monkeypatch)
    hop = _OpenAiHop(OV_URL + "/v1/chat/completions", _recorded())

    asked = _plain_ask(monkeypatch, tmp_path, hop)

    _assert_served(asked, hop)
    _assert_openai_wire(hop)
    assert asked.env["served_model"] == "gpt-oss-120b"
    for body, headers in zip(hop.bodies, hop.headers, strict=True):
        # OpenVault routes by role; DMS names no model.
        assert body["role"] == "sql"
        assert "model" not in body
        assert headers["Authorization"] == f"Bearer {OV_KEY}"


def test_cli_shim_hop_serves_the_answer_on_the_openai_wire(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _shim(monkeypatch)
    replies = _recorded()
    for reply in replies.values():
        if isinstance(reply, dict):
            # What tools/cli_shim/server.py stamps on a reply (openai_completion).
            reply.update(
                model="claude-code/claude", served_provider="claude-code", served_model="claude"
            )
    hop = _OpenAiHop(SHIM_CHAT, replies)

    asked = _plain_ask(monkeypatch, tmp_path, hop)

    _assert_served(asked, hop)
    _assert_openai_wire(hop)
    assert asked.env["served_model"] == "claude"
    for body, headers in zip(hop.bodies, hop.headers, strict=True):
        # The shim picks the CLI by model; a loopback hop sends no key.
        assert body["model"] == "claude"
        assert "role" not in body
        assert "Authorization" not in headers


def test_cli_shim_default_skips_compose_and_serves_the_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The shim default: one tool-loop call on the OpenAI wire, the figure from the rows."""
    _shim(monkeypatch, compose=False)
    replies = _recorded()
    # The recording predates the declaration run_sql now requires (#1088). Without it
    # nothing says what the figure is, and the model is asked to word it.
    declared = {"measures": "shipments", "answers_question": True, "sentence": ""}
    loop = replies["tool_loop"]
    replies["tool_loop"] = _with_args(loop, {**_args(loop), **declared})
    hop = _OpenAiHop(SHIM_CHAT, replies)

    asked = _plain_ask(monkeypatch, tmp_path, hop)

    env = asked.env
    truth = _truth(asked.db)
    assert hop.rejected == [], hop.rejected
    assert hop.stages == ["tool_loop"], hop.stages
    assert hop.bodies[0]["tool_choice"] == "auto"
    assert all(tool["type"] == "function" for tool in hop.bodies[0]["tools"])
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "AI_SQL_RAN"
    assert env["rows"] == truth
    assert env["sql_used"] == SQL
    assert _numbers(env["text"]) == [truth[0]["n"]], env["text"]


def _numbers(text: str) -> list[float]:
    from dms_core.pii import NUMBER_LITERAL

    return [float(m.group(0).replace(",", "")) for m in NUMBER_LITERAL.finditer(text)]


@pytest.mark.parametrize("transport", ["openvault", "shim"])
def test_a_figure_not_in_the_rows_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, transport: str
) -> None:
    (_openvault if transport == "openvault" else _shim)(monkeypatch)
    replies = _recorded()
    real = int(_args(replies["compose"])["figures"][0])
    wrong = real + 977
    args = _args(replies["compose"])
    args["direct_answer"] = f"There are {wrong} shipments with DHL MY."
    args["figures"] = [wrong]
    replies["compose"] = _with_args(replies["compose"], args)
    replies["check"] = _with_args(replies["check"], {"quantities": [wrong]})
    chat = OV_URL + "/v1/chat/completions" if transport == "openvault" else SHIM_CHAT
    hop = _OpenAiHop(chat, replies)

    asked = _plain_ask(monkeypatch, tmp_path, hop)
    env = asked.env

    assert hop.rejected == [], hop.rejected
    assert "compose" in hop.stages
    text = str(env.get("text") or "")
    assert str(wrong) not in text, text
    assert str(wrong) not in json.dumps(env.get("values") or [])
    if not env["abstained"]:
        # The model's figure was refused; what is served is backed by the rows.
        truth = _truth(asked.db)
        assert env["rows"] == truth
        assert set(_numbers(text)) <= {float(truth[0]["n"])}, text


@pytest.mark.parametrize("transport", ["openvault", "shim"])
def test_an_ungranted_table_is_not_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, transport: str
) -> None:
    (_openvault if transport == "openvault" else _shim)(monkeypatch)
    # transactions is in the demo warehouse; the rig's Ops Space does not grant it.
    replies = _recorded()
    replies["tool_loop"] = _with_args(
        replies["tool_loop"], {"sql": "SELECT COUNT(*) AS n FROM transactions"}
    )
    chat = OV_URL + "/v1/chat/completions" if transport == "openvault" else SHIM_CHAT
    hop = _OpenAiHop(chat, replies)

    env = _plain_ask(monkeypatch, tmp_path, hop, question="How many transactions are there?").env

    assert hop.rejected == [], hop.rejected
    assert env["abstained"] is True, (env.get("badge"), env.get("text"))
    assert env["badge"] != "AI_SQL_RAN"
    assert env["rows"] == [] and env["values"] == []
    assert "transactions" in str(env.get("text") or ""), (
        env.get("text"),
        env.get("assumptions"),
        env.get("abstain_reason"),
        hop.stages,
        [m.get("content") for m in hop.bodies[-1]["messages"] if m["role"] == "tool"],
    )


def test_the_fake_hop_rejects_the_old_anthropic_wire() -> None:
    """The fake is strict: the pre-#978 request shape gets the live 400."""
    hop = _OpenAiHop("http://x/v1/chat/completions", _recorded())
    old = {
        "role": "sql",
        "messages": [
            {"role": "user", "content": "q"},
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "t1", "name": "run_sql", "input": {}}],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "[]"}],
            },
        ],
        "tools": [{"name": "run_sql", "description": "d", "input_schema": {"type": "object"}}],
        "tool_choice": {"type": "auto"},
    }
    reply = hop("http://x/v1/chat/completions", headers={}, json=old, timeout=1.0)
    assert reply.status_code == 400
    found = set(hop.rejected[0])
    assert {"tool_not_openai_function", "tool_choice_not_auto_string"} <= found
    assert {"anthropic_tool_result", "anthropic_input_schema"} <= found


def test_deploy_docs_list_the_ov_key_next_to_the_flag_and_the_image_has_the_prompts() -> None:
    """The two #978 packaging gaps: the key is documented, the prompts ship."""
    import re

    root = Path(__file__).resolve().parents[1]
    deploy = (root / "docs" / "DEPLOY.md").read_text(encoding="utf-8")
    section = deploy.split("## AI ask path (`DMS_PLAIN_PATH`)", 1)
    assert len(section) == 2, "DEPLOY.md has no AI ask path section"
    body = section[1].split("\n## ", 1)[0]
    for name in ("DMS_PLAIN_PATH", "OPENVAULT_URL", "OPENVAULT_API_KEY", "CORTEX_API_KEY"):
        assert f"`{name}`" in body, name
    dockerfile = (root / "apps" / "api" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"(?m)^COPY prompts \./prompts\s*$", dockerfile)
    ignored = (root / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert not any(line.strip().rstrip("/") in {"prompts", "prompts/plain"} for line in ignored)
    assert (root / "prompts" / "plain" / "system.md").is_file()
