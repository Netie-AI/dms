"""DMS_PLAIN_PATH. Flag off unless the raw value is the exact string 1.

Covers the five founder additions: PII round-trip, ontology and samples,
the versioned prompt pack, the tool loop, and answer composition with a
number check. No eval-pack text is used as an example.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_core.pii import Masker
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import (
    FLAG,
    cache_builds,
    enabled,
    prompt_dir,
    prompt_version,
    reset_cache,
    run_plain,
    system_prompt,
    take_plain,
)

ROOT = Path(__file__).resolve().parents[1]


def _db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("create table people (email text, full_name text, qty integer)")
    con.execute(
        "insert into people values ('ada@example.com', 'Ada Lovelace', 2), "
        "('bea@example.com', 'Bea Miles', 5)"
    )
    con.execute("create table secrets (secret text)")
    con.execute("insert into secrets values ('hidden')")
    con.commit()
    con.close()


class Script:
    def __init__(self, steps: list[Any]) -> None:
        self.steps = steps
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]], timeout: float
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "messages": messages,
                "tools": [tool["function"]["name"] for tool in tools],
                "timeout": timeout,
            }
        )
        step = self.steps[min(len(self.calls) - 1, len(self.steps) - 1)]
        reply = step(messages) if callable(step) else step
        reply.setdefault("cost_usd", 0.01)
        return reply


def _use(name: str, args: dict[str, Any], tool_id: str = "t") -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": tool_id,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ]
    }


def _answer(text: str, figures: tuple[float, ...] = ()) -> dict[str, Any]:
    return _use(
        "return_answer",
        {
            "direct_answer": text,
            "explanation": "none",
            "chart_hint": "none",
            "caveats": "none",
            "figures": list(figures),
        },
        "ans",
    )


def _quantities(values: list[float]) -> dict[str, Any]:
    """The reply to the plain path's list_quantities check (#919)."""
    return _use("list_quantities", {"quantities": values}, "chk")


def _tokens(messages: list[dict[str, Any]]) -> list[str]:
    import re

    found: list[str] = []
    blob = json.dumps(messages)
    for token in re.findall(
        r"DMSMASK_(?:name|nric|phone|email|account|dob|passport|address|unknown)_\d{2,}",
        blob,
    ):
        if token not in found:
            found.append(token)
    return found


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    reset_cache()


def test_flag_is_exact_digit_and_honours_bools() -> None:
    assert enabled() is False
    assert enabled("1") is True
    assert enabled("true") is False
    assert enabled("True") is False
    assert enabled("yes") is False
    assert enabled("on") is False
    assert enabled("1\n") is False
    assert enabled(" 1") is False
    assert enabled(1) is False
    assert enabled(True) is True
    assert enabled(False) is False
    assert enabled(env={FLAG: True}) is True
    assert enabled(env={FLAG: False}) is False
    assert enabled(env={FLAG: "1"}) is True
    assert enabled(env={FLAG: "1 "}) is False


def test_prompt_pack_is_versioned_and_has_no_eval_example() -> None:
    assert prompt_version() == "2"
    text = system_prompt()
    assert "return_answer" in text
    assert "DMSMASK_" in text
    packed = (prompt_dir() / "context.xml").read_text(encoding="utf-8")
    assert "<question>" in packed
    assert "<examples>" in packed
    assert "eval" not in packed.lower() or "no eval" in packed.lower()
    for path in prompt_dir().iterdir():
        body = path.read_text(encoding="utf-8")
        assert "mini_dev" not in body
        assert "bird" not in body.lower()


def test_flag_off_does_not_call_the_model(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)

    def _boom(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise AssertionError("model called")

    assert (
        take_plain(
            "how many",
            warehouse=db,
            grantable={"people"},
            dialect="sqlite",
            space_id="s",
            session_id="a",
            chat=_boom,
        )
        is None
    )


def test_tools_schema_cache_ontology_and_composition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)
    monkeypatch.setattr(
        "dms_executor.learned_memory.examples_context",
        lambda *_a, **_k: "Question: earlier\nSQL: SELECT qty FROM people",
    )

    def _pack(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        raise AssertionError("eval pack was read")

    monkeypatch.setattr("dms_executor.verified_queries.retrieve_verified_examples", _pack)

    def _explore(messages: list[dict[str, Any]]) -> dict[str, Any]:
        if script.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([2, 5])
        if not any(call["tools"] == ["return_answer"] for call in script.calls):
            n = len(script.calls)
            if n == 1:
                return _use("list_tables", {}, "1")
            if n == 2:
                return _use("describe_table", {"table": "people"}, "2")
            if n == 3:
                return _use("sample_rows", {"table": "people"}, "3")
            return _use("run_sql", {"sql": "select email, full_name, qty from people"}, "4")
        tokens = _tokens(messages)
        return _answer(" ".join(tokens) + " qty 2 and 5", (2, 5))

    script = Script([_explore])
    onto = [
        {
            "kind": "rule",
            "payload": {
                "table": "people",
                "name": "headcount",
                "description": "A person row is one headcount.",
            },
        }
    ]
    first = run_plain(
        "who is listed",
        warehouse=db,
        grantable={"people"},
        dialect="sqlite",
        space_id="s",
        session_id="a",
        chat=script,
        ontology_items=onto,
        unmask_columns={"email", "full_name"},
    )
    second = run_plain(
        "who else",
        warehouse=db,
        grantable={"people"},
        dialect="sqlite",
        space_id="s",
        session_id="a",
        chat=script,
        ontology_items=onto,
    )
    assert cache_builds() == 1
    prefix = script.calls[0]["messages"][0]["content"][0]
    assert prefix["cache_control"] == {"type": "ephemeral"}
    assert "who is listed" not in prefix["text"]
    assert "headcount" in prefix["text"]
    assert "A person row is one headcount." in prefix["text"]
    assert prefix["text"] == script.calls[4]["messages"][0]["content"][0]["text"]
    user = script.calls[0]["messages"][1]["content"]
    assert "SELECT qty FROM people" in user
    assert "<question>" in user
    assert script.calls[0]["tools"] == ["list_tables", "describe_table", "sample_rows", "run_sql"]
    text = str(first["text"])
    assert "ada@example.com" in text
    assert "bea@example.com" in text
    assert text.index("ada@example.com") < text.index("bea@example.com")
    assert "DMSMASK_" not in text
    assert first["rows"] == [
        {"email": "ada@example.com", "full_name": "Ada Lovelace", "qty": 2},
        {"email": "bea@example.com", "full_name": "Bea Miles", "qty": 5},
    ]
    assert first["sql"]
    assert first["provenance"] == "ai"
    assert first["envelope"]["provenance"] == "ai"
    assert first["abstained"] is False
    assert first["envelope"]["badge"] == "AI_SQL_RAN"
    assert first["envelope"]["badge"] != "L2_VALIDATED"
    assert_envelope_valid(first["envelope"])
    assert second["provenance"] == "ai"


def test_caller_without_unmask_keeps_the_mask(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)

    def _step(messages: list[dict[str, Any]]) -> dict[str, Any]:
        if script.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([2, 5])
        if not any(call["tools"] == ["return_answer"] for call in script.calls):
            return _use("run_sql", {"sql": "select email, full_name, qty from people"}, "1")
        return _answer(" ".join(_tokens(messages)) + " qty 2 and 5", (2, 5))

    script = Script([_step])
    result = run_plain(
        "who is listed",
        warehouse=db,
        grantable={"people"},
        dialect="sqlite",
        space_id="s",
        chat=script,
    )
    text = str(result["text"])
    assert "ada@example.com" not in text
    assert "bea@example.com" not in text
    assert "Ada Lovelace" not in text
    assert "DMSMASK_" in text
    assert result["envelope"]["badge"] == "AI_SQL_RAN"
    assert {row["qty"] for row in result["rows"]} == {2, 5}
    assert all("@" not in str(row["email"]) for row in result["rows"])
    assert all(str(row["email"]).startswith("DMSMASK_") for row in result["rows"])
    assert_envelope_valid(result["envelope"])


def test_unverified_join_does_not_run(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)
    con = sqlite3.connect(db)
    con.execute("create table orders (buyer text, qty integer)")
    con.execute("insert into orders values ('ada@example.com', 1)")
    con.commit()
    con.close()
    sql = (
        "select people.qty from people join orders on people.email = orders.buyer"
    )
    calls = {"n": 0}

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            return _use("run_sql", {"sql": sql}, "1")
        return _answer("qty 2")

    result = run_plain(
        "joined qty",
        warehouse=db,
        grantable={"people", "orders"},
        dialect="sqlite",
        space_id="s",
        chat=Script([_step]),
    )
    assumptions = " ".join(str(item) for item in result["envelope"].get("assumptions") or [])
    assert result["envelope"]["plain_executes"] == 0
    assert result["abstained"] is True
    assert result["rows"] == []
    assert "unverified_join" in assumptions


def test_unmask_does_not_swap_tokens() -> None:
    masker = Masker()
    ada = masker.token("email", "ada@example.com")
    bea = masker.token("email", "bea@example.com")
    again = masker.token("email", "ada@example.com")
    assert ada == again
    assert ada != bea
    restored = masker.unmask(f"{bea} then {ada}")
    assert restored == "bea@example.com then ada@example.com"
    assert "DMSMASK_" not in restored


def test_number_not_in_rows_is_not_served(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)
    script = Script(
        [
            _use("run_sql", {"sql": "select qty from people"}, "1"),
            _answer("the total is 999"),
            _answer("the total is 999"),
        ]
    )
    result = run_plain(
        "how many",
        warehouse=db,
        grantable={"people"},
        dialect="sqlite",
        chat=script,
    )
    assert result["abstained"] is True
    assert "999" not in str(result["text"])
    # PLAIN-ABSTAIN-ROWS-01 (#939): an abstain serves no rows (E13).
    assert result["rows"] == []
    assert_envelope_valid(result["envelope"])
    assert "DMSMASK_" not in str(result["text"])
    assert result["provenance"] == "ai"


def test_empty_result_retries_once_and_identical_sql_stops(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)
    seen: list[str] = []

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        if retry.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([2, 5])
        if not seen:
            seen.append("empty")
            return _use("run_sql", {"sql": "select qty from people where qty = 99"}, "1")
        if seen == ["empty"]:
            seen.append("rows")
            return _use("run_sql", {"sql": "select qty from people"}, "2")
        return _answer("qty 2 and 5", (2, 5))

    retry = Script([_step])
    result = run_plain("qty", warehouse=db, grantable={"people"}, dialect="sqlite", chat=retry)
    assert result["abstained"] is False
    assert result["envelope"]["plain_executes"] == 2
    assert {row["qty"] for row in result["rows"]} == {2, 5}

    def _same(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        return _use("run_sql", {"sql": "select qty from people where qty = 99"}, "1")

    again = run_plain(
        "none", warehouse=db, grantable={"people"}, dialect="sqlite", chat=Script([_same])
    )
    assert again["envelope"]["plain_executes"] == 1
    assert again["abstained"] is True
    assert again["ask_back"] is False


def test_ungranted_asks_back_and_a_write_does_not(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)
    denied = run_plain(
        "the secret",
        warehouse=db,
        grantable={"people"},
        dialect="sqlite",
        chat=Script([_use("run_sql", {"sql": "select secret from secrets"}, "1")]),
    )
    assert denied["ask_back"] is True
    assert denied["abstained"] is True
    assert "secrets" in str(denied["text"])
    assert denied["envelope"]["plain_executes"] == 0
    assert denied["rows"] == []

    wiped = run_plain(
        "remove them",
        warehouse=db,
        grantable={"people"},
        dialect="sqlite",
        chat=Script([_use("run_sql", {"sql": "delete from people"}, "1")]),
    )
    assert wiped["ask_back"] is False
    assert wiped["envelope"]["plain_executes"] == 0
    con = sqlite3.connect(db)
    assert con.execute("select count(*) from people").fetchone()[0] == 2
    con.close()


def test_tool_turns_stop_at_six_and_on_a_repeat(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)

    def _fresh(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(looping.calls)
        return _use("describe_table", {"table": f"missing_{n}"}, str(n))

    looping = Script([_fresh])
    capped = run_plain("names", warehouse=db, grantable={"people"}, dialect="sqlite", chat=looping)
    assert capped["tool_turns"] == 6
    assert capped["envelope"]["plain_executes"] == 0
    assert len(looping.calls) == 6

    repeated = Script([_use("list_tables", {}, "1"), _use("list_tables", {}, "2")])
    stopped = run_plain(
        "names again", warehouse=db, grantable={"people"}, dialect="sqlite", chat=repeated
    )
    assert stopped["tool_turns"] == 2
    assert any(
        "repeated_tool" in str(item) for item in stopped["envelope"].get("assumptions") or []
    )
