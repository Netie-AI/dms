"""VALUE-VARIANT-GROUP-01 (F-TBD-117, dms#894, P0 class): spellings that split a group.

``GROUP BY status`` on a column that stores ``DELIVERED``, ``delivered`` and
``delivered `` served three rows for one status under L2_VALIDATED (redteam D-053,
D-054, D-065), and ``COUNT(DISTINCT status)`` counted them as three (D-058). Where the
column stores a value in several spellings, the statement now also runs with the
spellings merged; only when the results differ is it refused ``value_split``, naming the
column and the spellings. No flag. The "merge" and "as stored" pick cards follow in the
next PR, as F-TBD-116's did; this PR is the guard.

Rig: F-TBD-116's route rig (``test_value_variant_split_01``: the F-TBD-110 rig with the
lake dirtied before the ask). Every case posts ``POST /v1/chat/ask`` and asserts the
envelope (CLAUDE.md rules 10 and 10a): ``assert_envelope_valid``, badge, rendered text,
rows, values and ``sql_used``. No live model: the model SQL is planted.
"""

from __future__ import annotations

import json
import random
import re
from collections import Counter
from pathlib import Path
from typing import Any

import duckdb
import pytest
from test_impossible_filter_zero_01 import DOORS, VAGUE_Q, _ask
from test_value_variant_split_01 import _dirty

#: D-053's shape: raw status, which stores DELIVERED, delivered and 'delivered '.
_BY_STATUS = "SELECT status, COUNT(*) AS n FROM shipments GROUP BY status"
#: D-058's shape.
_DISTINCT = "SELECT COUNT(DISTINCT status) AS n FROM shipments"
#: The questions (D-053, D-058): a breakdown, and one total.
_GROUP_Q = "How many shipments are there per status?"
_DISTINCT_Q = "How many different shipment statuses are there?"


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


def _not_served(env: dict[str, Any]) -> str:
    assert env["abstained"] is True, (env.get("badge"), env.get("rows"), env.get("text"))
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    assert env.get("sql_used") is None
    assert not env.get("drillthrough_token")
    text = str(env.get("text") or "")
    assert "value_split" in text, text
    # No split figure, and no count of any kind: the sentence names, it does not count.
    assert not re.search(r"\d", text), text
    return text


def _served(env: dict[str, Any], db: Path, sql: str) -> None:
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert _bag(env["rows"]) == _bag(_rows(db, sql)), env["rows"]
    assert "value_split" not in str(env.get("text") or "")


def _group_ask(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    sql: str,
    door: str = "generate",
    asked: str = _GROUP_Q,
) -> Any:
    return _ask(monkeypatch, tmp_path, asked=asked, planted=[sql], door=door, before=_dirty)


# -- G1 (D-053) on every door: G8 ---------------------------------------------------


@pytest.mark.parametrize("door", DOORS)
def test_g1_a_group_split_by_spellings_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    asked = _group_ask(monkeypatch, tmp_path, _BY_STATUS, door)
    raw = _rows(asked.db, _BY_STATUS)
    assert {r["status"] for r in raw} >= {"DELIVERED", "delivered", "delivered "}
    text = _not_served(asked.env)
    assert "shipments.status" in text, text
    assert "'DELIVERED' is also stored as 'delivered' and 'delivered '" in text, text
    assert "Merge the spellings, or keep them as stored?" in text, text


# -- G3 (D-058) ------------------------------------------------------------------------


def test_g3_a_distinct_count_inflated_by_spellings_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = _group_ask(monkeypatch, tmp_path, _DISTINCT, asked=_DISTINCT_Q)
    assert _rows(asked.db, _DISTINCT)[0]["n"] == 6  # four statuses, counted as six
    text = _not_served(asked.env)
    assert text.startswith("Counting distinct values of shipments.status"), text


# -- G4: a collision the selected rows never reach --------------------------------------


def test_g4_rows_that_reach_one_spelling_are_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = "SELECT status, COUNT(*) AS n FROM shipments WHERE shipment_id < 'SH-900' GROUP BY status"
    asked = _group_ask(monkeypatch, tmp_path, sql)
    _served(asked.env, asked.db, sql)


# -- G5: already merged --------------------------------------------------------------


def test_g5_a_group_already_merged_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = "SELECT UPPER(TRIM(status)) AS status, COUNT(*) AS n FROM shipments GROUP BY 1"
    asked = _group_ask(monkeypatch, tmp_path, sql)
    _served(asked.env, asked.db, sql)
    assert {r["status"]: r["n"] for r in asked.env["rows"]}["DELIVERED"] == 14


# -- G6: the check is data-driven, not wrapper-driven ------------------------------------


def test_g6_a_wrapper_that_does_not_merge_still_asks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # UPPER keeps 'DHL MY ' apart from 'DHL MY'.
    sql = "SELECT UPPER(carrier) AS carrier, COUNT(*) AS n FROM shipments GROUP BY 1"
    asked = _group_ask(monkeypatch, tmp_path, sql)
    text = _not_served(asked.env)
    assert "shipments.carrier" in text and "'DHL MY '" in text, text


def test_g6_a_wrapper_that_merges_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # UPPER does merge 'Co' and 'CO': the merged reading gives the same rows.
    sql = "SELECT UPPER(element) AS element, COUNT(*) AS n FROM shipments GROUP BY 1"
    asked = _group_ask(monkeypatch, tmp_path, sql)
    _served(asked.env, asked.db, sql)


# -- G7: top-N -------------------------------------------------------------------------


def test_g7_top_n_asks_when_merging_changes_the_top_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # As stored: IN_TRANSIT 14 leads DELIVERED 12. Merged, DELIVERED is 14 and sorts first.
    sql = f"{_BY_STATUS} ORDER BY n DESC, status LIMIT 1"
    asked = _group_ask(monkeypatch, tmp_path, sql)
    assert _rows(asked.db, sql) == [{"status": "IN_TRANSIT", "n": 14}]
    _not_served(asked.env)


def test_g7_top_n_is_served_when_merging_keeps_the_top_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # City-Link 21 leads both as stored and with DHL MY's three spellings merged (19).
    sql = (
        "SELECT carrier, COUNT(*) AS n FROM shipments GROUP BY carrier "
        "ORDER BY n DESC, carrier LIMIT 1"
    )
    asked = _group_ask(monkeypatch, tmp_path, sql)
    _served(asked.env, asked.db, sql)
    assert asked.env["rows"] == [{"carrier": "City-Link", "n": 21}]


# -- G8: readings that agree on a split are not offered or served --------------------


def test_g8_readings_that_agree_on_a_split_are_not_offered_or_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("DMS_ASKBACK_SPECIFIC", "DMS_ASKBACK_DIFF"):
        monkeypatch.setenv(name, "1")
    for name in ("DMS_ASKBACK_PICK", "DMS_PICK_MEMORY", "DMS_AI_CLARIFY", "DMS_ASK_LADDER"):
        monkeypatch.delenv(name, raising=False)
    agreeing = [_BY_STATUS, "SELECT status, COUNT(1) AS n FROM shipments GROUP BY 1"]
    asked = _ask(
        monkeypatch, tmp_path, asked=VAGUE_Q, planted=agreeing, door="readings", before=_dirty
    )
    assert _bag(_rows(asked.db, agreeing[0])) == _bag(_rows(asked.db, agreeing[1]))
    env = asked.env
    assert env["abstained"] is True, (env.get("badge"), env.get("rows"), env.get("text"))
    assert env["rows"] == [] and env["values"] == []
    assert env.get("sql_used") is None
    assert "The readings I considered all return this same result." not in str(env["text"])
    readings = (env.get("clarify") or {}).get("readings") or []
    assert not any("status" in str(r.get("sql") or "") for r in readings), readings


# -- G10: a personal column names no spelling --------------------------------------------


def test_g10_a_personal_column_names_no_value(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = "SELECT manager_name, COUNT(*) AS n FROM shipments GROUP BY 1"
    asked = _group_ask(monkeypatch, tmp_path, sql)
    text = _not_served(asked.env)
    assert "shipments.manager_name" in text, text
    assert "mei ling" not in text.lower() and "Ops Lead" not in text, text
    # Nowhere in the envelope, not only the text (as F-TBD-116's V9 checks).
    whole = json.dumps(asked.env, default=str).lower()
    assert "mei ling" not in whole and "ops lead" not in whole
    assert not asked.env.get("clarify"), asked.env.get("clarify")


# -- G11: a clean lake costs no statement and serves --------------------------------------


def test_g11_a_clean_column_runs_no_reading_and_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import dms_executor.value_variants as vv

    def _no_run(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a clean column runs no reading")

    monkeypatch.setattr(vv, "_rows", _no_run)
    asked = _ask(monkeypatch, tmp_path, asked=_GROUP_Q, planted=[_BY_STATUS])
    _served(asked.env, asked.db, _BY_STATUS)
    assert {r["status"] for r in asked.env["rows"]} == {
        "IN_TRANSIT",
        "DELAYED",
        "DELIVERED",
        "CANCELLED",
    }


# -- the SQL key is F-TBD-116's Python key ------------------------------------------------

_KEY_TABLE = [
    "IN_TRANSIT",
    "In Transit",
    "MY ",
    "my",
    " MY",
    "A-",
    "B+",
    "-5",
    "a b c",
    "a b c d e f g",
    "x__y--z",
    "a _ b",
    "\tdelivered\n",
    "DHL MY ",
    "dhl  my",
    "Ünïcode Ä",
    "a- b",
    "a -b",
    "1 2 3",
    "a b",
    " pad ",
    "ab-",
    "-ab",
    "a-_-b",
    "",
    "   ",
    "İstanbul",
    "İ",
]


def test_the_sql_key_is_the_python_key() -> None:
    from dms_executor.stated_values import fold_key
    from dms_executor.value_variants import fold_sql

    rng = random.Random(117)
    alphabet = "aB1 _-\t é"
    samples = _KEY_TABLE + [
        "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 9))) for _ in range(500)
    ]
    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE k (v VARCHAR)")
        con.executemany("INSERT INTO k VALUES (?)", [(s,) for s in samples])
        got = con.execute(f"SELECT v, {fold_sql('v')} FROM k").fetchall()
    finally:
        con.close()
    wrong = [(v, k, fold_key(v)) for v, k in got if k != fold_key(v)]
    assert wrong == []


# -- the walk clause 1 uses: CTE, positions, GROUP BY ALL, other doors' shapes ------------


@pytest.mark.parametrize(
    "sql",
    [
        "WITH s AS (SELECT status AS st FROM shipments) SELECT st, COUNT(*) AS n FROM s "
        "GROUP BY st",
        "SELECT x.status, COUNT(*) AS n FROM shipments x GROUP BY ALL",
        "SELECT LOWER(status) AS s, SUM(quantity_kg) AS n FROM shipments GROUP BY 1",
        "SELECT COUNT(DISTINCT TRIM(carrier)) AS n FROM shipments",
    ],
)
def test_a_split_through_the_clause_one_walk_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str
) -> None:
    asked = _group_ask(monkeypatch, tmp_path, sql)
    _not_served(asked.env)


def test_a_plain_count_does_not_open_the_lake(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No GROUP BY and no COUNT(DISTINCT): nothing to check, so the lake is not opened."""
    import dms_executor.value_variants as vv

    db = tmp_path / "lake.duckdb"
    duckdb.connect(str(db)).close()

    def _no_open(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a plain count opens no lake")

    monkeypatch.setattr(vv, "connect_serving", _no_open)
    assert vv.group_split_reason("SELECT COUNT(*) AS n FROM shipments", db) is None
    assert vv.group_split_reason("SELECT COUNT(status) AS n FROM shipments", db) is None


# -- Grok on #912: shapes past one level of wrapper, and shapes with no GROUP BY ------------

_SHAPES = {
    "computed-derived": (
        "SELECT st, COUNT(*) AS n FROM (SELECT UPPER(carrier) AS st FROM shipments) t GROUP BY st",
        _GROUP_Q,
    ),
    "coalesce-derived": (
        "SELECT st, COUNT(*) AS n FROM (SELECT COALESCE(TRIM(carrier), 'none') AS st "
        "FROM shipments) t GROUP BY st",
        _GROUP_Q,
    ),
    "case-substring-derived": (
        "SELECT st, COUNT(*) AS n FROM (SELECT CASE WHEN carrier IS NULL THEN 'x' "
        "ELSE substring(carrier, 1, 6) END AS st FROM shipments) t GROUP BY st",
        _GROUP_Q,
    ),
    "select-distinct": ("SELECT DISTINCT status FROM shipments", _GROUP_Q),
    "count-over-distinct": (
        "SELECT COUNT(*) AS n FROM (SELECT DISTINCT status FROM shipments) t",
        _DISTINCT_Q,
    ),
    "window-partition": (
        "SELECT status, COUNT(*) OVER (PARTITION BY status) AS n FROM shipments",
        _GROUP_Q,
    ),
    "union-all-branches": (
        "SELECT st, COUNT(*) AS n FROM (SELECT status AS st FROM shipments "
        "WHERE shipment_id < 'SH-030' UNION ALL SELECT status FROM shipments "
        "WHERE shipment_id >= 'SH-030') u GROUP BY st",
        _GROUP_Q,
    ),
    "union-dedup": (
        "SELECT status FROM shipments UNION SELECT status FROM shipments WHERE quantity_kg > 0",
        _GROUP_Q,
    ),
}


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_a_split_in_every_shape_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shape: str
) -> None:
    from dms_executor.value_variants import group_split_reason

    sql, asked_q = _SHAPES[shape]
    asked = _group_ask(monkeypatch, tmp_path, sql, asked=asked_q)
    column = "carrier" if "carrier" in sql else "status"
    if shape.startswith("union"):
        # Rule 16 already refuses a set operation on every ask door
        # (unverified_join:set_operation), so the route shows no figure either way. The
        # split check refuses it too, for any door that comes to serve set operations.
        env = asked.env
        assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("text")
        assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
        why = group_split_reason(sql, asked.db) or ""
        assert why.startswith("value_split:") and f"shipments.{column}" in why, why
        return
    text = _not_served(asked.env)
    assert f"shipments.{column}" in text, text


def test_distinct_on_a_clean_column_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # grade stores A, A- and B: three keys, no collision.
    sql = "SELECT DISTINCT grade FROM shipments"
    asked = _group_ask(monkeypatch, tmp_path, sql)
    _served(asked.env, asked.db, sql)
