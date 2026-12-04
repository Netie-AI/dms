"""PLAIN-MASK-ALIAS-01 (#917). The model's alias does not decide what is masked.

The model writes the SQL, so it names the output columns. Masking follows
each output's source columns (sqlglot lineage on the granted schema), not
its alias. The test reads every message sent to the scripted model and the
served text and rows (rule 10 / 10a). Synthetic files only, no live model.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import FLAG, reset_cache, run_plain

RAW = ("Ada Lovelace", "Bea Miles", "ada@example.com", "bea@example.com")
DESHAPED = ("ada at example.com", "bea at example.com")


def _sqlite(path: Path) -> Path:
    db = path / "w.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table people (email text, full_name text, qty integer, team text)")
    con.execute(
        "insert into people values ('ada@example.com', 'Ada Lovelace', 2, 'north'), "
        "('bea@example.com', 'Bea Miles', 5, 'south')"
    )
    con.commit()
    con.close()
    return db


def _duckdb(path: Path) -> Path:
    db = path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("create table people (email varchar, full_name varchar, qty integer, team varchar)")
    con.execute(
        "insert into people values ('ada@example.com', 'Ada Lovelace', 2, 'north'), "
        "('bea@example.com', 'Bea Miles', 5, 'south')"
    )
    con.close()
    return db


WAREHOUSES: dict[str, Callable[[Path], Path]] = {"sqlite": _sqlite, "duckdb": _duckdb}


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


def _use(name: str, args: dict[str, Any], tool_id: str = "t") -> dict[str, Any]:
    return {"content": [{"type": "tool_use", "id": tool_id, "name": name, "input": args}]}


def _answer(text: str) -> dict[str, Any]:
    return _use(
        "return_answer",
        {"direct_answer": text, "explanation": "none", "chart_hint": "none", "caveats": "none"},
        "ans",
    )


def _ask(
    db: Path, dialect: str, sql: str, text: str, unmask: set[str] | None = None
) -> tuple[dict[str, Any], Script]:
    script = Script([_use("run_sql", {"sql": sql}, "1"), _answer(text), _answer(text)])
    result = run_plain(
        "q",
        warehouse=db,
        grantable={"people"},
        dialect=dialect,
        chat=script,
        unmask_columns=unmask,
    )
    return result, script


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    reset_cache()


HIDING = {
    "alias": "select full_name as label, qty from people",
    "expression": "select replace(email, '@', ' at ') as v, qty from people",
    "cte_rename": "with x as (select full_name as n, qty from people) select n as who, qty from x",
    "concat": "select full_name || ' / ' || team as tag, qty from people",
}


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
@pytest.mark.parametrize("shape", sorted(HIDING))
def test_alias_or_expression_does_not_unmask_for_the_model(
    tmp_path: Path, dialect: str, shape: str
) -> None:
    db = WAREHOUSES[dialect](tmp_path)
    result, script = _ask(db, dialect, HIDING[shape], "qty 2")
    assert result["envelope"]["plain_executes"] == 1
    for sent in script.sent:
        for raw in RAW + DESHAPED:
            assert raw not in sent, (shape, raw)
    # No unmask grant: the user sees tokens, never the raw value.
    blob = json.dumps(result["rows"], default=str) + str(result["text"])
    for raw in RAW + DESHAPED:
        assert raw not in blob, (shape, raw)
    assert "2" in str(result["text"])
    assert {row["qty"] for row in result["rows"]} == {2, 5}
    assert_envelope_valid(result["envelope"])


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
def test_unmask_follows_the_source_column_not_the_alias(tmp_path: Path, dialect: str) -> None:
    db = WAREHOUSES[dialect](tmp_path)
    sql = "select full_name as label, qty from people"
    granted, _ = _ask(db, dialect, sql, "qty 2", unmask={"full_name"})
    assert {row["label"] for row in granted["rows"]} == {"Ada Lovelace", "Bea Miles"}

    reset_cache()
    by_alias, _ = _ask(db, dialect, sql, "qty 2", unmask={"label"})
    served = json.dumps(by_alias["rows"], default=str)
    assert "Ada Lovelace" not in served and "Bea Miles" not in served


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
def test_alias_onto_an_unmasked_name_does_not_unlock(tmp_path: Path, dialect: str) -> None:
    # The caller may see raw emails. The model renames full_name to email.
    db = WAREHOUSES[dialect](tmp_path)
    result, script = _ask(
        db, dialect, "select full_name as email, qty from people", "qty 2", unmask={"email"}
    )
    blob = json.dumps(result["rows"], default=str) + str(result["text"])
    assert "Ada Lovelace" not in blob and "Bea Miles" not in blob
    assert all("Ada Lovelace" not in sent for sent in script.sent)


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
def test_non_personal_reads_are_unchanged(tmp_path: Path, dialect: str) -> None:
    db = WAREHOUSES[dialect](tmp_path)
    result, script = _ask(
        db, dialect, "select team as region, sum(qty) as total from people group by team", "5"
    )
    assert result["abstained"] is False
    assert {row["region"] for row in result["rows"]} == {"north", "south"}
    assert any("north" in sent for sent in script.sent[1:])
    assert "5" in str(result["text"])
    assert_envelope_valid(result["envelope"])


# Verify blocker at a8b5dcbf: a figure computed from a personal-data column is
# not that column's value, so it is served as a figure. Text that can still be
# the value (MIN of an email, an aggregated list) stays masked.
FIGURES = {
    "count_distinct": ("select count(distinct email) as n from people", "There are 2.", {"n": 2}),
    "count_star_and_column": (
        "select count(email) as people_n, sum(qty) as total from people",
        "2 people, 7 units.",
        {"people_n": 2, "total": 7},
    ),
    "length": (
        "select max(length(full_name)) as longest from people",
        "The longest is 12.",
        {"longest": 12},
    ),
}


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
@pytest.mark.parametrize("shape", sorted(FIGURES))
def test_figure_from_a_personal_column_is_served(tmp_path: Path, dialect: str, shape: str) -> None:
    db = WAREHOUSES[dialect](tmp_path)
    sql, text, row = FIGURES[shape]
    result, script = _ask(db, dialect, sql, text)
    assert result["abstained"] is False, (shape, result["text"])
    assert result["rows"] == [row]
    assert str(result["text"]) == text
    assert "DMSMASK" not in json.dumps(result["rows"], default=str)
    for raw in RAW:
        assert all(raw not in sent for sent in script.sent), (shape, raw)
    assert_envelope_valid(result["envelope"])


VALUE_KEEPING = {
    "min": "select min(email) as first_email, count(*) as n from people",
    "max_alias": "select max(full_name) as top, count(*) as n from people",
    "string_agg": "select string_agg(full_name, ', ') as names, count(*) as n from people",
}


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
@pytest.mark.parametrize("shape", sorted(VALUE_KEEPING))
def test_aggregate_that_keeps_the_value_stays_masked(
    tmp_path: Path, dialect: str, shape: str
) -> None:
    if dialect == "sqlite" and shape == "string_agg":
        sql = "select group_concat(full_name, ', ') as names, count(*) as n from people"
    else:
        sql = VALUE_KEEPING[shape]
    db = WAREHOUSES[dialect](tmp_path)
    result, script = _ask(db, dialect, sql, "There are 2.")
    assert result["envelope"]["plain_executes"] == 1
    blob = json.dumps(result["rows"], default=str) + str(result["text"])
    for raw in RAW:
        assert raw not in blob, (shape, raw)
        assert all(raw not in sent for sent in script.sent), (shape, raw)
    assert [row["n"] for row in result["rows"]] == [2]
    assert str(result["text"]) == "There are 2."
    assert_envelope_valid(result["envelope"])
