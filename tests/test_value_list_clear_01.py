"""VALUE-LIST-CLEAR-01 (F-TBD-124a, dms#38 item 4): a refusal that withholds every
stored value of its column offers a card that lists them.

Live VM at fdb7ca8b, Q01 "Who manages the penang distribution warehouse?": the model
wrote ``location_name = 'Penang Distribution Warehouse'``, clause 1 refused with
``value_not_found`` and "Its 20 stored values are not shown here.", because the
per-value mask (``schema_context._mask_would_flag``) reads every Title-Case place name
as a person. The right value was one exact step away and no card led to it.

Now the ask-back (``DMS_ASKBACK_CARDS``) adds one reading keyed to the structured
``value_not_found`` code and its withheld count: "Show the stored values of
locations.location_name", a ``SELECT DISTINCT`` run through the normal pick door. The
values reach the asker as answer rows; the writer model never sees them. A column the
classifier marks personal by name or values gets no such reading.

Through the routes (rules 10 and 10a): ``POST /v1/chat/ask`` on the generate door with
the model SQL planted, then ``POST /v1/chat/clarify/pick``. Free fakes only; the
readings model writes no reading, so every card here is the value-list one.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.row_listing import found_rows_text
from fastapi.testclient import TestClient
from test_impossible_filter_zero_01 import _ask

PLACES = (
    "Alor Setar Depot",
    "Bangi Cold Store",
    "Butterworth Rail Hub",
    "Ipoh North Depot",
    "Johor South Hub",
    "Kemaman Supply Base",
    "Klang Harbour Store",
    "Kota Kinabalu Hub",
    "Kuantan East Hub",
    "Kuching Port Store",
    "Melaka Coastal Depot",
    "Miri Field Depot",
    "Nilai Inland Port",
    "Penang Distribution",
    "Rawang North Depot",
    "Senai Air Cargo",
    "Seremban Cross Dock",
    "Shah Alam Central",
    "Sibu River Hub",
    "Tawau Bay Store",
)
CUSTOMERS = ("Tan Ah Kow", "Siti Aminah", "Rajesh Kumar", "Wong Mei Ling")
PLACE_Q = "What is the capacity of the penang distribution warehouse?"
PLACE_SQL = (
    "SELECT capacity_kg FROM locations WHERE location_name = 'Penang Distribution Warehouse'"
)
LISTING = (
    'SELECT DISTINCT "location_name" FROM "locations" WHERE "location_name" IS NOT NULL '
    "ORDER BY 1 LIMIT 40"
)
LABEL = "Show the stored values of locations.location_name"
CUSTOMER_Q = "How many shipments went to Tan Ah Kao?"
CUSTOMER_SQL = "SELECT COUNT(*) AS n FROM shipments WHERE customer_name = 'Tan Ah Kao'"


@pytest.fixture(autouse=True)
def _cards(monkeypatch: pytest.MonkeyPatch) -> Any:
    from dms_executor.clarify import _PENDING

    monkeypatch.setenv("DMS_ASKBACK_CARDS", "1")
    monkeypatch.setenv("DMS_ASKBACK_PICK", "1")
    for name in ("DMS_ASKBACK_CHOICES", "DMS_REPLY_HYGIENE", "DMS_PICK_MEMORY"):
        monkeypatch.delenv(name, raising=False)
    prompts: list[str] = []

    def _no_readings(body: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        prompts.append(json.dumps(body))
        return {"choices": [{"message": {"content": json.dumps({"readings": []})}}]}

    monkeypatch.setattr("dms_executor.qualifier_ai.default_transport", _no_readings)
    _PENDING.clear()
    yield prompts
    _PENDING.clear()


def _lake(_client: TestClient, db: Path) -> None:
    """``locations`` with 20 Title-Case place names; ``shipments`` with customer names."""
    con = duckdb.connect(str(db))
    try:
        con.execute("ALTER TABLE locations ADD COLUMN IF NOT EXISTS location_name VARCHAR")
        ids = [r[0] for r in con.execute("SELECT location_id FROM locations ORDER BY 1").fetchall()]
        for n in range(len(ids), len(PLACES)):
            con.execute(
                "INSERT INTO locations (location_id, name, capacity_kg) VALUES (?, ?, ?)",
                [f"WH-{n:02d}", f"Site {n}", 1000.0 + n],
            )
        ids = [r[0] for r in con.execute("SELECT location_id FROM locations ORDER BY 1").fetchall()]
        for loc, place in zip(ids, PLACES, strict=False):
            con.execute(
                "UPDATE locations SET location_name = ? WHERE location_id = ?", [place, loc]
            )
        con.execute("ALTER TABLE shipments ADD COLUMN IF NOT EXISTS customer_name VARCHAR")
        sids = [
            r[0] for r in con.execute("SELECT shipment_id FROM shipments ORDER BY 1").fetchall()
        ]
        for i, sid in enumerate(sids):
            con.execute(
                "UPDATE shipments SET customer_name = ? WHERE shipment_id = ?",
                [CUSTOMERS[i % len(CUSTOMERS)], sid],
            )
    finally:
        con.close()


def _readings(env: dict[str, Any]) -> list[dict[str, Any]]:
    clarify = env.get("clarify")
    return list(clarify.get("readings") or []) if isinstance(clarify, dict) else []


def _refused_without_values(env: dict[str, Any], stored: tuple[str, ...]) -> str:
    """Abstained, no figure, and no stored value in the text or the assumptions."""
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("text")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    blob = " ".join([str(env.get("text") or ""), *map(str, env.get("assumptions") or [])])
    for value in stored:
        assert value not in blob, (value, blob)
    return blob


def test_v2_a_withheld_listing_offers_the_value_list_reading(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _cards: list[str]
) -> None:
    asked = _ask(monkeypatch, tmp_path, asked=PLACE_Q, planted=[PLACE_SQL], before=_lake)
    env = asked.env
    blob = _refused_without_values(env, PLACES)
    assert "value_not_found" in blob, blob
    readings = _readings(env)
    labels = [str(r.get("text") or r.get("label")) for r in readings]
    assert LABEL in labels, labels
    card = readings[labels.index(LABEL)]
    assert card["row_count"] == len(PLACES), card
    assert card["sql_preview"] == LISTING
    # The writer model never saw a stored place name: only the asker's card holds them.
    for value in PLACES:
        assert all(value not in prompt for prompt in _cards), value


def test_v3_picking_the_value_list_reading_serves_the_stored_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    out: dict[str, Any] = {}

    def _ask_then_pick(client: TestClient, db: Path) -> None:
        _lake(client, db)
        env = client.post(
            "/v1/chat/ask", json={"question": PLACE_Q, "session_id": "ses_vl", "space_id": OPS}
        ).json()
        readings = _readings(env)
        labels = [str(r.get("text") or r.get("label")) for r in readings]
        assert LABEL in labels, (labels, env.get("text"))
        resp = client.post(
            "/v1/chat/clarify/pick",
            json={
                "clarify_id": env["clarify"]["clarify_id"],
                "reading_id": readings[labels.index(LABEL)]["id"],
            },
        )
        assert resp.status_code == 200, resp.text
        out["env"] = resp.json()
        assert_envelope_valid(out["env"])

    _ask(monkeypatch, tmp_path, asked=PLACE_Q, planted=[PLACE_SQL], before=_ask_then_pick)
    env = out["env"]
    assert env["abstained"] is False and env["badge"] == "L2_VALIDATED", env.get("text")
    assert env["sql_used"] == LISTING
    assert env["rows"] == [{"location_name": p} for p in PLACES], env["rows"]
    text = str(env["text"])
    assert text.startswith(LABEL), text
    assert found_rows_text(env["rows"]) in text, text
    assert "location_name=Penang Distribution" in text, text


def test_v6_a_personal_column_gets_no_values_and_no_value_list_reading(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _cards: list[str]
) -> None:
    asked = _ask(monkeypatch, tmp_path, asked=CUSTOMER_Q, planted=[CUSTOMER_SQL], before=_lake)
    env = asked.env
    blob = _refused_without_values(env, CUSTOMERS)
    assert "value_not_found" in blob and "shipments.customer_name" in blob, blob
    labels = [str(r.get("text") or r.get("label")) for r in _readings(env)]
    assert not any(label.startswith("Show the stored values") for label in labels), labels
    assert all(c not in json.dumps(env) for c in CUSTOMERS), "no customer name anywhere"


OPS = "dddddddd-dddd-dddd-dddd-dddddddddddd"
