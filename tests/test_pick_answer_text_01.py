"""PICK-ANSWER-TEXT-01 (F-TBD-125, routed to FIG-FIDELITY-01 dms#508): a served pick,
Yes or held run states its figure.

At fdb7ca8b these doors answered "The reading you picked ran.", "The confirmed reading
ran." and "The confirmed query ran.": the figure was in ``values`` and ``rows`` only, so
E4/E14 had nothing to check, the UI made no figure button and exports read an empty
sentence (VM Q02, capacity 24559). Each door now writes the reading's label and then the
one row writer's ``found_rows_text`` (``row_listing.served_reading_text``).

Through the routes (rules 10 and 10a): ``POST /v1/chat/ask`` then
``POST /v1/chat/clarify/pick`` or ``POST /v1/chat/ask/confirm``. Free fakes only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import cell_text
from fastapi.testclient import TestClient
from test_impossible_filter_zero_01 import OPS, VAGUE_Q, _ask
from test_literal_normalise_01 import _OTHER, _flags, _pick

_OLD = ("The reading you picked ran.", "The confirmed reading ran.", "The confirmed query ran.")
_CAPACITY = "SELECT capacity_kg FROM locations WHERE name = 'Johor South Hub'"
_TWENTY = "SELECT shipment_id FROM shipments ORDER BY shipment_id LIMIT 20"


def _hub(_client: TestClient, db: Path) -> None:
    """VM Q02's row: Johor South Hub holds 24559 kg."""
    con = duckdb.connect(str(db))
    try:
        con.execute(
            "UPDATE locations SET name = 'Johor South Hub', capacity_kg = 24559 "
            "WHERE location_id = 'WH-C'"
        )
    finally:
        con.close()


def _states_figure(env: dict[str, Any], figure: Any, column: str) -> str:
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert env["rows"] == [{column: figure}], env["rows"]
    assert env["values"] and env["values"][0]["value"] == figure, env["values"]
    text = str(env["text"])
    assert text not in _OLD, text
    assert f"{column}={cell_text(figure)}" in text, text
    assert "Found 1 row(s)." in text, text
    return text


def test_t1_a_picked_reading_states_its_figure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    picked = _pick(monkeypatch, tmp_path, _CAPACITY, prepare=_hub)
    text = _states_figure(picked.env, 24559, "capacity_kg")
    assert text.startswith("Reading 1."), text  # the reading's label, then the listing
    assert picked.env["sql_used"] == _CAPACITY


def test_t2_a_yes_on_the_reading_states_its_figure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The open reconfirm card (no pick buttons): Yes runs the first reading."""
    from dms_executor.envelope import assert_envelope_valid

    _flags(monkeypatch)
    monkeypatch.delenv("DMS_ASKBACK_PICK", raising=False)
    out: dict[str, Any] = {}

    def _card_then_yes(client: TestClient, db: Path) -> None:
        _hub(client, db)
        card = client.post(
            "/v1/chat/ask", json={"question": VAGUE_Q, "session_id": "ses_pt", "space_id": OPS}
        ).json()
        token = (card.get("reconfirm") or {}).get("token")
        assert token, card
        resp = client.post("/v1/chat/ask/confirm", json={"token": token, "yes": True})
        assert resp.status_code == 200, resp.text
        out["env"] = resp.json()
        assert_envelope_valid(out["env"])

    _ask(
        monkeypatch,
        tmp_path,
        asked=VAGUE_Q,
        planted=[_CAPACITY, _OTHER],
        door="readings",
        before=_card_then_yes,
    )
    _states_figure(out["env"], 24559, "capacity_kg")


def test_t2_a_held_yes_states_its_figure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.reconfirm import _save_pending

    monkeypatch.setenv("DMS_RECONFIRM_RUN_HELD", "1")
    out: dict[str, Any] = {}

    def _yes(client: TestClient, db: Path) -> None:
        _hub(client, db)
        token = _save_pending(
            {
                "question": "What is the capacity of Johor South Hub?",
                "sql": _CAPACITY,
                "grantable": ["locations"],
                "reason_code": "undeclared_join",
                "definition": "capacity of one location",
                "space_id": OPS,
                "session_id": "ses_pt",
            }
        )
        resp = client.post("/v1/chat/ask/confirm", json={"token": token, "yes": True})
        assert resp.status_code == 200, resp.text
        out["env"] = resp.json()
        assert_envelope_valid(out["env"])

    _ask(monkeypatch, tmp_path, asked=VAGUE_Q, planted=[_OTHER], before=_yes)
    text = _states_figure(out["env"], 24559, "capacity_kg")
    assert text.startswith("What is the capacity of Johor South Hub?"), text


def test_t3_a_twenty_row_pick_says_how_many_it_shows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    picked = _pick(monkeypatch, tmp_path, _TWENTY)
    env = picked.env
    assert env["abstained"] is False and env["badge"] == "L2_VALIDATED", env.get("text")
    assert len(env["rows"]) == 20
    text = str(env["text"])
    assert "Found 20 row(s). Showing 12 of 20." in text, text
    for row in env["rows"][:12]:
        assert f"shipment_id={row['shipment_id']}" in text, text
    for row in env["rows"][12:]:
        assert f"shipment_id={row['shipment_id']}" not in text, text


_ABOVE_Q = "Which locations hold above 10,000 kg?"
_ABOVE = "SELECT name FROM locations WHERE capacity_kg > 10000 ORDER BY name"


def test_t4_a_label_with_a_figure_does_not_withhold_the_listing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The asker's "10,000" is not a cell of this result. In the text, E4 would withhold
    the answer and clear its rows, so the label is left out and the listing stays."""
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.reconfirm import _save_pending
    from dms_executor.row_listing import found_rows_text

    monkeypatch.setenv("DMS_RECONFIRM_RUN_HELD", "1")
    out: dict[str, Any] = {}

    def _yes(client: TestClient, db: Path) -> None:
        _hub(client, db)
        con = duckdb.connect(str(db), read_only=True)
        try:
            out["want"] = [{"name": r[0]} for r in con.execute(_ABOVE).fetchall()]
        finally:
            con.close()
        token = _save_pending(
            {
                "question": _ABOVE_Q,
                "sql": _ABOVE,
                "grantable": ["locations"],
                "reason_code": "undeclared_join",
                "definition": "locations by capacity",
                "space_id": OPS,
                "session_id": "ses_pt",
            }
        )
        resp = client.post("/v1/chat/ask/confirm", json={"token": token, "yes": True})
        assert resp.status_code == 200, resp.text
        out["env"] = resp.json()
        assert_envelope_valid(out["env"])

    _ask(monkeypatch, tmp_path, asked=VAGUE_Q, planted=[_OTHER], before=_yes)
    env = out["env"]
    assert out["want"], "the fixture has a location above 10,000 kg"
    assert env["abstained"] is False and env["badge"] == "L2_VALIDATED", env.get("text")
    assert env["rows"] == out["want"], env["rows"]
    text = str(env["text"])
    assert text.startswith("Found "), text
    assert found_rows_text(env["rows"]) in text, text
    assert "10,000" not in text, text
