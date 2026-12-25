"""ASKBACK-DIFF-01 (dms#654, F-TBD-66). Ask back only when readings disagree.

Flag ``DMS_ASKBACK_DIFF`` (digit 1 only, default off), with
``DMS_ASKBACK_SPECIFIC=1`` for probed readings and ``DMS_AI_INTENT=1`` for
the model verdict. Answer-path assertions are on the rendered text and the
rows (CLAUDE.md rule 10). Synthetic schema only; no model is called.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest

_Q = "How many lots are on hand"
_AGREED_TEXT = "The readings I considered all return this same result."


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from dms_executor.ask_intent import reset_intent_cache
    from dms_executor.clarify import _PENDING
    from dms_executor.reconfirm import _reset_reconfirm
    from dms_executor.scale_miss import bind_turn, reset_turn

    for name in ("DMS_ASKBACK_PICK", "DMS_AI_CLARIFY", "DMS_ASK_LADDER"):
        monkeypatch.delenv(name, raising=False)
    _reset_reconfirm()
    _PENDING.clear()
    reset_intent_cache()
    token = bind_turn(None)
    yield
    reset_turn(token)
    reset_intent_cache()
    _reset_reconfirm()
    _PENDING.clear()


def _flags(monkeypatch: pytest.MonkeyPatch, *, diff: bool, specific: bool = True) -> None:
    for name, on in (
        ("DMS_ASKBACK_DIFF", diff),
        ("DMS_ASKBACK_SPECIFIC", specific),
        ("DMS_AI_INTENT", diff),
    ):
        if on:
            monkeypatch.setenv(name, "1")
        else:
            monkeypatch.delenv(name, raising=False)


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "lots.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE lots (sku VARCHAR, qty INTEGER)")
    con.execute("INSERT INTO lots VALUES ('a', 1), ('b', 2), ('c', 5), ('d', 7)")
    con.close()
    return path


def _ask(db: Path, readings: list[dict[str, str]]) -> dict[str, Any]:
    from dms_executor.scale_miss import Turn, bind_turn, empty_sql_askback, reset_turn

    def compute(_ctx: dict[str, Any]) -> dict[str, Any]:
        return {"readings": readings}

    turn = Turn()
    turn.question = _Q
    turn.compute = compute
    turn.warehouse = db
    turn.grantable = {"lots"}
    turn.dialect = "duckdb"
    token = bind_turn(turn)
    try:
        return empty_sql_askback(_Q)
    finally:
        reset_turn(token)


_AGREEING = [
    {"text": "Count every lot", "sql": "SELECT count(*) AS lots FROM lots"},
    {"text": "Count distinct skus", "sql": "SELECT count(DISTINCT sku) AS skus FROM lots"},
]
_DIFFERING = [
    {"text": "Count every lot", "sql": "SELECT count(*) AS lots FROM lots"},
    {
        "text": "Count lots with more than 3",
        "sql": "SELECT count(*) AS lots FROM lots WHERE qty > 3",
    },
]
_EMPTY = [
    {"text": "Lots for sku z", "sql": "SELECT sku, qty FROM lots WHERE sku = 'z'"},
    {"text": "Lots for sku y", "sql": "SELECT sku, qty FROM lots WHERE sku = 'y'"},
]


def test_flag_accepts_only_the_digit_one(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.askback_diff import diff_enabled

    for raw in ("", "0", "true", "yes"):
        monkeypatch.setenv("DMS_ASKBACK_DIFF", raw)
        assert diff_enabled() is False
    monkeypatch.delenv("DMS_ASKBACK_DIFF", raising=False)
    assert diff_enabled() is False
    monkeypatch.setenv("DMS_ASKBACK_DIFF", "1")
    assert diff_enabled() is True


def test_agreement_is_order_and_alias_blind_and_never_empty() -> None:
    from dms_executor.askback_diff import AGREE, DIFFER, EMPTY, SINGLE, agreement

    one = {"rows": [{"n": 4}]}
    assert agreement([one]) == SINGLE
    assert agreement([one, {"rows": [{"lots": 4}]}]) == AGREE
    assert agreement([{"rows": [{"a": 1}, {"a": 2}]}, {"rows": [{"b": 2}, {"b": 1}]}]) == AGREE
    assert agreement([one, {"rows": [{"n": 5}]}]) == DIFFER
    assert agreement([{"rows": []}, {"rows": []}]) == EMPTY
    assert agreement([{"rows": [{"n": None}]}, {"rows": [{"n": None}]}]) == EMPTY


def test_readings_that_agree_are_served_not_asked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    _flags(monkeypatch, diff=True)
    env = _ask(_db(tmp_path), _AGREEING)
    assert_envelope_valid(env)
    assert env["askback_diff"] == "agree"
    assert env["abstained"] is False
    assert env["text"] == _AGREED_TEXT
    assert env["rows"] == [{"lots": 4}]
    assert env["sql_used"] == "SELECT count(*) AS lots FROM lots"
    assert env.get("reconfirm") is None
    assert "clarify" not in env


def test_readings_that_differ_ask_back_and_say_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    _flags(monkeypatch, diff=True)
    env = _ask(_db(tmp_path), _DIFFERING)
    assert_envelope_valid(env)
    assert env["askback_diff"] == "differ"
    assert env["text"].startswith("These readings give different results. ")
    assert env["rows"] == []
    assert env["sql_used"] is None
    assert [r["text"] for r in env["reconfirm"]["readings"]] == [
        "Count every lot",
        "Count lots with more than 3",
    ]


def test_empty_probes_are_never_agreement(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Rule 12: a filter that matches nothing must not become an answer."""
    _flags(monkeypatch, diff=True)
    env = _ask(_db(tmp_path), _EMPTY)
    assert env["askback_diff"] == "empty"
    assert env["abstained"] is True
    assert env["rows"] == []
    assert env.get("sql_used") is None


def test_flag_off_keeps_asking_even_when_readings_agree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _flags(monkeypatch, diff=False)
    env = _ask(_db(tmp_path), _AGREEING)
    assert "askback_diff" not in env
    assert env["abstained"] is True
    assert env["text"].startswith("Which reading should I run? ")
    assert env["reconfirm"]["reading_sql"] == "SELECT count(*) AS lots FROM lots"


def _begin(db: Path, question: str, verdict: dict[str, Any]) -> tuple[Any, list[Any]]:
    from dms_executor.ask_intent import _CACHE
    from dms_executor.scale_miss import begin, bind_turn, reset_turn

    _CACHE.set((question, verdict))
    calls: list[Any] = []

    def compute(ctx: dict[str, Any]) -> dict[str, Any]:
        calls.append(dict(ctx))
        return {}

    token = bind_turn(None)
    try:
        out = begin(
            question=question,
            compute=compute,
            ontology=None,
            warehouse=db,
            grantable={"lots"},
            dialect="duckdb",
            space_id=None,
            session_id=None,
        )
    finally:
        reset_turn(token)
    return out, calls


def test_the_model_verdict_not_the_word_rule_decides_vague(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.keyword_routes import vague_question

    _flags(monkeypatch, diff=True, specific=False)
    db = _db(tmp_path)
    worded = "just give me the quantity of each lot"
    assert vague_question(worded) is True, "the word rule would hold this"
    out, calls = _begin(db, worded, {"kind": "history", "tables": ["lots"]})
    assert any(c.get("sql_vote_kind") != "readings" for c in calls), "it reaches generation"
    assert "vague_question" not in json.dumps(out or {})

    plain = "How many lots are on hand"
    assert vague_question(plain) is False
    held, held_calls = _begin(db, plain, {"kind": "vague", "tables": []})
    assert held is not None
    assert held["abstained"] is True
    assert "reconfirm: vague_question" in held["assumptions"]
    assert all(c.get("sql_vote_kind") == "readings" for c in held_calls), "no generation"


def test_without_a_verdict_the_word_rule_still_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.ask_intent import reset_intent_cache
    from dms_executor.scale_miss import begin, bind_turn, reset_turn

    _flags(monkeypatch, diff=True, specific=False)
    monkeypatch.delenv("DMS_AI_INTENT", raising=False)
    reset_intent_cache()
    calls: list[Any] = []
    token = bind_turn(None)
    try:
        held = begin(
            question="just give me the quantity of each lot",
            compute=lambda ctx: calls.append(ctx) or {},
            ontology=None,
            warehouse=_db(tmp_path),
            grantable={"lots"},
            dialect="duckdb",
            space_id=None,
            session_id=None,
        )
    finally:
        reset_turn(token)
    assert held is not None and "reconfirm: vague_question" in held["assumptions"]
    assert all(c.get("sql_vote_kind") == "readings" for c in calls), "no generation"


def _wide_db(tmp_path: Path) -> Path:
    path = tmp_path / "wide.duckdb"
    con = duckdb.connect(str(path))
    for name in ("alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "zulu"):
        con.execute(f"CREATE TABLE {name} (id INTEGER, amount DOUBLE)")
    con.close()
    return path


def test_clarify_context_is_wider_and_led_by_the_verdict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.ask_intent import _CACHE
    from dms_executor.clarify import _schema_slice

    db = _wide_db(tmp_path)
    grants = {"alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "zulu"}
    _flags(monkeypatch, diff=False)
    off = json.loads(_schema_slice(db, grants, question=_Q))
    assert [t["name"] for t in off["tables"]] == [
        "alpha",
        "bravo",
        "charlie",
        "delta",
        "echo",
        "foxtrot",
    ], "flag off: today's six tables in name order"
    _flags(monkeypatch, diff=True)
    _CACHE.set((_Q, {"kind": "history", "tables": ["zulu"]}))
    on = json.loads(_schema_slice(db, grants, question=_Q))
    names = [t["name"] for t in on["tables"]]
    assert names[0] == "zulu", "the table the verdict names leads"
    assert len(names) == 8


def test_no_new_word_rule_site() -> None:
    import importlib
    import sys

    root = Path(__file__).resolve().parents[1]
    path = str(root / "scripts" / "verify")
    if path not in sys.path:
        sys.path.insert(0, path)
    inv = importlib.import_module("rule_inventory")
    sites = inv.scan_file(
        root / "packages" / "executor" / "dms_executor" / "askback_diff.py",
        rel="packages/executor/dms_executor/askback_diff.py",
    )
    assert sites == [], [site.display() for site in sites]
