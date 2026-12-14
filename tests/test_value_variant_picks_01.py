"""VALUE-VARIANT-PICKS-01 (F-TBD-117 picks): merge the spellings, or keep them as stored.

F-TBD-117 refuses a ``GROUP BY`` or ``COUNT(DISTINCT)`` the stored spellings split
(``value_split``). The refusal now carries a pick card with two buttons from the shared
registry (``pick_kinds``): "Merge the spellings" and "Keep them as stored". A pick runs
the statement as written through every gate, then the kind's rewrite, and serves at
L2_VALIDATED with a line that says what was done: never L0 or L1. With
``DMS_PICK_MEMORY=1`` the Space's pick of the same question runs again, at L2.

Rig: F-TBD-117's route rig (``test_value_variant_group_01``). Every case posts
``POST /v1/chat/ask`` and ``POST /v1/chat/clarify/pick`` and asserts the envelope
(CLAUDE.md rules 10 and 10a): ``assert_envelope_valid``, badge, rendered text, rows,
values and ``sql_used``. No live model: the model SQL is planted.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import pick_kinds
from dms_executor import value_variants as vv
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import reject_hostile_chat_sql
from dms_executor.stated_values import fold_key
from fastapi.testclient import TestClient
from test_impossible_filter_zero_01 import DOORS, OPS, _ask
from test_value_variant_group_01 import _BY_STATUS, _DISTINCT, _DISTINCT_Q, _GROUP_Q
from test_value_variant_split_01 import _dirty

_LABELS = [vv.MERGE_LABEL, vv.AS_STORED_LABEL]
_MERGE_LINE = "Spellings of one value in shipments.status were merged before counting"


def _rows(db: Path, sql: str) -> list[dict[str, Any]]:
    con = duckdb.connect(str(db), read_only=True)
    try:
        cur = con.execute(sql)
        cols = [str(c[0]) for c in cur.description or []]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    finally:
        con.close()


def _bag(rows: list[dict[str, Any]]) -> Counter[tuple[tuple[str, Any], ...]]:
    return Counter(tuple(sorted(r.items())) for r in rows)


def _merged_by_status(db: Path) -> list[dict[str, Any]]:
    """The merged breakdown, worked out here without the code under test: one row per
    folded spelling, labelled by its most frequent stored spelling, blanks as NULL."""
    stored = _rows(db, "SELECT status, COUNT(*) AS n FROM shipments GROUP BY status")
    classes: dict[Any, list[tuple[str, int]]] = {}
    for row in stored:
        raw = row["status"]
        key = None if raw is None or not str(raw).strip() else fold_key(str(raw))
        classes.setdefault(key, []).append((raw, int(row["n"])))
    out = []
    for key, members in classes.items():
        label = None if key is None else sorted(members, key=lambda m: (-m[1], m[0]))[0][0]
        out.append({"status": label, "n": sum(n for _, n in members)})
    return out


def _card(env: dict[str, Any]) -> dict[str, Any]:
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("badge")
    assert env["rows"] == [] and env["values"] == []
    assert env.get("sql_used") is None
    assert "Merge the spellings, or keep them as stored?" in str(env["text"])
    card = env.get("clarify")
    assert isinstance(card, dict), (env.get("abstain_reason"), env.get("assumptions"))
    assert card["blocks"] is True
    assert [r["label"] for r in card["readings"]] == _LABELS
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


def _asked(client: TestClient, question: str) -> dict[str, Any]:
    res = client.post(
        "/v1/chat/ask", json={"question": question, "session_id": "ses_vv", "space_id": OPS}
    )
    assert res.status_code == 200, res.text
    return res.json()


def _served_l2(env: dict[str, Any]) -> str:
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert env["badge"] not in ("L0_CERTIFIED", "L1_GOVERNED_METRIC")
    text = str(env["text"])
    assert "value_split" not in text
    return text


def _then(*steps: Callable[[TestClient, Path], None]) -> Callable[[TestClient, Path], None]:
    def run(client: TestClient, db: Path) -> None:
        _dirty(client, db)
        for step in steps:
            step(client, db)

    return run


# -- C1: the refusal carries the card, on every door -----------------------------------


@pytest.mark.parametrize("door", DOORS)
def test_c1_a_split_group_asks_merge_or_as_stored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    asked = _ask(
        monkeypatch, tmp_path, asked=_GROUP_Q, planted=[_BY_STATUS], door=door, before=_dirty
    )
    _card(asked.env)
    assert "pick_card:value_split:group" in asked.env["assumptions"]
    assert _BY_STATUS not in asked.executed


# -- C2: "Merge the spellings" ---------------------------------------------------------


def test_c2_merge_serves_one_row_per_value_at_l2_with_its_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    got: list[dict[str, Any]] = []

    def pick(client: TestClient, _db: Path) -> None:
        got.append(_pick(client, _card(_asked(client, _GROUP_Q)), vv.MERGE_LABEL))

    asked = _ask(monkeypatch, tmp_path, asked=_GROUP_Q, planted=[_BY_STATUS], before=_then(pick))
    env = got[0]
    text = _served_l2(env)
    assert _MERGE_LINE in text, text
    assert "blank labels count as no value" in text, text
    merged = _merged_by_status(asked.db)
    assert _bag(env["rows"]) == _bag(merged), env["rows"]
    assert {r["status"]: r["n"] for r in env["rows"]}["DELIVERED"] == 14
    assert len(env["rows"]) < len(_rows(asked.db, _BY_STATUS))
    assert env["sql_used"] and env["sql_used"] != _BY_STATUS
    reject_hostile_chat_sql(env["sql_used"])  # the statement a pick runs and keeps
    assert "pick:value_split:merge" in env["assumptions"]


def test_c3_merge_on_a_distinct_count_counts_each_value_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    got: list[dict[str, Any]] = []

    def pick(client: TestClient, _db: Path) -> None:
        got.append(_pick(client, _card(_asked(client, _DISTINCT_Q)), vv.MERGE_LABEL))

    asked = _ask(monkeypatch, tmp_path, asked=_DISTINCT_Q, planted=[_DISTINCT], before=_then(pick))
    assert _rows(asked.db, _DISTINCT) == [{"n": 6}]  # four statuses, stored as six
    env = got[0]
    _served_l2(env)
    assert env["rows"] == [{"n": 4}], env["rows"]


# -- C4: "Keep them as stored" ---------------------------------------------------------


def test_c4_as_stored_serves_each_spelling_at_l2_and_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    got: list[dict[str, Any]] = []

    def pick(client: TestClient, _db: Path) -> None:
        got.append(_pick(client, _card(_asked(client, _GROUP_Q)), vv.AS_STORED_LABEL))

    asked = _ask(monkeypatch, tmp_path, asked=_GROUP_Q, planted=[_BY_STATUS], before=_then(pick))
    env = got[0]
    text = _served_l2(env)
    assert vv.AS_STORED_LINE in text, text
    assert _bag(env["rows"]) == _bag(_rows(asked.db, _BY_STATUS)), env["rows"]
    assert {"DELIVERED", "delivered", "delivered "} <= {r["status"] for r in env["rows"]}
    assert "pick:value_split:as_stored" in env["assumptions"]


# -- C5: the stored card decides what runs, not the client ------------------------------


def test_c5_a_tampered_pick_kind_runs_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.clarify import _PENDING

    got: list[dict[str, Any]] = []

    def pick(client: TestClient, _db: Path) -> None:
        card = _card(_asked(client, _GROUP_Q))
        for reading in _PENDING[card["clarify_id"]]["readings"]:
            reading["pick_kind"] = "value_split:invented"
        got.append(_pick(client, card, vv.MERGE_LABEL))

    _ask(monkeypatch, tmp_path, asked=_GROUP_Q, planted=[_BY_STATUS], before=_then(pick))
    env = got[0]
    assert env["abstained"] is True and env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    assert "pick_kind_unknown" in env["assumptions"]


def test_c6_a_lake_that_no_longer_splits_runs_as_written_and_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    got: list[dict[str, Any]] = []

    def pick(client: TestClient, db: Path) -> None:
        card = _card(_asked(client, _GROUP_Q))
        con = duckdb.connect(str(db))
        try:
            con.execute("UPDATE shipments SET status = UPPER(TRIM(status))")
        finally:
            con.close()
        got.append(_pick(client, card, vv.MERGE_LABEL))

    asked = _ask(monkeypatch, tmp_path, asked=_GROUP_Q, planted=[_BY_STATUS], before=_then(pick))
    env = got[0]
    text = _served_l2(env)
    assert vv.NOTHING_MERGED_LINE in text, text
    assert _bag(env["rows"]) == _bag(_rows(asked.db, _BY_STATUS))


# -- C7: pick memory -------------------------------------------------------------------


def test_c7_the_spaces_merge_pick_runs_again_at_l2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DMS_PICK_MEMORY", "1")
    got: list[dict[str, Any]] = []

    def pick(client: TestClient, _db: Path) -> None:
        got.append(_pick(client, _card(_asked(client, _GROUP_Q)), vv.MERGE_LABEL))

    asked = _ask(monkeypatch, tmp_path, asked=_GROUP_Q, planted=[_BY_STATUS], before=_then(pick))
    assert "pick_memory:example_kept" in got[0]["assumptions"], got[0]["assumptions"]
    env = asked.env
    text = _served_l2(env)
    assert env.get("clarify") is None
    assert "pick_memory:remembered" in env["assumptions"]
    assert _MERGE_LINE in text, text
    assert _bag(env["rows"]) == _bag(_merged_by_status(asked.db))
    assert_envelope_valid(env)


def test_c8_a_kept_as_stored_pick_is_never_replayed_as_a_choice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The as-stored rewrite is the statement as written, so its kept SQL matches any
    earlier pick of that SQL, chosen from this card or not. It is never replayed: the
    same question asks again instead of saying "as you chose"."""
    monkeypatch.setenv("DMS_PICK_MEMORY", "1")
    got: list[dict[str, Any]] = []

    def pick(client: TestClient, _db: Path) -> None:
        got.append(_pick(client, _card(_asked(client, _GROUP_Q)), vv.AS_STORED_LABEL))

    asked = _ask(monkeypatch, tmp_path, asked=_GROUP_Q, planted=[_BY_STATUS], before=_then(pick))
    assert "pick_memory:example_kept" in got[0]["assumptions"], got[0]["assumptions"]
    _card(asked.env)
    assert "pick_memory:remembered" not in asked.env["assumptions"]
    assert vv.AS_STORED_LINE not in str(asked.env["text"])


# -- C9 to C13: a card only for a choice the customer can see (Grok review) -------------


def _no_card(env: dict[str, Any]) -> str:
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("badge")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    assert not env.get("clarify"), env.get("clarify")
    text = str(env["text"])
    assert "value_split" in text, text
    assert "Merge the spellings, or keep them as stored?" not in text, text
    assert_envelope_valid(env)
    return text


def _insert(db: Path, rows: list[tuple[str, str, str]]) -> None:
    """(shipment_id, status, grade) rows on top of ``_dirty``."""
    con = duckdb.connect(str(db))
    try:
        for sid, status, grade in rows:
            con.execute(
                "INSERT INTO shipments (shipment_id, sku, destination_location_id, quantity_kg, "
                "status, cost_myr, carrier, element, grade, manager_name) "
                "VALUES (?, 'SKU-ALPHA', 'WH-A', 100.0, ?, 5.0, 'GDEX', 'Ni', ?, 'Ops Lead')",
                [sid, status, grade],
            )
    finally:
        con.close()


def test_c9_two_split_columns_get_no_card(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # status and carrier both store a value in several spellings; the sentence names one.
    sql = "SELECT status, carrier, COUNT(*) AS n FROM shipments GROUP BY status, carrier"
    asked = _ask(monkeypatch, tmp_path, asked=_GROUP_Q, planted=[sql], before=_dirty)
    _no_card(asked.env)


def test_c10_more_split_values_than_the_sentence_names_get_no_card(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    six = [
        (f"SH-95{i}", "IN_TRANSIT", g)
        for i, g in enumerate(
            ["c1", "C1", "c2", "C2", "c3", "C3", "c4", "C4", "c5", "C5", "c6", "C6"]
        )
    ]

    def before(client: TestClient, db: Path) -> None:
        _dirty(client, db)
        _insert(db, six)

    sql = "SELECT grade, COUNT(*) AS n FROM shipments GROUP BY grade"
    asked = _ask(monkeypatch, tmp_path, asked=_GROUP_Q, planted=[sql], before=before)
    text = _no_card(asked.env)
    assert "Other values stored in several spellings are not shown." in text, text


def test_c11_a_spelling_added_after_the_card_is_not_merged_unseen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    got: list[dict[str, Any]] = []

    def pick(client: TestClient, db: Path) -> None:
        shown = _asked(client, _GROUP_Q)
        card = _card(shown)
        got.append(shown)
        _insert(db, [("SH-960", "in transit", "B")])  # a new split value, never shown
        got.append(_pick(client, card, vv.MERGE_LABEL))

    _ask(monkeypatch, tmp_path, asked=_GROUP_Q, planted=[_BY_STATUS], before=_then(pick))
    shown, env = got
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("badge")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    assert "value_split" in str(env["text"]), env["text"]
    assert str(env["text"]) != str(shown["text"])  # not the refusal the card showed


def test_c12_no_card_when_the_ask_file_is_not_the_engine_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import shutil

    def two_files(client: TestClient, db: Path) -> None:
        _dirty(client, db)
        engine = tmp_path / "engine.duckdb"
        shutil.copyfile(db, engine)  # the same split, in the file Cortex runs on
        monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(engine))

    asked = _ask(
        monkeypatch, tmp_path, asked=_GROUP_Q, planted=[_BY_STATUS], door="vq", before=two_files
    )
    assert asked.env["abstained"] is True and not asked.env.get("clarify"), asked.env.get("clarify")
    assert asked.env["rows"] == [] and asked.env.get("sql_used") is None
    assert_envelope_valid(asked.env)


def test_c13_the_latest_choice_wins_in_pick_memory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A merge is kept, then the Space keeps the statement as written (a later pick of it,
    from this card's "as stored" or any other card). The later choice wins: the merge is
    not replayed over it, and the card asks again."""
    from dms_executor.verified_queries import save_pick_example

    monkeypatch.setenv("DMS_PICK_MEMORY", "1")
    got: list[dict[str, Any]] = []

    def merge_then_as_written(client: TestClient, db: Path) -> None:
        got.append(_pick(client, _card(_asked(client, _GROUP_Q)), vv.MERGE_LABEL))
        again = _asked(client, _GROUP_Q)
        assert "pick_memory:remembered" in again["assumptions"], again["assumptions"]
        kept = save_pick_example(
            question=_GROUP_Q, sql=_BY_STATUS, space_id=OPS, warehouse=db, dialect="duckdb"
        )
        assert kept is not None

    asked = _ask(
        monkeypatch,
        tmp_path,
        asked=_GROUP_Q,
        planted=[_BY_STATUS],
        before=_then(merge_then_as_written),
    )
    _card(asked.env)
    assert "pick_memory:remembered" not in asked.env["assumptions"]


# -- the registry ----------------------------------------------------------------------


def test_the_registry_offers_the_two_kinds_in_button_order() -> None:
    kinds = pick_kinds.kinds_for(vv.GROUP_FAMILY)
    assert [k.kind for k in kinds] == [vv.MERGE_KIND, vv.AS_STORED_KIND]
    assert [k.label for k in kinds] == _LABELS
    assert pick_kinds.kind_of("value_split:invented") is None


def test_an_offer_is_taken_once_and_only_for_its_own_refusal(tmp_path: Path) -> None:
    pick_kinds.offer(vv.GROUP_FAMILY, "value_split:a", "SELECT 1", tmp_path, None)
    assert pick_kinds.take_offer(["value_split:b"]) is None
    assert pick_kinds.take_offer(["value_split:a"]) is None  # dropped by the miss
    pick_kinds.offer(vv.GROUP_FAMILY, "value_split:a", "SELECT 1", tmp_path, None)
    held = pick_kinds.take_offer(["ungranted", "value_split:a"])
    assert held is not None and held.sql == "SELECT 1"
    assert pick_kinds.take_offer(["value_split:a"]) is None
