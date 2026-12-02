"""VALUE-VARIANT-SPLIT-01 (F-TBD-116, dms#893, P0 class): a filter that selects some
spellings of a stored value but not the others is not served as the figure.

``carrier = 'DHL MY'`` on a lake that also stores ``'DHL MY '`` and ``'dhl my'`` counts
only some of that carrier's shipments: an undercount under L2_VALIDATED (redteam D-027,
D-031). Clause 1 passed it because the literal exists. It is now refused as
``value_split``: the text names the column, the spelling selected and the ones left out,
and lists the stored values. The writer gets that sentence for one repair. No flag.

Rig: the F-TBD-110 route rig (``test_impossible_filter_zero_01._ask``), with the lake
dirtied before the ask. Every case posts ``POST /v1/chat/ask`` and asserts the envelope
(CLAUDE.md rules 10 and 10a): ``assert_envelope_valid``, badge, rendered text, rows,
values and ``sql_used``. No live model: the model SQL is planted. The two pick cards
("all spellings", "only this spelling") are the follow-up PR; this PR is the guard.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from fastapi.testclient import TestClient
from test_impossible_filter_zero_01 import DOORS, R09_Q, VAGUE_Q, _ask, _one

#: Shipments the dirty rows add: spellings of DHL MY and DELIVERED, case-bearing
#: elements (Co/CO), a grade with an edge separator (A-) and a personal column.
_EXTRA = [
    ("SH-900", "IN_TRANSIT", "dhl my", "CO", "A-", "TAN MEI LING"),
    ("SH-901", "DELAYED", "dhl my", "Ni", "B", "Ops Lead"),
    ("SH-902", "IN_TRANSIT", "DHL MY ", "CO", "A", "Ops Lead"),
    ("SH-903", "delivered", "GDEX", "Ni", "B", "Ops Lead"),
    ("SH-904", "delivered ", "City-Link", "Co", "A-", "Ops Lead"),
]


def _dirty(_client: TestClient, db: Path) -> None:
    con = duckdb.connect(str(db))
    try:
        for col in ("element", "grade", "manager_name"):
            con.execute(f"ALTER TABLE shipments ADD COLUMN IF NOT EXISTS {col} VARCHAR")
        con.execute(
            "UPDATE shipments SET "
            "element = CASE WHEN shipment_id < 'SH-010' THEN 'Co' "
            "WHEN shipment_id < 'SH-030' THEN 'Ni' END, "
            "grade = CASE WHEN shipment_id < 'SH-020' THEN 'A' ELSE 'B' END, "
            "manager_name = CASE WHEN shipment_id < 'SH-005' THEN 'Tan Mei Ling' "
            "ELSE 'Ops Lead' END"
        )
        for sid, status, carrier, element, grade, manager in _EXTRA:
            con.execute(
                "INSERT INTO shipments (shipment_id, sku, destination_location_id, quantity_kg, "
                "status, cost_myr, carrier, element, grade, manager_name) "
                "VALUES (?, 'SKU-ALPHA', 'WH-A', 100.0, ?, 5.0, ?, ?, ?, ?)",
                [sid, status, carrier, element, grade, manager],
            )
    finally:
        con.close()


def _split_ask(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str, door: str = "generate"
) -> Any:
    return _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[sql], door=door, before=_dirty)


def _not_served(env: dict[str, Any], *, figure: Any) -> str:
    assert env["abstained"] is True, (env.get("badge"), env.get("rows"), env.get("text"))
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    assert env.get("sql_used") is None
    assert not env.get("drillthrough_token")
    text = str(env.get("text") or "")
    assert "value_split" in text, text
    assert f"There are {figure}" not in text and f"n={figure}" not in text, text
    return text


def _served(env: dict[str, Any], truth: Any) -> None:
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert env["rows"] == [{"n": truth}]
    assert "value_split" not in str(env.get("text") or "")


_EXACT = "SELECT COUNT(*) AS n FROM shipments WHERE carrier = 'DHL MY'"
_WHOLE = "SELECT COUNT(*) AS n FROM shipments WHERE UPPER(TRIM(carrier)) = 'DHL MY'"


# -- V1 (D-027 shape) on every door: V8 ---------------------------------------


@pytest.mark.parametrize("door", DOORS)
def test_v1_a_filter_on_one_spelling_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    asked = _split_ask(monkeypatch, tmp_path, _EXACT, door=door)
    short, truth = _one(asked.db, _EXACT), _one(asked.db, _WHOLE)
    assert short < truth  # the undercount main served
    text = _not_served(asked.env, figure=short)
    assert "shipments.carrier selects only 'DHL MY'" in text, text
    assert "'DHL MY ' and 'dhl my' are not counted" in text, text
    assert "Count all spellings, or only 'DHL MY'?" in text, text
    assert "Stored values of carrier:" in text, text
    assert _EXACT not in asked.executed


def test_v2_a_sum_over_one_spelling_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = "SELECT SUM(quantity_kg) AS n FROM shipments WHERE carrier = 'DHL MY'"
    asked = _split_ask(monkeypatch, tmp_path, sql)
    short = _one(asked.db, sql)
    whole = _one(asked.db, sql.replace("carrier = 'DHL MY'", "UPPER(TRIM(carrier)) = 'DHL MY'"))
    assert short < whole
    text = _not_served(asked.env, figure=short)
    assert str(short) not in text and str(whole) not in text, text


def test_v3_an_exclusion_of_one_spelling_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = "SELECT COUNT(*) AS n FROM shipments WHERE status <> 'DELIVERED'"
    asked = _split_ask(monkeypatch, tmp_path, sql)
    inflated = _one(asked.db, sql)
    whole = sql.replace("status <> 'DELIVERED'", "UPPER(TRIM(status)) <> 'DELIVERED'")
    truth = _one(asked.db, whole)
    assert inflated > truth  # the delivered spellings were counted
    text = _not_served(asked.env, figure=inflated)
    assert "shipments.status removes only 'DELIVERED'" in text, text
    assert "'delivered' and 'delivered ' are still counted" in text, text
    assert str(inflated) not in text, text


@pytest.mark.parametrize(
    ("sql", "whole"),
    [
        (
            "SELECT COUNT(*) AS n FROM shipments WHERE carrier IN ('DHL MY', 'GDEX')",
            "SELECT COUNT(*) AS n FROM shipments WHERE UPPER(TRIM(carrier)) IN ('DHL MY', 'GDEX')",
        ),
        (
            "SELECT SUM(CASE WHEN carrier = 'DHL MY' THEN 1 ELSE 0 END) AS n FROM shipments",
            "SELECT SUM(CASE WHEN UPPER(TRIM(carrier)) = 'DHL MY' THEN 1 ELSE 0 END) AS n "
            "FROM shipments",
        ),
    ],
    ids=["partial_in", "case_when"],
)
def test_one_spelling_inside_a_list_or_a_case_when_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str, whole: str
) -> None:
    """Every value is stored; the list or CASE condition still selects one spelling."""
    asked = _split_ask(monkeypatch, tmp_path, sql)
    short, truth = _one(asked.db, sql), _one(asked.db, whole)
    assert short < truth
    text = _not_served(asked.env, figure=short)
    assert "shipments.carrier selects only 'DHL MY'" in text, text
    assert "'DHL MY ' and 'dhl my' are not counted" in text, text
    assert str(short) not in text and str(truth) not in text, text
    assert sql not in asked.executed


# -- V4, V5, V7: controls that serve ----------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        _WHOLE,
        "SELECT COUNT(*) AS n FROM shipments WHERE carrier IN ('DHL MY', 'DHL MY ', 'dhl my')",
        "SELECT COUNT(*) AS n FROM shipments WHERE carrier = 'GDEX'",
        "SELECT COUNT(*) AS n FROM shipments WHERE element = 'Ni'",
        "SELECT COUNT(*) AS n FROM shipments WHERE grade = 'A'",
    ],
    ids=["v4_upper_trim", "v4_every_spelling", "v5_clean_key", "v6_ni", "v7_edge_separator"],
)
def test_controls_serve(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str) -> None:
    asked = _split_ask(monkeypatch, tmp_path, sql)
    truth = _one(asked.db, sql)
    assert truth > 0
    _served(asked.env, truth)
    assert asked.executed == [sql]


# -- V6: case carries meaning (Co, CO) -----------------------------------------------


def test_v6_a_case_bearing_value_asks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Cobalt and carbon monoxide: never widened, never served as either. Asked.

    The mask flags the Title-Case 'Co' as a possible name, so no spelling is echoed and
    no value is listed (PRD amendment 2026-12-03c, one display rule for the family)."""
    sql = "SELECT COUNT(*) AS n FROM shipments WHERE element = 'Co'"
    asked = _split_ask(monkeypatch, tmp_path, sql)
    text = _not_served(asked.env, figure=_one(asked.db, sql))
    assert "shipments.element selects only some of the 2 spellings" in text, text
    assert "'Co'" not in text and "Stored values of element" not in text, text


# -- V8: two readings that agree on the undercount ------------------------------------


def test_v8_readings_that_agree_on_one_spelling_are_not_offered_or_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("DMS_ASKBACK_SPECIFIC", "DMS_ASKBACK_DIFF"):
        monkeypatch.setenv(name, "1")
    for name in ("DMS_ASKBACK_PICK", "DMS_PICK_MEMORY", "DMS_AI_CLARIFY", "DMS_ASK_LADDER"):
        monkeypatch.delenv(name, raising=False)
    agreeing = [_EXACT, "SELECT COUNT(*) AS n FROM shipments WHERE carrier LIKE 'DHL MY'"]
    asked = _ask(
        monkeypatch, tmp_path, asked=VAGUE_Q, planted=agreeing, door="readings", before=_dirty
    )
    short = _one(asked.db, _EXACT)
    assert _one(asked.db, agreeing[1]) == short
    env = asked.env
    assert env["abstained"] is True, (env.get("badge"), env.get("rows"), env.get("text"))
    assert env["rows"] == [] and env["values"] == []
    assert env.get("sql_used") is None
    assert "The readings I considered all return this same result." not in str(env["text"])
    readings = (env.get("clarify") or {}).get("readings") or []
    assert not any("DHL MY" in str(r.get("sql") or "") for r in readings), readings


# -- V9: a personal column never echoes a spelling ------------------------------------


def test_v9_a_personal_column_names_no_value(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = "SELECT COUNT(*) AS n FROM shipments WHERE manager_name = 'Tan Mei Ling'"
    asked = _split_ask(monkeypatch, tmp_path, sql)
    text = _not_served(asked.env, figure=_one(asked.db, sql))
    assert "shipments.manager_name selects only some of the 2 spellings" in text, text
    dumped = json.dumps(asked.env, default=str).lower()
    assert "tan mei ling" not in dumped, dumped[:400]


# -- the writer's repair to every spelling serves --------------------------------------


def test_a_repair_to_every_spelling_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DMS_INSIGHTS_CALL_CAP", "3")  # repair + second reading
    asked = _ask(
        monkeypatch,
        tmp_path,
        asked=R09_Q,
        planted=[_EXACT, _WHOLE],
        door="loop",
        before=_dirty,
    )
    _served(asked.env, _one(asked.db, _WHOLE))
    assert asked.executed[-1] == _WHOLE
    assert _EXACT not in asked.executed
    assert any("are not counted" in s for s in asked.seen), asked.seen
