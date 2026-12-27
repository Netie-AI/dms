"""A follow-up is read with the question before it, and spellings can be listed.

``And how about Penang?`` reached the model alone. And ``how many ways is the
state written`` could not be answered: grouping by the column is refused because
one value is stored several ways, which is the very thing asked about.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_core.people_map import bind_caller, reset_caller
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import reset_cache, run_plain

SPELLINGS = "list_spellings"


@pytest.fixture
def lake(tmp_path: Path) -> Iterator[Path]:
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE debtor (id VARCHAR, state VARCHAR, contact_email VARCHAR)")
    con.execute(
        "INSERT INTO debtor VALUES ('1','SELANGOR','a@example.com'), ('2','SEL.','b@example.com'),"
        " ('3','SELANGOR','c@example.com'), ('4','PG','d@example.com'), ('5',NULL,NULL)"
    )
    con.execute("CREATE TABLE secrets (code VARCHAR)")
    con.close()
    reset_cache()
    yield db
    reset_cache()


class Model:
    """Calls one tool per ask, chosen from the whole user message it was sent."""

    def __init__(self, choose: Any) -> None:
        self.choose = choose
        self.seen: list[str] = []
        self.tools: list[str] = []

    def __call__(self, messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        users = [m["content"] for m in messages if m["role"] == "user"]
        sent = users[0] if isinstance(users[0], str) else json.dumps(users[0])
        self.seen.append(sent)
        self.tools = [t["function"]["name"] for t in tools]
        name, args = self.choose(sent)
        call = {"name": name, "arguments": json.dumps(args)}
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "1", "type": "function", "function": call}],
        }
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}


def _ask(
    db: Path,
    question: str,
    model: Any,
    *,
    session: str | None = "s1",
    grants: Any = None,
    space: str | None = None,
) -> dict[str, Any]:
    result = run_plain(
        question,
        warehouse=db,
        grantable=grants or {"debtor"},
        dialect="duckdb",
        space_id=space,
        session_id=session,
        chat=model,
    )
    assert_envelope_valid(result["envelope"])
    return result


def _count(sent: str) -> tuple[str, dict[str, Any]]:
    asked = sent.split("<question>")[-1]
    state = "PG" if "Penang" in asked else "SELANGOR"
    # A follow-up says no measure. Without the turn before, this model cannot count.
    if "how about" in asked and "How many customers" not in sent:
        return "run_sql", {"sql": "SELECT id FROM debtor WHERE 1 = 0"}
    return "run_sql", {"sql": f"SELECT COUNT(*) AS n FROM debtor WHERE state = '{state}'"}


def test_a_follow_up_is_read_with_the_question_before_it(lake: Path) -> None:
    model = Model(_count)
    first = _ask(lake, "How many customers are in SELANGOR?", model)
    assert "earlier_questions" not in model.seen[0]
    assert first["rows"] == [{"n": 2}]
    second = _ask(lake, "And how about PG, in Penang?", model)
    assert second["rows"] == [{"n": 1}], second["text"]
    assert "How many customers are in SELANGOR?" in model.seen[-1]


@pytest.mark.parametrize("who", ["other_session", "no_session", "other_caller", "fewer_grants"])
def test_an_earlier_question_is_shown_only_to_the_one_who_asked_it(lake: Path, who: str) -> None:
    model = Model(_count)
    token = bind_caller("person-a")
    try:
        _ask(lake, "How many customers are in SELANGOR?", model, grants={"debtor", "secrets"})
    finally:
        reset_caller(token)
    session = {"other_session": "s2", "no_session": None}.get(who, "s1")
    token = bind_caller("person-b" if who == "other_caller" else "person-a")
    try:
        grants = {"debtor"} if who == "fewer_grants" else {"debtor", "secrets"}
        _ask(lake, "And how about PG?", model, session=session, grants=grants)
    finally:
        reset_caller(token)
    assert "How many customers" not in model.seen[-1], model.seen[-1]


def _spell(column: str, table: str = "debtor") -> Model:
    return Model(
        lambda _sent: (SPELLINGS, {"table": table, "column": column, "is_the_answer": True})
    )


def test_each_stored_spelling_is_listed_with_its_rows(lake: Path) -> None:
    model = _spell("state")
    result = _ask(lake, "How many ways is the state written?", model)
    assert SPELLINGS in model.tools
    assert result["abstained"] is False, result["text"]
    assert result["rows"] == [
        {"state": "PG", "rows": 1},
        {"state": "SEL.", "rows": 1},
        {"state": "SELANGOR", "rows": 2},
        {"state": "(empty)", "rows": 1},
    ]
    assert "one spelling" in result["text"] and "not added together" in result["text"]
    assert result["envelope"]["badge"] != "ABSTAIN"


class Looks:
    """Looks at how a column is written first, then counts with what it saw."""

    def __init__(self, **args: Any) -> None:
        self.args, self.told = args, ""

    def __call__(self, messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        tool = [m["content"] for m in messages if m["role"] == "tool"]
        self.told = self.told or (tool[0] if tool else "")
        if not tool:
            call = (SPELLINGS, {"table": "debtor", "column": "state", **self.args})
        else:
            sql = "SELECT COUNT(*) AS n FROM debtor WHERE state IN ('SELANGOR', 'SEL.')"
            call = ("run_sql", {"sql": sql})
        return Model(lambda _sent: call)(messages, tools=tools, timeout=timeout)


@pytest.mark.parametrize("args", [{"is_the_answer": False}, {}, {"is_the_answer": "false"}])
def test_a_look_at_the_spellings_does_not_end_the_question(lake: Path, args: Any) -> None:
    """On 27 Dec 2026 a real model looked at the status column before it added anything up.

    "How much is still open per customer?" and "What was paid in total?" were answered with
    "These are the ways status in invoices is written in the stored data", three times of three.
    """
    model = Looks(**args)
    result = _ask(lake, "How many customers are in Selangor?", model)
    assert result["rows"] == [{"n": 3}], result["text"]
    assert "one spelling" not in result["text"]
    assert {"state": "SEL.", "rows": 1} in json.loads(model.told)["spellings"], "it has to see them"
    assert [look["row_count"] for look in result["envelope"]["looked_up"]] == [4]


def test_who_only_looks_is_told_to_answer(lake: Path) -> None:
    con = duckdb.connect(str(lake))
    con.execute("CREATE TABLE kinds (a VARCHAR, b VARCHAR, c VARCHAR, d VARCHAR)")
    con.execute("INSERT INTO kinds VALUES ('open', 'big', 'red', 'new')")
    con.close()
    reset_cache()
    told: list[str] = []

    def look(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        told[:] = [m["content"] for m in messages if m["role"] == "tool"]
        args = {"table": "kinds", "column": "abcd"[min(len(told), 3)], "is_the_answer": False}
        return Model(lambda _sent: (SPELLINGS, args))(messages, tools=tools, timeout=timeout)

    result = _ask(lake, "What is there?", look, grants={"kinds"})
    assert result["abstained"] is True and result["rows"] == []
    assert ["peek_cap" in one for one in told[:4]] == [False, False, False, True], told


def test_a_look_shows_the_model_no_more_than_a_person_would_see(lake: Path) -> None:
    con = duckdb.connect(str(lake))
    con.execute("INSERT INTO debtor VALUES ('6','Lim Wei Ming',NULL)")
    con.close()
    reset_cache()
    model = Looks(is_the_answer=False)
    _ask(lake, "How many customers are in Selangor?", model)
    assert (
        "Lim" not in model.told
        and {"state": "(not shown)", "rows": 1} in json.loads(model.told)["spellings"]
    )


def test_a_spelling_that_may_name_a_person_is_counted_not_shown(lake: Path) -> None:
    con = duckdb.connect(str(lake))
    con.execute("INSERT INTO debtor VALUES ('6','Lim Wei Ming',NULL), ('7','Lim Wei Ming',NULL)")
    con.close()
    reset_cache()
    result = _ask(lake, "How many ways is the state written?", _spell("state"))
    assert "Lim" not in json.dumps(result["envelope"])
    assert {"state": "(not shown)", "rows": 2} in result["rows"]


@pytest.mark.parametrize(
    ("table", "column"),
    [("debtor", "contact_email"), ("secrets", "code"), ("debtor", "nope")],
)
def test_a_personal_ungranted_or_unknown_column_lists_nothing(
    lake: Path, table: str, column: str
) -> None:
    result = _ask(lake, "How is it written?", _spell(column, table))
    assert result["abstained"] is True and result["rows"] == [], result["rows"]
    assert "example.com" not in json.dumps(result["envelope"])


def test_grouping_by_the_column_is_still_refused(lake: Path) -> None:
    con = duckdb.connect(str(lake))
    con.execute("INSERT INTO debtor VALUES ('8','selangor ',NULL)")
    con.close()
    reset_cache()
    model = Model(
        lambda _s: ("run_sql", {"sql": "SELECT state, COUNT(*) AS n FROM debtor GROUP BY state"})
    )
    result = _ask(lake, "Customers by state", model)
    assert result["abstained"] is True and result["rows"] == [], result["rows"]


PEOPLE = ["Tan Ah Kow", "Chong Mei", "Ravi Kumar", "Siti Aminah Binti Rahman", "Lim Wei Ming"]
VARIANTS = ["lim wei ming", "SITI AMINAH BINTI RAHMAN"]


@pytest.mark.parametrize("column", ["salesperson", "contact", "remarks"])
def test_a_column_of_person_names_lists_none_of_them(tmp_path: Path, column: str) -> None:
    db = tmp_path / "p.duckdb"
    con = duckdb.connect(str(db))
    con.execute(f'CREATE TABLE visits (id INTEGER, "{column}" VARCHAR)')
    for i, name in enumerate(PEOPLE + VARIANTS):
        con.execute("INSERT INTO visits VALUES (?, ?)", [i, name])
    con.close()
    reset_cache()
    result = _ask(db, "How is it written?", _spell(column, "visits"), grants={"visits"})
    assert result["abstained"] is True and result["rows"] == [], result["rows"]
    said = json.dumps(result["envelope"]).lower()
    assert not [n for n in PEOPLE if n.lower() in said]


def test_a_steward_tag_lists_the_column(lake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store

    for flag in ("DMS_ONTO_PG", "DATABASE_URL", "DMS_ONTO_SPACE_SCOPE"):
        monkeypatch.delenv(flag, raising=False)
    con = duckdb.connect(str(lake))
    con.execute("INSERT INTO debtor VALUES ('6','Johor Bahru',NULL), ('7','Kota Bharu',NULL)")
    con.execute("INSERT INTO debtor VALUES ('8','Alor Setar',NULL), ('9','Kuala Lumpur',NULL)")
    con.close()
    reset_cache()
    untagged = _ask(lake, "How many ways is the state written?", _spell("state"), space="s")
    assert "Johor Bahru" not in json.dumps(untagged["envelope"])
    reset_ontology_data_store()
    ontology_data_store().store_tag(
        {"table": "debtor", "column": "state", "source": "steward", "field": "state"},
        actor="steward",
        space_id="s",
        tenant_id="t",
    )
    reset_cache()
    tagged = _ask(lake, "How many ways is the state written?", _spell("state"), space="s")
    assert {"state": "Johor Bahru", "rows": 1} in tagged["rows"], tagged["text"]
    reset_ontology_data_store()
