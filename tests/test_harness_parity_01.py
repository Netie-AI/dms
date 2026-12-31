"""HARNESS-PARITY-01: the harness may ask, and does not refuse or trim what is correct."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import FLAG, join_fanout_reason, reset_cache, run_plain, system_prompt
from dms_executor.total_guard import repeated_input_reason


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    reset_cache()


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "w.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE airports AS SELECT * FROM (VALUES ('KUL','KL'),('SIN','SG')) t(iata, city)"
    )
    con.execute("CREATE TABLE routes AS SELECT 1 AS route_id, 'KUL' AS origin")
    con.execute("CREATE TABLE flights AS SELECT 7 AS flight_id, 1 AS route_id")
    con.execute("CREATE TABLE delays AS SELECT 7 AS flight_id, 30 AS delay_minutes")
    con.close()
    return path


def _use(name: str, args: dict[str, Any]) -> dict[str, Any]:
    call = {
        "id": "c",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [call]}}]}


def _ask(tmp_path: Path, question: str, args: dict[str, Any]) -> dict[str, Any]:
    def chat(messages: Any, *, tools: Any = None, timeout: float = 0) -> dict[str, Any]:
        assert "ask_person" in [t["function"]["name"] for t in tools]
        return _use("ask_person", args)

    out = run_plain(
        question,
        warehouse=_db(tmp_path),
        grantable={"airports", "routes", "flights", "delays"},
        dialect="duckdb",
        chat=chat,
    )
    return out["envelope"]


def test_the_model_can_ask_which_reading_is_meant(tmp_path: Path) -> None:
    env = _ask(
        tmp_path,
        "Which airport is doing best?",
        {
            "why": "several_readings",
            "message": "Best by what: fewest delay minutes, or most flights?",
            "readings": ["Fewest delay minutes", "Most flights"],
        },
    )
    assert_envelope_valid(env)
    assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
    assert env["text"] == "Best by what: fewest delay minutes, or most flights?"
    assert [r["text"] for r in env["clarify"]["readings"]] == [
        "Fewest delay minutes",
        "Most flights",
    ]


def test_an_answer_not_in_the_data_is_said_and_states_no_figure(tmp_path: Path) -> None:
    env = _ask(
        tmp_path,
        "What did fuel cost?",
        {
            "why": "not_in_data",
            "message": "No table holds fuel cost. It was about 9000.",
            "readings": [],
        },
    )
    assert_envelope_valid(env)
    assert env["abstained"] is True and env["rows"] == []
    assert "9000" not in json.dumps(env)
    assert env["text"] == "The granted data does not hold what this question asks for."
    assert not env.get("clarify")


@pytest.mark.parametrize(
    "said",
    [
        "Revenue last year was about five million ringgit.",
        "Some twelve airports are listed.",
        "Hasilnya kira-kira lima juta ringgit.",
        "去年收入大约五百万令吉。",
        "It was about 9000.",
    ],
)
def test_a_figure_in_words_with_no_query_is_not_shown(tmp_path: Path, said: str) -> None:
    env = _ask(
        tmp_path,
        "What was revenue last year?",
        {"why": "several_readings", "message": said, "readings": ["Billed", said, "Received"]},
    )
    assert_envelope_valid(env)
    assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
    assert env["text"] == "This question can be read more than one way. Which do you mean?"
    assert [r["text"] for r in env["clarify"]["readings"]] == ["Billed", "Received"]
    assert said not in json.dumps(env, ensure_ascii=False)


def test_the_prompt_allows_asking_and_forbids_silent_row_drops() -> None:
    text = system_prompt()
    assert "ask_person" in text
    assert "do not decide in silence in either direction" in text
    # ONTO-BUILD: asked on every row state, 25 of 150 lab questions came back
    # unanswered. It is asked for money on undone records; else answer and say.
    assert "voided, cancelled, refunded or reversed" in text
    assert "In every other case answer over every row" in text
    assert "Do not ask the person to name tables" in text


def test_a_using_column_is_a_key_of_the_table_it_joins_only(tmp_path: Path) -> None:
    sql = (
        "SELECT p.city, SUM(d.delay_minutes) FROM delays d JOIN flights f USING(flight_id) "
        "JOIN routes r USING(route_id) JOIN airports p ON p.iata = r.origin GROUP BY 1"
    )
    assert join_fanout_reason(sql, _db(tmp_path), "duckdb") is None


def test_a_using_join_on_a_repeated_key_is_still_refused(tmp_path: Path) -> None:
    path = _db(tmp_path)
    con = duckdb.connect(str(path))
    con.execute("INSERT INTO flights VALUES (7, 1)")
    con.close()
    sql = (
        "SELECT SUM(d.delay_minutes) FROM delays d JOIN flights f USING(flight_id) "
        "JOIN routes r USING(route_id)"
    )
    assert join_fanout_reason(sql, path, "duckdb") is not None


@pytest.mark.parametrize(
    ("sql", "says"),
    [
        (
            "SELECT SUM(seats) FROM (SELECT seats, ROW_NUMBER() OVER (PARTITION BY t "
            "ORDER BY d DESC) rn FROM s) c WHERE rn = 1",
            "arg_max",
        ),
        (
            "SELECT COUNT(*) FROM m JOIN b a ON a.id = m.x JOIN b z ON z.id = m.y",
            "IN (SELECT",
        ),
    ],
)
def test_a_shape_refusal_says_which_form_passes(sql: str, says: str) -> None:
    reason = repeated_input_reason(sql, "duckdb")
    assert reason and says in reason


def test_the_form_the_hint_names_does_pass() -> None:
    for sql in (
        "SELECT SUM(x) FROM (SELECT t, arg_max(seats, d) AS x FROM s GROUP BY t) c",
        "SELECT COUNT(*) FROM m WHERE x IN (SELECT id FROM b) AND y IN (SELECT id FROM b)",
    ):
        assert repeated_input_reason(sql, "duckdb") is None


def test_a_reading_card_is_stored_so_a_pick_finds_it(tmp_path: Path) -> None:
    from dms_executor.clarify import peek_clarify

    env = _ask(
        tmp_path,
        "Which airport is doing best?",
        {"why": "several_readings", "message": "Best by what?", "readings": ["Delay", "Flights"]},
    )
    assert peek_clarify(env["clarify"]["clarify_id"]) is not None
    from dms_executor.clarify import resolve_pick

    pick = resolve_pick(
        env["clarify"]["clarify_id"], reading_id="r1", text=None, grantable=set(), dialect="duckdb"
    )
    # The question keeps its own words; the reading goes beside it, not into it.
    assert pick.question == "Which airport is doing best?"
    # Text, statement, cells left out told, and the company rule it names (none here).
    assert pick.picked == ("Delay", "", False, "")


def test_a_card_stored_before_rule_ids_can_still_be_picked() -> None:
    """A card stored in the older three-part shape, with no ``rule_id``, stays pickable.

    ``resolve_pick`` is the one reader of the stored reading; its only caller unpacks
    ``Pick.picked`` into ``picked_reading``. A missing rule id is an empty one, so the
    pick re-asks with the reading's own text and names no company rule.
    """
    from dms_executor.clarify import resolve_pick, save_question_readings
    from dms_executor.plain_path import picked, picked_block, picked_reading, picked_rule

    save_question_readings(
        "clr_before_rules",
        question="Which airport is doing best?",
        readings=[
            {"id": "r1", "text": "Delay", "sql_preview": "", "plain": True, "sql": ""},
            {"id": "r2", "text": "Flights", "sql_preview": "", "plain": True, "sql": ""},
        ],
        space_id=None,
        session_id=None,
        tables=None,
    )
    pick = resolve_pick(
        "clr_before_rules", reading_id="r2", text=None, grantable=set(), dialect="duckdb"
    )
    assert pick.question == "Which airport is doing best?"
    assert pick.picked == ("Flights", "", False, "")
    assert pick.picked is not None
    with picked_reading(*pick.picked):
        assert picked() == ("Flights", "")
        assert picked_rule() == ""
        block = picked_block("Question: Which airport is doing best?", None)
    assert "<picked_reading>\nFlights\n</picked_reading>" in block
    assert "company rule" not in block
    assert picked() is None
