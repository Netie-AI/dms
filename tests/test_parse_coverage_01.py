"""PARSE-COVERAGE-01 (dms#947, TEXT-FIGURE-01 class B, P0 class): an aggregate over a
``TRY_CAST`` that parsed none of the selected rows is not served as a figure.

``COALESCE(SUM(TRY_CAST(cost AS DOUBLE)), 0)`` over rows whose cost is ``TBC`` is 0:
"it cost nothing", one row, so rule 12 passes it (redteam D-014; D-015 without the
COALESCE is a NULL). Behind ``DMS_PARSE_COVERAGE`` (digit 1, default off) the statement
is counted once more with ``COUNT(<argument>)`` beside each such aggregate, and a non-empty
selection with no parsed input is refused ``no_parseable_value``.

Rig: the F-TBD-110 route rig (``test_impossible_filter_zero_01._ask``), with a text cost
column added before the ask. Every case posts ``POST /v1/chat/ask`` and asserts the
envelope (CLAUDE.md rules 10 and 10a): ``assert_envelope_valid``, badge, rendered text,
rows, values and ``sql_used``. No live model: the model SQL is planted. Each refusal case
also runs with the flag off and is served exactly as main serves it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from fastapi.testclient import TestClient
from test_impossible_filter_zero_01 import DOORS, R09_Q, _ask, _one

_PENDING = "Pending Co"
#: Two shipments whose cost was never keyed: 'TBC' and '-'. Everything else carries its
#: cost as text, some with a thousands separator.
_PENDING_ROWS = [("SH-950", "TBC"), ("SH-951", "-")]


def _text_costs(_client: TestClient, db: Path) -> None:
    con = duckdb.connect(str(db))
    try:
        con.execute("ALTER TABLE shipments ADD COLUMN IF NOT EXISTS cost_text VARCHAR")
        con.execute(
            "UPDATE shipments SET cost_text = CASE WHEN cost_myr >= 1000 "
            "THEN format('{:,.2f}', cost_myr) ELSE CAST(cost_myr AS VARCHAR) END"
        )
        for sid, cost in _PENDING_ROWS:
            con.execute(
                "INSERT INTO shipments (shipment_id, sku, destination_location_id, quantity_kg, "
                "status, cost_myr, carrier, cost_text) "
                "VALUES (?, 'SKU-ALPHA', 'WH-A', 100.0, 'DELAYED', NULL, ?, ?)",
                [sid, _PENDING, cost],
            )
    finally:
        con.close()


def _cost_ask(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    sql: str,
    *,
    on: bool = True,
    door: str = "generate",
) -> Any:
    if on:
        monkeypatch.setenv("DMS_PARSE_COVERAGE", "1")
    else:
        monkeypatch.delenv("DMS_PARSE_COVERAGE", raising=False)
    return _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[sql], door=door, before=_text_costs)


def _not_served(env: dict[str, Any], *, figure: Any) -> str:
    assert env["abstained"] is True, (env.get("badge"), env.get("rows"), env.get("text"))
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    assert env.get("sql_used") is None
    assert not env.get("drillthrough_token")
    text = str(env.get("text") or "")
    assert "no_parseable_value" in text, text
    assert f"n={figure}" not in text and f"is {figure}" not in text, text
    return text


def _served_as_main(env: dict[str, Any], truth: Any) -> None:
    """Flag off: served, the figure main serves, no new refusal."""
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] != "ABSTAIN"
    assert env["rows"] == [{"n": truth}], env["rows"]
    assert "no_parseable_value" not in json.dumps(env, default=str)


_TOTAL = (
    "SELECT COALESCE(SUM(TRY_CAST(REPLACE(cost_text, ',', '') AS DOUBLE)), 0) AS n "
    f"FROM shipments WHERE carrier = '{_PENDING}'"
)
_BARE = (
    "SELECT SUM(TRY_CAST(REPLACE(cost_text, ',', '') AS DOUBLE)) AS n "
    f"FROM shipments WHERE carrier = '{_PENDING}'"
)


# -- P1 (D-014): a total of nothing that parsed is not 0 -------------------------------


@pytest.mark.parametrize("door", DOORS)
def test_p1_a_coalesced_total_over_no_parsed_cost_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    asked = _cost_ask(monkeypatch, tmp_path, _TOTAL, door=door)
    assert _one(asked.db, _TOTAL) == 0  # what main serves
    text = _not_served(asked.env, figure=0)
    assert "The figure n reads cost_text through TRY_CAST" in text, text
    assert "none of the 2 selected rows holds a value that parses as DOUBLE" in text, text
    assert "TBC" not in text, text


def test_p1_flag_off_serves_as_main(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    asked = _cost_ask(monkeypatch, tmp_path, _TOTAL, on=False)
    _served_as_main(asked.env, 0.0)
    assert asked.executed == [_TOTAL]


# -- P2 (D-015): the same without COALESCE -----------------------------------------------


def test_p2_a_bare_total_over_no_parsed_cost_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = _cost_ask(monkeypatch, tmp_path, _BARE)
    assert _one(asked.db, _BARE) is None
    _not_served(asked.env, figure="None")
    assert _BARE not in asked.executed


# -- P3: one group with nothing parsed ------------------------------------------------


def test_p3_a_group_with_no_parsed_cost_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = (
        "SELECT carrier, COALESCE(SUM(TRY_CAST(REPLACE(cost_text, ',', '') AS DOUBLE)), 0) "
        "AS n FROM shipments GROUP BY carrier ORDER BY n DESC"
    )
    asked = _cost_ask(monkeypatch, tmp_path, sql)
    text = _not_served(asked.env, figure=0)
    assert "in at least one group, none of the 2 selected rows" in text, text


@pytest.mark.parametrize("agg", ["AVG", "MIN", "MAX"], ids=["avg", "min", "max"])
def test_other_aggregates_over_no_parsed_cost_are_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, agg: str
) -> None:
    sql = (
        f"SELECT {agg}(TRY_CAST(cost_text AS DOUBLE)) AS n "
        f"FROM shipments WHERE carrier = '{_PENDING}'"
    )
    asked = _cost_ask(monkeypatch, tmp_path, sql)
    _not_served(asked.env, figure="None")


# -- P4: controls that serve unchanged with the flag on --------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        # some rows parse: the total of what parsed (partial parse is a later disclosure)
        "SELECT COALESCE(SUM(TRY_CAST(REPLACE(cost_text, ',', '') AS DOUBLE)), 0) AS n "
        "FROM shipments",
        # no TRY_CAST at all
        f"SELECT COUNT(*) AS n FROM shipments WHERE carrier = '{_PENDING}'",
        # a numeric column, no cast
        "SELECT SUM(quantity_kg) AS n FROM shipments",
    ],
    ids=["some_parse", "count_star", "numeric_column"],
)
def test_p4_controls_serve(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str) -> None:
    asked = _cost_ask(monkeypatch, tmp_path, sql)
    truth = _one(asked.db, sql)
    assert truth
    env = asked.env
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert len(env["rows"]) == 1 and env["rows"][0]["n"] == pytest.approx(truth)
    assert asked.executed == [sql]


def test_p4_an_empty_selection_is_not_this_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No row selected: nothing went unparsed. Other gates own the empty case."""
    sql = (
        "SELECT COALESCE(SUM(TRY_CAST(cost_text AS DOUBLE)), 0) AS n FROM shipments "
        f"WHERE carrier = '{_PENDING}' AND status = 'IN_TRANSIT'"
    )
    asked = _cost_ask(monkeypatch, tmp_path, sql)
    assert "no_parseable_value" not in json.dumps(asked.env, default=str)


# -- the writer's repair to a figure that can be stated serves --------------------------


def test_a_repair_that_counts_what_parses_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DMS_INSIGHTS_CALL_CAP", "3")  # repair + second reading
    monkeypatch.setenv("DMS_PARSE_COVERAGE", "1")
    fixed = (
        "SELECT COUNT(TRY_CAST(REPLACE(cost_text, ',', '') AS DOUBLE)) AS n "
        f"FROM shipments WHERE carrier = '{_PENDING}'"
    )
    asked = _ask(
        monkeypatch,
        tmp_path,
        asked=R09_Q,
        planted=[_TOTAL, fixed],
        door="loop",
        before=_text_costs,
    )
    assert asked.executed[-1] == fixed
    assert _TOTAL not in asked.executed
    assert any("no_parseable_value" in s or "parses as DOUBLE" in s for s in asked.seen), asked.seen


# -- unit: what the check does not touch ------------------------------------------------


def test_unit_nothing_to_check_is_none(tmp_path: Path) -> None:
    from dms_executor.parse_coverage import no_parseable_value_reason

    db = tmp_path / "lake.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE t (c VARCHAR, k VARCHAR)")
    con.execute("INSERT INTO t VALUES ('TBC', 'a'), ('5', 'b')")
    con.close()
    assert no_parseable_value_reason("SELECT SUM(TRY_CAST(c AS DOUBLE)) FROM t", None) is None
    assert no_parseable_value_reason("SELECT COUNT(*) FROM t", db) is None
    assert (
        no_parseable_value_reason("SELECT SUM(TRY_CAST(c AS DOUBLE)) FROM t", db, grantable=["x"])
        is None
    )
    got = no_parseable_value_reason(
        "SELECT SUM(TRY_CAST(c AS DOUBLE)) AS s FROM t WHERE k = 'a'", db
    )
    assert got is not None and got.startswith("no_parseable_value:The figure s reads c"), got
    assert no_parseable_value_reason("SELECT SUM(TRY_CAST(c AS DOUBLE)) AS s FROM t", db) is None
    # a window aggregate and an aggregate inside a subquery are not this check's (v1)
    assert (
        no_parseable_value_reason(
            "SELECT SUM(TRY_CAST(c AS DOUBLE)) OVER () AS s FROM t WHERE k = 'a'", db
        )
        is None
    )
