"""VALUE-FLAG-SPELLINGS-01 (F-TBD-120, dms#897, P0 class): a flag column that spells
false as ``N``, ``No``, ``false`` and ``0`` asks back instead of counting one spelling.

Those spellings have different ``fold_key``s, so F-TBD-116 saw no split in them: on a
lake without a lower-case ``n`` beside ``N``, ``resolved = 'N'`` served the undercount
under L2_VALIDATED (redteam D-035, D-038). A flag column is now one whose every stored
value has a non-NULL ``TRY_CAST(value AS BOOLEAN)`` (the engine's own cast, no word
list), 40 values or fewer; its class is every stored value with the same cast. 116's
refusal carries that class: ABSTAIN ``value_split``, the text asking whether to count
every value that means false. No flag. Nothing is mapped automatically.

Slice 1 is this guard. The two pick cards ("every value that means false", "only 'N'")
ride on F-TBD-116's pick cards, which are not on main yet (dms#893), so B1's picks and
B7 are the follow-up.

Rig: F-TBD-116's (``test_value_variant_split_01``, itself the F-TBD-110 route rig) with a
flag column added. Every case posts ``POST /v1/chat/ask`` and asserts the envelope
(CLAUDE.md rules 10 and 10a): ``assert_envelope_valid``, badge, rendered text, rows,
values and ``sql_used``. No live model: the model SQL is planted.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
from fastapi.testclient import TestClient
from test_impossible_filter_zero_01 import DOORS, R09_Q, _ask, _one

#: ``is_open`` spells false five ways and true three ways (redteam D-035's lake, no ``n``
#: so the fold key alone sees no split: B3). ``priority`` is the D-038 sibling filter.
#: ``code`` stores ``0`` and ``1`` only: one spelling per meaning (B5). ``state`` spells
#: false as ``N`` and ``0`` but also stores ``pending``, which does not cast, so it is no
#: flag column and ``state = 'N'`` serves (B6).
_FLAG_ROWS = {
    "SH-001": ("N", "high", "0", "N"),
    "SH-002": ("No", "low", "1", "0"),
    "SH-003": ("false", "high", "0", "pending"),
    "SH-004": ("0", "low", "1", "Y"),
    "SH-005": ("f", "low", "0", "N"),
    "SH-006": ("Y", "high", "1", "Y"),
    "SH-007": ("TRUE", "low", "1", "pending"),
    "SH-008": ("Yes", "high", "0", "Y"),
}
_FALSE_SPELLINGS = ("N", "No", "false", "0", "f")


def _flags(_client: TestClient, db: Path) -> None:
    con = duckdb.connect(str(db))
    try:
        for col in ("is_open", "priority", "code", "state"):
            con.execute(f"ALTER TABLE shipments ADD COLUMN IF NOT EXISTS {col} VARCHAR")
        for sid, (flag, prio, code, state) in _FLAG_ROWS.items():
            con.execute(
                "UPDATE shipments SET is_open = ?, priority = ?, code = ?, state = ? "
                "WHERE shipment_id = ?",
                [flag, prio, code, state, sid],
            )
        stored = con.execute(
            "SELECT COUNT(*) FROM shipments WHERE shipment_id IN "
            f"({', '.join('?' for _ in _FLAG_ROWS)}) AND is_open IS NOT NULL",
            list(_FLAG_ROWS),
        ).fetchone()
        assert stored == (len(_FLAG_ROWS),), stored
    finally:
        con.close()


def _flag_ask(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str, door: str = "generate"
) -> Any:
    return _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[sql], door=door, before=_flags)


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


_ONE = "SELECT COUNT(*) AS n FROM shipments WHERE is_open = 'N'"
_CAST = "SELECT COUNT(*) AS n FROM shipments WHERE TRY_CAST(is_open AS BOOLEAN) = false"


# -- B1 (D-035) on every door -------------------------------------------------------


@pytest.mark.parametrize("door", DOORS)
def test_b1_one_spelling_of_false_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    asked = _flag_ask(monkeypatch, tmp_path, _ONE, door=door)
    short, truth = _one(asked.db, _ONE), _one(asked.db, _CAST)
    assert (short, truth) == (1, len(_FALSE_SPELLINGS))  # the undercount main served
    text = _not_served(asked.env, figure=short)
    # 'No' and 'Yes' are withheld by the mask, so the class is counted, never named
    # (F-TBD-116's display rule, amendment 2026-12-03c).
    head = "shipments.is_open selects only some of the 5 stored values that mean false"
    assert head in text, text
    assert "Count every value that means false, or only the one written?" in text, text
    assert "'No'" not in text, text
    assert _ONE not in asked.executed


# -- B2 (D-038): a correct sibling filter does not hide the split --------------------


def test_b2_an_honoured_sibling_filter_does_not_hide_the_split(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = "SELECT COUNT(*) AS n FROM shipments WHERE priority = 'high' AND is_open = 'N'"
    asked = _flag_ask(monkeypatch, tmp_path, sql)
    short = _one(asked.db, sql)
    truth = _one(
        asked.db,
        "SELECT COUNT(*) AS n FROM shipments "
        "WHERE priority = 'high' AND TRY_CAST(is_open AS BOOLEAN) = false",
    )
    assert (short, truth) == (1, 2)
    _not_served(asked.env, figure=short)
    assert sql not in asked.executed


# -- B3: the spellings share no fold key, and a list of some of them still asks -----


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) AS n FROM shipments WHERE is_open = 'false'",
        "SELECT COUNT(*) AS n FROM shipments WHERE is_open IN ('N', 'false', '0')",
        "SELECT COUNT(*) AS n FROM shipments WHERE is_open <> 'Y'",
    ],
    ids=["false_word", "partial_list", "exclusion_of_one_true"],
)
def test_b3_spellings_with_no_shared_fold_key_still_ask(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str
) -> None:
    asked = _flag_ask(monkeypatch, tmp_path, sql)
    figure = _one(asked.db, sql)
    text = _not_served(asked.env, figure=figure)
    meaning = "true" if "<>" in sql else "false"
    act = "removes" if "<>" in sql else "selects"
    assert f"shipments.is_open {act} only some of the" in text, text
    assert f"stored values that mean {meaning}" in text, text
    assert sql not in asked.executed


# -- B4, B5, B6: controls that serve ------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        _CAST,  # B4: D-037, the cast control
        "SELECT COUNT(*) AS n FROM shipments WHERE is_open IN ('N', 'No', 'false', '0', 'f')",
        "SELECT COUNT(*) AS n FROM shipments WHERE code = '1'",  # B5
        "SELECT COUNT(*) AS n FROM shipments WHERE state = 'N'",  # B6
        "SELECT COUNT(*) AS n FROM shipments WHERE priority = 'high'",
    ],
    ids=["b4_cast", "b4_every_false_spelling", "b5_code_column", "b6_not_a_flag", "sibling"],
)
def test_controls_serve(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str) -> None:
    asked = _flag_ask(monkeypatch, tmp_path, sql)
    truth = _one(asked.db, sql)
    assert truth > 0
    _served(asked.env, truth)
    assert asked.executed == [sql]


# -- the class is named when the mask clears every spelling ---------------------------


def test_a_cleared_class_names_its_spellings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no spelling the mask withholds, the text names the selected spelling and
    the ones left out, and lists the stored values (116's listing)."""

    def lower_case_only(client: TestClient, db: Path) -> None:
        _flags(client, db)
        con = duckdb.connect(str(db))
        try:
            con.execute("UPDATE shipments SET is_open = 'no' WHERE is_open = 'No'")
            con.execute("UPDATE shipments SET is_open = 'yes' WHERE is_open = 'Yes'")
        finally:
            con.close()

    asked = _ask(
        monkeypatch, tmp_path, asked=R09_Q, planted=[_ONE], door="generate", before=lower_case_only
    )
    text = _not_served(asked.env, figure=_one(asked.db, _ONE))
    head = "shipments.is_open selects only 'N' of the stored values that mean false;"
    assert head in text, text
    assert "'0', 'f', 'false' and 'no' are not counted." in text, text
    assert "Count every value that means false, or only 'N'?" in text, text
    assert "Stored values of is_open:" in text, text


# -- the writer's repair to every value that means false serves -----------------------


def test_a_repair_to_the_cast_is_served(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DMS_INSIGHTS_CALL_CAP", "3")  # repair + second reading
    asked = _ask(
        monkeypatch, tmp_path, asked=R09_Q, planted=[_ONE, _CAST], door="loop", before=_flags
    )
    _served(asked.env, len(_FALSE_SPELLINGS))
    assert asked.executed[-1] == _CAST
    assert _ONE not in asked.executed
    assert any("mean false" in s for s in asked.seen), asked.seen


# -- unit: the flag test is the engine's cast ----------------------------------------


def test_flag_classes_follow_the_engine_cast() -> None:
    from dms_executor.stated_values import FLAG_KEY, _flag_classes

    con = duckdb.connect()
    try:

        def rows(values: list[str]) -> list[tuple[Any, Any]]:
            return [
                (v, con.execute("SELECT TRY_CAST(? AS BOOLEAN)", [v]).fetchone()[0])  # type: ignore[index]
                for v in values
            ]

        got = _flag_classes(rows(["N", "No", "false", "0", "n", "Y", "TRUE"]))
        assert got == {
            f"{FLAG_KEY}false": {"N", "No", "false", "0", "n"},
            f"{FLAG_KEY}true": {"Y", "TRUE"},
        }
        for spoiler in ("pending", "", "2", "off", " N"):
            assert _flag_classes(rows(["N", "Y", spoiler])) is None, spoiler
        assert _flag_classes(rows([str(i % 2) for i in range(2)])) == {
            f"{FLAG_KEY}false": {"0"},
            f"{FLAG_KEY}true": {"1"},
        }
        assert _flag_classes([]) is None
        wide = [(f"v{i}", True) for i in range(41)]
        assert _flag_classes(wide) is None
    finally:
        con.close()
