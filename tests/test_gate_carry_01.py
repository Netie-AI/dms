"""GATE-CARRY-01 (F-TBD-70): F5 sees what the request is about.

``compliance_gate`` posted only ``task_id``, ``actor``, ``accepted`` and an
explicit ``filled_template`` to Cortex ``POST /dms/tasks/choose``. Every other
metadata key was dropped, so the F5 event for an ask did not say what was asked
or in which Space. These tests run the REAL ``compliance_gate`` over an
``httpx.MockTransport`` and assert the JSON body that reaches the wire.

Cortex F5 has no rule for any read task (``dms_rules_v1.yaml``), so a read's
gate call is an audited pass, not a policy check, until founder decision F21.
These tests pin what the event records. They do not claim a read can be refused.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cortex_client import gate as gate_mod
from cortex_client.gate import compliance_gate

_DEMO_SPACE = "cccccccc-cccc-cccc-cccc-cccccccccccc"
_PICK_SPACE = "space-gate-carry-01"


class _Wire:
    """The Cortex side of ``/dms/tasks/choose``: records each body, says pass."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.raw: list[bytes] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/dms/tasks/choose"
        self.raw.append(request.content)
        self.bodies.append(json.loads(request.content))
        event_id = f"ev-{len(self.bodies)}"
        verdict = {"status": "pass", "violations": [], "executable": True, "event_id": event_id}
        return httpx.Response(200, json={"ok": True, "event_id": event_id, "verdict": verdict})

    def templates(self) -> list[dict[str, Any]]:
        return [b["filled_template"] for b in self.bodies]


class _Cortex:
    base_url = "http://cortex.test"
    api_key = None


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> _Wire:
    """Route only the gate module's httpx.Client to the mock, nothing else."""
    w = _Wire()
    real_client = httpx.Client

    def _client(*args: Any, **kwargs: Any) -> httpx.Client:
        return real_client(*args, transport=httpx.MockTransport(w.handler), **kwargs)

    monkeypatch.setattr(
        gate_mod, "httpx", SimpleNamespace(Client=_client, HTTPError=httpx.HTTPError)
    )
    return w


def _leaf_keys(obj: Any) -> Iterator[str]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _leaf_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _leaf_keys(v)


def _gate(wire: _Wire, metadata: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    decision = compliance_gate(action="chat.ask", metadata=metadata, client=_Cortex(), **kwargs)
    assert decision.allowed is True
    assert len(wire.bodies) == 1
    return wire.bodies[0]


# --------------------------------------------------------------------------
# 1. the carry rule, on the real gate
# --------------------------------------------------------------------------


def test_the_question_and_the_space_reach_the_wire(wire: _Wire) -> None:
    body = _gate(
        wire,
        {"task_id": "chat.ask", "question": "total revenue by month", "space_id": _DEMO_SPACE},
    )
    assert body["task_id"] == "chat.ask"
    assert body["accepted"] is False
    assert body["filled_template"] == {
        "question": "total revenue by month",
        "space_id": _DEMO_SPACE,
    }


def test_task_id_is_the_routing_key_and_is_not_copied(wire: _Wire) -> None:
    body = _gate(wire, {"task_id": "library.promote", "scope": "space:x", "table": "sales"})
    assert body["task_id"] == "library.promote"
    assert "task_id" not in body["filled_template"]
    assert "filled_template" not in body["filled_template"]
    assert body["filled_template"] == {"scope": "space:x", "table": "sales"}


def test_the_callers_filled_template_wins_on_a_collision(wire: _Wire) -> None:
    body = _gate(
        wire,
        {
            "task_id": "insight_proof.run",
            "space_id": "loose-space",
            "question": "carried",
            "filled_template": {"space_id": "explicit-space"},
        },
    )
    assert body["filled_template"]["space_id"] == "explicit-space"
    assert body["filled_template"]["question"] == "carried"


def test_a_resource_and_a_tool_and_sql_are_carried(wire: _Wire) -> None:
    body = _gate(
        wire,
        {"task_id": "mcp.call", "tool": "ask", "sql": "SELECT 1"},
        resource="warehouse:sales",
    )
    assert body["filled_template"] == {
        "resource": "warehouse:sales",
        "tool": "ask",
        "sql": "SELECT 1",
    }


def test_existing_filled_template_callers_are_byte_identical(wire: _Wire) -> None:
    """actions.py and insight_proof.py set filled_template today; their keys do not move."""
    template = {
        "action_type": "set_status",
        "object_type": "order",
        "field": "status",
        "spec_sha": "abc123",
    }
    compliance_gate(
        action="action.apply",
        actor="steward",
        metadata={"task_id": "action.apply", "filled_template": dict(template)},
        client=_Cortex(),
    )
    compliance_gate(
        action="insight_proof.run",
        actor="steward",
        metadata={
            "task_id": "insight_proof.run",
            "space_id": "sp-1",
            "filled_template": {"space_id": "sp-1"},
        },
        client=_Cortex(),
    )
    compliance_gate(
        action="action.list",
        metadata={"task_id": "action.list", "filled_template": {"list": "types"}},
        client=_Cortex(),
    )
    assert (
        wire.raw[0]
        == json.dumps(
            {
                "task_id": "action.apply",
                "filled_template": template,
                "actor": "steward",
                "accepted": False,
            },
            separators=(",", ":"),
        ).encode()
    )
    assert wire.bodies[1]["filled_template"] == {"space_id": "sp-1"}
    assert wire.bodies[2]["filled_template"] == {"list": "types"}


# --------------------------------------------------------------------------
# 2. what never leaves DMS
# --------------------------------------------------------------------------

_SECRET_NAMES = (
    "token",
    "token_prefix",
    "token_id",
    "api_key",
    "APIKEY",
    "apiKey",
    "Authorization",
    "password",
    "db_passwd",
    "client_secret",
    "session_cookie",
    "bearer",
    "credentials",
    "private_key",
    "key",
    "signing_key",
    "x-api-key",
    "accessKey",
)


def test_secret_like_keys_are_dropped_not_redacted(wire: _Wire) -> None:
    meta: dict[str, Any] = {"task_id": "connect.source", "question": "keep me"}
    for i, name in enumerate(_SECRET_NAMES):
        meta[name] = f"sekret-value-{i}"
    meta["options"] = {"host": "db.local", "auth_token": "sekret-nested", "Password": "p"}
    body = _gate(wire, meta)
    keys = {k.lower() for k in _leaf_keys(body["filled_template"])}
    for name in _SECRET_NAMES:
        assert name.lower() not in keys, name
    assert "auth_token" not in keys and "password" not in keys
    assert b"sekret" not in wire.raw[0]
    assert b"[redacted]" not in wire.raw[0].lower()
    assert body["filled_template"]["question"] == "keep me"
    assert body["filled_template"]["options"] == {"host": "db.local"}


def test_key_matches_the_name_or_a_suffix_not_any_substring(wire: _Wire) -> None:
    body = _gate(
        wire,
        {
            "task_id": "chat.ask",
            "keyword": "lots",
            "monkey": "ok",
            "key_id": "k-1",
            "keys": 3,
            "primary_key": "drop-me",
        },
    )
    assert body["filled_template"] == {
        "keyword": "lots",
        "monkey": "ok",
        "key_id": "k-1",
        "keys": 3,
    }


def test_loose_metadata_cannot_set_a_key_cortex_rules_read(wire: _Wire) -> None:
    """A carried key must never turn an F5 pass into a refusal, or the reverse."""
    body = _gate(
        wire,
        {
            "task_id": "chat.ask",
            "question": "q",
            "task_action": "send_outbound",
            "customer_verified": True,
            "human_acknowledged": True,
            "value_myr": 999999,
            "quote_total_myr": 1,
            "pickup_address": "x",
            "doc_type": "spa",
            "verdict": "pass",
            "force_pass": True,
        },
    )
    assert body["filled_template"] == {"question": "q"}


def test_an_explicit_template_still_sets_the_keys_cortex_rules_read(wire: _Wire) -> None:
    body = _gate(
        wire,
        {
            "task_id": "send_quote",
            "human_acknowledged": True,
            "filled_template": {"task_action": "send_quote", "quote_total_myr": 120.5},
        },
    )
    assert body["filled_template"] == {"task_action": "send_quote", "quote_total_myr": 120.5}


# --------------------------------------------------------------------------
# 3. caps: one gate call cannot ship megabytes
# --------------------------------------------------------------------------


def test_a_long_question_is_truncated_with_a_marker(wire: _Wire) -> None:
    body = _gate(wire, {"task_id": "chat.ask", "question": "x" * 10_000})
    q = body["filled_template"]["question"]
    assert q.startswith("x" * 4000)
    assert "truncated" in q[4000:]
    assert len(q) < 4100


def test_containers_and_key_counts_are_bounded(wire: _Wire) -> None:
    meta: dict[str, Any] = {"task_id": "chat.ask"}
    for i in range(200):
        meta[f"k{i:03d}"] = "y" * 5000
    meta["k000"] = {"deep": {"deeper": {"deepest": {"bottom": 1}}}}
    meta["k001"] = list(range(1000))
    body = _gate(wire, meta)
    tpl = body["filled_template"]
    assert 1 <= len(tpl) <= 33
    assert len(wire.raw[0]) < 64_000
    lst = tpl["k001"]
    assert isinstance(lst, list) and len(lst) <= 33
    assert "more" in str(lst[-1])


def test_values_stay_json_serialisable(wire: _Wire) -> None:
    when = datetime(2026, 12, 2, tzinfo=UTC)
    body = _gate(
        wire,
        {
            "task_id": "chat.ask",
            "when": when,
            "path": Path("a") / "b",
            "blob": b"\x00\x01binary",
            "nan": math.nan,
            "tags": {"b", "a"},
            "obj": object(),
            "ok": 1.5,
            "flag": False,
            "none": None,
        },
    )
    tpl = body["filled_template"]
    assert tpl["when"] == str(when)
    assert tpl["path"] == str(Path("a") / "b")
    assert tpl["blob"] == "<8 bytes>"
    assert tpl["nan"] == "nan"
    assert tpl["tags"] == ["a", "b"]
    assert isinstance(tpl["obj"], str)
    assert tpl["ok"] == 1.5 and tpl["flag"] is False and tpl["none"] is None
    assert b"NaN" not in wire.raw[0]


# --------------------------------------------------------------------------
# 4. the routes, through the FastAPI TestClient
# --------------------------------------------------------------------------


@pytest.fixture
def demo_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wire: _Wire) -> Any:
    monkeypatch.setenv("DMS_ASK_MODE", "demo")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    path = tmp_path / "wh.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(path))
    from dms_api.settings import get_settings
    from dms_executor import demo_warehouse as dw
    from dms_executor.demo_warehouse import ensure_demo_warehouse

    dw._SEEDED.clear()
    ensure_demo_warehouse(path)
    get_settings.cache_clear()
    from dms_api.app import create_app

    app = create_app()
    app.state.cortex = _Cortex()
    return app


def test_chat_ask_puts_the_question_and_space_on_the_wire(demo_app: Any, wire: _Wire) -> None:
    from dms_executor.envelope import assert_envelope_valid
    from fastapi.testclient import TestClient

    question = "What was total revenue?"
    res = TestClient(demo_app).post(
        "/v1/chat/ask", json={"question": question, "space_id": _DEMO_SPACE}
    )
    assert res.status_code == 200, res.text
    env = res.json()
    assert_envelope_valid(env)
    assert str(env.get("text") or "").strip()
    assert isinstance(env.get("rows", []), list)
    asks = [b for b in wire.bodies if b["task_id"] == "chat.ask"]
    assert len(asks) == 1, wire.bodies
    assert asks[0]["filled_template"]["question"] == question
    assert asks[0]["filled_template"]["space_id"] == _DEMO_SPACE


def test_an_mcp_tool_name_reaches_the_wire(
    demo_app: Any, wire: _Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_MCP", "1")
    from dms_api.app import create_app
    from dms_api.settings import get_settings

    get_settings.cache_clear()

    app = create_app()
    app.state.cortex = _Cortex()
    question = "What was total revenue?"
    res = TestClient(app).post(
        "/v1/mcp/call",
        json={"name": "ask", "arguments": {"question": question, "space_id": _DEMO_SPACE}},
    )
    assert res.status_code == 200, res.text
    assert str(res.json()["result"].get("text") or "").strip()
    mcp = [b for b in wire.bodies if b["task_id"] == "mcp.call"]
    assert len(mcp) == 1, wire.bodies
    assert mcp[0]["filled_template"]["tool"] == "ask"
    asks = [b for b in wire.bodies if b["task_id"] == "chat.ask"]
    assert asks and asks[0]["filled_template"]["question"] == question


# -- the clarify pick and the confirm -----------------------------------------


@pytest.fixture
def _clean_cards() -> Iterator[None]:
    from dms_executor.clarify import _PENDING
    from dms_executor.reconfirm import _reset_reconfirm

    _reset_reconfirm()
    _PENDING.clear()
    yield
    _reset_reconfirm()
    _PENDING.clear()


def _spaced_card(db: Path) -> dict[str, Any]:
    from dms_executor.scale_miss import Turn, bind_turn, empty_sql_askback, reset_turn
    from test_askback_pick_01 import _Q, _compute

    turn = Turn()
    turn.question = _Q
    turn.compute = _compute
    turn.warehouse = db
    turn.grantable = {"lots"}
    turn.dialect = "duckdb"
    turn.space_id = _PICK_SPACE
    token = bind_turn(turn)
    try:
        return empty_sql_askback(_Q)
    finally:
        reset_turn(token)


def _real_gate_client(executor: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    from test_askback_pick_01 import _client

    client = _client(executor, monkeypatch, tmp_path)
    # _client stubs the chat gate; this test needs the real one on the wire.
    monkeypatch.setattr("dms_api.routes.chat.compliance_gate", gate_mod.compliance_gate)
    client.app.state.cortex = _Cortex()
    return client


def test_clarify_pick_puts_the_picked_reading_and_space_on_the_wire(
    _clean_cards: None, wire: _Wire, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.row_listing import found_rows_text
    from test_askback_pick_01 import _Q, _db, _executor, _flags

    _flags(monkeypatch, pick=True)
    db = _db(tmp_path)
    card = _spaced_card(db)["clarify"]
    executor, _spy = _executor(db, monkeypatch)
    client = _real_gate_client(executor, monkeypatch, tmp_path)
    res = client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": card["clarify_id"], "reading_id": "r1"},
    )
    assert res.status_code == 200, res.text
    env = res.json()
    assert_envelope_valid(env)
    assert found_rows_text(env["rows"]) in env["text"]
    assert env["rows"] == [{"sku": "a"}, {"sku": "b"}, {"sku": "c"}, {"sku": "d"}]
    assert len(wire.bodies) == 1, wire.bodies
    tpl = wire.bodies[0]["filled_template"]
    assert wire.bodies[0]["task_id"] == "chat.ask"
    assert tpl["reading_id"] == "r1"
    assert tpl["reading"] == "List every lot sku"
    assert tpl["original_question"] == _Q
    assert tpl["space_id"] == _PICK_SPACE
    # The pick gates on the reading, never on its stored SQL (ASKBACK-PICK-01).
    assert "SELECT" not in json.dumps(tpl)


def test_clarify_pick_free_text_puts_the_typed_question_on_the_wire(
    _clean_cards: None, wire: _Wire, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from test_askback_pick_01 import _db, _executor, _flags

    _flags(monkeypatch, pick=True)
    db = _db(tmp_path)
    card = _spaced_card(db)["clarify"]
    executor, _spy = _executor(db, monkeypatch)

    def live_ask(question: str, **_kwargs: Any) -> dict[str, Any]:
        return {"text": "typed ran", "rows": [], "abstained": True}

    executor.live_ask = live_ask  # type: ignore[method-assign]
    client = _real_gate_client(executor, monkeypatch, tmp_path)
    client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": card["clarify_id"], "text": "count  the lots"},
    )
    assert wire.bodies, "the gate ran before the pick"
    tpl = wire.bodies[0]["filled_template"]
    assert tpl["question"] == "count the lots"
    assert tpl["space_id"] == _PICK_SPACE


def test_ask_confirm_puts_the_suggested_question_and_space_on_the_wire(
    _clean_cards: None, wire: _Wire, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.reconfirm import NOT_LOOKED_UP, _save_pending
    from test_askback_pick_01 import _db, _executor

    db = _db(tmp_path)
    executor, _spy = _executor(db, monkeypatch)
    token = _save_pending(
        {
            "suggested_question": "How many lots are on hand today",
            "question": "lots on hand",
            "reason_code": "scale_miss",
            "space_id": _PICK_SPACE,
            "session_id": None,
            "tables": ["lots"],
            "ask_path": None,
        }
    )
    client = _real_gate_client(executor, monkeypatch, tmp_path)
    res = client.post("/v1/chat/ask/confirm", json={"token": token, "yes": "no"})
    assert res.status_code == 200, res.text
    env = res.json()
    assert_envelope_valid(env)
    assert env["text"] == NOT_LOOKED_UP
    assert env["rows"] == []
    assert len(wire.bodies) == 1, wire.bodies
    tpl = wire.bodies[0]["filled_template"]
    assert wire.bodies[0]["task_id"] == "chat.ask"
    assert tpl["question"] == "How many lots are on hand today"
    assert tpl["original_question"] == "lots on hand"
    assert tpl["space_id"] == _PICK_SPACE
    assert tpl["choice"] == "no"
    # The confirm token is a capability handle; no part of it reaches F5.
    assert token[:12].encode() not in wire.raw[0]
