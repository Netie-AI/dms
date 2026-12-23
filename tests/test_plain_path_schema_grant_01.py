"""PLAIN-GRANT-02 (#926). A bare grant covers the default schema only.

Grant ``people`` must not list, describe or sample ``hr.people``. The test
reads every message sent to the scripted model (the provider payload) and
the tool results it got back (rule 10 / 10a). Synthetic DuckDB file only.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.plain_path import FLAG, reset_cache, run_plain
from test_plain_door_guards_01 import _answer, _figures, _tool_name, _use

HIDDEN = ("hidden", "4242", "salary_note")


def _db(path: Path) -> Path:
    db = path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("create table people (team varchar, qty integer)")
    con.execute("insert into people values ('north', 2), ('south', 5)")
    con.execute("create schema hr")
    con.execute("create table hr.people (salary_note varchar, amount integer)")
    con.execute("insert into hr.people values ('hidden', 4242)")
    con.close()
    return db


class Script:
    """A scripted model on the OpenAI tool wire the plain path reads since dms#978.

    It plays ``steps`` in order. A figure check (``list_quantities`` offered
    alone, PLAIN-FIGURE-WORDS-01) is answered with the figures of ``text``.
    """

    def __init__(self, steps: list[dict[str, Any]], text: str = "") -> None:
        self.steps = steps
        self.text = text
        self.played = 0
        self.sent: list[str] = []

    def __call__(
        self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]], timeout: float
    ) -> dict[str, Any]:
        self.sent.append(json.dumps(messages, default=str))
        if [_tool_name(tool) for tool in tools] == ["list_quantities"]:
            return _use("list_quantities", {"quantities": _figures(self.text)}, "q")
        step = dict(self.steps[min(self.played, len(self.steps) - 1)])
        self.played += 1
        return step


def _tool_results(script: Script) -> dict[str, dict[str, Any]]:
    """Every tool result the model was sent, by tool call id, parsed."""
    found: dict[str, dict[str, Any]] = {}
    for sent in script.sent:
        for message in json.loads(sent):
            if message.get("role") == "tool":
                found[str(message.get("tool_call_id"))] = json.loads(message["content"])
    return found


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    reset_cache()


def test_other_schema_never_reaches_the_provider(tmp_path: Path) -> None:
    db = _db(tmp_path)
    # ``sample_rows`` is no longer a plain-path tool on main. The call stays as
    # a probe: whatever answers it must not carry the other schema's rows.
    script = Script(
        [
            _use("list_tables", {}, "1"),
            _use("describe_table", {"table": "hr.people"}, "2"),
            _use("sample_rows", {"table": "hr.people"}, "3"),
            _use("run_sql", {"sql": "select team, qty from people"}, "4"),
            _answer("north has 2", [2]),
        ],
        "north has 2",
    )
    result = run_plain("q", warehouse=db, grantable={"people"}, dialect="duckdb", chat=script)
    for sent in script.sent:
        for secret in HIDDEN:
            assert secret not in sent, secret
    # Granted main.people still reaches the model and serves.
    assert any("north" in sent for sent in script.sent)
    assert result["abstained"] is False
    assert {row["qty"] for row in result["rows"]} == {2, 5}
    assert "2" in str(result["text"])


def test_other_schema_tools_are_errors(tmp_path: Path) -> None:
    db = _db(tmp_path)
    script = Script(
        [
            _use("describe_table", {"table": "hr.people"}, "1"),
            _use("sample_rows", {"table": "hr.people"}, "2"),
            _answer("none"),
        ]
    )
    run_plain("q", warehouse=db, grantable={"people"}, dialect="duckdb", chat=script)
    results = _tool_results(script)
    assert sorted(results) == ["1", "2"], results
    # On the OpenAI wire an error result is a JSON object with an ``error`` key.
    assert all("error" in result for result in results.values()), results
    assert all("columns" not in result for result in results.values()), results


def test_exact_schema_grant_lists_it(tmp_path: Path) -> None:
    db = _db(tmp_path)
    script = Script([_use("describe_table", {"table": "hr.people"}, "1"), _answer("none")])
    run_plain("q", warehouse=db, grantable={"hr.people"}, dialect="duckdb", chat=script)
    assert any("hidden" in sent for sent in script.sent)
    assert all("north" not in sent for sent in script.sent)
    described = _tool_results(script)["1"]
    assert [col["name"] for col in described["columns"]] == ["salary_note", "amount"], described
