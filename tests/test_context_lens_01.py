"""CONTEXT-LENS-01: the context map, and the comparison answer without context."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.context_lens import BARE_TURNS, bare_ask, context_map
from dms_executor.plain_path import reset_cache
from fastapi.testclient import TestClient

GRANTS = {"bronze.clinics", "bronze.visits", "bronze.guide", "bronze.staff"}


@pytest.fixture
def db(tmp_path: Path) -> Path:
    reset_cache()
    path = tmp_path / "clinic.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        "create schema bronze;"
        "create table bronze.clinics (clinic_id bigint primary key, region varchar);"
        "insert into bronze.clinics values (1, 'Negeri Sembilan'), (2, 'N. Sembilan'),"
        " (3, 'Pahang'), (4, 'Kelantan');"
        "create table bronze.visits (visit_id bigint, clinic_id bigint, fee double,"
        " state varchar);"
        "insert into bronze.visits values (1, 1, 100, 'PAID'), (2, 2, 300, 'VOID');"
        "create table bronze.guide (topic varchar, meaning varchar);"
        "insert into bronze.guide values"
        " ('income', 'Income is the sum of fee on visits whose state is PAID.');"
        "create table bronze.staff (full_name varchar, email varchar);"
        "insert into bronze.staff values ('Siti Aminah', 'siti@example.com');"
        "create table bronze.hidden (secret varchar); insert into bronze.hidden values ('zzz');"
    )
    con.close()
    return path


def _map(db: Path) -> dict[str, Any]:
    return context_map(db, GRANTS, dialect="duckdb", space_id=None)


def test_map_has_tables_terms_and_spellings(db: Path) -> None:
    got = _map(db)
    assert {t["label"] for t in got["tables"]} == {"clinics", "visits", "guide", "staff"}
    assert got["terms"] == [
        {
            "name": "income",
            "text": "Income is the sum of fee on visits whose state is PAID.",
            "source": "bronze.guide",
        }
    ]
    assert [s["values"] for s in got["spellings"]] == [["N. Sembilan", "Negeri Sembilan"]]
    assert [t["definitions"] for t in got["tables"] if t["label"] == "guide"] == [True]


def test_map_never_shows_an_ungranted_table_or_a_personal_value(db: Path) -> None:
    blob = json.dumps(_map(db))
    assert "hidden" not in blob
    assert "zzz" not in blob
    assert "Siti" not in blob
    assert "siti@example.com" not in blob


def test_no_grants_is_an_empty_map(db: Path) -> None:
    assert context_map(db, set(), dialect="duckdb", space_id=None)["tables"] == []


def _call(sql: str) -> dict[str, Any]:
    fn = {"name": "run_sql", "arguments": json.dumps({"sql": sql})}
    message = {"role": "assistant", "tool_calls": [{"id": "1", "type": "function", "function": fn}]}
    return {"choices": [{"message": message, "finish_reason": "tool_calls"}]}


def _say(text: str) -> dict[str, Any]:
    message = {"role": "assistant", "content": text}
    return {"choices": [{"message": message, "finish_reason": "stop"}]}


class Model:
    def __init__(self, *steps: dict[str, Any]) -> None:
        self.steps, self.calls = list(steps), []

    def __call__(self, messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        self.calls.append((json.dumps(messages, default=str), tools))
        return self.steps[min(len(self.calls), len(self.steps)) - 1]


def _bare(db: Path, model: Model) -> dict[str, Any]:
    return bare_ask(
        "What was income?", warehouse=db, grantable=GRANTS, dialect="duckdb", chat=model
    )


def test_bare_model_sees_names_and_no_context(db: Path) -> None:
    model = Model(_call("select sum(fee) as t from bronze.visits"), _say("Income was 400."))
    out = _bare(db, model)
    assert out["text"] == "Income was 400."
    assert out["rows"] == [{"t": 400.0}]
    assert (out["kind"], out["queries"], out["failed"]) == ("comparison", 1, "")
    first = model.calls[0][0]
    assert "bronze.visits(" in first
    for leaked in ("guide", "PAID", "Sembilan", "Income is the sum"):
        assert leaked not in first


@pytest.mark.parametrize(
    "sql",
    ["select meaning from bronze.guide", "select * from bronze.hidden", "drop table bronze.visits"],
)
def test_bare_cannot_read_definitions_other_tables_or_write(db: Path, sql: str) -> None:
    model = Model(_call(sql), _say("I cannot tell."))
    out = _bare(db, model)
    assert out["rows"] == []
    assert "error" in model.calls[1][0]
    con = duckdb.connect(str(db), read_only=True)
    assert con.execute("select count(*) from bronze.visits").fetchone() == (2,)
    con.close()


def test_bare_stops_and_says_so(db: Path) -> None:
    model = Model(_call("select 1 as x from bronze.visits"))
    out = _bare(db, model)
    assert len(model.calls) == BARE_TURNS + 1
    assert model.calls[-1][1] is None
    assert out["text"] == ""


def _client(monkeypatch: pytest.MonkeyPatch, flag: str | None) -> TestClient:
    if flag is None:
        monkeypatch.delenv("DMS_CONTEXT_LENS", raising=False)
    else:
        monkeypatch.setenv("DMS_CONTEXT_LENS", flag)
    from dms_api.app import create_app

    return TestClient(create_app())


@pytest.mark.parametrize("flag", [None, "0", "true", "01"])
def test_routes_are_absent_unless_the_flag_is_one(
    monkeypatch: pytest.MonkeyPatch, flag: str | None
) -> None:
    client = _client(monkeypatch, flag)
    assert client.get("/v1/context/map", params={"space_id": "x"}).status_code == 404
    assert client.get("/v1/features").json()["context_lens"] is False


def test_unknown_space_reads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(monkeypatch, "1")
    assert client.get("/v1/features").json()["context_lens"] is True
    got = client.get("/v1/context/map", params={"space_id": "nope"})
    assert (got.status_code, got.json()["detail"]) == (404, "space_not_found")
    body = {"space_id": "nope", "question": "q"}
    assert client.post("/v1/context/bare", json=body).status_code == 404


def test_bare_does_not_run_when_the_gate_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.routes import context_lens
    from fastapi import HTTPException

    client = _client(monkeypatch, "1")
    ran: list[int] = []
    monkeypatch.setattr(context_lens, "context_bare_ask", lambda *_a, **_k: ran.append(1))
    monkeypatch.setattr(context_lens, "compliance_gate", lambda **_k: None)

    def _refuse(_decision: Any) -> None:
        raise HTTPException(status_code=503, detail="gate_unavailable")

    monkeypatch.setattr(context_lens, "enforce", _refuse)
    space = client.get("/v1/spaces").json()["spaces"][0]["id"]
    got = client.post("/v1/context/bare", json={"space_id": space, "question": "q"})
    assert got.status_code == 503
    assert ran == []
