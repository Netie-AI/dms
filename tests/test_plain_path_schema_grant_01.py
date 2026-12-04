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
    def __init__(self, steps: list[dict[str, Any]]) -> None:
        self.steps = steps
        self.sent: list[str] = []

    def __call__(
        self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]], timeout: float
    ) -> dict[str, Any]:
        self.sent.append(json.dumps(messages, default=str))
        step = dict(self.steps[min(len(self.sent) - 1, len(self.steps) - 1)])
        step.setdefault("cost_usd", 0.0)
        return step


def _use(name: str, args: dict[str, Any], tool_id: str) -> dict[str, Any]:
    return {"content": [{"type": "tool_use", "id": tool_id, "name": name, "input": args}]}


def _answer(text: str) -> dict[str, Any]:
    return _use(
        "return_answer",
        {"direct_answer": text, "explanation": "none", "chart_hint": "none", "caveats": "none"},
        "ans",
    )


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    reset_cache()


def test_other_schema_never_reaches_the_provider(tmp_path: Path) -> None:
    db = _db(tmp_path)
    script = Script(
        [
            _use("list_tables", {}, "1"),
            _use("describe_table", {"table": "hr.people"}, "2"),
            _use("sample_rows", {"table": "hr.people"}, "3"),
            _use("run_sql", {"sql": "select team, qty from people"}, "4"),
            _answer("north has 2"),
        ]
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
    last = json.loads(script.sent[-1])
    results = [
        block
        for message in last
        if isinstance(message.get("content"), list)
        for block in message["content"]
        if isinstance(block, dict) and block.get("type") == "tool_result"
    ]
    assert len(results) == 2
    assert all(block.get("is_error") for block in results)


def test_exact_schema_grant_lists_it(tmp_path: Path) -> None:
    db = _db(tmp_path)
    script = Script([_use("sample_rows", {"table": "hr.people"}, "1"), _answer("none")])
    run_plain("q", warehouse=db, grantable={"hr.people"}, dialect="duckdb", chat=script)
    assert any("hidden" in sent for sent in script.sent)
    assert all("north" not in sent for sent in script.sent)
