"""ASKBACK-FIX-01: every button on every ask-back card answers or abstains, never 404.

Found by the mock client sale: the plain path attached cards it never stored, so
pressing a button said "that clarify id is unknown". Assertions are on the HTTP
response and the customer envelope.
"""

from __future__ import annotations

import ast
import json
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid, build_answer_envelope
from dms_executor.plain_path import run_plain

_SRC = Path(__file__).resolve().parents[1] / "packages" / "executor" / "dms_executor"


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    from dms_executor.clarify import _PENDING

    _PENDING.clear()
    yield
    _PENDING.clear()


def _served(question: str = "q") -> dict[str, Any]:
    return build_answer_envelope(
        answer_id="ans_c",
        text="The total is 10.",
        badge="L2_VALIDATED",
        abstained=False,
        values=[{"id": "v0", "value": 10, "label": "n"}],
        sql_used="SELECT 10 AS n",
        rows=[{"n": 10}],
        assumptions=[],
        ask_mode="live",
        route="ai",
    )


@pytest.fixture
def press(monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[[], dict[str, Any]]], list[Any]]:
    """Press every button of a freshly made card, one card per button."""
    from dms_api import deps
    from dms_api.app import create_app
    from dms_executor import Executor
    from fastapi.testclient import TestClient

    monkeypatch.delenv("DMS_SSO", raising=False)
    monkeypatch.setattr(
        "dms_api.routes.chat.compliance_gate",
        lambda **_kwargs: SimpleNamespace(allowed=True, reason="allowed"),
    )
    executor = Executor(dialect="duckdb")
    executor.grantable_tables = lambda space_id=None: ["people"]  # type: ignore[method-assign]
    executor.live_ask = lambda question, **_k: _served(question)  # type: ignore[method-assign]
    executor.offer_reconfirm = lambda env, **_k: env  # type: ignore[method-assign]
    app = create_app()
    app.dependency_overrides[deps.get_ask_service] = lambda: executor
    client = TestClient(app)

    def _press(make: Callable[[], dict[str, Any]]) -> list[Any]:
        card = make().get("clarify")
        if card is None:
            return []
        replies = []
        for index in range(len(card["readings"])):
            fresh = make()["clarify"]
            reading = fresh["readings"][index]
            res = client.post(
                "/v1/chat/clarify/pick",
                json={"clarify_id": fresh["clarify_id"], "reading_id": reading["id"]},
            )
            assert res.status_code == 200, (reading["text"], res.status_code, res.text)
            assert_envelope_valid(res.json())
            replies.append(res.json())
        return replies

    return _press


class _Script:
    def __init__(self, sql: str) -> None:
        self.sql = sql

    def __call__(self, messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        call = {"name": "run_sql", "arguments": json.dumps({"sql": self.sql})}
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "1", "type": "function", "function": call}],
        }
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "t.sqlite"
    if not path.exists():
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE people (name TEXT, team TEXT)")
        con.execute("CREATE TABLE notes (note_text TEXT, author_code INTEGER)")
        con.execute("CREATE TABLE secrets (secret TEXT)")
        con.execute("INSERT INTO people VALUES ('a', 'x')")
        con.execute("INSERT INTO notes VALUES ('hi', 1)")
        con.commit()
        con.close()
    return path


def test_ungranted_table_is_named_and_offers_no_dead_button(tmp_path: Path, press: Any) -> None:
    def make() -> dict[str, Any]:
        return run_plain(
            "the secret",
            warehouse=_db(tmp_path),
            grantable={"people"},
            dialect="sqlite",
            chat=_Script("select secret from secrets"),
        )["envelope"]

    env = make()
    assert env["abstained"] is True
    assert env["rows"] == []
    assert "secrets" in env["text"]
    assert "not granted" in env["text"]
    assert "administrator" in env["text"]
    assert not env.get("clarify")
    assert press(make) == []


def test_unlinked_tables_are_named_and_no_unsupported_join_is_offered(
    tmp_path: Path, press: Any
) -> None:
    def make() -> dict[str, Any]:
        return run_plain(
            "match people to notes",
            warehouse=_db(tmp_path),
            grantable={"people", "notes"},
            dialect="sqlite",
            space_id="sp-connected",
            chat=_Script("select p.name from people p join notes n on p.name = n.note_text"),
        )["envelope"]

    env = make()
    assert env["abstained"] is True
    assert env["rows"] == []
    assert "Join on" not in env["text"]
    assert "people" in env["text"] and "notes" in env["text"]
    assert "no confirmed link" in env["text"].lower()
    assert not env.get("clarify")
    assert press(make) == []


def test_unsure_card_buttons_both_work(press: Any) -> None:
    from dms_executor.confidence import apply_answer_bar, note_question

    def make() -> dict[str, Any]:
        note_question("What is the total")
        env = _served()
        apply_answer_bar(env, bar=0.99)
        return env

    replies = press(make)
    assert len(replies) == 2
    assert replies[0]["rows"] == [{"n": 10}]
    assert replies[1]["abstained"] is True
    assert "Type the question" in replies[1]["text"]


def test_cube_card_buttons_work(press: Any) -> None:
    from dms_executor.cube.offer import _clarify_envelope

    readings = [
        {"id": "r1", "text": "Total by order", "sql_preview": ""},
        {"id": "r2", "text": "Total by line", "sql_preview": ""},
    ]
    replies = press(lambda: _clarify_envelope("total", readings, space_id=None, session_id=None))
    assert [r["rows"] for r in replies] == [[{"n": 10}], [{"n": 10}]]


def _calls(node: ast.AST) -> set[str]:
    out = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            func = child.func
            out.add(func.id if isinstance(func, ast.Name) else getattr(func, "attr", ""))
    return out


def test_every_function_that_shows_a_card_also_stores_it() -> None:
    savers = {"_save", "save_sql_readings", "save_question_readings", "save_choice_plan"}
    unsaved = []
    for path in sorted(_SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.FunctionDef):
                continue
            calls = _calls(node)
            if "attach_clarify_block" in calls and not calls & savers:
                unsaved.append(f"{path.name}:{node.name}")
    assert unsaved == []
