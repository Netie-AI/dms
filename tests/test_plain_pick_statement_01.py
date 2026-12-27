"""A picked reading runs the statement that was checked when it was offered.

Found on a trial company: after an ask-back the person picked a reading, DMS asked
the model the question again with the reading glued on, and the second ask often
ended in "could not complete a query", with no reason recorded. Every offered
reading, picked, must give an answer or a named reason. Asserted on the
POST /v1/chat/ask and /v1/chat/clarify/pick envelopes (rules 10, 10a).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_executor import plain_path
from dms_executor.envelope import assert_envelope_valid

_Q = "Which sku is doing best?"
_QTY = "SELECT sku, SUM(qty) AS units FROM lots GROUP BY sku ORDER BY units DESC"
_LOTS = "SELECT sku, COUNT(*) AS lots FROM lots GROUP BY sku ORDER BY lots DESC"
_BAD = "SELECT sku, SUM(quantity_missing) AS units FROM lots GROUP BY sku"


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    fn = {"name": name, "arguments": json.dumps(args)}
    call = {"id": name, "type": "function", "function": fn}
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [call]}}]}


class _Model:
    """Plays the model. It asks, then only words the rows it is handed."""

    def __init__(self, *asks: list[dict[str, str]], fail_after_pick: bool = False) -> None:
        self.asks = list(asks)
        self.fail_after_pick = fail_after_pick
        self.seen: list[tuple[list[str], str]] = []

    def __call__(self, messages: Any, *, tools: Any = None, timeout: float = 0) -> dict[str, Any]:
        names = [t["function"]["name"] for t in tools or []]
        text = json.dumps(messages, default=str)
        self.seen.append((names, text))
        if names == ["return_answer"]:
            return _call("return_answer", {"direct_answer": "The rows are below.", "figures": []})
        if "picked_reading" in text:
            if self.fail_after_pick:
                return {"choices": [{"message": {"role": "assistant", "content": "I am unsure."}}]}
            raise AssertionError("the statement already ran; the model was asked for another")
        readings = self.asks.pop(0) if len(self.asks) > 1 else self.asks[0]
        return _call(
            "ask_person",
            {"why": "several_readings", "message": "Best by what?", "readings": readings},
        )


def _client(model: _Model, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    from dms_api import deps
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from dms_executor import Executor
    from dms_executor.clarify import _PENDING
    from fastapi.testclient import TestClient

    db = tmp_path / "lots.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE lots (sku VARCHAR, qty INTEGER)")
    con.execute("INSERT INTO lots VALUES ('a', 9), ('b', 2), ('b', 2), ('b', 2)")
    con.close()
    _PENDING.clear()
    plain_path.reset_cache()
    monkeypatch.setenv(plain_path.FLAG, "1")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(db))
    monkeypatch.setattr(plain_path, "_guarded_ov", lambda: model)
    get_settings.cache_clear()
    monkeypatch.setattr(
        "dms_api.routes.chat.compliance_gate",
        lambda **_kwargs: SimpleNamespace(allowed=True, reason="allowed"),
    )
    executor = Executor(warehouse_path=db, dialect="duckdb")
    executor.grantable_tables = lambda space_id=None: ["lots"]  # type: ignore[method-assign]
    executor._cortex = SimpleNamespace()
    # The ledger append needs a signing key; it is not what this test is about.
    executor._ledger_verified_query = lambda **_kwargs: None  # type: ignore[method-assign]
    app = create_app()
    app.dependency_overrides[deps.get_ask_service] = lambda: executor
    app.dependency_overrides[deps.get_cortex_client] = lambda: executor._cortex
    return TestClient(app)


def _ask(client: Any) -> dict[str, Any]:
    resp = client.post("/v1/chat/ask", json={"question": _Q, "session_id": "ses_pick"})
    assert resp.status_code == 200, resp.text
    env = resp.json()
    assert_envelope_valid(env)
    return env


def _pick(client: Any, card: dict[str, Any], reading_id: str) -> dict[str, Any]:
    resp = client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": card["clarify_id"], "reading_id": reading_id},
    )
    assert resp.status_code == 200, resp.text
    env = resp.json()
    assert_envelope_valid(env)
    return env


_READINGS = [{"text": "Most units", "sql": _QTY}, {"text": "Most lots", "sql": _LOTS}]


@pytest.mark.parametrize(
    ("reading_id", "statement", "first"),
    [("r1", _QTY, {"sku": "a", "units": 9}), ("r2", _LOTS, {"sku": "b", "lots": 3})],
)
def test_each_offered_reading_runs_its_own_checked_statement(
    reading_id: str,
    statement: str,
    first: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    model = _Model(_READINGS)
    client = _client(model, monkeypatch, tmp_path)
    card = _ask(client)
    assert card["rows"] == [] and card["sql_used"] is None
    assert "sql" not in card["clarify"]["readings"][0], "the statement stays server side"

    env = _pick(client, card["clarify"], reading_id)
    assert env["abstained"] is False, env["text"]
    assert env["rows"][0] == first
    assert env["sql_used"].split() == statement.split()
    assert any(a.startswith("reading_picked: ") for a in env["assumptions"])


def test_a_refused_statement_goes_back_to_the_model_before_the_card_is_shown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    broken = [{"text": "Most units", "sql": _BAD}, {"text": "Most lots", "sql": _LOTS}]
    model = _Model(broken, _READINGS)
    client = _client(model, monkeypatch, tmp_path)
    card = _ask(client)
    assert "reading_sql_refused" in model.seen[1][1]

    env = _pick(client, card["clarify"], "r1")
    assert env["abstained"] is False, env["text"]
    assert env["rows"][0] == {"sku": "a", "units": 9}


def test_a_pick_that_cannot_be_answered_names_why(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Two readings: one button is not a choice (NO-DEAD-END-01). The broken one is picked.
    broken = [{"text": "Most units", "sql": _BAD}, {"text": "Most lots", "sql": _LOTS}]
    model = _Model(broken, fail_after_pick=True)
    client = _client(model, monkeypatch, tmp_path)
    card = _ask(client)

    seen = len(model.seen)
    env = _pick(client, card["clarify"], "r1")
    assert env["abstained"] is True
    assert env["rows"] == [] and env["sql_used"] is None
    named = " ".join(env["assumptions"])
    assert "last_gate: " in named and "quantity_missing" in named, env["assumptions"]
    # NO-DEAD-END-01 point 4: one plain sentence, the other choice again, no model call.
    assert env["text"] == "This choice did not work out: Most units."
    assert [r["text"] for r in env["clarify"]["readings"]] == ["Most lots"]
    assert len(model.seen) == seen, "no other statement was asked for in its place"

    again = _pick(client, env["clarify"], "r1")
    assert again["abstained"] is False, again["text"]
    assert again["rows"][0] == {"sku": "b", "lots": 3}


def test_a_refused_pick_with_no_other_choice_says_so_in_one_sentence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = _Model([{"text": "Most units", "sql": _BAD}], fail_after_pick=True)
    client = _client(model, monkeypatch, tmp_path)
    card = _ask(client)
    env = _pick(client, card["clarify"], "r1")
    assert env["text"] == "This choice did not work out: Most units."
    assert not env.get("clarify") and env["rows"] == []
