"""EGRESS-GATE-01 (F-TBD-69 under dms#272 PII-01): every model call carries a leave decision.

Three things must hold for every DMS send to a model, and these tests fail
when a new send site breaks any of them:

1. It goes through ``dms_core.ov_chat.post_chat`` with a typed declaration
   (``egress=Egress(role=..., sends=...)``): the role, and the content
   classes it sends (question, schema, samples, rows, docs). A missing
   declaration is a ``TypeError``, never a default.
2. No module under ``packages/`` or ``apps/`` imports a provider SDK, and no
   module that names an OpenVault chat or insight path, or a provider host,
   POSTs around ``post_chat``. The one exception is the strict-pin probe,
   which sends a fixed text, reads the raw refusal itself, and still declares
   and asks the leave gate.
3. With ``DMS_EGRESS_GATE=1`` (the digit only), ``post_chat`` asks the
   OpenVault leave-machine gate (``POST /api/gate/check``, action ``leave``)
   before an off-box send and refuses the leg as ``egress_denied:<why>``.
   A declared local hop is not a leave (founder decision F20 pending).

The role scan also covers ``ready_flow.ROLE_QUESTIONS`` and literal
``"role": "..."`` keys of chat bodies, which ``test_ov_roles_01`` misses.

No real model call, no real gate and no real key: OpenVault is a stand-in.
"""

from __future__ import annotations

import ast
import functools
import re
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCAN = ("packages", "apps")
CHOKEPOINT = "packages/core/dms_core/ov_chat.py"
#: Sends a fixed probe text and reads OpenVault's raw refusal itself, so it
#: cannot use post_chat. It must still declare and ask the leave gate.
GATED_PROBES = frozenset({"packages/cortex_client/cortex_client/strict_pin.py"})
#: A string naming one of these makes a module a send site.
SEND_TARGETS = (
    "/v1/chat/completions",
    "/v1/web-insight",
    "api.cursor.com",
    "api.anthropic.com",
    "api.openai.com",
    "generativelanguage.googleapis.com",
    "openrouter.ai",
    "api.groq.com",
)
SDK_ROOTS = ("anthropic", "openai", "google.generativeai", "google.genai", "cursor")
_ROLE_NAME = re.compile(r"^_?ROLE(?:_[A-Z]+)*$")
#: A role alias is one short word. ``ai_floor._ROLE`` is a system prompt, not a route.
_ROLE_VALUE = re.compile(r"^[a-z][a-z_]{0,31}$")

KEY = "ov_test_egress_01"
OV = "http://ov.invalid"
SEALED = {
    "allowed": False,
    "action": "leave",
    "reasons": ["vault is sealed; unseal before deploy/leave"],
}
OPEN = {"allowed": True, "action": "leave", "reasons": ["gate open"]}


# ------------------------------------------------------------------ AST scan
def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


@functools.lru_cache(maxsize=1)
def _modules() -> tuple[tuple[str, ast.Module], ...]:
    found: list[tuple[str, ast.Module]] = []
    for base in SCAN:
        for path in sorted((ROOT / base).rglob("*.py")):
            if {"generated", "node_modules", "tests"} & set(path.parts):
                continue
            text = path.read_text(encoding="utf-8")
            found.append((_rel(path), ast.parse(text)))
    return tuple(found)


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _post_chat_calls(tree: ast.AST) -> list[ast.Call]:
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _call_name(n) == "post_chat"]


def _names_a_target(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if any(target in node.value for target in SEND_TARGETS):
                return True
        if isinstance(node, ast.ImportFrom) and node.module == "dms_core.ov_chat":
            if any(alias.name == "CHAT_PATH" for alias in node.names):
                return True
    return False


def _is_direct_post(node: ast.Call) -> bool:
    if _call_name(node) in {"post", "urlopen"}:
        return True
    return any(
        isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.lower() == "post"
        for arg in node.args
    )


def _post_seams(tree: ast.AST) -> set[str]:
    """Functions handed to post_chat as its ``post`` transport. They send for it."""
    names: set[str] = set()
    for call in _post_chat_calls(tree):
        for kw in call.keywords:
            if kw.arg == "post" and isinstance(kw.value, ast.Name):
                names.add(kw.value.id)
    return names


def _direct_posts_outside(tree: ast.Module, allowed: set[str]) -> list[int]:
    lines: list[int] = []

    def visit(node: ast.AST, inside: bool) -> None:
        for child in ast.iter_child_nodes(node):
            here = inside
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name in allowed:
                here = True
            if isinstance(child, ast.Call) and not here and _is_direct_post(child):
                lines.append(child.lineno)
            visit(child, here)

    visit(tree, False)
    return lines


def _send_modules() -> dict[str, ast.Module]:
    return {
        rel: tree for rel, tree in _modules() if _names_a_target(tree) or _post_chat_calls(tree)
    }


def test_no_provider_sdk_is_imported() -> None:
    offenders: list[str] = []
    for rel, tree in _modules():
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module] + [f"{node.module}.{alias.name}" for alias in node.names]
            for name in names:
                if any(name == root or name.startswith(root + ".") for root in SDK_ROOTS):
                    offenders.append(f"{rel}:{node.lineno} imports {name}")
    assert offenders == [], offenders


def test_the_scan_sees_every_known_send_site() -> None:
    seen = set(_send_modules())
    for rel in (
        CHOKEPOINT,
        "packages/ao_vendor/ao_vendor/llm/ov_client.py",
        "packages/core/dms_core/control_plane/ready_flow.py",
        "packages/core/dms_core/create_generator.py",
        "packages/core/dms_core/skills/web_insight.py",
        "packages/cortex_client/cortex_client/strict_pin.py",
        "packages/executor/dms_executor/ai_floor_direct.py",
        "packages/executor/dms_executor/chart_spec.py",
        "packages/executor/dms_executor/grain_ai.py",
        "packages/executor/dms_executor/join_repair.py",
        "packages/executor/dms_executor/link_propose.py",
        "packages/executor/dms_executor/qualifier_ai.py",
        "packages/executor/dms_executor/sell_profile.py",
        "packages/executor/dms_executor/shape_check.py",
    ):
        assert rel in seen, rel


def test_every_post_chat_call_declares_its_egress() -> None:
    offenders: list[str] = []
    for rel, tree in _modules():
        for call in _post_chat_calls(tree):
            if not any(kw.arg == "egress" for kw in call.keywords):
                offenders.append(f"{rel}:{call.lineno}")
    assert offenders == [], f"post_chat without egress=: {offenders}"


def test_no_module_sends_around_post_chat() -> None:
    offenders: list[str] = []
    for rel, tree in _send_modules().items():
        if rel == CHOKEPOINT or rel in GATED_PROBES:
            continue
        if not _post_chat_calls(tree):
            offenders.append(f"{rel}: names a send target but never calls post_chat")
        for line in _direct_posts_outside(tree, _post_seams(tree)):
            offenders.append(f"{rel}:{line}: POSTs around post_chat")
    assert offenders == [], offenders


def test_the_gated_probe_declares_and_asks_the_gate() -> None:
    trees = dict(_modules())
    for rel in sorted(GATED_PROBES):
        tree = trees[rel]
        declared = {
            target.id
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and _call_name(node.value) == "Egress"
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        assert declared, f"{rel} has no module-level Egress declaration"
        asks = [
            call
            for call in ast.walk(tree)
            if isinstance(call, ast.Call)
            and _call_name(call) == "require_leave"
            and any(isinstance(a, ast.Name) and a.id in declared for a in call.args)
        ]
        assert asks, f"{rel} never asks require_leave with its declaration"


# ------------------------------------------------------------------ roles
def _roles() -> list[tuple[str, str]]:
    """Every role DMS names for OpenVault: role constants and chat-body literals."""
    found: list[tuple[str, str]] = []
    for rel, tree in _modules():
        if not rel.startswith("packages/"):
            continue
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
                and _ROLE_VALUE.match(node.value.value)
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name) and _ROLE_NAME.match(target.id):
                        found.append((rel, node.value.value))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            keys = {
                k.value: v
                for k, v in zip(node.keys, node.values, strict=False)
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            }
            role = keys.get("role")
            if (
                "messages" in keys
                and isinstance(role, ast.Constant)
                and isinstance(role.value, str)
            ):
                found.append((rel, role.value))
    return sorted(set(found))


#: Found by this scan, not fixed here: routed as a defect, not part of this card.
_KNOWN_UNROUTED = {("packages/core/dms_core/control_plane/ready_flow.py", "questions")}


def test_the_role_scan_sees_constants_and_literal_role_keys() -> None:
    found = set(_roles())
    assert ("packages/core/dms_core/control_plane/ready_flow.py", "questions") in found
    assert ("packages/executor/dms_executor/sell_profile.py", "sql") in found
    assert ("packages/ao_vendor/ao_vendor/llm/ov_client.py", "ontology") in found


@pytest.mark.parametrize(
    ("where", "role"),
    [
        pytest.param(
            where,
            role,
            marks=pytest.mark.xfail(
                strict=True,
                reason="ready_flow role 'questions' is not an OpenVault route role (422)",
            ),
        )
        if (where, role) in _KNOWN_UNROUTED
        else (where, role)
        for where, role in _roles()
    ],
)
def test_every_named_role_is_one_openvault_routes(where: str, role: str) -> None:
    from dms_core.create_generator import _OV_ROLES

    assert role in _OV_ROLES, f"{where} names role {role!r}; OpenVault answers 422"


# ------------------------------------------------------------------ runtime
class _Recorder:
    """A stand-in POST. Each answer is (status, json)."""

    def __init__(self, status: int = 200, payload: Any = None, *, boom: Exception | None = None):
        self.status = status
        self.payload = (
            payload if payload is not None else {"choices": [{"message": {"content": "{}"}}]}
        )
        self.boom = boom
        self.calls: list[dict[str, Any]] = []

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"url": url, **kwargs})
        if self.boom is not None:
            raise self.boom
        return httpx.Response(self.status, json=self.payload)


def _env(monkeypatch: pytest.MonkeyPatch, flag: str | None = "1") -> None:
    monkeypatch.setenv("OPENVAULT_API_KEY", KEY)
    monkeypatch.setenv("OPENVAULT_URL", OV)
    monkeypatch.delenv("CORTEX_API_KEY", raising=False)
    if flag is None:
        monkeypatch.delenv("DMS_EGRESS_GATE", raising=False)
    else:
        monkeypatch.setenv("DMS_EGRESS_GATE", flag)


def _gate(monkeypatch: pytest.MonkeyPatch, payload: Any = None, **kw: Any) -> _Recorder:
    gate = _Recorder(payload=payload if payload is not None else OPEN, **kw)
    monkeypatch.setattr("dms_core.ov_chat._gate_post", gate)
    return gate


def _sql_egress() -> Any:
    from dms_core.ov_chat import Egress, Sends

    return Egress(role="sql", sends=frozenset({Sends.QUESTION, Sends.SCHEMA}))


def test_post_chat_without_a_declaration_is_a_type_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.ov_chat import post_chat

    _env(monkeypatch, flag=None)
    chat = _Recorder()
    with pytest.raises(TypeError):
        post_chat({"role": "sql", "messages": []}, api_key=KEY, url=OV + "/x", post=chat)
    with pytest.raises(TypeError):
        post_chat(
            {"role": "sql", "messages": []}, egress=None, api_key=KEY, url=OV + "/x", post=chat
        )
    assert chat.calls == []


def test_a_declaration_needs_a_role_and_typed_content_classes() -> None:
    from dms_core.ov_chat import Egress, Sends

    with pytest.raises(TypeError):
        Egress(role="sql")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        Egress(sends=frozenset({Sends.ROWS}))  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        Egress(role="", sends=frozenset({Sends.ROWS}))
    with pytest.raises(TypeError):
        Egress(role="sql", sends=frozenset({"rows"}))  # type: ignore[arg-type]
    declared = Egress(role="sql", sends=frozenset({Sends.QUESTION, Sends.ROWS}))
    assert declared.local is False
    assert {s.value for s in Sends} == {"question", "schema", "samples", "rows", "docs"}
    with pytest.raises(Exception):
        declared.role = "reason"  # type: ignore[misc]


def test_the_declared_role_must_match_the_body(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.ov_chat import post_chat

    _env(monkeypatch, flag=None)
    chat = _Recorder()
    with pytest.raises(ValueError, match="egress_role_mismatch"):
        post_chat({"role": "reason"}, egress=_sql_egress(), api_key=KEY, url=OV + "/x", post=chat)
    assert chat.calls == []


@pytest.mark.parametrize("flag", [None, "0", "true", "01", " 1x"])
def test_flag_off_sends_without_asking_the_gate(
    monkeypatch: pytest.MonkeyPatch, flag: str | None
) -> None:
    from dms_core.ov_chat import post_chat

    _env(monkeypatch, flag=flag)
    gate = _gate(monkeypatch, SEALED)
    chat = _Recorder()
    post_chat({"role": "sql"}, egress=_sql_egress(), api_key=KEY, url=OV + "/x", post=chat)
    assert gate.calls == []
    assert len(chat.calls) == 1


def test_flag_on_a_denied_leave_refuses_the_leg_with_a_named_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dms_core.ov_chat import EgressDenied, OvCallError, post_chat

    _env(monkeypatch)
    gate = _gate(monkeypatch, SEALED)
    chat = _Recorder()
    with pytest.raises(EgressDenied) as info:
        post_chat({"role": "sql"}, egress=_sql_egress(), api_key=KEY, url=OV + "/x", post=chat)
    assert isinstance(info.value, OvCallError)
    assert info.value.code == "egress_denied:vault_sealed"
    assert chat.calls == []
    assert len(gate.calls) == 1


def test_flag_on_an_allowed_leave_asks_openvault_then_sends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dms_core.ov_chat import post_chat

    _env(monkeypatch)
    gate = _gate(monkeypatch, OPEN)
    chat = _Recorder()
    post_chat({"role": "sql"}, egress=_sql_egress(), api_key=KEY, url=OV + "/x", post=chat)
    assert len(chat.calls) == 1
    (asked,) = gate.calls
    assert asked["url"] == OV + "/api/gate/check"
    assert asked["json"]["action"] == "leave"
    assert asked["json"]["destination"] == "dms:sql"
    assert asked["headers"]["Authorization"] == f"Bearer {KEY}"
    assert asked["timeout"] is not None


@pytest.mark.parametrize(
    ("gate_kw", "code"),
    [
        ({"boom": httpx.ConnectError("refused")}, "egress_denied:gate_unreachable"),
        (
            {"status": 401, "payload": {"error": {"type": "unauthorized"}}},
            "egress_denied:gate_unauthorized",
        ),
        ({"status": 500, "payload": {"detail": "x"}}, "egress_denied:gate_http_500"),
        (
            {"payload": {"allowed": False, "reasons": ["no enabled keys in OpenVault"]}},
            "egress_denied:no_keys",
        ),
        (
            {"payload": {"allowed": False, "reasons": ["need one of providers: groq"]}},
            "egress_denied:no_provider_key",
        ),
        ({"payload": {"allowed": "yes"}}, "egress_denied:denied"),
    ],
)
def test_flag_on_anything_but_an_allow_is_a_denial(
    monkeypatch: pytest.MonkeyPatch, gate_kw: dict[str, Any], code: str
) -> None:
    from dms_core.ov_chat import EgressDenied, post_chat

    _env(monkeypatch)
    gate = _Recorder(**gate_kw)
    monkeypatch.setattr("dms_core.ov_chat._gate_post", gate)
    chat = _Recorder()
    with pytest.raises(EgressDenied) as info:
        post_chat({"role": "sql"}, egress=_sql_egress(), api_key=KEY, url=OV + "/x", post=chat)
    assert info.value.code == code
    assert KEY not in str(info.value)
    assert chat.calls == []


def test_flag_on_no_openvault_url_is_a_denial(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.ov_chat import EgressDenied, post_chat

    _env(monkeypatch)
    monkeypatch.delenv("OPENVAULT_URL")
    gate = _gate(monkeypatch, OPEN)
    chat = _Recorder()
    with pytest.raises(EgressDenied) as info:
        post_chat(
            {"role": "sql"}, egress=_sql_egress(), api_key=KEY, url="http://elsewhere/x", post=chat
        )
    assert info.value.code == "egress_denied:gate_unconfigured"
    assert gate.calls == [] and chat.calls == []


def test_a_local_hop_is_declared_and_is_not_a_leave(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.ov_chat import Egress, Sends, post_chat

    _env(monkeypatch)
    gate = _gate(monkeypatch, SEALED)
    chat = _Recorder()
    local = Egress(role="sql", sends=frozenset({Sends.ROWS}), local=True)
    post_chat({"role": "sql"}, egress=local, api_key=KEY, url=OV + "/x", post=chat)
    assert gate.calls == []
    assert len(chat.calls) == 1


# ------------------------------------------------------------------ callers
def test_ai_floor_direct_stops_on_a_denied_leave(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_core.ov_chat import EgressDenied
    from dms_executor import ai_floor_direct as fl

    lake = tmp_path / "w.sqlite"
    con = sqlite3.connect(lake)
    con.execute("create table t (amount int)")
    con.execute("insert into t values (1)")
    con.commit()
    con.close()
    calls: list[str] = []

    def chat(role: str, messages: Any, **_kw: Any) -> dict[str, Any]:
        calls.append(role)
        raise EgressDenied("vault_sealed")

    out = fl.run_direct("total amount?", db=fl.Db(lake), chat=chat, max_attempts=4)
    assert calls == ["sql"]
    assert "egress_denied:vault_sealed" in str(out)
    assert not out.get("rows")


def test_ai_floor_direct_declares_its_role(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.ov_chat import Sends
    from dms_executor import ai_floor_direct as fl

    seen: list[Any] = []

    def fake(body: Any, **kw: Any) -> dict[str, Any]:
        seen.append(kw["egress"])
        return {"choices": [{"message": {"content": "x"}}]}

    monkeypatch.setattr("dms_core.ov_chat.post_chat", fake)
    fl.ov_chat("reason", [{"role": "user", "content": "q"}], timeout=5.0)
    (declared,) = seen
    assert declared.role == "reason"
    assert {Sends.QUESTION, Sends.SCHEMA, Sends.SAMPLES, Sends.ROWS} <= declared.sends


def test_the_ontology_transport_keeps_the_egress_name(monkeypatch: pytest.MonkeyPatch) -> None:
    from ao_vendor.llm.ov_client import AoLlmError, default_transport

    _env(monkeypatch)
    _gate(monkeypatch, SEALED)
    chat = _Recorder()
    monkeypatch.setattr(httpx, "post", chat)
    with pytest.raises(AoLlmError) as info:
        default_transport(
            OV + "/v1/chat/completions",
            {"Authorization": f"Bearer {KEY}"},
            {"role": "ontology", "messages": []},
        )
    assert info.value.code == "egress_denied:vault_sealed"
    assert chat.calls == []


def test_web_insight_goes_through_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.skills.errors import SkillError
    from dms_core.skills.web_insight import default_transport

    _env(monkeypatch)
    monkeypatch.delenv("DMS_WEB_INSIGHT_FETCH_URL", raising=False)
    _gate(monkeypatch, SEALED)
    chat = _Recorder(payload={"overview": "x"})
    monkeypatch.setattr(httpx, "post", chat)
    with pytest.raises(SkillError) as info:
        default_transport("what is the price of tin?")
    assert info.value.code == "egress_denied:vault_sealed"
    assert chat.calls == []


def test_web_insight_still_fetches_when_the_flag_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.skills.web_insight import default_transport

    _env(monkeypatch, flag=None)
    monkeypatch.delenv("DMS_WEB_INSIGHT_FETCH_URL", raising=False)
    chat = _Recorder(payload={"overview": "Tin is up."})
    monkeypatch.setattr(httpx, "post", chat)
    assert default_transport("price of tin?") == {"overview": "Tin is up."}
    (sent,) = chat.calls
    assert sent["url"] == OV + "/v1/web-insight"
    assert sent["headers"]["Authorization"] == f"Bearer {KEY}"


def test_the_cursor_launch_goes_through_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.create_generator import GeneratorError, default_cursor

    _env(monkeypatch)
    monkeypatch.setenv("CURSOR_AGENTS_URL", "https://cursor.invalid")
    _gate(monkeypatch, SEALED)
    sent = _Recorder()
    monkeypatch.setattr(httpx, "post", sent)
    with pytest.raises(GeneratorError) as info:
        default_cursor({"prompt": {"text": "Build the deck"}}, "cursor_test_key")
    assert info.value.code == "egress_denied:vault_sealed"
    assert sent.calls == []


def test_the_strict_pin_probe_declares_and_meets_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    from cortex_client import strict_pin

    _env(monkeypatch)
    monkeypatch.delenv("DMS_STRICT_MODEL", raising=False)
    monkeypatch.delenv("DMS_STRICT_PROVIDER", raising=False)
    _gate(monkeypatch, SEALED)

    class _NoClient:
        def __init__(self, *a: Any, **k: Any) -> None:
            raise AssertionError("the probe was sent")

    monkeypatch.setattr(strict_pin.httpx, "Client", _NoClient)
    shot = strict_pin.post_once(OV)
    assert shot.kind == "unavailable"
    assert shot.name == "egress_denied:vault_sealed"
    assert strict_pin.EGRESS.sends == frozenset()


def test_the_cca_anthropic_bypass_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.cca import proposer

    assert not hasattr(proposer, "AnthropicProposer")
    monkeypatch.setenv("DMS_CCA_PROPOSER", "anthropic")
    with pytest.raises(proposer.ProposerUnavailable):
        proposer.get_proposer()
    monkeypatch.setenv("DMS_CCA_PROPOSER", "lexicon")
    assert isinstance(proposer.get_proposer(), proposer.LexiconProposer)
