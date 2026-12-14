"""FLOOR-PII-01 (#931). The AI floor DIRECT prompt sends no personal-data values.

The scripted chat records every message the provider would get (rule 10a).
Sample values, example rows, an earlier attempt's result head and a database
error must not carry an email, a name or a phone number. Non-personal
samples and every column name still go. Synthetic files only.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.ai_floor_direct import WITHHELD, Db, run_direct

RAW = ("ada@example.com", "Ada Lovelace", "+60 12-345 6789", "345 6789")


def _sqlite(path: Path) -> Path:
    db = path / "w.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table people (email text, full_name text, phone text, team text, qty int)")
    con.execute(
        "insert into people values ('ada@example.com', 'Ada Lovelace', '+60 12-345 6789', "
        "'north', 2)"
    )
    con.commit()
    con.close()
    return db


def _duckdb(path: Path) -> Path:
    db = path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute(
        "create table people (email varchar, full_name varchar, phone varchar, "
        "team varchar, qty integer)"
    )
    con.execute(
        "insert into people values ('ada@example.com', 'Ada Lovelace', '+60 12-345 6789', "
        "'north', 2)"
    )
    con.close()
    return db


WAREHOUSES: dict[str, Callable[[Path], Path]] = {"sqlite": _sqlite, "duckdb": _duckdb}


class Chat:
    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.sent: list[str] = []

    def __call__(self, role: str, messages: list[dict[str, Any]], *, timeout: float) -> Any:
        self.sent.append(json.dumps(messages, default=str))
        text = self.replies[min(len(self.sent) - 1, len(self.replies) - 1)]
        return {"choices": [{"message": {"content": text}}], "model": "scripted"}


def _run(path: Path, dialect: str, chat: Chat, prior: list[dict[str, Any]] | None = None) -> Any:
    db = Db(path, dialect)
    try:
        return run_direct(
            "how many in north",
            db=db,
            grantable={"people"},
            chat=chat,
            max_attempts=1,
            prior_attempts=prior or [],
        )
    finally:
        db.close()


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
def test_schema_and_example_rows_withhold_personal_values(tmp_path: Path, dialect: str) -> None:
    path = WAREHOUSES[dialect](tmp_path)
    chat = Chat(["```sql\nselect sum(qty) as n from people where team = 'north'\n```"])
    out = _run(path, dialect, chat)
    assert chat.sent, "the model was not called"
    for sent in chat.sent:
        for raw in RAW:
            assert raw not in sent, raw
    prompt = chat.sent[0]
    assert WITHHELD in prompt
    assert "north" in prompt
    for column in ("email", "full_name", "phone", "team", "qty"):
        assert column in prompt
    assert out["rows"] and out["rows"][0]["n"] == 2


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
def test_earlier_result_head_withholds_aliased_personal_values(
    tmp_path: Path, dialect: str
) -> None:
    path = WAREHOUSES[dialect](tmp_path)
    prior = [{"sql": "select full_name as who, email as contact, qty from people", "error": None}]
    chat = Chat(["```sql\nselect sum(qty) as n from people\n```"])
    _run(path, dialect, chat, prior)
    assert chat.sent
    for sent in chat.sent:
        for raw in RAW:
            assert raw not in sent, raw
    assert "EARLIER ATTEMPTS THAT RAN" in chat.sent[0]
    assert WITHHELD in chat.sent[0]


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
def test_database_error_text_is_masked(tmp_path: Path, dialect: str) -> None:
    path = WAREHOUSES[dialect](tmp_path)
    prior = [{"sql": "select cast(email as integer) as x from people", "error": None}]
    chat = Chat(["```sql\nselect sum(qty) as n from people\n```"])
    _run(path, dialect, chat, prior)
    for sent in chat.sent:
        assert "ada@example.com" not in sent


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
def test_floor_compute_seam_never_sends_a_personal_value(tmp_path: Path, dialect: str) -> None:
    # The seam ai_floor.run_floor calls: each compute() is one model attempt and
    # every earlier attempt is fed back. The first SQL aliases personal columns;
    # its re-run result head goes into the second prompt.
    from dms_executor.ai_floor_direct import floor_compute

    path = WAREHOUSES[dialect](tmp_path)
    chat = Chat(
        [
            "```sql\nselect full_name as who, email as contact, phone as p, qty from people\n```",
            "```sql\nselect sum(qty) as n from people where team = 'north'\n```",
        ]
    )
    compute = floor_compute(
        "who is in north", db_path=path, grantable={"people"}, dialect=dialect, chat=chat
    )
    first = compute({})
    assert "who" in str(first.get("query_sql") or ""), first
    second = compute({})
    assert "sum(qty)" in str(second.get("query_sql") or ""), second
    assert len(chat.sent) == 2
    for sent in chat.sent:
        for raw in RAW:
            assert raw not in sent, raw
    assert "EARLIER ATTEMPTS THAT RAN" in chat.sent[1]
    assert WITHHELD in chat.sent[1]
    assert "north" in chat.sent[0]
