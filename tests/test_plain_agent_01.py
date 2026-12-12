"""DMS_PLAIN_AGENT. Default on unless the digit 0.

Tool-using loop on the direct path: search_schema, describe_table,
sample_values, run_sql, answer. Scripted fake model. No live key.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import (
    AGENT_FLAG,
    AGENT_TOOLS,
    FIRST_CALL_S,
    FLAG,
    LEGACY_TOOLS,
    MAX_TOOL_TURNS,
    agent_enabled,
    agent_system_prompt,
    fixed_prompt_tokens,
    reset_cache,
    run_plain,
    schema_map,
    take_plain,
)
from dms_executor.schema_context import estimate_tokens
from test_plain_path_01 import Script, _answer, _db, _quantities, _use

WIDE_TABLES = 321


def _agent_answer(text: str, figures: tuple[float, ...] = ()) -> dict[str, Any]:
    return _use(
        "answer",
        {
            "direct_answer": text,
            "explanation": "none",
            "chart_hint": "none",
            "caveats": "none",
            "figures": list(figures),
        },
        "ans",
    )


def _wide_db(path: Path, n: int = WIDE_TABLES) -> list[str]:
    con = sqlite3.connect(path)
    names: list[str] = []
    for i in range(1, n + 1):
        name = f"t_{i:03d}"
        names.append(name)
        con.execute(f'create table "{name}" (id integer primary key, name text, amt integer)')
        con.execute(f"insert into \"{name}\" values (1, 'a', {i})")
    con.commit()
    con.close()
    return names


@pytest.fixture(autouse=True)
def _clean() -> None:
    reset_cache()


def test_agent_flag_is_on_unless_digit_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(AGENT_FLAG, raising=False)
    assert agent_enabled() is True
    assert agent_enabled("0") is False
    assert agent_enabled("1") is True
    assert agent_enabled("true") is True
    assert agent_enabled(" 0") is False
    assert agent_enabled(0) is False
    assert agent_enabled(1) is True
    assert agent_enabled(True) is True
    assert agent_enabled(False) is False
    assert agent_enabled(env={AGENT_FLAG: True}) is True
    assert agent_enabled(env={AGENT_FLAG: False}) is False
    assert agent_enabled(env={AGENT_FLAG: "0"}) is False
    assert agent_enabled(env={}) is True


def test_agent_off_keeps_legacy_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(AGENT_FLAG, "0")
    reset_cache()
    db = tmp_path / "t.sqlite"
    _db(db)

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([2, 5])
        if tools == ["return_answer"]:
            return _answer("qty 2 and 5", (2, 5))
        return _use("run_sql", {"sql": "select qty from people"}, "1")

    script = Script([_step])
    result = run_plain(
        "how many",
        warehouse=db,
        grantable={"people"},
        dialect="sqlite",
        chat=script,
    )
    assert script.calls[0]["tools"] == list(LEGACY_TOOLS)
    prefix = script.calls[0]["messages"][0]["content"][0]["text"]
    assert "samples:" in prefix
    assert "search_schema" not in prefix
    assert result["abstained"] is False
    assert {row["qty"] for row in result["rows"]} == {2, 5}
    assert_envelope_valid(result["envelope"])


def test_each_agent_tool_and_served_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(AGENT_FLAG, "1")
    reset_cache()
    db = tmp_path / "t.sqlite"
    _db(db)
    seen: list[str] = []

    def _step(messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([2, 5])
        n = sum(1 for call in script.calls if call["tools"] != ["list_quantities"])
        if n == 1:
            seen.append("search_schema")
            return _use("search_schema", {"query": "people"}, "1")
        blob = json.dumps(messages)
        if n == 2:
            seen.append("describe_table")
            assert "people" in blob
            return _use("describe_table", {"table": "people"}, "2")
        if n == 3:
            seen.append("sample_values")
            assert "qty" in blob
            return _use("sample_values", {"table": "people", "column": "qty"}, "3")
        if n == 4:
            seen.append("run_sql")
            assert "2" in blob or "5" in blob
            return _use("run_sql", {"sql": "select qty from people"}, "4")
        seen.append("answer")
        assert "row_count" in blob
        return _agent_answer("qty {f1} and {f2}", (2, 5))

    script = Script([_step])
    result = run_plain(
        "how many people qty",
        warehouse=db,
        grantable={"people"},
        dialect="sqlite",
        space_id="s",
        session_id="a",
        chat=script,
        unmask_columns={"qty"},
    )
    assert seen == [
        "search_schema",
        "describe_table",
        "sample_values",
        "run_sql",
        "answer",
    ]
    assert script.calls[0]["tools"] == list(AGENT_TOOLS)
    prefix = script.calls[0]["messages"][0]["content"][0]["text"]
    assert "samples:" not in prefix
    assert "search_schema" in prefix
    assert "Call answer" in agent_system_prompt() or "call answer" in agent_system_prompt()
    text = str(result["text"])
    assert "2" in text and "5" in text
    assert {row["qty"] for row in result["rows"]} == {2, 5}
    assert result["abstained"] is False
    assert result["envelope"]["badge"] == "AI_SQL_RAN"
    assert result["provenance"] == "ai"
    assert result["tool_turns"] == 5
    assert_envelope_valid(result["envelope"])


def test_step_budget_stops_at_six(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(AGENT_FLAG, "1")
    reset_cache()
    db = tmp_path / "t.sqlite"
    _db(db)

    def _fresh(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(looping.calls)
        return _use("search_schema", {"query": f"missing_{n}"}, str(n))

    looping = Script([_fresh])
    capped = run_plain(
        "names", warehouse=db, grantable={"people"}, dialect="sqlite", chat=looping
    )
    assert capped["tool_turns"] == MAX_TOOL_TURNS
    assert capped["envelope"]["plain_executes"] == 0
    assert len(looping.calls) == MAX_TOOL_TURNS
    assert capped["ask_back"] is True
    assert capped["abstained"] is True
    assert_envelope_valid(capped["envelope"])


def test_321_table_fixed_prompt_under_5000_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(AGENT_FLAG, "1")
    reset_cache()
    db = tmp_path / "wide.sqlite"
    names = _wide_db(db, WIDE_TABLES)
    mapped = schema_map(
        db,
        set(names),
        dialect="sqlite",
        space_id=None,
        ontology_items=[],
    )
    assert len(mapped["tables"]) == WIDE_TABLES
    prefix = str(mapped["prefix"])
    assert "samples:" not in prefix
    assert "integer primary key" not in prefix
    for name in names:
        assert name in prefix
    tokens = fixed_prompt_tokens(mapped)
    assert tokens < 5000
    assert estimate_tokens(prefix) < 5000


def test_agent_sql_retry_then_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(AGENT_FLAG, "1")
    reset_cache()
    db = tmp_path / "t.sqlite"
    _db(db)
    seen: list[str] = []

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = retry.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([2, 5])
        if not seen:
            seen.append("empty")
            return _use("run_sql", {"sql": "select qty from people where qty = 99"}, "1")
        if seen == ["empty"]:
            seen.append("rows")
            return _use("run_sql", {"sql": "select qty from people"}, "2")
        return _agent_answer("qty {f1} and {f2}", (2, 5))

    retry = Script([_step])
    result = run_plain(
        "qty", warehouse=db, grantable={"people"}, dialect="sqlite", chat=retry
    )
    assert result["abstained"] is False
    assert result["envelope"]["plain_executes"] == 2
    assert {row["qty"] for row in result["rows"]} == {2, 5}
    assert_envelope_valid(result["envelope"])


def test_agent_first_hop_passes_deadline_kwargs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(AGENT_FLAG, "1")
    reset_cache()
    db = tmp_path / "t.sqlite"
    _db(db)
    seen: list[dict[str, Any]] = []

    def _ov(
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        timeout: float = 30.0,
        deadline: float | None = None,
        default_wait_s: float | None = None,
    ) -> dict[str, Any]:
        names = [
            str((tool.get("function") or {}).get("name") or "")
            for tool in (tools or [])
            if isinstance(tool, dict)
        ]
        seen.append(
            {
                "timeout": timeout,
                "deadline": deadline,
                "default_wait_s": default_wait_s,
                "tools": names,
            }
        )
        if names == ["list_quantities"]:
            return _quantities([2, 5])
        if len(seen) == 1:
            return _use("run_sql", {"sql": "select qty from people"}, "1")
        return _agent_answer("qty {f1} and {f2}", (2, 5))

    monkeypatch.setattr("dms_executor.plain_path.ov_chat", _ov)
    env = take_plain(
        "how many",
        warehouse=db,
        grantable={"people"},
        dialect="sqlite",
        space_id="s",
        session_id="a",
    )
    assert env is not None
    assert seen[0]["timeout"] == FIRST_CALL_S
    assert seen[0]["deadline"] is not None
    assert seen[0]["default_wait_s"] == FIRST_CALL_S
    assert seen[0]["tools"] == list(AGENT_TOOLS)
    assert {row["qty"] for row in env["rows"]} == {2, 5}
    assert_envelope_valid(env)


def test_agent_timeout_only_ov_chat_retries_without_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(AGENT_FLAG, "1")
    reset_cache()
    db = tmp_path / "t.sqlite"
    _db(db)
    seen: list[float] = []

    def _timeout_only(
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        names = [
            str((tool.get("function") or {}).get("name") or "")
            for tool in (tools or [])
            if isinstance(tool, dict)
        ]
        seen.append(timeout)
        if names == ["list_quantities"]:
            return _quantities([2, 5])
        n = len(seen)
        if n == 1:
            return _use("run_sql", {"sql": "select qty from people"}, "1")
        return _agent_answer("qty {f1} and {f2}", (2, 5))

    monkeypatch.setattr("dms_executor.plain_path.ov_chat", _timeout_only)
    env = take_plain(
        "how many",
        warehouse=db,
        grantable={"people"},
        dialect="sqlite",
        space_id="s",
        session_id="a",
    )
    assert env is not None
    assert seen[0] == FIRST_CALL_S
    assert {row["qty"] for row in env["rows"]} == {2, 5}
    assert_envelope_valid(env)
