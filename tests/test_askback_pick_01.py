"""ASKBACK-PICK-01 (P8). Every reading is a button; only the picked one runs.

Flags: ``DMS_ASKBACK_SPECIFIC=1`` and ``DMS_ASKBACK_PICK=1`` (digit 1 only,
default off). Each probed reading is stored server side with its SQL. A pick
posts ``{clarify_id, reading_id}`` and runs that reading's stored SQL through
``validated_sql_reason`` and the compiled-SQL check. The client never sends
SQL. Answer-path assertions are on the rendered text and the returned rows
(CLAUDE.md rules 10, 10a). Synthetic schema only; Cortex is not called.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_executor.row_listing import found_rows_text

_Q = "How many lots are on hand"
_SKU = "SELECT sku FROM lots ORDER BY sku"
_QTY = "SELECT sku, qty FROM lots ORDER BY sku"
_COUNT = "SELECT count(*) AS lots FROM lots"
_MORE = "SELECT max(qty) AS top_qty FROM lots"


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    from dms_executor.clarify import _PENDING
    from dms_executor.reconfirm import _reset_reconfirm
    from dms_executor.scale_miss import bind_turn, reset_turn

    _reset_reconfirm()
    _PENDING.clear()
    token = bind_turn(None)
    yield
    reset_turn(token)
    _reset_reconfirm()
    _PENDING.clear()


def _flags(monkeypatch: pytest.MonkeyPatch, *, pick: bool) -> None:
    monkeypatch.setenv("DMS_ASKBACK_SPECIFIC", "1")
    if pick:
        monkeypatch.setenv("DMS_ASKBACK_PICK", "1")
    else:
        monkeypatch.delenv("DMS_ASKBACK_PICK", raising=False)


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "lots.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE lots (sku VARCHAR, qty INTEGER)")
    con.execute("INSERT INTO lots VALUES ('a', 1), ('b', 2), ('c', 5), ('d', 7)")
    con.close()
    return path


def _compute(_ctx: dict[str, Any]) -> dict[str, Any]:
    return {
        "readings": [
            {"text": "List every lot sku", "sql": _SKU},
            {"text": "Quantity on hand for each lot", "sql": _QTY},
            {"text": "Count the lots", "sql": _COUNT},
            {"text": "The largest lot quantity", "sql": _MORE},
        ]
    }


def _card(db: Path) -> dict[str, Any]:
    from dms_executor.scale_miss import Turn, bind_turn, empty_sql_askback, reset_turn

    turn = Turn()
    turn.question = _Q
    turn.compute = _compute
    turn.warehouse = db
    turn.grantable = {"lots"}
    turn.dialect = "duckdb"
    token = bind_turn(turn)
    try:
        return empty_sql_askback(_Q)
    finally:
        reset_turn(token)


class _Spy:
    def __init__(self) -> None:
        self.gated: list[tuple[str, str]] = []
        self.ran: list[str] = []
        self.saved: list[dict[str, Any]] = []


def _executor(db: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, _Spy]:
    from dms_executor import Executor
    from dms_executor.sql_loop import run_readonly as real_run

    spy = _Spy()

    def gate(sql: str, **kwargs: Any) -> None:
        spy.gated.append((sql, str(kwargs.get("question") or "")))
        return None

    def run(sql: str, warehouse: Path, **kwargs: Any) -> Any:
        spy.ran.append(sql)
        return real_run(sql, warehouse, **kwargs)

    def save(**kwargs: Any) -> dict[str, Any]:
        spy.saved.append(kwargs)
        return {"asset_id": "vq_test"}

    monkeypatch.setattr("dms_executor.generative_ask.validated_sql_reason", gate)
    monkeypatch.setattr("dms_executor.sql_loop.run_readonly", run)
    monkeypatch.setattr("dms_executor.maybe_save_checked_sql", save)
    executor = Executor(warehouse_path=db, dialect="duckdb")
    executor.grantable_tables = lambda space_id=None: ["lots"]  # type: ignore[method-assign]
    return executor, spy


def _client(executor: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    from dms_api import deps
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(tmp_path / "lots.duckdb"))
    get_settings.cache_clear()
    monkeypatch.setattr(
        "dms_api.routes.chat.compliance_gate",
        lambda **_kwargs: SimpleNamespace(allowed=True, reason="allowed"),
    )
    app = create_app()
    app.dependency_overrides[deps.get_ask_service] = lambda: executor
    return TestClient(app)


def test_flag_accepts_only_the_digit_one(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.askback_specific import pick_enabled

    for raw in ("", "0", "true", "yes"):
        monkeypatch.setenv("DMS_ASKBACK_PICK", raw)
        assert pick_enabled() is False
    monkeypatch.delenv("DMS_ASKBACK_PICK", raising=False)
    assert pick_enabled() is False
    monkeypatch.setenv("DMS_ASKBACK_PICK", "1")
    assert pick_enabled() is True


def test_flag_off_keeps_the_reconfirm_card(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _flags(monkeypatch, pick=False)
    env = _card(_db(tmp_path))
    assert env["askback_specific"] == "open"
    assert env["reconfirm"]["reading_sql"] == _SKU
    assert len(env["reconfirm"]["readings"]) == 4
    assert "clarify" not in env


def test_each_reading_is_a_button_with_a_row_preview(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.clarify import peek_clarify
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.reconfirm import apply_reconfirm

    _flags(monkeypatch, pick=True)
    env = _card(_db(tmp_path))
    assert_envelope_valid(env)
    assert env["askback_specific"] == "picks"
    assert env.get("reconfirm") is None
    assert env["rows"] == []
    assert env["sql_used"] is None
    card = env["clarify"]
    assert card["blocks"] is True
    readings = card["readings"]
    # Cap aligned to 3.
    assert [r["reading_id"] for r in readings] == ["r1", "r2", "r3"]
    assert [r["label"] for r in readings] == [
        "List every lot sku",
        "Quantity on hand for each lot",
        "Count the lots",
    ]
    assert [r["id"] for r in readings] == ["r1", "r2", "r3"]
    assert readings[1]["row_count"] == 4
    assert readings[1]["preview_rows"] == [
        {"sku": "a", "qty": 1},
        {"sku": "b", "qty": 2},
        {"sku": "c", "qty": 5},
    ]
    assert readings[2]["preview_rows"] == [{"lots": 4}]
    stored = peek_clarify(card["clarify_id"])
    assert stored is not None
    assert [r["sql"] for r in stored["readings"]] == [_SKU, _QTY, _COUNT]

    def _refuse(_prompt: str) -> str:
        raise AssertionError("the pick card is the one confirm")

    offered = apply_reconfirm(
        env,
        question=_Q,
        space_id=None,
        session_id=None,
        tables=None,
        ask_path=None,
        ontology="",
        schema="",
        complete=_refuse,
    )
    assert offered.get("reconfirm") is None, "no second Yes/No card"
    assert offered["clarify"]["clarify_id"] == card["clarify_id"]


def test_picking_reading_two_runs_its_stored_sql_and_shows_its_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    _flags(monkeypatch, pick=True)
    db = _db(tmp_path)
    card = _card(db)["clarify"]
    executor, spy = _executor(db, monkeypatch)
    client = _client(executor, monkeypatch, tmp_path)
    resp = client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": card["clarify_id"], "reading_id": "r2"},
    )
    assert resp.status_code == 200, resp.text
    env = resp.json()
    assert_envelope_valid(env)
    assert found_rows_text(env["rows"]) in env["text"]  # F-TBD-125
    assert env["abstained"] is False
    assert env["badge"] == "L2_VALIDATED"
    assert env["rows"] == [
        {"sku": "a", "qty": 1},
        {"sku": "b", "qty": 2},
        {"sku": "c", "qty": 5},
        {"sku": "d", "qty": 7},
    ]
    assert env["sql_used"] == _QTY
    assert spy.ran == [_QTY], "only the picked reading runs"
    assert spy.gated == [(_QTY, _Q)], "the pick passes validated_sql_reason"
    assert spy.saved and spy.saved[0]["sql"] == _QTY
    assert spy.saved[0]["question"] == _Q
    again = client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": card["clarify_id"], "reading_id": "r1"},
    )
    assert again.status_code == 404, "a card picks once"


def test_the_client_cannot_submit_sql(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _flags(monkeypatch, pick=True)
    db = _db(tmp_path)
    card = _card(db)["clarify"]
    executor, spy = _executor(db, monkeypatch)
    client = _client(executor, monkeypatch, tmp_path)
    hostile = "SELECT 999 AS forged"
    resp = client.post(
        "/v1/chat/clarify/pick",
        json={
            "clarify_id": card["clarify_id"],
            "reading_id": "r3",
            "sql": hostile,
            "sql_preview": hostile,
            "reading": {"sql": hostile},
        },
    )
    assert resp.status_code == 200, resp.text
    env = resp.json()
    assert env["rows"] == [{"lots": 4}]
    assert found_rows_text(env["rows"]) in env["text"]  # F-TBD-125
    assert spy.ran == [_COUNT]
    assert hostile not in json.dumps(env)


def test_a_tampered_stored_reading_does_not_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.clarify import _PENDING

    _flags(monkeypatch, pick=True)
    db = _db(tmp_path)
    card = _card(db)["clarify"]
    _PENDING[card["clarify_id"]]["readings"][0]["sql"] = "SELECT 1 AS other"
    executor, spy = _executor(db, monkeypatch)
    client = _client(executor, monkeypatch, tmp_path)
    resp = client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": card["clarify_id"], "reading_id": "r1"},
    )
    assert resp.status_code == 400
    assert spy.ran == []


def test_none_of_these_free_text_re_enters_the_ask_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _flags(monkeypatch, pick=True)
    db = _db(tmp_path)
    card = _card(db)["clarify"]
    executor, spy = _executor(db, monkeypatch)
    asked: list[str] = []
    served = {
        "text": "There are 4 lots.",
        "rows": [{"lots": 4}],
        "abstained": False,
    }

    def live_ask(question: str, **_kwargs: Any) -> dict[str, Any]:
        asked.append(question)
        return dict(served)

    executor.live_ask = live_ask  # type: ignore[method-assign]
    executor.offer_reconfirm = lambda env, **_kwargs: env  # type: ignore[method-assign]
    client = _client(executor, monkeypatch, tmp_path)
    resp = client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": card["clarify_id"], "text": "  how many lots in total  "},
    )
    assert resp.status_code == 200, resp.text
    env = resp.json()
    assert asked == ["how many lots in total"]
    assert env["text"] == "There are 4 lots."
    assert env["rows"] == [{"lots": 4}]
    assert spy.ran == [], "free text is a new question, not a stored reading"


def test_a_value_match_card_can_be_picked(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.clarify import resolve_pick
    from dms_executor.value_match import _READINGS, take_clarify_envelope

    monkeypatch.setenv("DMS_VALUE_MATCH", "1")
    token = _READINGS.set(
        (
            ("a", "sales.region is Georgia", "sales.region", "Georgia"),
            ("b", "accounts.region is Georgia", "accounts.region", "Georgia"),
        )
    )
    try:
        env = take_clarify_envelope("total for Georgia")
    finally:
        _READINGS.reset(token)
    assert env is not None
    card = env["clarify"]
    assert [r["reading_id"] for r in card["readings"]] == ["a", "b"]
    assert [r["label"] for r in card["readings"]] == [
        "sales.region is Georgia",
        "accounts.region is Georgia",
    ]
    picked = resolve_pick(
        card["clarify_id"], reading_id="b", text=None, grantable=set(), dialect="duckdb"
    )
    assert picked.question == "accounts.region is Georgia"
    assert picked.tables is None


def _judge_env() -> dict[str, Any]:
    from dms_executor.abstain import build_abstain
    from dms_executor.envelope import assert_envelope_valid

    env = build_abstain(
        reason="qualifier_period_unstated",
        question=_Q,
        stage="generative",
        answer_id="ans_judge_askback",
        text="Which period do you mean?",
        abstain_reason="qualifier_period_unstated",
        rows=[],
        sql_used=None,
        values=[],
        assumptions=["qualifier_period_unstated"],
        space_id=None,
        session_id="s-judge",
        ask_mode="live",
        route="abstain",
    )
    assert_envelope_valid(env)
    return env


_JUDGE = [
    {"text": "Lots with any stock", "sql": "SELECT sku FROM lots WHERE qty > 0 ORDER BY sku"},
    {"text": "Lots holding more than 3", "sql": "SELECT sku, qty FROM lots WHERE qty > 3"},
    {"text": "Add a lot", "sql": "INSERT INTO lots VALUES ('z', 9)"},
]


def test_offer_readings_is_a_no_op_with_the_flag_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.askback_specific import offer_readings

    monkeypatch.delenv("DMS_ASKBACK_PICK", raising=False)
    env = _judge_env()
    out = offer_readings(
        env,
        question=_Q,
        readings=_JUDGE,
        warehouse=_db(tmp_path),
        grantable={"lots"},
        dialect="duckdb",
        space_id=None,
        session_id="s-judge",
    )
    assert out is env
    assert "clarify" not in out


def test_offer_readings_returns_env_when_nothing_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.askback_specific import offer_readings

    _flags(monkeypatch, pick=True)
    env = _judge_env()
    out = offer_readings(
        env,
        question=_Q,
        readings=[_JUDGE[2], {"text": "Ungranted", "sql": "SELECT * FROM secrets"}],
        warehouse=_db(tmp_path),
        grantable={"lots"},
        dialect="duckdb",
        space_id=None,
        session_id="s-judge",
    )
    assert out is env
    assert "clarify" not in out


def test_a_judge_reading_becomes_a_button_and_its_pick_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.askback_specific import offer_readings
    from dms_executor.envelope import assert_envelope_valid

    _flags(monkeypatch, pick=True)
    db = _db(tmp_path)
    env = _judge_env()
    out = offer_readings(
        env,
        question=_Q,
        readings=_JUDGE,
        warehouse=db,
        grantable={"lots"},
        dialect="duckdb",
        space_id=None,
        session_id="s-judge",
    )
    assert_envelope_valid(out)
    assert out is not env and "clarify" not in env
    assert out["abstain_reason"] == "qualifier_period_unstated"
    assert out["text"] == "Which period do you mean?"
    card = out["clarify"]
    assert [r["label"] for r in card["readings"]] == [
        "Lots with any stock",
        "Lots holding more than 3",
    ], "the write reading is dropped"
    assert card["readings"][1]["preview_rows"] == [
        {"sku": "c", "qty": 5},
        {"sku": "d", "qty": 7},
    ]
    executor, spy = _executor(db, monkeypatch)
    client = _client(executor, monkeypatch, tmp_path)
    resp = client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": card["clarify_id"], "reading_id": "r2"},
    )
    assert resp.status_code == 200, resp.text
    served = resp.json()
    assert_envelope_valid(served)
    assert found_rows_text(served["rows"]) in served["text"]  # F-TBD-125
    assert served["rows"] == [{"sku": "c", "qty": 5}, {"sku": "d", "qty": 7}]
    assert spy.ran == ["SELECT sku, qty FROM lots WHERE qty > 3"]


def test_a_pick_works_with_the_id_the_client_was_shown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """live_ask masks the whole envelope last; the client posts what it was shown."""
    from dms_core.pii import mask_unknown_keys
    from dms_executor.envelope import assert_envelope_valid

    _flags(monkeypatch, pick=True)
    db = _db(tmp_path)
    executor, spy = _executor(db, monkeypatch)
    client = _client(executor, monkeypatch, tmp_path)
    for _ in range(20):
        shown = mask_unknown_keys(_card(db))["clarify"]["clarify_id"]
        assert not any(ch.isdigit() for ch in shown)
        resp = client.post(
            "/v1/chat/clarify/pick",
            json={"clarify_id": shown, "reading_id": "r2"},
        )
        assert resp.status_code == 200, resp.text
        env = resp.json()
        assert_envelope_valid(env)
        assert found_rows_text(env["rows"]) in env["text"]  # F-TBD-125
        assert env["sql_used"] == _QTY
        assert env["rows"][0] == {"sku": "a", "qty": 1}
    assert spy.ran.count(_QTY) >= 20, "each pick ran its reading"
