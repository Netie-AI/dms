"""DR-0012: no hand-built rule reads the question to steer the model.

A comma count and a list of words once told the model to rewrite a good
statement. The model's columns and rows now reach the envelope checks as
written.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor.envelope import _requests_multiple_rows, assert_envelope_valid
from dms_executor.plain_path import run_plain
from dms_executor.reconfirm import question_requests_pii
from test_plain_path_01 import Script, _answer, _quantities, _use


def _db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("create table stock (sku text, name text, qty integer)")
    con.execute("insert into stock values ('A', 'Alpha', 10), ('B', 'Beta', 4)")
    con.commit()
    con.close()


@pytest.mark.parametrize(
    ("question", "sql"),
    [
        ("Show me total sales, by sku", "select sku, name, qty from stock order by sku"),
        ("Show sku, name", "select * from stock order by sku"),
        ("Show the units for each sku", "select sum(qty) as qty from stock"),
        ("How many units in total?", "select sku, sum(qty) as qty from stock group by sku"),
    ],
)
def test_the_first_statement_is_never_sent_back_for_the_question_words(
    tmp_path: Path, question: str, sql: str
) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)
    ran: list[str] = []

    def _step(messages: list[dict[str, Any]]) -> dict[str, Any]:
        if script.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([])
        if not ran and script.calls[-1]["tools"] != ["return_answer"]:
            ran.append(sql)
            return _use("run_sql", {"sql": sql}, "c1")
        return _answer("See the rows.", ())

    script = Script([_step])
    result = run_plain(question, warehouse=db, grantable={"stock"}, dialect="sqlite", chat=script)
    assert ran, "run_sql was never called"
    told = str([call["messages"] for call in script.calls])
    assert "projection:" not in told and "result_shape:" not in told
    assert_envelope_valid(result["envelope"])


def test_word_rules_match_main() -> None:
    assert question_requests_pii("What is the school street") is True
    assert _requests_multiple_rows("For every product, do till sales match stock") is False
    assert _requests_multiple_rows("Which products at which branches are short") is False
