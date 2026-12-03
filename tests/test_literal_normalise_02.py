"""LITERAL-NORMALISE-01 PR-b (F-TBD-115, dms#892): the generative doors read a filter
literal in another spelling of one stored value as that value, and say so.

PR-a (#908) brought ``stated_values.normalise_filter_values`` to the readings, pick and
held-Yes doors. The first generate, the extract loop and the ladder still refused
``status = 'in-transit'`` with ``value_not_found`` (redteam B-058 shape), and the extract
loop spent the writer's one repair on it. Now the door's clause-1 check takes the
rewritten statement's refusal and the submit runs the rewritten statement, with the
read-as line in the text and a ``value_normalised:`` assumption. The PR-a rules are
unchanged: one stored value folds to the literal, no fold collision in the column, at
most 40 values, the mask passes, only the literal changes, exactness probe, re-gate.

Through ``POST /v1/chat/ask`` (rules 10 and 10a) on the F-TBD-110 rig: the model SQL
is planted, Cortex submit runs it on the lake. Free fakes only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
from fastapi.testclient import TestClient
from test_impossible_filter_zero_01 import R09_REF, _ask, _one

DOORS = ("generate", "loop")
ASKED = "how many shipments are in transit with DHL MY"
N3 = (
    "SELECT COUNT(*) AS n FROM shipments WHERE status = 'in-transit' AND carrier = 'DHL MY'"
)
N3_REF = R09_REF
N3_LINE = "I read 'in-transit' as IN_TRANSIT, the value stored in shipments.status."
M = "SELECT COUNT(*) AS n FROM shipments WHERE status = 'In Transit' AND carrier = 'DHL'"
ZERO_FOLD = (
    "SELECT COUNT(*) AS n FROM shipments WHERE status = 'cancelled' AND carrier = 'GDEX'"
)
ZERO_REF = "SELECT COUNT(*) AS n FROM shipments WHERE status = 'CANCELLED' AND carrier = 'GDEX'"
A1 = "SELECT COUNT(*) AS n FROM shipments WHERE status = 'In Transit'"


def _normalised(env: dict[str, Any]) -> list[str]:
    return [str(a) for a in env.get("assumptions") or [] if str(a).startswith("value_normalised:")]


def _served(env: dict[str, Any], truth: Any) -> str:
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert env["rows"] == [{"n": truth}], env["rows"]
    text = str(env.get("text") or "")
    assert "value_not_found" not in text, text
    assert f"n={truth}" in text, text
    return text


def _refused(env: dict[str, Any], *, column: str, listed: tuple[str, ...]) -> str:
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("text")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    text = str(env.get("text") or "")
    assert "value_not_found" in text and f"shipments.{column}" in text, text
    for value in listed:
        assert value in text, (value, text)
    assert "I read" not in text, text
    assert _normalised(env) == [], env.get("assumptions")
    return text


@pytest.mark.parametrize("door", DOORS)
def test_n3_a_folded_literal_is_served_with_its_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    asked = _ask(monkeypatch, tmp_path, asked=ASKED, planted=[N3], door=door)
    truth = _one(asked.db, N3_REF)
    assert truth > 0 and _one(asked.db, N3) == 0  # as written, the filter matches nothing
    env = asked.env
    text = _served(env, truth)
    assert N3_LINE in text, text
    assert _normalised(env) == ["value_normalised:shipments.status:in-transit->IN_TRANSIT"]
    assert "'IN_TRANSIT'" in str(env["sql_used"]) and "in-transit" not in str(env["sql_used"])
    assert asked.executed == [env["sql_used"]], asked.executed
    # A foldable miss costs no repair: no writer prompt carries the refusal. (The extract
    # loop asks twice for an exact statement too: once for SQL, once with the plan.)
    assert all("value_not_found" not in s and "matches no row" not in s for s in asked.seen)
    assert len(asked.seen) == (1 if door == "generate" else 2), len(asked.seen)


@pytest.mark.parametrize("door", DOORS)
def test_m_only_the_miss_that_does_not_fold_is_asked_about(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    env = _ask(monkeypatch, tmp_path, asked=ASKED, planted=[M], door=door).env
    text = _refused(env, column="carrier", listed=("DHL MY",))
    assert "shipments.status" not in text, text


@pytest.mark.parametrize("door", DOORS)
def test_z_a_folded_true_zero_still_serves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    asked = _ask(monkeypatch, tmp_path, asked=ASKED, planted=[ZERO_FOLD], door=door)
    assert _one(asked.db, ZERO_REF) == 0
    text = _served(asked.env, 0)
    assert "I read 'cancelled' as CANCELLED, the value stored in shipments.status." in text
    assert _normalised(asked.env) == ["value_normalised:shipments.status:cancelled->CANCELLED"]


@pytest.mark.parametrize("door", DOORS)
def test_c_an_exact_statement_has_no_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    asked = _ask(monkeypatch, tmp_path, asked=ASKED, planted=[R09_REF], door=door)
    text = _served(asked.env, _one(asked.db, R09_REF))
    assert "I read" not in text, text
    assert _normalised(asked.env) == []
    assert asked.env["sql_used"] == R09_REF


def _hand_keyed(_client: TestClient, db: Path) -> None:
    """A hand-keyed ``in-transit`` beside ``IN_TRANSIT``: the column folds two values."""
    con = duckdb.connect(str(db))
    try:
        con.execute(
            "UPDATE shipments SET status = 'in-transit' WHERE shipment_id = "
            "(SELECT MIN(shipment_id) FROM shipments WHERE status = 'IN_TRANSIT')"
        )
    finally:
        con.close()


@pytest.mark.parametrize("door", DOORS)
def test_a1_two_stored_spellings_are_not_guessed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    asked = _ask(monkeypatch, tmp_path, asked=ASKED, planted=[A1], door=door, before=_hand_keyed)
    text = _refused(asked.env, column="status", listed=("IN_TRANSIT", "in-transit"))
    for sql in (
        "SELECT COUNT(*) FROM shipments WHERE status = 'IN_TRANSIT'",
        "SELECT COUNT(*) FROM shipments WHERE status = 'in-transit'",
        "SELECT COUNT(*) FROM shipments WHERE status IN ('IN_TRANSIT', 'in-transit')",
    ):
        assert f"n={_one(asked.db, sql)}" not in text, (sql, text)


def test_ladder_a_climbed_statement_is_read_and_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The generate ladder's climb (``ClimbSession``): the first statement fails the
    checker, the repair writes a folded literal, and the climb serves the rewrite.
    The ladder rig calls ``maybe_generative_ask``, as ``test_ask_ladder_01`` does."""
    from dms_executor.envelope import assert_envelope_valid
    from test_ask_ladder_01 import _BAD, _arm, _names
    from test_ask_ladder_01 import _ask as _ladder_ask

    _arm(monkeypatch, flag="1", cap="4")
    db = tmp_path / "ladder.duckdb"
    # The demo warehouse stores shipments.status as in_transit (two rows: SH-100, SH-103).
    target, written = "in_transit", "IN-TRANSIT"
    folded = f"SELECT COUNT(*) AS n FROM shipments WHERE status = '{written}'"
    calls: list[dict[str, Any]] = []
    submitted: list[str] = []

    def compute(ctx: dict[str, Any]) -> dict[str, Any]:
        calls.append(dict(ctx))
        return _names(query_sql=_BAD if len(calls) == 1 else folded)

    env = _ladder_ask(db, compute, submitted, question="How many shipments are in transit?")
    assert env is not None
    assert_envelope_valid(env)
    assert env["abstained"] is False and env["badge"] == "L2_VALIDATED", env.get("text")
    assert len(submitted) == 1 and f"'{target}'" in submitted[0], submitted
    assert written not in submitted[0] and _BAD not in submitted, submitted
    assert env["sql_used"] == submitted[0]
    text = str(env["text"])
    assert f"I read '{written}' as {target}, the value stored in shipments.status." in text, text
    assert env["rows"] == [{"n": 2}], env["rows"]
    assert "n=2" in text, text
    assert f"value_normalised:shipments.status:{written}->{target}" in env["assumptions"]


# -- review fixes (Grok at 8458fe03) ----------------------------------------------------------

DOUBLED = (
    "SELECT SUM(CASE status WHEN 'in-transit' THEN 1 ELSE 0 END) + "
    "SUM(CASE status WHEN 'IN_TRANSIT' THEN 1 ELSE 0 END) AS n FROM shipments"
)


def test_vote_compares_the_folded_readings_not_two_zeros(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The extract loop's two readings fold to different stored values. As written both
    count 0 and would agree; folded they disagree, so neither figure is served."""
    asked = _ask(monkeypatch, tmp_path, asked=ASKED, planted=[N3, ZERO_FOLD], door="loop")
    a, b = _one(asked.db, N3_REF), _one(asked.db, ZERO_REF)
    assert a != b and _one(asked.db, N3) == 0 == _one(asked.db, ZERO_FOLD)
    env = asked.env
    assert env["badge"] != "L2_VALIDATED" or env["abstained"] is True, env.get("text")
    assert env["rows"] == [] and env["values"] == [], env["rows"]
    assert f"n={a}" not in str(env.get("text") or ""), env.get("text")


@pytest.mark.parametrize("door", DOORS)
def test_a_stored_value_already_written_is_not_read_twice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    """Folding 'in-transit' beside a written 'IN_TRANSIT' would add one value twice."""
    asked = _ask(monkeypatch, tmp_path, asked=ASKED, planted=[DOUBLED], door=door)
    once = _one(asked.db, "SELECT COUNT(*) AS n FROM shipments WHERE status = 'IN_TRANSIT'")
    text = _refused(asked.env, column="status", listed=("IN_TRANSIT",))
    assert f"n={2 * once}" not in text, text


def test_a_read_statement_is_regated_as_a_rewrite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The folded statement takes the rewrite gates (join rule, total guard); the
    statement as written, unread, does not need them again."""
    import dms_executor.generative_ask as ga

    seen: list[str] = []

    def gate(sql: str, **_kw: Any) -> str | None:
        seen.append(sql)
        return "join_unverified:review-test"

    monkeypatch.setattr(ga, "rewritten_sql_reason", gate)
    folded = _ask(monkeypatch, tmp_path / "f", asked=ASKED, planted=[N3]).env
    assert folded["abstained"] is True and folded["rows"] == [], folded.get("text")
    assert any("'IN_TRANSIT'" in s for s in seen), seen
    seen.clear()
    exact = _ask(monkeypatch, tmp_path / "e", asked=ASKED, planted=[R09_REF]).env
    assert exact["abstained"] is False and exact["badge"] == "L2_VALIDATED", exact.get("text")
    assert seen == [], seen


def test_a_rewrite_that_drops_the_filter_drops_its_line(tmp_path: Path) -> None:
    """A later rewrite (qualifier repair, qualifier AI) keeps only the reads it still
    filters on, so the text never says 'I read' for a filter the served SQL lacks."""
    from dms_executor.demo_warehouse import ensure_demo_warehouse
    from dms_executor.generative_ask import _reads_in
    from dms_executor.stated_values import normalise_filter_values
    from test_impossible_filter_zero_01 import _live_encodings

    db = ensure_demo_warehouse(tmp_path / "w.duckdb")
    _live_encodings(db)
    norm = normalise_filter_values(N3, db)
    assert norm.refusal is None and len(norm.reads) == 1, norm
    assert _reads_in(norm.sql, norm.reads) == norm.reads
    dropped = "SELECT COUNT(*) AS n FROM shipments WHERE carrier = 'DHL MY'"
    assert _reads_in(dropped, norm.reads) == ()
