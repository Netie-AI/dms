"""F-TBD-94 (hr09): a pack metric Insights ranked is not this Space's gap.

A2's FDE HR arm: "New hires per month from January to June 2026." abstained
with ``unknown_measure: no measure named 'expired_last_month'``. Insights ranks
its own pack metrics (``expired_last_month``, ``active_alerts``) even for a
``source: space`` body, and ``ranking_missing_metric_gap`` named the first one
the Space lacks. On a non-demo Space that ranking is noise: the ask falls
through to the AI ladder. The demo Space keeps the named refusal.
Asserted on ``POST /v1/chat/ask`` (rules 10/10a) on the ONTO-DERIVE-01 rig.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import dms_executor
import pytest
import test_onto_derive_01 as od
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor.demo_warehouse import ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.generative_ask import load_verified_ontology, maybe_generative_ask
from dms_executor.manifest import ManifestMinter
from dms_executor.ontology import demo_ontology
from dms_executor.space_ontology import set_ontology_store

HR09_Q = "New hires per month from January to June 2026."
PACK_IDS = ("expired_last_month", "active_alerts")
DEMO_FINANCE = "cccccccc-cccc-cccc-cccc-cccccccccccc"


def _rank(*metric_ids: str) -> dict[str, Any]:
    """Insights as hr09 saw it: no SQL, a ranking of pack metrics."""
    return {
        "ok": False,
        "status": "REFUSE",
        "phase": "generate",
        "generative": {"ok": False, "sql": None, "climb": {"final": "UNARMED"}},
        "ontology": {
            "ok": True,
            "metrics": [
                {"id": mid, "importance": {"rank": i + 1}} for i, mid in enumerate(metric_ids)
            ],
        },
        "values": [],
    }


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return od.make_minter(monkeypatch)


@pytest.fixture()
def store() -> Iterator[OntologyStore]:
    fresh = OntologyStore()
    prev = set_ontology_store(fresh)
    try:
        yield fresh
    finally:
        set_ontology_store(prev)


def test_a_non_demo_space_does_not_name_a_pack_metric(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    real = dms_executor.load_space_ontology

    def _with_a_measure(space_id: str) -> Any:
        # The Space declares a measure of its own, as the FDE HR Space does.
        onto = real(space_id)
        assert onto is not None
        onto.add_measure("school_count", od.SCHOOLS, "COUNT(*)")
        return onto

    monkeypatch.setattr(dms_executor, "load_space_ontology", _with_a_measure)
    rig = od._space(tmp_path, monkeypatch, minter)
    env = rig.ask(HR09_Q, _rank(*PACK_IDS))

    assert_envelope_valid(env)
    shown = json.dumps(env)
    for mid in PACK_IDS:
        assert mid not in shown, (env.get("text"), env.get("assumptions"))
    assert "unknown_measure" not in shown
    # Nothing was invented: no rows, no green badge on a miss.
    assert rig.cortex.executed == []
    assert env["rows"] == [] and env["values"] == []
    assert env["badge"] != "GREEN"


def _ledger_ok(_payload: dict[str, Any]) -> Any:
    return SimpleNamespace(entry_id="led_hr09", hash="hash_hr09_not_entry")


def _submit_trap(sql: str) -> Any:
    raise AssertionError(f"demo missing-metric path executed SQL: {sql[:80]}")


@pytest.mark.parametrize("space_id", [None, DEMO_FINANCE])
def test_the_demo_space_still_names_the_ranked_metric(
    tmp_path: Path, space_id: str | None
) -> None:
    db = tmp_path / "hr09_demo.duckdb"
    ensure_demo_warehouse(db)
    onto = load_verified_ontology(db, demo_ontology(db))
    env = maybe_generative_ask(
        "What is profit by location_code?",
        warehouse=db,
        grantable={"inventory", "locations", "transactions", "suppliers"},
        compute=lambda _c: _rank("cq_gross_profit"),
        submit=_submit_trap,
        ledger_append=_ledger_ok,
        ontology=onto,
        bind_on_miss=False,
        dialect="duckdb",
        space_id=space_id,
    )
    assert env is not None
    assert_envelope_valid(env)
    assert env["badge"] == "ABSTAIN" and env["abstained"] is True
    assert env["rows"] == []
    assert "unknown_measure" in str(env["text"])
    assert "cq_gross_profit" in str(env["text"])
