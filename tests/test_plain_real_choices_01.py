"""NO-DEAD-END-01 Part A: a question back offers the choices the model wrote.

Found in 12 recorded cases: the model wrote two readings, each with its own
statement, and DMS threw one away because its words held a number ("more than
5% scrap", a machine named with digits). The person saw one button, or none.

A number in a reading stays when the question or that reading's own statement
holds it. A number the statement compares with, and that neither the question
nor a text value holds, is the model's suggestion and the choice says so. A
number no statement holds still removes the reading. Fewer than two choices:
the model is told once, then no card with one button.

Asserted on the POST /v1/chat/ask and /v1/chat/clarify/pick envelopes and on
what was sent to the scripted model (rules 10, 10a). Invented data only.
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

_Q = "Is the press line scrapping too much?"
_ANY = (
    "SELECT machine, SUM(scrap_qty) AS scrap FROM lots "
    "WHERE machine = 'PRS-03' AND scrap_qty > 0 GROUP BY machine"
)
_RATE = (
    "SELECT machine, ROUND(100.0 * SUM(scrap_qty) / SUM(pieces), 1) AS scrap_pct FROM lots "
    "WHERE machine = 'PRS-03' GROUP BY machine "
    "HAVING 100.0 * SUM(scrap_qty) / SUM(pieces) > 5"
)
_RATE_SHARE = (
    "SELECT machine, SUM(scrap_qty) * 1.0 / SUM(pieces) AS scrap_share FROM lots "
    "WHERE machine = 'PRS-03' GROUP BY machine HAVING SUM(scrap_qty) * 1.0 / SUM(pieces) > 0.05"
)
_TOTAL = "SELECT SUM(scrap_qty) AS scrap FROM lots"

_TWO = [
    {"text": "Any scrap at all on PRS-03: scrap quantity above 0", "sql": _ANY},
    {"text": "A high scrap rate on PRS-03: more than 5% of the pieces", "sql": _RATE},
]
_INVENTED = {"text": "All scrap: the total is 5,200", "sql": _TOTAL}
_GENERAL = "This question can be read more than one way. Which do you mean?"


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    fn = {"name": name, "arguments": json.dumps(args)}
    call = {"id": name, "type": "function", "function": fn}
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [call]}}]}


class _Model:
    """Plays the model: asks back with the readings it is given, then words the rows."""

    def __init__(self, *asks: list[dict[str, str]], message: str = "Too much by which measure?"):
        self.asks = list(asks)
        self.message = message
        self.seen: list[str] = []
        self.ask_turns = 0

    def __call__(self, messages: Any, *, tools: Any = None, timeout: float = 0) -> dict[str, Any]:
        names = [t["function"]["name"] for t in tools or []]
        text = json.dumps(messages, default=str)
        self.seen.append(text)
        if names == ["return_answer"]:
            return _call("return_answer", {"direct_answer": "The rows are below.", "figures": []})
        if "picked_reading" in text:
            raise AssertionError("the picked statement already ran; the model was asked again")
        self.ask_turns += 1
        readings = self.asks.pop(0) if len(self.asks) > 1 else self.asks[0]
        return _call(
            "ask_person",
            {"why": "several_readings", "message": self.message, "readings": readings},
        )


def _client(model: _Model, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    from dms_api import deps
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from dms_executor import Executor
    from dms_executor.clarify import _PENDING
    from fastapi.testclient import TestClient

    tmp_path.mkdir(parents=True, exist_ok=True)
    db = tmp_path / "lots.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE lots (machine VARCHAR, scrap_qty INTEGER, pieces INTEGER)")
    con.execute("INSERT INTO lots VALUES ('PRS-03', 6, 50), ('PRS-03', 0, 40), ('PRS-07', 1, 100)")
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
    executor._ledger_verified_query = lambda **_kwargs: None  # type: ignore[method-assign]
    app = create_app()
    app.dependency_overrides[deps.get_ask_service] = lambda: executor
    app.dependency_overrides[deps.get_cortex_client] = lambda: executor._cortex
    return TestClient(app)


def _ask(client: Any) -> dict[str, Any]:
    resp = client.post("/v1/chat/ask", json={"question": _Q, "session_id": "ses_choices"})
    assert resp.status_code == 200, resp.text
    env = resp.json()
    assert_envelope_valid(env)
    assert env["rows"] == [] and env["values"] == [] and env["sql_used"] is None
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


def _shown(env: dict[str, Any]) -> list[tuple[str, str]]:
    return [(r["text"], r.get("uses", "")) for r in (env.get("clarify") or {}).get("readings", [])]


def test_both_readings_with_their_own_numbers_are_offered(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = _Model(_TWO)
    env = _ask(_client(model, monkeypatch, tmp_path))
    assert env["text"] == "Too much by which measure?"
    assert _shown(env) == [
        # 0 is no limit the model chose; PRS-03 is a code (NO-DEAD-END-01 point 6).
        (_TWO[0]["text"], ""),
        (_TWO[1]["text"], "The AI chose this limit: 5%. Your data sets none."),
    ]
    assert model.ask_turns == 1, "nothing fell away, so the model was not asked again"
    assert "sql" not in env["clarify"]["readings"][0], "the statement stays server side"


def test_a_percent_written_as_a_share_in_the_statement_still_stays(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    share = [_TWO[0], {"text": _TWO[1]["text"], "sql": _RATE_SHARE}]
    env = _ask(_client(_Model(share), monkeypatch, tmp_path))
    assert [text for text, _uses in _shown(env)] == [r["text"] for r in share]
    assert _shown(env)[1][1] == "The AI chose this limit: 5%. Your data sets none."


@pytest.mark.parametrize(
    ("reading_id", "statement", "rows", "read"),
    [
        ("r1", _ANY, [{"machine": "PRS-03", "scrap": 6}], "scrap: 6"),
        ("r2", _RATE, [{"machine": "PRS-03", "scrap_pct": 6.7}], "scrap_pct: 6.7"),
    ],
)
def test_a_pick_runs_the_statement_of_that_choice(
    reading_id: str,
    statement: str,
    rows: list[dict[str, Any]],
    read: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    model = _Model(_TWO)
    client = _client(model, monkeypatch, tmp_path)
    card = _ask(client)
    env = _pick(client, card["clarify"], reading_id)
    assert env["abstained"] is False, env["text"]
    assert env["rows"] == rows
    assert env["sql_used"].split() == statement.split()
    assert "PRS-03" in env["text"] and read in env["text"], env["text"]


def test_a_number_no_statement_holds_still_removes_the_reading(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = _Model([*_TWO, _INVENTED])
    env = _ask(_client(model, monkeypatch, tmp_path))
    assert [text for text, _uses in _shown(env)] == [r["text"] for r in _TWO]
    said = json.dumps(env)
    assert "5,200" not in said and "5200" not in said


def test_the_message_follows_the_same_rule_and_is_never_a_choice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    held = _Model(_TWO, message="PRS-03 above 0, or above 5%?")
    env = _ask(_client(held, monkeypatch, tmp_path / "held"))
    assert env["text"] == "PRS-03 above 0, or above 5%?"

    invented = _Model(_TWO, message="Scrap was 5,200 pieces. Which do you mean?")
    env = _ask(_client(invented, monkeypatch, tmp_path / "invented"))
    assert env["text"] == _GENERAL
    assert _GENERAL not in [text for text, _uses in _shown(env)]
    assert "5,200" not in json.dumps(env)


def test_one_reading_left_tells_the_model_once_then_shows_a_card_of_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = _Model([_TWO[0], _INVENTED])
    env = _ask(_client(model, monkeypatch, tmp_path))
    assert model.ask_turns == 2, "told once, and asked no more"
    told = model.seen[1]
    assert "readings_fell_away" in told
    assert _INVENTED["text"] in told, "the model hears which reading fell away"
    assert model.seen[0].count("readings_fell_away") == 0
    # The second answer offers no more than the first: the first card stands (point 5).
    assert [text for text, _uses in _shown(env)] == [_TWO[0]["text"]]
    assert env["text"] == "Too much by which measure?"
    assert env["abstained"] is True
    assert "5,200" not in json.dumps(env)


def test_nothing_fell_away_so_one_choice_is_a_card_as_on_main(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lone = [{"text": "Scrap per machine", "sql": _TOTAL}]
    model = _Model(lone)
    env = _ask(_client(model, monkeypatch, tmp_path))
    assert model.ask_turns == 1 and "readings_fell_away" not in model.seen[-1]
    assert [text for text, _uses in _shown(env)] == ["Scrap per machine"]


class _Late(_Model):
    """Asks back, then fails on the extra call."""

    def __call__(self, messages: Any, *, tools: Any = None, timeout: float = 0) -> dict[str, Any]:
        if "readings_fell_away" in json.dumps(messages, default=str):
            self.seen.append("extra call")
            raise TimeoutError("late")
        return super().__call__(messages, tools=tools, timeout=timeout)


def test_a_failed_extra_call_shows_the_card_already_made(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = _Late([_TWO[0], _INVENTED], message="Above 0, or something else?")
    env = _ask(_client(model, monkeypatch, tmp_path))
    assert model.seen[-1] == "extra call"
    assert env["text"] == "Above 0, or something else?"
    assert [text for text, _uses in _shown(env)] == [_TWO[0]["text"]]


def test_a_late_extra_call_shows_the_card_already_made(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lefts = iter([30.0, 25.0])
    model = _Model([_TWO[0], _INVENTED], _TWO)
    client = _client(model, monkeypatch, tmp_path)
    monkeypatch.setattr(plain_path, "_turn_left_s", lambda: next(lefts, -1.0))
    env = _ask(client)
    assert model.ask_turns == 2, "the extra call was made"
    assert [text for text, _uses in _shown(env)] == [_TWO[0]["text"]], "but it came late"


def test_no_extra_call_with_less_than_20_seconds_left(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = _Model([_TWO[0], _INVENTED], _TWO)
    client = _client(model, monkeypatch, tmp_path)
    monkeypatch.setattr(plain_path, "_turn_left_s", lambda: 19.0)
    env = _ask(client)
    assert model.ask_turns == 1
    assert "readings_fell_away" not in json.dumps(model.seen)
    assert [text for text, _uses in _shown(env)] == [_TWO[0]["text"]]


_NONE_PASS = {
    "text": "more than 5% of the pieces",
    "sql": "SELECT machine, SUM(scrap_qty) AS scrap FROM lots WHERE pieces > 1000 "
    "GROUP BY machine HAVING 100.0 * SUM(scrap_qty) / SUM(pieces) > 5",
}


def test_a_pick_with_no_rows_is_said_as_an_answer_and_not_sent_to_the_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = _Model([_TWO[0], _NONE_PASS])
    client = _client(model, monkeypatch, tmp_path)
    card = _ask(client)
    asked = len(model.seen)
    env = _pick(client, card["clarify"], "r2")
    assert env["text"] == "No rows pass this: more than 5% of the pieces."
    assert env["rows"] == [] and env["values"] == []
    assert env["sql_used"].split() == _NONE_PASS["sql"].split()
    assert len(model.seen) == asked, "the model was not asked again"
    assert "empty_result" not in json.dumps(model.seen)


def test_a_reading_after_the_model_was_told_brings_back_two_choices(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = _Model([_TWO[0], _INVENTED], _TWO)
    env = _ask(_client(model, monkeypatch, tmp_path))
    assert "readings_fell_away" in model.seen[1]
    assert [text for text, _uses in _shown(env)] == [r["text"] for r in _TWO]
