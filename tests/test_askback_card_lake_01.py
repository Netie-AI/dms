"""ASKBACK-CARD-LAKE-01 (F-TBD-106, P0, dms#654): a clicked card serves the ask's file.

Live VM at 4637a174: "which product category do we hold the most kg of?" was
refused, card 1 was clicked, and the pick served PACKAGING 4,300 kg from the
7-row DMS fixture under L2_VALIDATED. The truth on the serving file is
ELECTRONICS 164,273. ``offer_reconfirm`` passed ``self._warehouse or
warehouse_path()`` to the cards and choices, and the live Executor has no
warehouse, so the schema prompt, the probes, the stored clarify entry and the
pick all read the fixture while the ask itself read ``ask_lake_default()``.

Two DuckDB files that disagree on one value and one column name. Asserted on
the envelopes from POST /v1/chat/ask and POST /v1/chat/clarify/pick with
``assert_envelope_valid``, on the rendered text and the rows (rules 10/10a).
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

Q = "which product category do we hold the most kg of?"
TOP = "SELECT category, SUM(kg) AS kg FROM stock GROUP BY category ORDER BY kg DESC LIMIT 1"
#: ``name`` exists only in the fixture. The serving file calls it ``location_name``.
FIXTURE_ONLY = "SELECT name, COUNT(*) AS n FROM locations GROUP BY name ORDER BY n DESC"
SERVING_ROWS = [{"category": "ELECTRONICS", "kg": 164273.0}]
FIXTURE_ROWS = [{"category": "PACKAGING", "kg": 4300.0}]
NEITHER = "Neither of these: I'll rephrase"


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from dms_executor.clarify import _PENDING
    from dms_executor.reconfirm import _reset_reconfirm

    monkeypatch.setenv("DMS_ASKBACK_PICK", "1")
    for name in ("DMS_ASKBACK_CARDS", "DMS_ASKBACK_CHOICES", "DMS_REPLY_HYGIENE"):
        monkeypatch.delenv(name, raising=False)
    _reset_reconfirm()
    _PENDING.clear()
    yield
    _reset_reconfirm()
    _PENDING.clear()


def two_files(tmp_path: Path) -> tuple[Path, Path]:
    """The DMS fixture and a serving copy that differ in one value and one column name."""
    fixture = tmp_path / "fixture.duckdb"
    serving = tmp_path / "serving.duckdb"
    for path, rows, column in (
        (fixture, "('PACKAGING', 4300.0), ('ELECTRONICS', 900.0)", "name"),
        (serving, "('ELECTRONICS', 164273.0), ('PACKAGING', 5200.0)", "location_name"),
    ):
        con = duckdb.connect(str(path))
        con.execute("CREATE TABLE stock (category VARCHAR, kg DOUBLE)")
        con.execute(f"INSERT INTO stock VALUES {rows}")
        con.execute(f"CREATE TABLE locations ({column} VARCHAR)")
        con.execute("INSERT INTO locations VALUES ('North'), ('South')")
        con.close()
    return fixture, serving


def rerun(path: Path, sql: str) -> list[dict[str, Any]]:
    con = duckdb.connect(str(path), read_only=True)
    try:
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
    finally:
        con.close()


class Model:
    """OpenVault ``reason`` chat, stubbed. Cards read ``readings``; choices read a tool call."""

    def __init__(self, readings: list[dict[str, str]]) -> None:
        self.readings = readings
        self.prompts: list[str] = []

    def compute_insights(self, question: str, **kwargs: Any) -> dict[str, Any] | None:
        return None

    def complete(self, prompt: str) -> str:
        return ""

    def transport(self, body: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        self.prompts.append(str(body["messages"][-1]["content"]))
        if body.get("tools"):
            args = json.dumps({"choices": [{**r, "kind": "reading"} for r in self.readings]})
            call = {"function": {"name": "offer_choices", "arguments": args}}
            return {"choices": [{"message": {"tool_calls": [call]}}]}
        return {"choices": [{"message": {"content": json.dumps({"readings": self.readings})}}]}


def refused(reason: str) -> dict[str, Any]:
    from dms_executor.abstain import build_abstain

    return build_abstain(
        reason=reason,
        question=Q,
        stage="generative",
        answer_id="ans_card_lake_test",
        text="I cannot certify that, so I am not stating a figure.",
        rows=[],
        sql_used=None,
        values=[],
        assumptions=[f"reconfirm: {reason}"],
        as_of="2026-12-02T00:00:00Z",
        space_id=None,
        session_id=None,
        ask_mode="live",
        route="abstain",
    )


def live_client(
    monkeypatch: pytest.MonkeyPatch,
    fixture: Path,
    serving: Path,
    model: Model,
    *,
    engine_lake: bool = True,
    reason: str = "unspecified",
) -> Any:
    """The live wiring: an Executor with no warehouse, the fixture and the engine file both set."""
    from dms_api import deps
    from dms_api.app import create_app
    from dms_api.routes import chat
    from dms_api.settings import get_settings
    from dms_executor import Executor
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_ASK_ENGINE_LAKE", "1" if engine_lake else "0")
    monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(serving))
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(fixture))
    monkeypatch.setattr(
        "dms_api.routes.chat.compliance_gate",
        lambda **_kwargs: SimpleNamespace(allowed=True, reason="allowed"),
    )
    monkeypatch.setattr(chat, "_answer_ask", lambda *_a, **_k: refused(reason))
    monkeypatch.setattr("dms_executor.qualifier_ai.default_transport", model.transport)
    monkeypatch.setattr("dms_executor.generative_ask.validated_sql_reason", lambda *_a, **_k: None)
    monkeypatch.setattr("dms_executor.maybe_save_checked_sql", lambda **_k: None)
    get_settings.cache_clear()
    executor = Executor(cortex=None, dialect="duckdb")
    assert executor._warehouse is None, "the live Executor carries no warehouse"
    executor.grantable_tables = lambda space_id=None: ["stock", "locations"]  # type: ignore[method-assign]
    executor._cortex = model

    def _no_reask(question: str, **_kwargs: Any) -> dict[str, Any]:
        raise AssertionError("a reading pick runs its stored SQL, not a new ask")

    executor.live_ask = _no_reask  # type: ignore[method-assign]
    app = create_app()
    app.dependency_overrides[deps.get_ask_service] = lambda: executor
    app.dependency_overrides[deps.get_cortex_client] = lambda: model
    return TestClient(app)


def ask(client: Any) -> dict[str, Any]:
    resp = client.post("/v1/chat/ask", json={"question": Q})
    assert resp.status_code == 200, resp.text
    return resp.json()


def pick(client: Any, env: dict[str, Any], reading_id: str) -> dict[str, Any]:
    body = {"clarify_id": env["clarify"]["clarify_id"], "reading_id": reading_id}
    resp = client.post("/v1/chat/clarify/pick", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _no_fixture_figure(env: dict[str, Any]) -> None:
    blob = json.dumps(env)
    assert "4300" not in blob and "4,300" not in blob, blob
    assert "PACKAGING" not in blob, blob


READINGS = [
    {"text": "The category with the most kg in stock", "sql": TOP},
    {"text": "Stock rows by location name", "sql": FIXTURE_ONLY},
]


def test_card_pick_serves_the_serving_file_not_the_fixture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    fixture, serving = two_files(tmp_path)
    monkeypatch.setenv("DMS_ASKBACK_CARDS", "1")
    model = Model(READINGS)
    client = live_client(monkeypatch, fixture, serving, model)
    env = ask(client)
    assert_envelope_valid(env)
    assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
    assert env["askback_cards"] == "readings"
    readings = env["clarify"]["readings"]
    # The fixture-only column does not run on the serving file, so it is not offered.
    assert [r["label"] for r in readings] == [READINGS[0]["text"], NEITHER]
    assert readings[0]["row_count"] == 1
    assert readings[0]["preview_rows"] == SERVING_ROWS
    assert "warehouse" not in json.dumps(env["clarify"]), "the path stays server side"
    assert "location_name" in model.prompts[0], "the model saw the serving file's schema"
    _no_fixture_figure(env)

    ran = pick(client, env, "r1")
    assert_envelope_valid(ran)
    assert ran["abstained"] is False and ran["badge"] == "L2_VALIDATED", ran
    assert found_rows_text(ran["rows"]) in ran["text"]  # F-TBD-125: the figure is stated
    assert ran["sql_used"] == TOP
    assert ran["rows"] == SERVING_ROWS
    assert ran["rows"] == rerun(serving, ran["sql_used"]), "it reproduces on the serving file"
    assert ran["rows"] != rerun(fixture, ran["sql_used"])
    _no_fixture_figure(ran)


def test_choice_pick_serves_the_serving_file_not_the_fixture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    fixture, serving = two_files(tmp_path)
    monkeypatch.setenv("DMS_ASKBACK_CHOICES", "1")
    model = Model(
        [
            {"text": "The category with the most kg in stock", "uses": "stock.kg", "sql": TOP},
            {
                "text": "The category with the least kg in stock",
                "uses": "stock.kg",
                "sql": TOP.replace("DESC", "ASC"),
            },
        ]
    )
    client = live_client(monkeypatch, fixture, serving, model, reason="unverified_join:fan_trap")
    env = ask(client)
    assert_envelope_valid(env)
    assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
    assert env["askback_choices"] == "model"
    assert "location_name" in model.prompts[0], "the model saw the serving file's schema"
    ran = pick(client, env, "r1")
    assert_envelope_valid(ran)
    assert ran["abstained"] is False, ran
    assert ran["sql_used"] == TOP
    assert ran["rows"] == SERVING_ROWS == rerun(serving, TOP)
    _no_fixture_figure(ran)


def test_a_card_stored_on_another_file_never_serves_a_figure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A card stored before the fix (on the fixture) is refused, not run on any file."""
    from dms_executor.clarify import _PENDING
    from dms_executor.envelope import assert_envelope_valid

    fixture, serving = two_files(tmp_path)
    monkeypatch.setenv("DMS_ASKBACK_CARDS", "1")
    client = live_client(monkeypatch, fixture, serving, Model(READINGS))
    env = ask(client)
    for entry in _PENDING.values():
        entry["warehouse"] = str(fixture)
    ran = pick(client, env, "r1")
    assert_envelope_valid(ran)
    assert ran["abstained"] is True and ran["badge"] == "ABSTAIN", ran
    assert ran["abstain_reason"] == "reading_lake_changed"
    assert ran["rows"] == [] and ran["values"] == [] and ran["sql_used"] is None
    _no_fixture_figure(ran)
