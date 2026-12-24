"""PARSE-COVERAGE-01 (dms#947, TEXT-FIGURE-01 class B, P0 class): an aggregate over a
TRY_CAST that parsed no selected row is not served as a figure.

Red-team on main: "Total shipping cost to WH-E" ran
``COALESCE(SUM(TRY_CAST(REPLACE(cost_myr, ',', '') AS DOUBLE)), 0)`` where the only WH-E
row holds ``TBC``. It served 0.0, "it cost nothing" (D-014). Without COALESCE the one
NULL cell came back too (D-015). One row returns, so the zero-row rule never fired.

The clause-1 entry point probes such an aggregate and refuses ``no_parseable_value``.
PARSE-COVERAGE-02 (tests/test_text_money_947.py) turned the check on by default and widened
it: a figure that leaves out some of its filled cells is refused too, and a CTE, a subquery
or a window no longer hides one. ``DMS_PARSE_COVERAGE=0``: the check is not entered.

Rig: F-TBD-110's route rig (``test_impossible_filter_zero_01._ask``) with
``shipments.cost_myr`` rebuilt as the hand-keyed text a customer sheet holds. Every case
posts ``POST /v1/chat/ask`` and asserts the envelope (CLAUDE.md rules 10 and 10a):
``assert_envelope_valid`` (in ``_ask``), badge, rendered text, rows, values and
``sql_used``. Each of P1 to P4 runs with the flag on and off. No live model: the model
SQL is planted.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
from fastapi.testclient import TestClient
from test_impossible_filter_zero_01 import DOORS, _ask

FLAG = "DMS_PARSE_COVERAGE"

#: The cost as a hand-keyed sheet stores it, per destination. WH-D: nothing parses.
#: WH-A: some rows parse. WH-B and WH-C: every row parses.
_COSTS = {
    "WH-A": ("1,200.50", "TBC", "350"),
    "WH-B": ("2,310.50", "410", "95.25"),
    "WH-C": ("120", "1,000", "80"),
    "WH-D": ("TBC", "-", "TBC"),
}

_CAST = "TRY_CAST(REPLACE(cost_myr, ',', '') AS DOUBLE)"
_TO = "FROM shipments WHERE destination_location_id = '{}'"

#: P1 (D-014's shape): COALESCE turns "nothing parsed" into 0.
P1 = f"SELECT COALESCE(SUM({_CAST}), 0) AS total_cost_myr {_TO.format('WH-D')}"
#: P2 (D-015's shape): the same without COALESCE, one NULL cell.
P2 = f"SELECT SUM({_CAST}) AS total_cost_myr {_TO.format('WH-D')}"
#: P3: a GROUP BY where one group (WH-D) parses nothing.
P3 = (
    f"SELECT destination_location_id, SUM({_CAST}) AS total_cost_myr FROM shipments "
    "GROUP BY destination_location_id ORDER BY destination_location_id"
)
#: Some rows parse: 1,200.50 and 350 do, TBC does not. Until dms#947 was reopened this was a
#: control served as a total with nothing said about TBC. That is the defect, so it is held.
PARTIAL = f"SELECT COALESCE(SUM({_CAST}), 0) AS total_cost_myr {_TO.format('WH-A')}"
#: P4 controls, served unchanged with the flag on.
CONTROLS = {
    "every_row_parses": f"SELECT COALESCE(SUM({_CAST}), 0) AS total_cost_myr {_TO.format('WH-B')}",
    "no_try_cast": f"SELECT SUM(quantity_kg) AS total_kg {_TO.format('WH-D')}",
    "empty_selection": (
        f"SELECT COALESCE(SUM({_CAST}), 0) AS total_cost_myr {_TO.format('WH-D')} "
        "AND quantity_kg > 100000"
    ),
    "count_star": f"SELECT COUNT(*) AS n {_TO.format('WH-D')}",
}
_COST_Q = "What is the total shipping cost to WH-D?"
_BY_Q = "What is the total shipping cost per destination?"


def _text_costs(_client: TestClient, db: Path) -> None:
    """``shipments.cost_myr`` as hand-keyed text: ``TBC``, ``-``, ``1,200.50``."""
    con = duckdb.connect(str(db))
    try:
        con.execute("ALTER TABLE shipments ALTER cost_myr TYPE VARCHAR")
        ids = con.execute(
            "SELECT shipment_id, destination_location_id FROM shipments ORDER BY shipment_id"
        ).fetchall()
        seen: dict[str, int] = {}
        for sid, loc in ids:
            n = seen.get(loc, 0)
            seen[loc] = n + 1
            costs = _COSTS[loc]
            con.execute(
                "UPDATE shipments SET cost_myr = ? WHERE shipment_id = ?",
                [costs[n % len(costs)], sid],
            )
    finally:
        con.close()


def _rows(db: Path, sql: str) -> list[dict[str, Any]]:
    con = duckdb.connect(str(db), read_only=True)
    try:
        cur = con.execute(sql)
        cols = [str(c[0]) for c in cur.description or []]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    finally:
        con.close()


def _flag(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    if on:
        monkeypatch.delenv(FLAG, raising=False)
    else:
        monkeypatch.setenv(FLAG, "0")


def _not_entered(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Flag off: the probe must never run. Returns the calls it saw (none)."""
    import dms_executor.parse_coverage as pc

    calls: list[str] = []

    def _never(sql: str, *_a: Any, **_k: Any) -> None:
        calls.append(sql)
        raise AssertionError("PARSE-COVERAGE-01 entered with the flag off")

    monkeypatch.setattr(pc, "no_parseable_value_reason", _never)
    return calls


def _cost_ask(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    sql: str,
    *,
    asked: str = _COST_Q,
    door: str = "generate",
) -> Any:
    return _ask(monkeypatch, tmp_path, asked=asked, planted=[sql], door=door, before=_text_costs)


def _refused(env: dict[str, Any], *, output: str) -> str:
    """No figure, no row, no badge; the text names the output and the source column."""
    assert env["abstained"] is True, (env.get("badge"), env.get("rows"), env.get("text"))
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    assert env.get("sql_used") is None
    assert not env.get("drillthrough_token")
    text = str(env.get("text") or "")
    assert "no_parseable_value" in text, text
    assert f"The figure {output} reads shipments.cost_myr" in text, text
    # It echoes no value: neither the stored text nor a figure.
    for stored in ("TBC", "1,200.50", "2,310.50"):
        assert stored not in text, text
    assert "0.0" not in text and "There are" not in text, text
    return text


# -- P1 (D-014) and P2 (D-015) ---------------------------------------------------------


@pytest.mark.parametrize("flag_on", [True, False], ids=["flag_on", "flag_off"])
@pytest.mark.parametrize(("case", "sql"), [("P1", P1), ("P2", P2)])
def test_p1_p2_a_total_no_selected_row_parsed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: str, sql: str, flag_on: bool
) -> None:
    _flag(monkeypatch, flag_on)
    calls = [] if flag_on else _not_entered(monkeypatch)
    asked = _cost_ask(monkeypatch, tmp_path, sql)
    raw = _rows(asked.db, sql)
    # The defect's shape: one row, and no WH-D cost parses.
    assert raw == [{"total_cost_myr": 0.0 if case == "P1" else None}], raw
    assert _rows(asked.db, f"SELECT COUNT(*) AS n {_TO.format('WH-D')}")[0]["n"] > 0
    env = asked.env
    if flag_on:
        _refused(env, output="total_cost_myr")
        assert sql not in asked.executed
        return
    # Flag off: served exactly as main serves it (the defect stays visible), and the
    # probe was never entered.
    assert calls == []
    assert "no_parseable_value" not in str(env.get("text") or "")
    assert env["abstained"] is False, (env.get("badge"), env.get("text"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert env["rows"] == raw, env["rows"]
    assert env["sql_used"] == sql
    assert asked.executed == [sql]


def test_p1_flag_on_text_is_the_customer_sentence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _flag(monkeypatch, True)
    env = _cost_ask(monkeypatch, tmp_path, P1).env
    text = _refused(env, output="total_cost_myr")
    assert text == (
        "The figure total_cost_myr reads shipments.cost_myr, and no selected row holds a "
        "value there that reads as a number, so the figure would state an amount the data "
        "does not hold. No figure was returned. (gap: no_parseable_value)"
    ), text
    assumptions = [str(a) for a in env.get("assumptions") or []]
    assert any("no_parseable_value:" in a for a in assumptions), assumptions


# -- P3: a GROUP BY where one group parses nothing --------------------------------------


@pytest.mark.parametrize("flag_on", [True, False], ids=["flag_on", "flag_off"])
def test_p3_a_group_that_parsed_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flag_on: bool
) -> None:
    _flag(monkeypatch, flag_on)
    calls = [] if flag_on else _not_entered(monkeypatch)
    asked = _cost_ask(monkeypatch, tmp_path, P3, asked=_BY_Q)
    raw = _rows(asked.db, P3)
    by = {r["destination_location_id"]: r["total_cost_myr"] for r in raw}
    assert by["WH-D"] is None and all(by[k] is not None for k in ("WH-A", "WH-B", "WH-C"))
    env = asked.env
    if flag_on:
        text = _refused(env, output="total_cost_myr")
        assert "no selected row in at least one of its groups" in text, text
        assert P3 not in asked.executed
        return
    assert calls == []
    assert env["abstained"] is False, (env.get("badge"), env.get("text"))
    assert env["rows"] == raw
    assert env["sql_used"] == P3


# -- P4: controls, served unchanged ------------------------------------------------------


def _shown(env: dict[str, Any]) -> tuple[Any, ...]:
    return (
        env.get("badge"),
        env.get("abstained"),
        env.get("text"),
        env.get("rows"),
        env.get("values"),
        env.get("sql_used"),
    )


@pytest.mark.parametrize("name", sorted(CONTROLS))
def test_p4_controls_are_served_the_same_with_the_flag_on_and_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    sql = CONTROLS[name]
    _flag(monkeypatch, False)
    off = _cost_ask(monkeypatch, tmp_path / "off", sql)
    _flag(monkeypatch, True)
    on = _cost_ask(monkeypatch, tmp_path / "on", sql)
    raw = _rows(on.db, sql)
    for asked in (off, on):
        env = asked.env
        assert "no_parseable_value" not in str(env.get("text") or "")
        assert asked.executed == [sql]
        assert env["sql_used"] == sql
        assert env["rows"] == raw, env["rows"]
    assert _shown(on.env) == _shown(off.env)
    if name != "empty_selection":
        assert on.env["abstained"] is False, (on.env.get("badge"), on.env.get("text"))
    if name == "every_row_parses":
        assert raw[0]["total_cost_myr"] > 0


def test_a_total_that_leaves_one_cell_out_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _flag(monkeypatch, True)
    asked = _cost_ask(monkeypatch, tmp_path, PARTIAL)
    env = asked.env
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("text")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    assert "filled cells there could not be read as a number" in env["text"]
    assert "TBC" not in str(env)  # the reason is logged, so it quotes no cell
    assert PARTIAL not in asked.executed


def test_p4_no_try_cast_does_not_open_the_lake(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No TRY_CAST target: the probe costs nothing (no lake opened, no statement run)."""
    import dms_executor.parse_coverage as pc

    def _no_open(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("no target opens no lake")

    db = tmp_path / "lake.duckdb"
    duckdb.connect(str(db)).close()
    monkeypatch.setattr(pc, "connect_serving", _no_open)
    for sql in (CONTROLS["no_try_cast"], CONTROLS["count_star"]):
        assert pc.no_parseable_value_reason(sql, db) is None


# -- every door that runs clause 1 ------------------------------------------------------

#: P1 aliased ``n``: the rig's contract stub words its answer from column ``n``.
P1_N = P1.replace("AS total_cost_myr", "AS n")


@pytest.mark.parametrize("door", DOORS)
def test_p1_is_refused_on_every_door(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    _flag(monkeypatch, True)
    asked = _cost_ask(monkeypatch, tmp_path, P1_N, door=door)
    assert _rows(asked.db, P1_N) == [{"n": 0.0}]
    _refused(asked.env, output="n")
    assert P1_N not in asked.executed


def test_the_writer_gets_the_sentence_for_one_repair(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Extract loop: the refusal goes back to the writer; a repair that reads a column
    that parses is served."""
    _flag(monkeypatch, True)
    monkeypatch.setenv("DMS_INSIGHTS_CALL_CAP", "3")  # repair + second reading
    fixed = "SELECT COUNT(*) AS n " + _TO.format("WH-D")
    asked = _ask(
        monkeypatch,
        tmp_path,
        asked=_COST_Q,
        planted=[P1_N, fixed],
        door="loop",
        before=_text_costs,
    )
    assert any("The figure n reads shipments.cost_myr" in s for s in asked.seen[1:]), asked.seen
    env = asked.env
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["rows"] == _rows(asked.db, fixed)
    assert P1_N not in asked.executed
    assert asked.executed[-1] == fixed


# -- fail closed, and the flag reads digit 1 only ----------------------------------------


def test_a_probe_that_cannot_run_refuses(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import dms_executor.parse_coverage as pc

    _flag(monkeypatch, True)

    def _broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("lake will not open")

    monkeypatch.setattr(pc, "connect_serving", _broken)
    # A control that serves with a working probe: only the probe failing refuses it.
    asked = _cost_ask(monkeypatch, tmp_path, CONTROLS["every_row_parses"])
    env = asked.env
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("text")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    text = str(env.get("text") or "")
    assert "I could not check that the figure total_cost_myr reads values that parse" in text
    assert "no_parseable_value" in text, text
    assert CONTROLS["every_row_parses"] not in asked.executed


@pytest.mark.parametrize("raw", ["true", "1", "off", "", None])
def test_only_zero_turns_the_check_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, raw: str | None
) -> None:
    """The default flipped with dms#947: a wrong figure is not served unless asked for."""
    if raw is None:
        monkeypatch.delenv(FLAG, raising=False)
    else:
        monkeypatch.setenv(FLAG, raw)
    _refused(_cost_ask(monkeypatch, tmp_path, P1).env, output="total_cost_myr")


# -- the probe's reach: shapes counted, and the stated residuals ---------------------------


def _lake(tmp_path: Path) -> Path:
    db = tmp_path / "shapes.duckdb"
    con = duckdb.connect(str(db))
    try:
        con.execute(
            "CREATE TABLE shipments AS SELECT * FROM (VALUES "
            "('WH-A', '1,200.50', '2026-01-02'), ('WH-A', 'TBC', 'soon'), "
            "('WH-E', 'TBC', 'TBC'), ('WH-B', '-', '2026-03-04'), ('WH-C', '75', 'TBC')) "
            "t(destination_location_id, cost_myr, due)"
        )
    finally:
        con.close()
    return db


@pytest.mark.parametrize(
    ("sql", "refused"),
    [
        # Every aggregate kind, and the reads-as wording follows the cast type.
        ("SELECT AVG(TRY_CAST(cost_myr AS DOUBLE)) AS a FROM shipments "
         "WHERE destination_location_id = 'WH-E'", "a number"),
        ("SELECT MIN(TRY_CAST(due AS DATE)) AS d FROM shipments "
         "WHERE destination_location_id = 'WH-E'", "a date or time"),
        ("SELECT MAX(TRY_CAST(cost_myr AS DOUBLE)) AS m FROM shipments "
         "WHERE destination_location_id = 'WH-B'", "a number"),
        # The aggregate's own FILTER is its selection.
        ("SELECT SUM(TRY_CAST(cost_myr AS DOUBLE)) FILTER "
         "(WHERE destination_location_id = 'WH-E') AS e FROM shipments", "a number"),
        # SUM(DISTINCT ...) counts the same argument.
        ("SELECT SUM(DISTINCT TRY_CAST(cost_myr AS DOUBLE)) AS s FROM shipments "
         "WHERE destination_location_id = 'WH-E'", "a number"),
        # Parsed in one figure, not in the other: the second refuses.
        ("SELECT SUM(TRY_CAST(REPLACE(cost_myr, ',', '') AS DOUBLE)) AS ok, "
         "MAX(TRY_CAST(due AS DATE)) AS late FROM shipments "
         "WHERE destination_location_id = 'WH-C'", "a date or time"),
        # Parses somewhere, not under this aggregate's selection.
        ("SELECT SUM(TRY_CAST(REPLACE(cost_myr, ',', '') AS DOUBLE)) AS t FROM shipments "
         "WHERE destination_location_id = 'WH-B'", "a number"),
        # Served: every selected row parses; an empty selection; no TRY_CAST; COUNT.
        ("SELECT SUM(TRY_CAST(REPLACE(cost_myr, ',', '') AS DOUBLE)) AS t FROM shipments "
         "WHERE destination_location_id = 'WH-C'", None),
        ("SELECT SUM(TRY_CAST(cost_myr AS DOUBLE)) AS t FROM shipments "
         "WHERE destination_location_id = 'WH-Z'", None),
        ("SELECT COUNT(*) AS n FROM shipments", None),
        # COUNT of a cast is a figure too: 75 is counted and TBC is fairly not.
        ("SELECT COUNT(TRY_CAST(cost_myr AS DOUBLE)) AS n FROM shipments "
         "WHERE destination_location_id IN ('WH-C', 'WH-E')", None),
        # A window, a CTE and a subquery were stated residuals. They are read now.
        ("SELECT SUM(TRY_CAST(cost_myr AS DOUBLE)) OVER () AS w FROM shipments "
         "WHERE destination_location_id = 'WH-E'", "a number"),
        ("WITH c AS (SELECT SUM(TRY_CAST(cost_myr AS DOUBLE)) AS t FROM shipments "
         "WHERE destination_location_id = 'WH-E') SELECT t FROM c", "a number"),
        ("SELECT (SELECT SUM(TRY_CAST(cost_myr AS DOUBLE)) FROM shipments "
         "WHERE destination_location_id = 'WH-E') AS t", "a number"),
    ],
)
def test_the_probe_reads_each_shape(tmp_path: Path, sql: str, refused: str | None) -> None:
    from dms_executor.parse_coverage import no_parseable_value_reason

    got = no_parseable_value_reason(sql, _lake(tmp_path))
    if refused is None:
        assert got is None, got
        return
    assert got is not None and got.startswith("no_parseable_value:"), got
    assert f"reads as {refused}" in got and "shipments." in got, got
    assert "TBC" not in got and "1,200.50" not in got, got


def test_a_count_of_a_cast_that_missed_a_number_is_refused(tmp_path: Path) -> None:
    """It was listed as served. It counted 1 of the 2 costs: 1,200.50 is a number."""
    from dms_executor.parse_coverage import no_parseable_value_reason

    got = no_parseable_value_reason(
        "SELECT COUNT(TRY_CAST(cost_myr AS DOUBLE)) AS n FROM shipments", _lake(tmp_path)
    )
    assert got is not None and "1 cell there could not be compared as a number" in got, got


def test_an_ungranted_relation_is_left_to_the_grant_gate(tmp_path: Path) -> None:
    from dms_executor.parse_coverage import no_parseable_value_reason

    sql = (
        "SELECT SUM(TRY_CAST(cost_myr AS DOUBLE)) AS t FROM shipments "
        "WHERE destination_location_id = 'WH-E'"
    )
    db = _lake(tmp_path)
    assert no_parseable_value_reason(sql, db, grantable={"shipments"}) is not None
    assert no_parseable_value_reason(sql, db, grantable={"other"}) is None


def test_the_reason_is_a_named_gap() -> None:
    from dms_executor.gen_path_refuse import GAP_REASONS, customer_abstain_text
    from dms_executor.parse_coverage import REASON_NO_PARSEABLE_VALUE

    assert REASON_NO_PARSEABLE_VALUE in GAP_REASONS
    body = "The figure t reads shipments.cost_myr. No figure was returned."
    assert customer_abstain_text(f"{REASON_NO_PARSEABLE_VALUE}:{body}") == (
        f"{body} (gap: no_parseable_value)"
    )
