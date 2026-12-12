"""DMS_PLAIN_PATH. Default on unless the raw value is the digit 0.

Covers the compact schema map, catalog FK joins, learned SQL rerun, thin
ask-back, the versioned prompt pack, the tool loop, and answer composition
with a number check. No eval-pack text is used as an example.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from dms_core.pii import Masker
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import (
    FIRST_CALL_S,
    FLAG,
    cache_builds,
    enabled,
    first_call_s,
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


def _answer(
    text: str, figures: tuple[float, ...] = (), chart_hint: str = "none"
) -> dict[str, Any]:
    return _use(
        "return_answer",
        {
            "direct_answer": text,
            "explanation": "none",
            "chart_hint": chart_hint,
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


def test_flag_is_on_unless_digit_zero_and_honours_bools() -> None:
    assert enabled() is True
    assert enabled("0") is False
    assert enabled("1") is True
    assert enabled("true") is True
    assert enabled(" 0") is False
    assert enabled("0\n") is False
    assert enabled(0) is False
    assert enabled(1) is True
    assert enabled(True) is True
    assert enabled(False) is False
    assert enabled(env={FLAG: True}) is True
    assert enabled(env={FLAG: False}) is False
    assert enabled(env={FLAG: "0"}) is False
    assert enabled(env={FLAG: "1"}) is True
    assert enabled(env={}) is True


def test_prompt_pack_is_versioned_and_has_no_eval_example() -> None:
    assert prompt_version() == "7"
    text = system_prompt()
    assert "return_answer" in text
    assert "DMSMASK_" in text
    assert "compact map" in text
    assert "sample_rows" not in text
    packed = (prompt_dir() / "context.xml").read_text(encoding="utf-8")
    assert "<question>" in packed
    assert "<examples>" in packed
    assert "eval" not in packed.lower() or "no eval" in packed.lower()
    for path in prompt_dir().iterdir():
        body = path.read_text(encoding="utf-8")
        assert "mini_dev" not in body
        assert "bird" not in body.lower()


def test_flag_off_does_not_call_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)
    monkeypatch.setenv(FLAG, "0")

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


def test_default_on_calls_the_model(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)
    called = {"n": 0}

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        called["n"] += 1
        return _use("run_sql", {"sql": "select qty from people"}, "1")

    env = take_plain(
        "how many",
        warehouse=db,
        grantable={"people"},
        dialect="sqlite",
        space_id="s",
        session_id="a",
        chat=Script([_step]),
    )
    assert env is not None
    assert called["n"] >= 1
    assert env.get("provenance") == "ai"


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
            return _use("run_sql", {"sql": "select email, full_name, qty from people"}, "3")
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
    assert "<sample_rows>" not in prefix["text"]
    assert "samples:" in prefix["text"]
    assert prefix["text"] == script.calls[3]["messages"][0]["content"][0]["text"]
    user = script.calls[0]["messages"][1]["content"]
    assert "SELECT qty FROM people" in user
    assert "<question>" in user
    assert script.calls[0]["tools"] == ["list_tables", "describe_table", "run_sql"]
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
    assert result["abstained"] is False
    assert "999" not in str(result["text"])
    assert {row["qty"] for row in result["rows"]} == {2, 5}
    assert "Here are the query results." in str(result["text"])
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
    assert again["ask_back"] is True
    assert "enough to answer" in str(again["text"])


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
    assert capped["ask_back"] is True

    repeated = Script([_use("list_tables", {}, "1"), _use("list_tables", {}, "2")])
    stopped = run_plain(
        "names again", warehouse=db, grantable={"people"}, dialect="sqlite", chat=repeated
    )
    assert stopped["tool_turns"] == 2
    assert any(
        "repeated_tool" in str(item) for item in stopped["envelope"].get("assumptions") or []
    )


def test_catalog_fk_join_runs_and_a_guessed_join_does_not(tmp_path: Path) -> None:
    db = tmp_path / "fk.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table people (id integer primary key, qty integer)")
    con.execute(
        "create table orders (id integer primary key, "
        "person_id integer not null references people(id), qty integer)"
    )
    con.execute("insert into people values (1, 2), (2, 5)")
    con.execute("insert into orders values (10, 1, 3), (11, 2, 7)")
    con.execute("create table notes (id integer primary key, body text)")
    con.execute("insert into notes values (1, 'x')")
    con.commit()
    con.close()
    sql = (
        "select orders.qty from orders join people on orders.person_id = people.id"
    )

    def _ok(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        if joined.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([3, 7])
        if not any(call["tools"] == ["return_answer"] for call in joined.calls):
            return _use("run_sql", {"sql": sql}, "1")
        return _answer("qty 3 and 7", (3, 7))

    joined = Script([_ok])
    result = run_plain(
        "joined qty",
        warehouse=db,
        grantable={"people", "orders"},
        dialect="sqlite",
        space_id="s",
        chat=joined,
    )
    assert result["abstained"] is False
    assert result["envelope"]["plain_executes"] == 1
    assert {row["qty"] for row in result["rows"]} == {3, 7}
    assert_envelope_valid(result["envelope"])

    guessed = (
        "select people.qty from people join notes on people.id = notes.id"
    )

    def _bad(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        return _use("run_sql", {"sql": guessed}, "1")

    refused = run_plain(
        "guessed join",
        warehouse=db,
        grantable={"people", "notes"},
        dialect="sqlite",
        space_id="s",
        chat=Script([_bad]),
    )
    assumptions = " ".join(str(item) for item in refused["envelope"].get("assumptions") or [])
    assert refused["envelope"]["plain_executes"] == 0
    assert refused["abstained"] is True
    assert "unverified_join" in assumptions


def test_learned_sql_reruns_without_the_tool_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)
    monkeypatch.setattr(
        "dms_executor.learned_memory.exact_action",
        lambda *_a, **_k: ("run", "select qty from people"),
    )

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([2, 5])
        if tools == ["return_answer"]:
            return _answer("qty 2 and 5", (2, 5))
        raise AssertionError(f"tool loop ran with {tools}")

    script = Script([_step])
    result = run_plain(
        "how many",
        warehouse=db,
        grantable={"people"},
        dialect="sqlite",
        space_id="s",
        session_id="a",
        asker="a",
        chat=script,
    )
    assert result["abstained"] is False
    assert result["tool_turns"] == 0
    assert result["envelope"]["plain_executes"] == 1
    assert {row["qty"] for row in result["rows"]} == {2, 5}
    assert_envelope_valid(result["envelope"])


def test_no_model_falls_through_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Product default on, no ov_ key: do not hold the ask. Existing path can run."""
    for name in ("OPENVAULT_API_KEY", "CORTEX_API_KEY", "OPENVAULT_URL"):
        monkeypatch.delenv(name, raising=False)
    db = tmp_path / "t.sqlite"
    _db(db)
    t0 = time.perf_counter()
    env = take_plain(
        "how many",
        warehouse=db,
        grantable={"people"},
        dialect="sqlite",
        space_id="s",
        session_id="a",
    )
    elapsed = time.perf_counter() - t0
    assert env is None
    assert elapsed < 1.0


def test_unreachable_model_falls_through_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENVAULT_API_KEY", "ov_test_not_a_real_key")
    monkeypatch.setenv("OPENVAULT_URL", "http://127.0.0.1:9")
    db = tmp_path / "t.sqlite"
    _db(db)
    t0 = time.perf_counter()
    env = take_plain(
        "how many",
        warehouse=db,
        grantable={"people"},
        dialect="sqlite",
        space_id="s",
        session_id="a",
    )
    elapsed = time.perf_counter() - t0
    assert env is None
    assert elapsed < FIRST_CALL_S + 1.0


def test_no_model_existing_path_still_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_sell_profile_01 import PACK_Q, _ask, _Spoof

    monkeypatch.setenv(FLAG, "1")
    for name in ("OPENVAULT_API_KEY", "CORTEX_API_KEY", "OPENVAULT_URL"):
        monkeypatch.delenv(name, raising=False)
    t0 = time.perf_counter()
    env = _ask(tmp_path, _Spoof(), PACK_Q)
    elapsed = time.perf_counter() - t0
    assert elapsed < 5.0
    assert_envelope_valid(env)
    assert env["badge"] == "L1_GOVERNED_METRIC"
    assert env.get("provenance") != "ai"


def test_no_model_records_find_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_core.ask_stream import bind_ask, clear_asks, finish_ask, wait_events

    for name in ("OPENVAULT_API_KEY", "CORTEX_API_KEY", "OPENVAULT_URL"):
        monkeypatch.delenv(name, raising=False)
    clear_asks()
    token = bind_ask("plainmiss01")
    db = tmp_path / "t.sqlite"
    _db(db)
    try:
        env = take_plain(
            "how many",
            warehouse=db,
            grantable={"people"},
            dialect="sqlite",
            space_id="s",
            session_id="a",
        )
        events, _done = wait_events("plainmiss01", 0, 0.2)
    finally:
        finish_ask(token)
        clear_asks()
    assert env is None
    stages = {(item.get("stage"), item.get("status")) for item in events}
    assert ("find", "failed") in stages
    assert ("understand", "done") in stages


def test_first_call_s_default_is_3(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_PLAIN_FIRST_CALL_S", raising=False)
    assert FIRST_CALL_S == 3.0
    assert first_call_s() == 3.0


def test_first_call_s_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_PLAIN_FIRST_CALL_S", "7.5")
    assert first_call_s() == 7.5
    monkeypatch.setenv("DMS_PLAIN_FIRST_CALL_S", "0")
    assert first_call_s() == FIRST_CALL_S
    monkeypatch.setenv("DMS_PLAIN_FIRST_CALL_S", "nope")
    assert first_call_s() == FIRST_CALL_S


def test_guarded_first_hop_uses_override(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.plain_path import _guarded_ov

    monkeypatch.setenv("DMS_PLAIN_FIRST_CALL_S", "7.5")
    seen: list[dict[str, Any]] = []

    def _fake(
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        timeout: float = 30.0,
        deadline: float | None = None,
        default_wait_s: float | None = None,
    ) -> dict[str, Any]:
        seen.append(
            {
                "timeout": timeout,
                "deadline": deadline,
                "default_wait_s": default_wait_s,
                "tools": tools,
            }
        )
        return {"choices": [{"message": {"content": "{}"}}]}

    monkeypatch.setattr("dms_executor.plain_path.ov_chat", _fake)
    _guarded_ov()([], tools=None)
    assert seen[0]["timeout"] == 7.5
    assert seen[0]["default_wait_s"] == 7.5


def _northwind(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("create table customers (CustomerID text primary key, CompanyName text)")
    con.execute("create table orders (OrderID integer primary key, CustomerID text)")
    con.execute(
        "create table order_details (OrderID integer, ProductID integer, "
        "UnitPrice real, Quantity integer)"
    )
    con.execute("insert into customers values ('ALFKI', 'Alfreds'), ('ANATR', 'Ana Trujillo')")
    con.execute("insert into orders values (10248, 'ALFKI'), (10249, 'ANATR')")
    con.execute("insert into order_details values (10248, 1, 10, 2), (10249, 2, 20, 3)")
    con.commit()
    con.close()


def test_name_match_join_runs_northwind_shape(tmp_path: Path) -> None:
    db = tmp_path / "nw.sqlite"
    _northwind(db)
    sql = (
        "select customers.CompanyName, "
        "sum(order_details.UnitPrice * order_details.Quantity) as revenue "
        "from order_details "
        "join orders on order_details.OrderID = orders.OrderID "
        "join customers on orders.CustomerID = customers.CustomerID "
        "group by customers.CompanyName"
    )

    def _ok(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        if joined.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([20, 60])
        if not any(call["tools"] == ["return_answer"] for call in joined.calls):
            return _use("run_sql", {"sql": sql}, "1")
        return _answer("Alfreds 20 and Ana Trujillo 60", (20, 60))

    joined = Script([_ok])
    result = run_plain(
        "Who are the top 5 customers by revenue?",
        warehouse=db,
        grantable={"customers", "orders", "order_details"},
        dialect="sqlite",
        space_id="s",
        chat=joined,
    )
    assert result["abstained"] is False, result["text"]
    assert result["envelope"]["plain_executes"] == 1
    names = {row["CompanyName"] for row in result["rows"]}
    assert names == {"Alfreds", "Ana Trujillo"}
    assert_envelope_valid(result["envelope"])


def test_grouping_by_id_without_lookup_name_does_not_run(tmp_path: Path) -> None:
    db = tmp_path / "nw.sqlite"
    _northwind(db)
    sql = (
        "select orders.CustomerID, sum(order_details.Quantity) as n "
        "from order_details join orders on order_details.OrderID = orders.OrderID "
        "group by orders.CustomerID"
    )
    seen: list[str] = []

    def _bad(messages: list[dict[str, Any]]) -> dict[str, Any]:
        seen.append(json.dumps(messages))
        return _use("run_sql", {"sql": sql}, "1")

    refused = run_plain(
        "top customers",
        warehouse=db,
        grantable={"customers", "orders", "order_details"},
        dialect="sqlite",
        space_id="s",
        chat=Script([_bad]),
    )
    assert refused["envelope"]["plain_executes"] == 0
    assert any("lookup_name_missing" in blob for blob in seen)


def test_question_year_is_kept_in_the_answer(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table orders (year integer, n integer)")
    con.execute("insert into orders values (1997, 408)")
    con.commit()
    con.close()
    sql = "select n from orders where year = 1997"

    def _ok(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        if script.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([408, 1997])
        if not any(call["tools"] == ["return_answer"] for call in script.calls):
            return _use("run_sql", {"sql": sql}, "1")
        return _answer("There were {f1} orders in 1997.", (408,))

    script = Script([_ok])
    result = run_plain(
        "How many orders were placed in 1997?",
        warehouse=db,
        grantable={"orders"},
        dialect="sqlite",
        chat=script,
    )
    assert result["abstained"] is False, result["text"]
    assert "408" in str(result["text"])
    assert "1997" in str(result["text"])
    assert "requested year" not in str(result["text"]).lower()


def test_numbers_backed_allows_question_literals() -> None:
    from dms_executor.plain_figures import narrative_from_rows, numbers_backed

    rows = [{"n": 408}]
    assert numbers_backed("There were 408 orders in 1997.", rows, question="orders in 1997")
    assert not numbers_backed("There were 408 orders in 1997.", rows)
    assert not numbers_backed("There were 999 orders in 1997.", rows, question="orders in 1997")
    table = [
        {"CompanyName": "Alfreds", "revenue": 20},
        {"CompanyName": "Ana Trujillo", "revenue": 60},
    ]
    text = narrative_from_rows(table)
    assert text == "Here are the query results."
    assert numbers_backed(text, table)


def _stock_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("create table stock (warehouse text, qty integer)")
    con.execute("insert into stock values ('WH-A', 110), ('WH-B', 80), ('WH-C', 40)")
    con.commit()
    con.close()


def test_ranked_table_summary_without_placeholders_is_served(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _stock_db(db)
    sql = "select warehouse, qty from stock order by qty desc"
    summary = "WH-A leads with 110, followed by WH-B (80) and WH-C (40)."
    hint = '{"type":"bar","x":"warehouse","y":["qty"]}'

    def _ok(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        if script.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([110, 80, 40])
        if not any(call["tools"] == ["return_answer"] for call in script.calls):
            return _use("run_sql", {"sql": sql}, "1")
        return _answer(summary, (), hint)

    script = Script([_ok])
    result = run_plain(
        "who has the most stock",
        warehouse=db,
        grantable={"stock"},
        dialect="sqlite",
        chat=script,
    )
    assert result["abstained"] is False, result["text"]
    assert "WH-A leads with 110" in str(result["text"])
    assert "WH-B (80)" in str(result["text"])
    assert "Here are the query results." not in str(result["text"])
    assert result["rows"] == [
        {"warehouse": "WH-A", "qty": 110},
        {"warehouse": "WH-B", "qty": 80},
        {"warehouse": "WH-C", "qty": 40},
    ]
    env = result["envelope"]
    chart = env.get("chart")
    assert isinstance(chart, dict)
    assert chart.get("type") == "bar"
    assert chart.get("kind") == "bar"
    assert chart.get("x") == "warehouse"
    assert chart.get("y") == ["qty"]
    spec = env.get("chart_spec")
    assert isinstance(spec, dict)
    assert spec.get("type") == "bar"
    assert spec.get("x") == "warehouse"
    assert spec.get("y") == ["qty"]
    assert_envelope_valid(env)


def test_ranked_summary_invented_figure_is_not_served(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _stock_db(db)
    sql = "select warehouse, qty from stock order by qty desc"

    def _ok(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        if script.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([999])
        if not any(call["tools"] == ["return_answer"] for call in script.calls):
            return _use("run_sql", {"sql": sql}, "1")
        return _answer("WH-A leads with 999.", ())

    script = Script([_ok])
    result = run_plain(
        "who has the most stock",
        warehouse=db,
        grantable={"stock"},
        dialect="sqlite",
        chat=script,
    )
    assert result["abstained"] is False, result["text"]
    assert "999" not in str(result["text"])
    assert "Here are the query results." in str(result["text"])
    assert len(result["rows"]) == 3


def test_ranked_summary_is_kept_when_the_check_cannot_run(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _stock_db(db)
    sql = "select warehouse, qty from stock order by qty desc"
    summary = "WH-A leads with 110, followed by WH-B (80) and WH-C (40)."

    def _ok(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        if script.calls[-1]["tools"] == ["list_quantities"]:
            raise RuntimeError("ov_http_400")
        if not any(call["tools"] == ["return_answer"] for call in script.calls):
            return _use("run_sql", {"sql": sql}, "1")
        return _answer(summary, ())

    script = Script([_ok])
    result = run_plain(
        "who has the most stock",
        warehouse=db,
        grantable={"stock"},
        dialect="sqlite",
        chat=script,
    )
    assert result["abstained"] is False, result["text"]
    assert "WH-A leads with 110" in str(result["text"])
    assert "Here are the query results." not in str(result["text"])
    assert len(result["rows"]) == 3


def test_placeholder_first_answer_is_repaired_to_a_summary(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _stock_db(db)
    sql = "select warehouse, qty from stock order by qty desc"
    summary = "WH-A leads with 110, followed by WH-B (80) and WH-C (40)."
    answers = {"n": 0}

    def _ok(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        if script.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([110, 80, 40])
        if script.calls[-1]["tools"] == ["return_answer"]:
            answers["n"] += 1
            if answers["n"] == 1:
                return _answer("Here are the query results.", ())
            return _answer(summary, ())
        return _use("run_sql", {"sql": sql}, "1")

    script = Script([_ok])
    result = run_plain(
        "who has the most stock",
        warehouse=db,
        grantable={"stock"},
        dialect="sqlite",
        chat=script,
    )
    assert result["abstained"] is False, result["text"]
    assert answers["n"] >= 2
    assert "WH-A leads with 110" in str(result["text"])
    assert "Here are the query results." not in str(result["text"])


def test_money_figures_are_grouped_and_match_the_rows(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table sales (company text, revenue real)")
    con.execute(
        "insert into sales values ('QUICK-Stop', 110277.305), "
        "('Ernst Handel', 104874.9785)"
    )
    con.commit()
    con.close()
    sql = "select company, revenue from sales order by revenue desc"

    def _ok(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        if script.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([110, 277.31, 104, 874.98])
        if not any(call["tools"] == ["return_answer"] for call in script.calls):
            return _use("run_sql", {"sql": sql}, "1")
        return _answer(
            "QUICK-Stop leads with {f1}, followed by Ernst Handel ({f2}).",
            (110277.305, 104874.9785),
        )

    script = Script([_ok])
    result = run_plain(
        "top customers by revenue",
        warehouse=db,
        grantable={"sales"},
        dialect="sqlite",
        chat=script,
    )
    assert result["abstained"] is False, result["text"]
    text = str(result["text"])
    assert "110,277.31" in text
    assert "104,874.98" in text
    assert "110277.305" not in text
    assert "Here are the query results." not in text
    assert_envelope_valid(result["envelope"])


def test_214_row_list_returned_in_full_via_http_ask_and_xlsx_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """214-row list returns all 214 rows on /v1/chat/ask and /v1/chat/export.xlsx."""
    import io

    import duckdb
    import httpx
    from dms_core import ov_chat
    from dms_executor import plain_path
    from openpyxl import load_workbook
    from test_ov_wait_01 import _SPACE, _ask_client, _Cortex

    monkeypatch.setattr(ov_chat, "_sleep", lambda _s: None)
    monkeypatch.setattr(
        httpx,
        "post",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no live network")),
    )
    cortex = _Cortex()
    client = _ask_client(tmp_path, monkeypatch, cortex)
    con = duckdb.connect(str(tmp_path / "ov_wait.duckdb"))
    try:
        con.execute("DELETE FROM suppliers")
        con.executemany(
            "INSERT INTO suppliers "
            "(supplier_id, supplier_name, country, lead_time_days, risk_score, last_audit_date) "
            "VALUES (?, ?, ?, ?, ?, DATE '2026-09-01')",
            [
                (
                    f"SUP-{idx:03d}",
                    f"Supplier {idx:03d}",
                    "MY",
                    idx,
                    round(10.25 + idx, 2),
                )
                for idx in range(1, 215)
            ],
        )
    finally:
        con.close()

    sql = (
        "SELECT supplier_id, lead_time_days, risk_score "
        "FROM suppliers ORDER BY lead_time_days"
    )

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([214, 11.25, 224.25])
        if tools == ["return_answer"]:
            return _answer(
                "{f1} suppliers are listed, from SUP-001 ({f2}) to SUP-214 ({f3}).",
                (214, 11.25, 224.25),
            )
        return _use("run_sql", {"sql": sql}, "sql_214")

    script = Script([_step])
    monkeypatch.setenv(plain_path.FLAG, "1")
    monkeypatch.setattr(plain_path, "ov_chat", script)
    try:
        resp = client.post(
            "/v1/chat/ask",
            json={
                "question": "List all suppliers with their lead times and risk scores",
                "space_id": _SPACE,
                "session_id": "ses_214_rows",
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert_envelope_valid(body)
        assert body["badge"] == "AI_SQL_RAN", body["text"]
        assert body["abstained"] is False
        assert len(body["rows"]) == 214
        assert body["rows"][0]["supplier_id"] == "SUP-001"
        assert body["rows"][199]["supplier_id"] == "SUP-200"
        assert body["rows"][200]["supplier_id"] == "SUP-201"
        assert body["rows"][213]["supplier_id"] == "SUP-214"
        assert body["rows"][213]["risk_score"] == pytest.approx(224.25)
        assert body["audit_receipt"]["include"]["row_count"] == 214
        assert len(body["audit_receipt"]["include"]["rows"]) == 214
        assert "214 suppliers are listed" in body["text"]
        assert "224.25" in body["text"]
        assert "capped" not in body["text"].lower()
        assert "truncat" not in body["text"].lower()

        compose_call = next(
            call for call in script.calls if call["tools"] == ["return_answer"]
        )
        tool_msg = next(
            msg for msg in compose_call["messages"] if msg.get("role") == "tool"
        )
        tool_payload = json.loads(tool_msg["content"])
        assert tool_payload["row_count"] == 214
        assert tool_payload["truncated"] is False

        exported = client.post("/v1/chat/export.xlsx", json={"envelope": body})
        assert exported.status_code == 200, exported.text
        wb = load_workbook(io.BytesIO(exported.content), read_only=True, data_only=True)
        sheet_rows = list(wb["Rows"].iter_rows(values_only=True))
        assert len(sheet_rows) == 215
        assert sheet_rows[1][0] == "SUP-001"
        assert sheet_rows[214][0] == "SUP-214"
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()


def test_ai_floor_direct_db_run_returns_all_214_rows_uncapped(tmp_path: Path) -> None:
    from dms_executor.ai_floor_direct import Db

    db_path = tmp_path / "items214.sqlite"
    con = sqlite3.connect(db_path)
    con.execute("create table items (idx integer primary key, label text)")
    con.executemany(
        "insert into items values (?, ?)",
        [(i, f"item-{i}") for i in range(1, 215)],
    )
    con.commit()
    con.close()
    with Db(db_path, "sqlite") as db:
        cols, rows, truncated = db.run("select idx, label from items order by idx")
    assert cols == ["idx", "label"]
    assert truncated is False
    assert len(rows) == 214
    assert rows[0] == (1, "item-1")
    assert rows[213] == (214, "item-214")


def test_scalar_deterministic_summary_skips_compose_on_llm_direct(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_LLM_DIRECT", "1")
    monkeypatch.setenv("DMS_TENANT_ID", "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    db = tmp_path / "orders.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table orders (year integer, n integer)")
    con.execute("insert into orders values (1997, 408)")
    con.commit()
    con.close()
    sql = "select n from orders where year = 1997"

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools != ["list_tables", "describe_table", "run_sql"]:
            raise AssertionError(f"unexpected extra model call with tools={tools}")
        reply = _use("run_sql", {"sql": sql}, "1")
        reply["served_provider"] = "claude-code"
        reply["served_model"] = "claude"
        return reply

    script = Script([_step])
    result = run_plain(
        "How many orders were placed in 1997?",
        warehouse=db,
        grantable={"orders"},
        dialect="sqlite",
        chat=script,
    )
    assert len(script.calls) == 1
    assert result["abstained"] is False, result["text"]
    assert result["text"] == "408 orders were placed in 1997."
    assert result["rows"] == [{"n": 408}]
    assert result["envelope"]["served_provider"] == "claude-code"
    assert_envelope_valid(result["envelope"])
