"""VALUE-VARIANT-SPLIT-PICKS-01 (F-TBD-116 picks, dms#893): "all spellings" or "only this
spelling".

F-TBD-116 refuses a filter that selects some spellings of a stored value but not the
others (``value_split``). The refusal now carries a pick card with two buttons from the
shared registry (``pick_kinds``): "All spellings" (the whole key class, the writer's NULL
handling kept, no spelling listed in ``sql_used``) and "Only this spelling" (as written).
A pick serves L2_VALIDATED with a line that says what was counted: never L0 or L1.

Rig: the F-TBD-116 route rig (``test_value_variant_split_01``): ``POST /v1/chat/ask`` then
``POST /v1/chat/clarify/pick``, with the lake dirtied before the ask. Every case asserts
the envelope (CLAUDE.md rules 10, 10a and 12): ``assert_envelope_valid``, badge, rendered
text, rows, values and ``sql_used``. No live model: the model SQL is planted.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import pick_kinds
from dms_executor import value_split_picks as vsp
from dms_executor import value_variants as vv
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import reject_hostile_chat_sql
from fastapi.testclient import TestClient
from test_impossible_filter_zero_01 import DOORS, OPS, _ask, _one
from test_value_variant_group_01 import _BY_STATUS
from test_value_variant_split_01 import _dirty

_LABELS = [vsp.ALL_LABEL, vsp.ONLY_LABEL]
_EXACT = "SELECT COUNT(*) AS n FROM shipments WHERE carrier = 'DHL MY'"
_WHOLE = "SELECT COUNT(*) AS n FROM shipments WHERE UPPER(TRIM(carrier)) = 'DHL MY'"
_SUM = "SELECT SUM(quantity_kg) AS n FROM shipments WHERE carrier = 'DHL MY'"
_NOT_DELIVERED = "SELECT COUNT(*) AS n FROM shipments WHERE status <> 'DELIVERED'"
_FLAG = "SELECT COUNT(*) AS n FROM shipments WHERE resolved = 'N'"
_ELEMENT = "SELECT COUNT(*) AS n FROM shipments WHERE element = 'Co'"
_GROUPED = (
    "SELECT carrier, COUNT(*) AS n FROM shipments WHERE carrier = 'DHL MY' GROUP BY carrier"
)
_QUESTION = "How many shipments does DHL MY carry?"


def _lake(_client: TestClient, db: Path) -> None:
    """``_dirty`` plus a NULL status and a flag column spelled N, n, No, false, 0 and Y."""
    _dirty(_client, db)
    con = duckdb.connect(str(db))
    try:
        con.execute("ALTER TABLE shipments ADD COLUMN IF NOT EXISTS resolved VARCHAR")
        con.execute(
            "UPDATE shipments SET resolved = CASE "
            "WHEN shipment_id < 'SH-004' THEN 'N' WHEN shipment_id < 'SH-007' THEN 'n' "
            "WHEN shipment_id < 'SH-010' THEN 'No' WHEN shipment_id < 'SH-013' THEN 'false' "
            "WHEN shipment_id < 'SH-016' THEN '0' ELSE 'Y' END"
        )
        con.execute(
            "INSERT INTO shipments (shipment_id, sku, destination_location_id, quantity_kg, "
            "status, cost_myr, carrier, resolved) "
            "VALUES ('SH-905', 'SKU-ALPHA', 'WH-A', 100.0, NULL, 5.0, 'GDEX', 'Y')"
        )
    finally:
        con.close()


def _asked(client: TestClient, question: str = _QUESTION) -> dict[str, Any]:
    res = client.post(
        "/v1/chat/ask", json={"question": question, "session_id": "ses_vs", "space_id": OPS}
    )
    assert res.status_code == 200, res.text
    return res.json()


def _card(
    env: dict[str, Any], labels: list[str] = _LABELS, ask: str = "Count all spellings, or only"
) -> dict[str, Any]:
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("badge")
    assert env["rows"] == [] and env["values"] == []
    assert env.get("sql_used") is None
    assert "value_split" in str(env["text"])
    assert ask in str(env["text"])
    card = env.get("clarify")
    assert isinstance(card, dict), (env.get("abstain_reason"), env.get("assumptions"))
    assert card["blocks"] is True
    assert [r["label"] for r in card["readings"]] == labels
    for reading in card["readings"]:
        assert reading["sql_preview"] == ""  # the client never sees or sends SQL
    assert env["route"] == "needs_clarification"
    assert_envelope_valid(env)
    return card


def _pick(client: TestClient, card: dict[str, Any], label: str) -> dict[str, Any]:
    reading = next(r for r in card["readings"] if r["label"] == label)
    res = client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": card["clarify_id"], "reading_id": reading["reading_id"]},
    )
    assert res.status_code == 200, res.text
    env = res.json()
    assert_envelope_valid(env)
    return env


def _served_l2(env: dict[str, Any]) -> str:
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert env["badge"] not in ("L0_CERTIFIED", "L1_GOVERNED_METRIC")
    text = str(env["text"])
    assert "value_split" not in text
    return text


def _no_card(env: dict[str, Any]) -> str:
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("badge")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    assert not env.get("clarify"), env.get("clarify")
    text = str(env["text"])
    assert "value_split" in text, text
    assert_envelope_valid(env)
    return text


def _picked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str, label: str, **kw: Any
) -> tuple[dict[str, Any], Path, list[str]]:
    got: list[dict[str, Any]] = []

    def pick(client: TestClient, db: Path) -> None:
        _lake(client, db)
        got.append(_pick(client, _card(_asked(client), **kw), label))

    asked = _ask(monkeypatch, tmp_path, asked=_QUESTION, planted=[sql], before=pick)
    return got[0], asked.db, asked.executed


# -- P1 (D-027 shape): the refusal carries both cards, on every door -------------------


@pytest.mark.parametrize("door", DOORS)
def test_p1_a_split_filter_asks_all_or_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    asked = _ask(
        monkeypatch, tmp_path, asked=_QUESTION, planted=[_EXACT], door=door, before=_lake
    )
    _card(asked.env)
    assert "pick_card:value_split:filter" in asked.env["assumptions"]
    short = _one(asked.db, _EXACT)
    assert f"There are {short}" not in str(asked.env["text"])
    assert _EXACT not in asked.executed


# -- P2: "All spellings" ----------------------------------------------------------------


def test_p2_all_spellings_counts_the_whole_class_at_l2_with_its_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env, db, executed = _picked(monkeypatch, tmp_path, _EXACT, vsp.ALL_LABEL)
    text = _served_l2(env)
    short, truth = _one(db, _EXACT), _one(db, _WHOLE)
    assert short < truth
    assert env["rows"] == [{"n": truth}], env["rows"]
    assert (
        "Counted all 3 spellings of 'DHL MY' in shipments.carrier: "
        "'DHL MY', 'DHL MY ' and 'dhl my'." in text
    ), text
    sql = str(env["sql_used"])
    assert sql and sql != _EXACT
    assert "'DHL MY '" not in sql and "'dhlmy'" in sql  # the key, never a listed spelling
    reject_hostile_chat_sql(sql)  # the statement a pick runs and keeps
    assert "pick:value_split:filter_all" in env["assumptions"]
    assert _EXACT not in executed  # the statement as written never ran


def test_p3_all_spellings_of_a_sum(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env, db, _ = _picked(monkeypatch, tmp_path, _SUM, vsp.ALL_LABEL)
    text = _served_l2(env)
    assert "Counted all 3 spellings of 'DHL MY' in shipments.carrier: " in text, text
    whole = _SUM.replace("carrier = 'DHL MY'", "UPPER(TRIM(carrier)) = 'DHL MY'")
    assert env["rows"] == [{"n": _one(db, whole)}], env["rows"]
    assert env["rows"] != [{"n": _one(db, _SUM)}]


def test_p4_an_exclusion_excludes_the_whole_class_and_keeps_null_handling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env, db, _ = _picked(monkeypatch, tmp_path, _NOT_DELIVERED, vsp.ALL_LABEL)
    text = _served_l2(env)
    inflated = _one(db, _NOT_DELIVERED)
    truth = _one(db, _NOT_DELIVERED.replace("status <>", "UPPER(TRIM(status)) <>"))
    assert truth < inflated
    assert env["rows"] == [{"n": truth}], env["rows"]
    assert "Excluded all 3 spellings of 'DELIVERED' in shipments.status" in text, text
    # The NULL status the writer's <> drops is dropped still (D-028 is another class).
    assert env["rows"][0]["n"] == _one(
        db, "SELECT COUNT(*) AS n FROM shipments WHERE status IS NOT NULL "
        "AND UPPER(TRIM(status)) <> 'DELIVERED'"
    )


def test_p5_a_case_bearing_value_is_widened_only_by_the_pick(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Co and CO (cobalt, carbon monoxide) are asked, never widened unasked. The mask
    withholds the spelling: the line counts it, never names it."""
    both, db, _ = _picked(monkeypatch, tmp_path, _ELEMENT, vsp.ALL_LABEL)
    text = _served_l2(both)
    lowered = _ELEMENT.replace("element = 'Co'", "LOWER(element) = 'co'")
    assert both["rows"] == [{"n": _one(db, lowered)}]
    assert "'Co'" not in text, text  # the withheld spelling is counted, never named
    line = "Counted all 2 spellings of one value in shipments.element: 'CO' (1 more not shown)"
    assert line in text, text
    assert "'CO'" not in str(both["sql_used"]), both["sql_used"]  # only the written literal


# -- P6: "Only this spelling" ------------------------------------------------------------


def test_p6_only_this_spelling_serves_as_written_and_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env, db, _executed = _picked(monkeypatch, tmp_path, _EXACT, vsp.ONLY_LABEL)
    text = _served_l2(env)
    assert env["rows"] == [{"n": _one(db, _EXACT)}], env["rows"]
    assert (
        "Counted only the exact spelling 'DHL MY' in shipments.carrier; "
        "2 other spellings were not counted." in text
    ), text
    assert env["sql_used"] == _EXACT
    assert "pick:value_split:filter_only" in env["assumptions"]


def test_p7_only_the_cobalt_spelling(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env, db, _ = _picked(monkeypatch, tmp_path, _ELEMENT, vsp.ONLY_LABEL)
    text = _served_l2(env)
    assert env["rows"] == [{"n": _one(db, _ELEMENT)}], env["rows"]
    assert "the spelling as written in shipments.element; 1 other spelling was not counted" in text


# -- P8: a flag column offers no "all spellings" card (F-TBD-120 later) -----------------


def test_p8_a_flag_column_offers_only_the_exact_spelling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    got: list[dict[str, Any]] = []

    def pick(client: TestClient, db: Path) -> None:
        _lake(client, db)
        shown = _asked(client)
        # F-TBD-120 (#927): a flag column asks by meaning, and its class is every
        # stored value the engine casts to false, not one fold key.
        card = _card(shown, labels=[vsp.ONLY_LABEL], ask="Count every value that means false")
        assert "pick_card:value_split:filter_flag" in shown["assumptions"]
        got.append(shown)
        got.append(_pick(client, card, vsp.ONLY_LABEL))

    asked = _ask(monkeypatch, tmp_path, asked=_QUESTION, planted=[_FLAG], before=pick)
    _shown, env = got
    text = _served_l2(env)
    assert env["rows"] == [{"n": _one(asked.db, _FLAG)}], env["rows"]
    assert env["sql_used"] == _FLAG
    assert (
        "Counted only the exact spelling 'N' in shipments.resolved; "
        "4 other spellings were not counted." in text
    ), text


# -- P9: a personal column gets no card and names no value -------------------------------


def test_p9_a_personal_column_gets_no_card(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An e-mail column is personal: no value is shown and no card is offered."""

    def emails(client: TestClient, db: Path) -> None:
        _lake(client, db)
        con = duckdb.connect(str(db))
        try:
            con.execute("ALTER TABLE shipments ADD COLUMN IF NOT EXISTS contact_email VARCHAR")
            con.execute(
                "UPDATE shipments SET contact_email = CASE WHEN shipment_id < 'SH-004' "
                "THEN 'ops@acme.example' WHEN shipment_id < 'SH-008' THEN 'OPS@acme.example' END"
            )
        finally:
            con.close()

    sql = "SELECT COUNT(*) AS n FROM shipments WHERE contact_email = 'ops@acme.example'"
    asked = _ask(monkeypatch, tmp_path, asked=_QUESTION, planted=[sql], before=emails)
    _no_card(asked.env)
    assert "acme.example" not in json.dumps(asked.env, default=str).lower()


def test_p9b_a_name_flagged_by_value_counts_without_naming(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The column passes the personal-column check, the mask withholds its values: the
    card stays (PRD note 2026-12-03c), and no name is in the text, the line or the SQL."""
    sql = "SELECT COUNT(*) AS n FROM shipments WHERE manager_name = 'Tan Mei Ling'"
    env, db, _ = _picked(monkeypatch, tmp_path, sql, vsp.ALL_LABEL)
    _served_l2(env)
    lowered = "SELECT COUNT(*) AS n FROM shipments WHERE LOWER(manager_name) = 'tan mei ling'"
    assert env["rows"] == [{"n": _one(db, lowered)}]
    assert "Tan Mei Ling" not in str(env["text"]), env["text"]  # the mask withheld it
    assert "TAN MEI LING" not in str(env["sql_used"]), env["sql_used"]  # the other spelling


def test_p10_two_split_columns_get_no_card(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = (
        "SELECT COUNT(*) AS n FROM shipments "
        "WHERE carrier = 'DHL MY' AND status = 'DELIVERED'"
    )
    asked = _ask(monkeypatch, tmp_path, asked=_QUESTION, planted=[sql], before=_lake)
    _no_card(asked.env)


# -- P11: the card decides what runs, and only for the refusal it showed ----------------


def test_p11_a_spelling_added_after_the_card_is_not_counted_unseen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    got: list[dict[str, Any]] = []

    def pick(client: TestClient, db: Path) -> None:
        _lake(client, db)
        shown = _asked(client)
        card = _card(shown)
        con = duckdb.connect(str(db))
        try:
            con.execute(
                "INSERT INTO shipments (shipment_id, sku, destination_location_id, "
                "quantity_kg, status, cost_myr, carrier) "
                "VALUES ('SH-960', 'SKU-ALPHA', 'WH-A', 1.0, 'DELAYED', 1.0, 'dHL mY')"
            )
        finally:
            con.close()
        got.extend([shown, _pick(client, card, vsp.ALL_LABEL)])

    _ask(monkeypatch, tmp_path, asked=_QUESTION, planted=[_EXACT], before=pick)
    shown, env = got
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("badge")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    assert str(env["text"]) != str(shown["text"])  # not the refusal the card showed


# -- P12 (V11): pick memory replays only while the class is unchanged -------------------


def test_p12_a_remembered_all_pick_is_replayed_until_a_spelling_joins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DMS_PICK_MEMORY", "1")
    got: list[dict[str, Any]] = []

    def steps(client: TestClient, db: Path) -> None:
        _lake(client, db)
        got.append(_pick(client, _card(_asked(client)), vsp.ALL_LABEL))
        again = _asked(client)
        assert_envelope_valid(again)
        assert "pick_memory:remembered" in again["assumptions"], again["assumptions"]
        got.append(again)
        con = duckdb.connect(str(db))
        try:
            con.execute(
                "INSERT INTO shipments (shipment_id, sku, destination_location_id, "
                "quantity_kg, status, cost_myr, carrier) "
                "VALUES ('SH-961', 'SKU-ALPHA', 'WH-A', 1.0, 'DELAYED', 1.0, 'dHL mY')"
            )
        finally:
            con.close()

    asked = _ask(monkeypatch, tmp_path, asked=_QUESTION, planted=[_EXACT], before=steps)
    first, replayed = got
    text = _served_l2(replayed)
    assert replayed["rows"] == first["rows"]
    assert str(replayed["rows"][0]["n"]) in text, text
    # The class now has a fourth spelling the pick never saw: it asks again.
    _card(asked.env)
    assert "pick_memory:remembered" not in asked.env["assumptions"]


def test_p13_an_only_pick_is_never_replayed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DMS_PICK_MEMORY", "1")

    def steps(client: TestClient, db: Path) -> None:
        _lake(client, db)
        _pick(client, _card(_asked(client)), vsp.ONLY_LABEL)

    asked = _ask(monkeypatch, tmp_path, asked=_QUESTION, planted=[_EXACT], before=steps)
    _card(asked.env)
    assert "pick_memory:remembered" not in asked.env["assumptions"]


# -- P14: a filter split that also groups by a split column gets no card ---------------


def test_p14_a_grouped_split_filter_gets_no_card(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Widening ``carrier = 'DHL MY'`` under ``GROUP BY carrier`` would serve each stored
    spelling as its own row (F-TBD-117's split): no card, and no figure."""
    asked = _ask(monkeypatch, tmp_path, asked=_QUESTION, planted=[_GROUPED], before=_lake)
    _no_card(asked.env)
    assert "DHL MY" not in json_rows(asked.env)


def json_rows(env: dict[str, Any]) -> str:
    return json.dumps(env.get("rows") or [], default=str)


def test_p14b_the_all_spellings_rewrite_refuses_a_grouped_split(tmp_path: Path) -> None:
    db = _lake_file(tmp_path)
    assert vsp.all_spellings(_GROUPED, db) is None
    assert vsp.all_spellings(_EXACT, db) is not None


def test_p15_only_this_spelling_refuses_when_the_lake_cannot_be_read(tmp_path: Path) -> None:
    """A probe that cannot run says nothing about spellings: no pick, never the partial
    count under the line that nothing is split."""
    assert vsp.only_this_spelling(_EXACT, tmp_path / "missing.duckdb") is None


# -- the registry and the excuses -----------------------------------------------------------


def _lake_file(tmp_path: Path) -> Path:
    from dms_executor.demo_warehouse import ensure_demo_warehouse
    from test_impossible_filter_zero_01 import _live_encodings

    db = ensure_demo_warehouse(tmp_path / "w.duckdb")
    _live_encodings(db)
    _lake(None, db)  # type: ignore[arg-type]
    return db


def test_the_registry_offers_the_filter_kinds_in_button_order() -> None:
    kinds = pick_kinds.kinds_for(vsp.FILTER_FAMILY)
    assert [k.kind for k in kinds] == [vsp.ALL_KIND, vsp.ONLY_KIND]
    assert [k.label for k in kinds] == _LABELS
    flag = pick_kinds.kinds_for(vsp.FILTER_FLAG_FAMILY)
    assert [k.kind for k in flag] == [vsp.ONLY_FLAG_KIND]
    # The group family (F-TBD-117) keeps its own kinds.
    assert [k.kind for k in pick_kinds.kinds_for(vv.GROUP_FAMILY)] == [
        vv.MERGE_KIND,
        vv.AS_STORED_KIND,
    ]


def test_a_filter_kind_excuses_only_the_filter_split_sentence(tmp_path: Path) -> None:
    from dms_executor.stated_values import missing_filter_value_reason

    db = _lake_file(tmp_path)
    split = missing_filter_value_reason(_EXACT, db)
    group = missing_filter_value_reason(_BY_STATUS, db)
    assert split and split.startswith("value_split:") and "selects only 'DHL MY'" in split
    assert group and group.startswith("value_split:") and "Grouping by" in group
    for name in (vsp.ALL_KIND, vsp.ONLY_KIND):
        kind = pick_kinds.kind_of(name)
        assert kind is not None
        assert kind.excuses(split, _EXACT, db, None, None) is True
        # The group sentence, on the group statement or on the filter statement: no.
        assert kind.excuses(group, _BY_STATUS, db, None, None) is False
        assert kind.excuses(group, _EXACT, db, None, None) is False
        assert kind.excuses(split, _WHOLE, db, None, None) is False  # no longer a split
    for name in (vv.MERGE_KIND, vv.AS_STORED_KIND):
        kind = pick_kinds.kind_of(name)
        assert kind is not None
        assert kind.excuses(group, _BY_STATUS, db, None, None) is True
        assert kind.excuses(split, _EXACT, db, None, None) is False


def test_a_flag_column_is_settled_by_its_own_family_only(tmp_path: Path) -> None:
    from dms_executor.stated_values import missing_filter_value_reason

    db = _lake_file(tmp_path)
    flag = missing_filter_value_reason(_FLAG, db)
    assert flag and flag.startswith("value_split:")
    only = pick_kinds.kind_of(vsp.ONLY_FLAG_KIND)
    all_ = pick_kinds.kind_of(vsp.ALL_KIND)
    assert only is not None and all_ is not None
    assert only.excuses(flag, _FLAG, db, None, None) is True
    assert all_.excuses(flag, _FLAG, db, None, None) is False
    assert only.excuses(
        missing_filter_value_reason(_EXACT, db) or "", _EXACT, db, None, None
    ) is False


def test_the_filter_offer_is_made_only_for_a_filter_split(tmp_path: Path) -> None:
    from dms_executor.stated_values import missing_filter_value_reason

    db = _lake_file(tmp_path)
    pick_kinds.clear_offer()
    missing_filter_value_reason(_BY_STATUS, db)
    held = pick_kinds.take_offer([missing_filter_value_reason(_BY_STATUS, db) or ""])
    assert held is not None and held.family == vv.GROUP_FAMILY
    reason = missing_filter_value_reason(_EXACT, db) or ""
    held = pick_kinds.take_offer([reason])
    assert held is not None and held.family == vsp.FILTER_FAMILY and held.sql == _EXACT
