# ruff: noqa: F811 - the imported fixtures are used by name
"""VQ-03 replay (salvage plan 2026-12-02 row 2b): a replayed verified query meets rule 16.

``maybe_verified_ask`` replays a stored statement at L0_CERTIFIED. Since #714
the replay runs the total guard, but not the Space join rule the generate
door runs (``space_ontology.unverified_join_reason``). So a stored statement
that joins on a link the lake no longer supports, on columns no link
declares, or with no link at all, served a wrong figure under the strongest
badge.

Now the replay resolves the Space ontology as the generate door does,
measures it on the lake, and runs the same join rule. A join that is not
verified abstains ``unverified_join:<why>`` with no rows and no figure, and the
stored statement never reaches Cortex submit. A store that cannot be read
proves no join: ``unverified_join:check_unavailable`` (as #706 on the
generate door). A verified join and a one-table statement still serve L0.

Every assertion is on the envelope from ``POST /v1/chat/ask`` (rules 10/10a).
Demo Spaces are not gated here: the generate door skips rule 16 for them on
main, and changing that is founder decision F2.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import test_onto_derive_01 as od
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from test_onto_derive_01 import minter, store  # noqa: F401 - fixtures

#: name -> stored SQL. Each one served L0_CERTIFIED at replay before the fix.
UNVERIFIED: dict[str, str] = {
    # The declared FK that verify() rejects: two enrollments name schools
    # that do not exist (the link a steward would revoke).
    "join_over_the_link_verify_rejects": od.BROKEN_SQL,
    # Columns no link declares: counts schools against the wrong district.
    "join_on_columns_no_link_declares": od.WRONG_JOIN_SQL,
    # The verified link, but the one side is summed after the join: fanned out
    # (each district id counted once per school, 5 for the true 3).
    "fan_trap_over_the_verified_link": (
        f"SELECT SUM(CAST(d.district_id AS INTEGER)) AS total FROM {od.SCHOOLS} s "
        f"JOIN {od.DISTRICTS} d ON s.district_id = d.district_id"
    ),
}
# A comma cross product is not here: lookup_verified_query already declines it
# on main, so it never replays (the ladder answers) and is not this hole.

SINGLE_Q = "VQ replay: how many schools are there?"
SINGLE_SQL = f"SELECT COUNT(*) AS school_count FROM {od.SCHOOLS}"

#: COVERAGE COST. Correct for the matched rows (2 enrollments name a school
#: that exists), but it joins over the link verify() rejects, so the rule
#: cannot prove it. It served L0 before; it now abstains.
COST_MATCHED_Q = "VQ replay: how many enrollments name a school that exists?"
COST_MATCHED_SQL = (
    f"SELECT COUNT(*) AS matched FROM {od.ENROLL} e "
    f"JOIN {od.SCHOOLS} s ON e.school_id = s.school_id"
)


def _register(rig: Any, question: str, sql: str) -> None:
    r = rig.client.post(
        "/v1/studio/verified-queries",
        json={"space_id": rig.space_id, "question": question, "sql": sql},
    )
    assert r.status_code == 200, r.text


def _ask(rig: Any, question: str) -> dict[str, Any]:
    r = rig.client.post(
        "/v1/chat/ask",
        json={"question": question, "space_id": rig.space_id, "session_id": "ses_vq_replay"},
    )
    assert r.status_code == 200, r.text
    env = r.json()
    assert_envelope_valid(env)
    return env


def _assert_abstained(env: dict[str, Any], rig: Any, sql: str, figure: Any) -> str:
    assert env["badge"] == "ABSTAIN", (env["badge"], env.get("text"), od._reasons(env))
    assert env["abstained"] is True
    assert env["rows"] == [] and env["values"] == []
    assert not env.get("drillthrough_token")
    assert env.get("route") != "verified_query", env.get("route")
    text = str(env.get("text") or "")
    shown = str(figure)
    if len(shown) > 1:
        assert not re.search(rf"(?<![\d.]){re.escape(shown)}(?![\d.])", text), (shown, text)
    assert sql not in rig.cortex.executed, "the stored statement reached Cortex submit"
    reasons = od._reasons(env) + " " + text
    assert "unverified_join:" in reasons, reasons
    return reasons


@pytest.mark.parametrize("name", sorted(UNVERIFIED))
def test_a_replayed_verified_query_over_an_unverified_join_abstains(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    sql = UNVERIFIED[name]
    rig = od._space(tmp_path, monkeypatch, minter)
    oracle = od._oracle(rig.lake, sql)
    assert oracle, name
    figure = next(iter(oracle[0].values()))
    question = f"VQ replay {name}?"
    _register(rig, question, sql)
    env = _ask(rig, question)
    _assert_abstained(env, rig, sql, figure)


def test_a_replay_whose_ontology_store_cannot_be_read_abstains_check_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    """A store that cannot be read proves no join (#706). COVERAGE COST: this is
    the verified join, which serves L0 when the store reads."""
    rig = od._space(tmp_path, monkeypatch, minter)
    _register(rig, od.VERIFIED_Q, od.VERIFIED_SQL)

    def _unreadable(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("ontology store offline")

    import dms_executor.space_ontology as space_ontology

    monkeypatch.setattr(space_ontology, "load_space_ontology", _unreadable)
    env = _ask(rig, od.VERIFIED_Q)
    reasons = _assert_abstained(env, rig, od.VERIFIED_SQL, 3)
    assert "unverified_join:check_unavailable" in reasons, reasons


def test_coverage_cost_a_correct_matched_row_count_over_the_rejected_link_abstains(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    """Named coverage cost: right for the matched rows, refused because the link
    it joins over fails verify(). The steward re-registers once the link holds."""
    rig = od._space(tmp_path, monkeypatch, minter)
    assert od._oracle(rig.lake, COST_MATCHED_SQL) == [{"matched": 2}]
    _register(rig, COST_MATCHED_Q, COST_MATCHED_SQL)
    env = _ask(rig, COST_MATCHED_Q)
    _assert_abstained(env, rig, COST_MATCHED_SQL, 2)


def test_a_replayed_verified_query_over_the_verified_link_still_serves_l0(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = od._space(tmp_path, monkeypatch, minter)
    truth = od._oracle(rig.lake, od.VERIFIED_SQL)
    assert truth == [{"school_count": 3}]
    _register(rig, od.VERIFIED_Q, od.VERIFIED_SQL)
    env = _ask(rig, od.VERIFIED_Q)
    assert env["badge"] == "L0_CERTIFIED", (env["badge"], env.get("text"), od._reasons(env))
    assert env["abstained"] is False
    assert env["rows"] == truth
    assert env["sql_used"] == od.VERIFIED_SQL
    assert re.search(r"(?<![\d.])3(?![\d.])", str(env["text"])), env["text"]
    assert od.VERIFIED_SQL in rig.cortex.executed


def test_a_replayed_one_table_verified_query_still_serves_l0(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = od._space(tmp_path, monkeypatch, minter)
    truth = od._oracle(rig.lake, SINGLE_SQL)
    assert truth == [{"school_count": 4}]
    _register(rig, SINGLE_Q, SINGLE_SQL)
    env = _ask(rig, SINGLE_Q)
    assert env["badge"] == "L0_CERTIFIED", (env["badge"], env.get("text"), od._reasons(env))
    assert env["abstained"] is False
    assert env["rows"] == truth
    assert env["sql_used"] == SINGLE_SQL
    assert re.search(r"(?<![\d.])4(?![\d.])", str(env["text"])), env["text"]
    assert SINGLE_SQL in rig.cortex.executed
