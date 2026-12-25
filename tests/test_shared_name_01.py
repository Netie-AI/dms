"""SHARED-NAME-01: one company under two accounts is said to the writer before the figure."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import FLAG, reset_cache, run_plain
from dms_executor.shared_names import split_names

BY_ID = (
    "SELECT d.name, SUM(i.amt) AS owed FROM inv i JOIN debtor d ON d.no = i.no "
    "GROUP BY i.no, d.name ORDER BY owed DESC LIMIT 2"
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    reset_cache()


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "w.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE debtor AS SELECT * FROM (VALUES ('C1','Maju Sdn Bhd','KL'),"
        "('C2','MAJU SDN. BHD.','KL'),('C3','Teguh Hardware','PG'),('C4','Sinar Depot','PG'),"
        "('C5','Indah Mart','PG'),('C6','Jaya Stores','KL'),('C7','Bumi Supply','KL'),"
        "('C8','Cahaya Trading','PG'),('C9','Emas Works','KL'),('C10','Wira Foods','PG'))"
        " t(no, name, state)"
    )
    con.execute("CREATE TABLE inv AS SELECT no, 10 AS amt FROM debtor")
    con.close()
    return path


def _split(tmp_path: Path, sql: str) -> list[Any]:
    return split_names(sql, _db(tmp_path), grantable={"debtor", "inv"}, dialect="duckdb")


def test_grouped_by_account_says_which_name_is_split(tmp_path: Path) -> None:
    found = _split(tmp_path, BY_ID)
    assert [(f.column, f.count) for f in found] == [("debtor.name", 1)]


def test_grouped_by_the_name_as_stored_says_so_too(tmp_path: Path) -> None:
    sql = "SELECT d.name, SUM(i.amt) FROM inv i JOIN debtor d USING (no) GROUP BY d.name"
    assert [f.count for f in _split(tmp_path, sql)] == [1]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT d.state, SUM(i.amt) FROM inv i JOIN debtor d USING (no) GROUP BY d.state",
        "SELECT d.no, d.state, SUM(i.amt) FROM inv i JOIN debtor d USING (no) GROUP BY 1, 2",
        "SELECT lower(d.name), SUM(i.amt) FROM inv i JOIN debtor d USING (no) GROUP BY 1",
        "SELECT name FROM debtor",
    ],
)
def test_a_category_or_an_already_folded_name_is_not(tmp_path: Path, sql: str) -> None:
    assert _split(tmp_path, sql) == []


def test_the_writer_is_told_once_and_the_answer_says_what_stays_apart(tmp_path: Path) -> None:
    seen: list[str] = []

    def chat(messages: Any, *, tools: Any = None, timeout: float = 0) -> dict[str, Any]:
        names = [t["function"]["name"] for t in tools or []]
        if "run_sql" in names:
            seen.extend(m["content"] for m in messages if m["role"] == "tool")
            name, args = "run_sql", {"sql": BY_ID}
        elif "return_answer" in names:
            name, args = "return_answer", {"direct_answer": "The top accounts are listed."}
        else:
            name, args = "list_quantities", {"quantities": []}
        call = {"id": "c", "type": "function"}
        call["function"] = {"name": name, "arguments": json.dumps(args)}
        message = {"role": "assistant", "content": None, "tool_calls": [call]}
        return {"choices": [{"message": message}]}

    env = run_plain(
        "who owes the most",
        warehouse=_db(tmp_path),
        grantable={"debtor", "inv"},
        dialect="duckdb",
        chat=chat,
    )["envelope"]
    assert_envelope_valid(env)
    assert any("shared_name" in text for text in seen)
    assert env["abstained"] is False and len(env["rows"]) == 2
    assert "Counted apart" in json.dumps(env)
