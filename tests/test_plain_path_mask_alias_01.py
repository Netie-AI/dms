"""PLAIN-MASK-ALIAS-01 (#917). The model's alias does not decide what is masked.

The model writes the SQL, so it names the output columns. Masking follows
each output's source columns (sqlglot lineage on the granted schema), not
its alias. The test reads every message sent to the scripted model and the
served text and rows (rule 10 / 10a). Synthetic files only, no live model.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Collection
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
    """A scripted model on the OpenAI wire. ``sent`` keeps every request body."""

    def __init__(self, sql: str, text: str, figures: tuple[float, ...]) -> None:
        self.sql = sql
        self.text = text
        self.figures = figures
        self.sent: list[str] = []
        self.stages: list[str] = []

    def __call__(
        self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]], timeout: float
    ) -> dict[str, Any]:
        _ = timeout
        self.sent.append(json.dumps(messages, default=str))
        names = [tool["function"]["name"] for tool in tools]
        if names == ["list_quantities"]:
            self.stages.append("check")
            reply = _use("list_quantities", {"quantities": list(self.figures)}, "chk")
        elif names == ["return_answer"]:
            self.stages.append("compose")
            reply = _answer(self.text, self.figures)
        else:
            self.stages.append("tool_loop")
            reply = _use("run_sql", {"sql": self.sql}, "1")
        reply["cost_usd"] = 0.0
        return reply


def _use(name, args, tool_id="t"):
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


def _answer(text: str, figures: tuple[float, ...]) -> dict[str, Any]:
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


#: ``None`` is the default caller, who sees raw values (founder go 2026-12-13,
#: 4167d98). An explicit empty grant keeps every token for the user.
NO_GRANT: tuple[str, ...] = ()


def _ask(
    db: Path,
    dialect: str,
    sql: str,
    text: str,
    unmask: Collection[str] | None = NO_GRANT,
    figures: tuple[float, ...] = (2,),
) -> tuple[dict[str, Any], Script]:
    script = Script(sql, text, figures)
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
    monkeypatch.delenv("DMS_LLM_DIRECT", raising=False)
    # Every case crosses the compose call, so the answer text is the model's.
    monkeypatch.setenv("DMS_PLAIN_SKIP_COMPOSE", "0")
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
    # An explicit empty grant: the user sees tokens, never the raw value.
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
        db,
        dialect,
        "select team as region, qty as total from people",
        "5",
        figures=(5,),
    )
    assert result["abstained"] is False
    assert {row["region"] for row in result["rows"]} == {"north", "south"}
    assert any("north" in sent for sent in script.sent[1:])
    assert "5" in str(result["text"])
    assert_envelope_valid(result["envelope"])


# Verify blocker at a8b5dcbf: a figure computed from a personal-data column is
# not that column's value, so it is served as a figure. Text that can still be
# the value (MIN of an email, an aggregated list) stays masked.
FIGURES: dict[str, tuple[str, str, dict[str, int], tuple[float, ...]]] = {
    "count_distinct": (
        "select count(distinct email) as n from people",
        "There are 2.",
        {"n": 2},
        (2,),
    ),
    "count_star_and_column": (
        "select count(email) as people_n, sum(qty) as total from people",
        "2 people, 7 units.",
        {"people_n": 2, "total": 7},
        (2, 7),
    ),
    "length": (
        "select max(length(full_name)) as longest from people",
        "The longest is 12.",
        {"longest": 12},
        (12,),
    ),
}


#: Shapes main's pre-execution guards (plain_guards.vet, #1004 and earlier)
#: refuse before any row is read. They are asserted as that refusal, with no
#: raw value sent, so a later guard change shows up here.
GUARDED = {
    ("count_distinct", "sqlite"): "value_split:",
    ("string_agg", "sqlite"): "repeated_input:",
    ("string_agg", "duckdb"): "repeated_input:",
}


def _duckdb_reads_sqlite() -> bool:
    """The value check opens a SQLite file through DuckDB's sqlite extension.

    A host that cannot load it (offline) refuses, because a check that cannot
    finish refuses. A host that can, such as CI, finds no split and serves.
    """
    try:
        duckdb.connect().execute("LOAD sqlite")
    except duckdb.Error:
        try:
            duckdb.connect().execute("INSTALL sqlite; LOAD sqlite")
        except duckdb.Error:
            return False
    return True


def _assert_guarded(result: dict[str, Any], script: Script, why: str) -> None:
    env = result["envelope"]
    assert env["plain_executes"] == 0
    assert result["abstained"] is True
    assert result["rows"] == []
    assert any(str(item).startswith(why) for item in env.get("assumptions") or []), env
    for raw in RAW + DESHAPED:
        assert all(raw not in sent for sent in script.sent), raw
    assert_envelope_valid(env)


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
@pytest.mark.parametrize("shape", sorted(FIGURES))
def test_figure_from_a_personal_column_is_served(tmp_path: Path, dialect: str, shape: str) -> None:
    db = WAREHOUSES[dialect](tmp_path)
    sql, text, row, figures = FIGURES[shape]
    result, script = _ask(db, dialect, sql, text, figures=figures)
    needs_extension = (shape, dialect) == ("count_distinct", "sqlite")
    if (shape, dialect) in GUARDED and not (needs_extension and _duckdb_reads_sqlite()):
        _assert_guarded(result, script, GUARDED[(shape, dialect)])
        return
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
    needs_extension = (shape, dialect) == ("count_distinct", "sqlite")
    if (shape, dialect) in GUARDED and not (needs_extension and _duckdb_reads_sqlite()):
        _assert_guarded(result, script, GUARDED[(shape, dialect)])
        return
    assert result["envelope"]["plain_executes"] == 1
    blob = json.dumps(result["rows"], default=str) + str(result["text"])
    for raw in RAW:
        assert raw not in blob, (shape, raw)
        assert all(raw not in sent for sent in script.sent), (shape, raw)
    assert [row["n"] for row in result["rows"]] == [2]
    assert str(result["text"]) == "There are 2."
    assert_envelope_valid(result["envelope"])


@pytest.mark.parametrize("dialect", sorted(WAREHOUSES))
@pytest.mark.parametrize("shape", sorted(HIDING))
def test_default_caller_sees_raw_but_the_model_never_does(
    tmp_path: Path, dialect: str, shape: str
) -> None:
    # The default caller (no unmask_columns) is the one POST /v1/chat/ask uses.
    # User-facing output unmasks for them; the provider wire stays masked.
    db = WAREHOUSES[dialect](tmp_path)
    result, script = _ask(db, dialect, HIDING[shape], "qty 2", unmask=None)
    assert result["envelope"]["plain_executes"] == 1
    assert "compose" in script.stages
    for sent in script.sent:
        for raw in RAW + DESHAPED:
            assert raw not in sent, (shape, raw)
    served = json.dumps(result["rows"], default=str)
    assert "DMSMASK_" not in served
    assert "Ada Lovelace" in served or "ada at example.com" in served, served
    assert {row["qty"] for row in result["rows"]} == {2, 5}
    assert "2" in str(result["text"])
    assert_envelope_valid(result["envelope"])


# ---------------------------------------------------------------- route (rule 10a)
ROUTE_PEOPLE = ("Ada Lovelace", "Bea Miles")
ROUTE_EMAILS = ("ada@example.com", "bea@example.com")
ROUTE_LEAKS = ROUTE_PEOPLE + ROUTE_EMAILS + ("ada at example.com", "bea at example.com")
ROUTE_SQL = {
    # The issue's example: an email shape is still caught by its value on main.
    "email_as_contact": "SELECT email AS contact, quantity_kg FROM shipments "
    "WHERE email IS NOT NULL ORDER BY quantity_kg",
    "name_as_label": "SELECT full_name AS label, quantity_kg FROM shipments "
    "WHERE full_name IS NOT NULL ORDER BY quantity_kg",
    "deshaped_email": "SELECT replace(email, '@', ' at ') AS v, quantity_kg FROM shipments "
    "WHERE email IS NOT NULL ORDER BY quantity_kg",
}


def _plant_people(_client: Any, db: Path) -> None:
    """Two shipments carry a person: a name column and an email column."""
    con = duckdb.connect(str(db))
    try:
        con.execute("ALTER TABLE shipments ADD COLUMN IF NOT EXISTS email VARCHAR")
        con.execute("ALTER TABLE shipments ADD COLUMN IF NOT EXISTS full_name VARCHAR")
        for sid, email, name in (
            ("SH-000", ROUTE_EMAILS[0], ROUTE_PEOPLE[0]),
            ("SH-001", ROUTE_EMAILS[1], ROUTE_PEOPLE[1]),
        ):
            con.execute(
                "UPDATE shipments SET email = ?, full_name = ? WHERE shipment_id = ?",
                [email, name, sid],
            )
    finally:
        con.close()


class _Hop:
    """The OpenAI-compatible OpenVault hop at ``httpx.post``. Records every body."""

    def __init__(self, sql: str) -> None:
        self.sql = sql
        self.bodies: list[str] = []

    def __call__(self, url: str, *, headers: dict[str, str], json: Any, timeout: Any) -> Any:
        import httpx

        _ = (headers, timeout)
        request = httpx.Request("POST", url)
        self.bodies.append(_json.dumps(json, default=str))
        names = [tool["function"]["name"] for tool in json.get("tools") or []]
        # The first token in the run_sql result is the lightest shipment's cell.
        results = [m for m in json.get("messages") or [] if m.get("role") == "tool"]
        tokens = _TOKEN.findall(str(results[-1].get("content"))) if results else []
        if names == ["list_quantities"]:
            reply = _use("list_quantities", {"quantities": [10]}, "chk")
        elif names == ["return_answer"]:
            # The model can only repeat what it was sent: the masked cells.
            reply = _answer(f"The lightest is {' '.join(tokens[:1]) or 'unknown'} at 10 kg.", (10,))
        else:
            reply = _use("run_sql", {"sql": self.sql}, "call_sql")
        return httpx.Response(200, json=reply, request=request)


_json = json
_TOKEN = __import__("re").compile(r"DMSMASK_[a-z]+_\d+")


@pytest.mark.parametrize("shape", sorted(ROUTE_SQL))
def test_route_alias_never_sends_a_raw_value_to_the_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shape: str
) -> None:
    import httpx
    from dms_executor import plain_path
    from test_impossible_filter_zero_01 import _ask as _route_ask

    monkeypatch.delenv("DMS_LLM_DIRECT", raising=False)
    monkeypatch.delenv("DMS_EGRESS_GATE", raising=False)
    monkeypatch.delenv("CORTEX_API_KEY", raising=False)
    monkeypatch.setenv("OPENVAULT_URL", "http://127.0.0.1:59917")
    monkeypatch.setenv("OPENVAULT_API_KEY", "ov_fixture_917_not_a_key")
    monkeypatch.setenv("DMS_PLAIN_PATH", "1")
    hop = _Hop(ROUTE_SQL[shape])
    monkeypatch.setattr(httpx, "post", hop)
    plain_path.reset_cache()
    try:
        asked = _route_ask(
            monkeypatch,
            tmp_path,
            asked="Which person has the lightest shipment?",
            planted=["SELECT 1 AS n"],
            before=_plant_people,
        )
    finally:
        plain_path.reset_cache()
    env = asked.env  # assert_envelope_valid already ran on it in _route_ask
    assert asked.executed == [], asked.executed
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "AI_SQL_RAN"
    assert env["sql_used"] == ROUTE_SQL[shape]
    assert [row["quantity_kg"] for row in env["rows"]] == [10.0, 11.0]
    assert len(hop.bodies) >= 3
    for body in hop.bodies:
        for raw in ROUTE_LEAKS:
            assert raw not in body, (shape, raw)
    # The default route caller is unmasked (4167d98): the user gets the person
    # the model only saw as a token, in the rows and in the rendered text.
    text = str(env["text"])
    assert "DMSMASK_" not in text and "DMSMASK_" not in json.dumps(env["rows"])
    first = next(iter(env["rows"][0].values()))
    assert first in {
        ROUTE_EMAILS[0],
        ROUTE_PEOPLE[0],
        "ada at example.com",
    }, env["rows"]
    assert text.startswith(f"The lightest is {first} at 10 kg."), text
