"""LEARN-PICKS-01 (dms#652, F-TBD-67). A confirmed pick becomes Space context.

Flags ``DMS_PICK_MEMORY`` and ``DMS_VQ_SKELETON`` (digit 1 only, default off).
Answer-path assertions are on the rendered text and the rows (CLAUDE.md rule
10). Synthetic schema only; no model is called.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_executor.row_listing import found_rows_text

_Q = "How many lots do we hold"
_SKU = "SELECT sku FROM lots"
_COUNT = "SELECT count(*) AS lots FROM lots"
_MORE = "SELECT max(qty) AS top_qty FROM lots"
_SPACE = "sp_one"
_REMEMBERED = "You picked this reading for this question before in this Space: Count the lots"


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from dms_core.control_plane.onto_data import reset_ontology_data_store
    from dms_executor.clarify import _PENDING
    from dms_executor.reconfirm import _reset_reconfirm
    from dms_executor.scale_miss import bind_turn, reset_turn

    for name in (
        "DMS_ASKBACK_DIFF",
        "DMS_AI_CLARIFY",
        "DMS_ASK_LADDER",
        "DMS_VQ_RAG",
        "DMS_FEEDBACK_LEARN",
        "DMS_EVAL_QUESTION_HASHES_FILE",
        "DMS_ONTO_PG",
        "DMS_VQ_SKELETON",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DMS_ASKBACK_SPECIFIC", "1")
    monkeypatch.setenv("DMS_ASKBACK_PICK", "1")
    reset_ontology_data_store()
    _reset_reconfirm()
    _PENDING.clear()
    token = bind_turn(None)
    yield
    reset_turn(token)
    _reset_reconfirm()
    _PENDING.clear()
    reset_ontology_data_store()


def _memory(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    if on:
        monkeypatch.setenv("DMS_PICK_MEMORY", "1")
    else:
        monkeypatch.delenv("DMS_PICK_MEMORY", raising=False)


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
            {"text": "Count the lots", "sql": _COUNT},
            {"text": "The largest lot quantity", "sql": _MORE},
        ]
    }


def _ask(db: Path, space_id: str) -> dict[str, Any]:
    from dms_executor.scale_miss import Turn, bind_turn, empty_sql_askback, reset_turn

    turn = Turn()
    turn.question = _Q
    turn.compute = _compute
    turn.warehouse = db
    turn.grantable = {"lots"}
    turn.dialect = "duckdb"
    turn.space_id = space_id
    token = bind_turn(turn)
    try:
        return empty_sql_askback(_Q)
    finally:
        reset_turn(token)


def _client(db: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    from dms_api import deps
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from dms_executor import Executor
    from fastapi.testclient import TestClient

    monkeypatch.setattr("dms_executor.generative_ask.validated_sql_reason", lambda *_a, **_k: None)
    monkeypatch.setattr("dms_executor.maybe_save_checked_sql", lambda **_k: None)
    executor = Executor(warehouse_path=db, dialect="duckdb")
    executor.grantable_tables = lambda space_id=None: ["lots"]  # type: ignore[method-assign]
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(db))
    get_settings.cache_clear()
    monkeypatch.setattr(
        "dms_api.routes.chat.compliance_gate",
        lambda **_kwargs: SimpleNamespace(allowed=True, reason="allowed"),
    )
    app = create_app()
    app.dependency_overrides[deps.get_ask_service] = lambda: executor
    return TestClient(app)


def _pick_count(db: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    card = _ask(db, _SPACE)["clarify"]
    reading_id = next(r["reading_id"] for r in card["readings"] if r["text"] == "Count the lots")
    client = _client(db, monkeypatch, tmp_path)
    resp = client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": card["clarify_id"], "reading_id": reading_id},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _proposed_measures() -> list[dict[str, Any]]:
    from dms_core.control_plane.onto_data import ontology_data_store

    store = ontology_data_store()
    return [
        {"status": row.status, "source": row.source, **row.payload}
        for row in store._items.values()  # type: ignore[union-attr]
        if row.kind == "measure"
    ]


def test_flags_accept_only_the_digit_one(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.pick_memory import pick_memory_enabled, skeleton_enabled

    for name, check in (
        ("DMS_PICK_MEMORY", pick_memory_enabled),
        ("DMS_VQ_SKELETON", skeleton_enabled),
    ):
        for raw in ("", "0", "true", "yes"):
            monkeypatch.setenv(name, raw)
            assert check() is False
        monkeypatch.setenv(name, "1")
        assert check() is True


def test_a_remembered_pick_is_served_on_the_next_ask_in_that_space(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    _memory(monkeypatch, True)
    db = _db(tmp_path)
    picked = _pick_count(db, monkeypatch, tmp_path)
    assert_envelope_valid(picked)
    assert found_rows_text(picked["rows"]) in picked["text"]  # F-TBD-125: the figure is stated
    assert picked["rows"] == [{"lots": 4}]
    assert "pick_memory:example_kept" in picked["assumptions"]
    assert "pick_memory:definition_proposed" in picked["assumptions"]

    again = _ask(db, _SPACE)
    assert_envelope_valid(again)
    assert again["text"] == _REMEMBERED
    assert again["abstained"] is False
    assert again["badge"] == "L2_VALIDATED", "a pick never certifies alone"
    assert again["rows"] == [{"lots": 4}]
    assert again["sql_used"] == _COUNT
    assert "pick_memory:remembered" in again["assumptions"]
    assert "clarify" not in again


def test_the_pick_is_filed_as_a_proposed_definition_never_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _memory(monkeypatch, True)
    _pick_count(_db(tmp_path), monkeypatch, tmp_path)
    measures = _proposed_measures()
    assert len(measures) == 1
    measure = measures[0]
    assert measure["status"] == "proposed"
    assert measure["source"] == "pick-memory"
    assert measure["meaning"] == "Count the lots"
    assert measure["grain"] == "lots"
    assert measure["expression"].upper() == "COUNT(*)"


def test_another_space_and_flag_off_still_ask(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _memory(monkeypatch, True)
    db = _db(tmp_path)
    _pick_count(db, monkeypatch, tmp_path)
    other = _ask(db, "sp_two")
    assert other["abstained"] is True and "clarify" in other, "one Space only"
    _memory(monkeypatch, False)
    off = _ask(db, _SPACE)
    assert off["abstained"] is True and "clarify" in off
    assert off["text"].startswith("Which reading should I run? ")


def test_flag_off_keeps_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from dms_executor.verified_queries import pick_rows

    _memory(monkeypatch, False)
    db = _db(tmp_path)
    picked = _pick_count(db, monkeypatch, tmp_path)
    assert not any(str(a).startswith("pick_memory") for a in picked["assumptions"])
    assert pick_rows(_Q, space_id=_SPACE, warehouse=db) == []
    assert _proposed_measures() == []


def test_an_eval_question_is_never_kept(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The #716 exclusion applies to picks even with DMS_FEEDBACK_LEARN off."""
    from dms_executor.feedback_learn import question_hash
    from dms_executor.verified_queries import pick_rows

    _memory(monkeypatch, True)
    hashes = tmp_path / "eval.txt"
    hashes.write_text(question_hash(_Q) + "\n", encoding="utf-8")
    monkeypatch.setenv("DMS_EVAL_QUESTION_HASHES_FILE", str(hashes))
    db = _db(tmp_path)
    _pick_count(db, monkeypatch, tmp_path)
    assert pick_rows(_Q, space_id=_SPACE, warehouse=db) == []
    assert _proposed_measures() == []
    assert "clarify" in _ask(db, _SPACE)


def test_an_unusable_eval_file_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.verified_queries import pick_rows

    _memory(monkeypatch, True)
    db = _db(tmp_path)
    _pick_count(db, monkeypatch, tmp_path)
    assert len(pick_rows(_Q, space_id=_SPACE, warehouse=db)) == 1
    monkeypatch.setenv("DMS_EVAL_QUESTION_HASHES_FILE", str(tmp_path / "missing.txt"))
    assert pick_rows(_Q, space_id=_SPACE, warehouse=db) == []
    assert "clarify" in _ask(db, _SPACE)


def test_a_pick_is_never_replayed_and_is_an_example_only_under_the_flag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.verified_queries import lookup_verified_query, retrieve_verified_examples

    _memory(monkeypatch, True)
    db = _db(tmp_path)
    _pick_count(db, monkeypatch, tmp_path)
    assert lookup_verified_query(_Q, space_id=_SPACE, warehouse=db, grantable={"lots"}) is None
    shown = retrieve_verified_examples(
        _Q, space_id=_SPACE, warehouse=db, grantable={"lots"}, dialect="duckdb", force=True
    )
    assert [row["sql"] for row in shown] == [_COUNT]
    _memory(monkeypatch, False)
    hidden = retrieve_verified_examples(
        _Q, space_id=_SPACE, warehouse=db, grantable={"lots"}, dialect="duckdb", force=True
    )
    assert hidden == []


def test_a_remembered_reading_with_no_values_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Rule 12: the remembered SQL must still return values this turn."""
    from dms_executor.pick_memory import remembered_reading

    _memory(monkeypatch, True)
    db = _db(tmp_path)
    _pick_count(db, monkeypatch, tmp_path)
    empty = [{"text": "Count the lots", "sql": _COUNT, "rows": [{"lots": None}]}]
    assert remembered_reading(_Q, empty, space_id=_SPACE, warehouse=db) is None
    full = [{"text": "Count the lots", "sql": _COUNT, "rows": [{"lots": 4}]}]
    assert remembered_reading(_Q, full, space_id=_SPACE, warehouse=db) == full[0]


def test_skeleton_ranking_masks_the_stored_names(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.pick_memory import masked_stored_text
    from dms_executor.verified_queries import _rank_examples

    assert (
        masked_stored_text(
            "Count customers per city", "SELECT city, count(*) FROM customers GROUP BY city"
        )
        == "Count <name> per <name>"
    )
    assert masked_stored_text("orders in north", "SELECT * FROM orders WHERE region = 'north'") == (
        "<name> in <value>"
    )
    shape = {
        "question": "Count customers per city",
        "sql": "SELECT city, count(*) FROM customers GROUP BY city",
    }
    names = {"question": "orders by region", "sql": "SELECT * FROM orders WHERE region = 'n'"}
    asked = "How many orders per region"
    off = _rank_examples(asked, [shape, names], None)
    assert off[0] is names, "flag off: the shared entity names win"
    monkeypatch.setenv("DMS_VQ_SKELETON", "1")
    on = _rank_examples(asked, [shape, names], None)
    assert on[0] is shape, "flag on: the shared shape wins"


def test_no_new_word_rule_site() -> None:
    import importlib
    import sys

    root = Path(__file__).resolve().parents[1]
    path = str(root / "scripts" / "verify")
    if path not in sys.path:
        sys.path.insert(0, path)
    inv = importlib.import_module("rule_inventory")
    sites = inv.scan_file(
        root / "packages" / "executor" / "dms_executor" / "pick_memory.py",
        rel="packages/executor/dms_executor/pick_memory.py",
    )
    assert sites == [], [site.display() for site in sites]
