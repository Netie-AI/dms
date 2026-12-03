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
    # The one row writer lists 12 and says so; every value is in the rows the UI shows.
    assert "Found 20 row(s). Showing 12 of 20." in text, text
    for place in PLACES[:12]:
        assert f"location_name={place}" in text, (place, text)
    assert {"location_name": "Penang Distribution"} in env["rows"]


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


# -- F-TBD-124b: the listing decides by column first --------------------------------------------

MANAGERS = ("Lim Wei Ming", "Ahmad Rahman", "Siti Nurhaliza", "Rajesh Kumar", "Tan Mei Ling")
MANAGER_Q = "What is the capacity of the site Lim Wei runs?"
MANAGER_SQL = "SELECT capacity_kg FROM locations WHERE manager_name = 'Lim Wei'"
#: Hard PII kinds stored among the place names of a tagged column.
HARD = ("ops@harborline.my", "+60 12-345 6789", "900101-14-5678")


def _tag(monkeypatch: pytest.MonkeyPatch, *columns: str) -> None:
    """The ontology this ask binds tags ``locations.<column>`` non_personal, with a
    source and a field (a steward's clear)."""
    from dms_executor import Executor
    from dms_executor.ontology import demo_ontology

    def _turn(self: Any, space_id: str | None) -> Any:
        onto = demo_ontology(Path(self._engine_lake()))
        onto.non_personal = [  # type: ignore[attr-defined]
            {"table": "locations", "column": c, "source": "steward", "field": c} for c in columns
        ]
        return onto

    monkeypatch.setattr(Executor, "_demo_turn_ontology", _turn)


def _managers(client: TestClient, db: Path) -> None:
    _lake(client, db)
    con = duckdb.connect(str(db))
    try:
        con.execute("ALTER TABLE locations ADD COLUMN IF NOT EXISTS manager_name VARCHAR")
        ids = [r[0] for r in con.execute("SELECT location_id FROM locations ORDER BY 1").fetchall()]
        for i, loc in enumerate(ids):
            con.execute(
                "UPDATE locations SET manager_name = ? WHERE location_id = ?",
                [MANAGERS[i % len(MANAGERS)], loc],
            )
    finally:
        con.close()


def _hard(client: TestClient, db: Path) -> None:
    """Three place names replaced by an email, a phone and an NRIC."""
    _lake(client, db)
    con = duckdb.connect(str(db))
    try:
        for place, value in zip(PLACES[:3], HARD, strict=True):
            con.execute(
                "UPDATE locations SET location_name = ? WHERE location_name = ?", [value, place]
            )
    finally:
        con.close()


def test_v1_a_tagged_column_lists_its_stored_place_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("DMS_ASKBACK_CARDS", raising=False)
    _tag(monkeypatch, "location_name")
    env = _ask(monkeypatch, tmp_path, asked=PLACE_Q, planted=[PLACE_SQL], before=_lake).env
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("text")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    text = str(env["text"])
    assert "value_not_found" in text and "locations.location_name" in text, text
    assert "not shown here" not in text and "more not shown" not in text, text
    assert "Penang Distribution" in text, text
    for place in PLACES:
        assert place in text, (place, text)


@pytest.mark.parametrize("cards", [False, True], ids=["plain", "cards"])
def test_v4_an_untagged_name_column_shows_no_stored_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cards: bool
) -> None:
    if not cards:
        monkeypatch.delenv("DMS_ASKBACK_CARDS", raising=False)
    env = _ask(monkeypatch, tmp_path, asked=MANAGER_Q, planted=[MANAGER_SQL], before=_managers).env
    blob = _refused_without_values(env, MANAGERS)
    assert "value_not_found" in blob and "locations.manager_name" in blob, blob
    labels = " ".join(str(r.get("text") or r.get("label")) for r in _readings(env))
    for name in MANAGERS:
        assert name not in labels, (name, labels)


def test_v5_a_tagged_column_holding_hard_pii_values_lists_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The tag does not outrank the classifier (rule 1): ``classify_column`` marks a
    column personal by values when any one is an email, a phone or an NRIC, so the
    whole listing is withheld, place names included. Doubt shows nothing. The
    per-value hard-kind check on a cleared column stays as a second layer."""
    monkeypatch.delenv("DMS_ASKBACK_CARDS", raising=False)
    _tag(monkeypatch, "location_name")
    env = _ask(monkeypatch, tmp_path, asked=PLACE_Q, planted=[PLACE_SQL], before=_hard).env
    blob = _refused_without_values(env, HARD + PLACES[3:])
    assert "value_not_found" in blob and "locations.location_name" in blob, blob
    assert "Its 20 stored values are not shown here." in str(env["text"]), env["text"]


REGION_Q = "How much capacity is in the Lim Wei region?"
REGION_SQL = "SELECT SUM(capacity_kg) AS kg FROM locations WHERE region = 'Lim Wei'"


def _regions(client: TestClient, db: Path) -> None:
    """``region`` is a metric-skip name, but this lake stores person names in it."""
    _lake(client, db)
    con = duckdb.connect(str(db))
    try:
        con.execute("ALTER TABLE locations ADD COLUMN IF NOT EXISTS region VARCHAR")
        ids = [r[0] for r in con.execute("SELECT location_id FROM locations ORDER BY 1").fetchall()]
        for i, loc in enumerate(ids):
            con.execute(
                "UPDATE locations SET region = ? WHERE location_id = ?",
                [MANAGERS[i % len(MANAGERS)], loc],
            )
    finally:
        con.close()


def test_v7_a_metric_skip_name_without_a_tag_keeps_the_mask(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Second-model review at 2b1f518d: a column name says nothing about what it
    stores. ``region`` with no tag holding ``Lim Wei Ming`` keeps the mask, so no name
    reaches the text or the writer's repair hint."""
    monkeypatch.delenv("DMS_ASKBACK_CARDS", raising=False)
    env = _ask(monkeypatch, tmp_path, asked=REGION_Q, planted=[REGION_SQL], before=_regions).env
    blob = _refused_without_values(env, MANAGERS)
    assert "value_not_found" in blob and "locations.region" in blob, blob


def test_withheld_listing_reads_only_its_own_sentence() -> None:
    """A column whose name carries the withheld phrase cannot stand in for the miss."""
    from dms_executor.stated_values import withheld_listing

    real = (
        "value_not_found:The filter on locations.location_name matches no row, so any "
        "figure from it would be empty. Its 20 stored values are not shown here. Which "
        "value did you mean? No figure was returned."
    )
    assert withheld_listing(real) == ("locations", "location_name")
    shown = real.replace(
        "Its 20 stored values are not shown here.", "Stored values of location_name: A, B."
    )
    assert withheld_listing(shown) is None
    evil = (
        "value_not_found:The filter on locations.region matches no row. Its 1 stored "
        "values are not shown here. matches no row, so any figure from it would be empty. "
        "Stored values of region matches no row. Its 1 stored values are not shown here.: "
        "North. Which value did you mean? No figure was returned."
    )
    assert withheld_listing(evil) is None
    assert withheld_listing(real.replace("value_not_found", "value_split", 1)) is None
