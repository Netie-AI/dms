"""ID-LABEL-01 (F-TBD-100, #178): a grouped answer names the declared label it left out.

A2's arm (c) on 6762eead, rt08: "for each warehouse" served ``warehouse_id``
only (1 -> 8, 2 -> 4). The counts were right and unreadable. Here the same
shape on the ONTO-DERIVE-01 schools Space: the model's SQL groups schools by
``district_id`` and returns no district name.

* The Space declares ``name`` as the districts label (a steward-approved object
  item): the answer keeps its rows and figure, its text names the missing label
  ``bronze.public_districts.name``, and a suggestion asks again with names.
* SQL that already returns the name gets no note.
* A Space with no declared label is unchanged.

All through ``POST /v1/chat/ask`` with ``assert_envelope_valid`` (rules 10/10a).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_onto_derive_01 as od
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from dms_executor.space_ontology import set_ontology_store

RT08_Q = "How many schools are in each district?"
RT08_SQL = (
    f"SELECT district_id, COUNT(*) AS schools FROM {od.SCHOOLS} "
    "GROUP BY district_id ORDER BY district_id"
)
NAMED_SQL = (
    f"SELECT d.name AS district, COUNT(*) AS schools FROM {od.SCHOOLS} s "
    f"JOIN {od.DISTRICTS} d ON s.district_id = d.district_id "
    "GROUP BY d.name ORDER BY d.name"
)
LABEL = f"{od.DISTRICTS}.name"


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return od.make_minter(monkeypatch)


@pytest.fixture()
def store() -> Iterator[OntologyStore]:
    fresh = OntologyStore()
    prev = set_ontology_store(fresh)
    reset_ontology_data_store()
    try:
        yield fresh
    finally:
        set_ontology_store(prev)
        reset_ontology_data_store()


def _one_view(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_ONTO_FROM_DATA", "1")
    monkeypatch.setenv("DMS_ONTO_ONE_VIEW", "1")


def _declare_district_label(space_id: str) -> None:
    """A steward approves the districts object with ``name`` as its label."""
    data = ontology_data_store()
    stored = data.store_proposal(
        {
            "status": "proposed",
            "import_items": [
                {
                    "kind": "object",
                    "payload": {
                        "name": od.DISTRICTS,
                        "relation": od.DISTRICTS,
                        "key": ["district_id"],
                        "label": "name",
                    },
                }
            ]
        },
        created_by="steward",
        space_id=space_id,
    )
    assert stored["items"], stored
    for item in stored["items"]:
        assert data.approve(item["id"], actor="steward") is not None


def _rows(env: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [tuple(r.values()) for r in env["rows"]]


def test_a_declared_label_left_out_is_named_and_the_figure_stands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = od._space(tmp_path, monkeypatch, minter)
    _one_view(monkeypatch)
    _declare_district_label(rig.space_id)
    assert od._oracle(rig.lake, RT08_SQL) == [
        {"district_id": "1", "schools": 3},
        {"district_id": "2", "schools": 1},
    ]

    env = rig.ask(RT08_Q, {"query_sql": RT08_SQL, "plan_source": "ontology_plan"})

    assert_envelope_valid(env)
    # The right answer is still served, rows as the SQL returned them.
    assert env["abstained"] is False, (env["badge"], env.get("text"), env.get("assumptions"))
    assert rig.cortex.executed == [RT08_SQL]
    assert _rows(env) == [("1", 3), ("2", 1)]
    # The rendered text names the label it left out; a suggestion asks with names.
    text = str(env.get("text") or "")
    assert LABEL in text, text
    assert "district_id" in text
    assert f"id_label_missing: district_id -> {LABEL}" in env.get("assumptions", [])
    assert env["suggestions"][0] == f"{RT08_Q.rstrip('?')}, with the name of each district_id"


def test_sql_that_returns_the_label_gets_no_note(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = od._space(tmp_path, monkeypatch, minter)
    _one_view(monkeypatch)
    _declare_district_label(rig.space_id)

    env = rig.ask(RT08_Q, {"query_sql": NAMED_SQL, "plan_source": "ontology_plan"})

    assert_envelope_valid(env)
    assert env["abstained"] is False, (env["badge"], env.get("text"), env.get("assumptions"))
    assert sorted(_rows(env)) == [("North", 3), ("South", 1)]
    assert "North" in str(env.get("text") or "")
    assert LABEL not in str(env.get("text") or "")
    assert not any("id_label_missing" in str(a) for a in env.get("assumptions") or [])


def test_a_space_with_no_declared_label_is_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = od._space(tmp_path, monkeypatch, minter)
    _one_view(monkeypatch)

    env = rig.ask(RT08_Q, {"query_sql": RT08_SQL, "plan_source": "ontology_plan"})

    assert_envelope_valid(env)
    assert env["abstained"] is False, (env["badge"], env.get("text"), env.get("assumptions"))
    assert _rows(env) == [("1", 3), ("2", 1)]
    text = str(env.get("text") or "")
    assert "label" not in text and "Ask again with names" not in text, text
    assert not any("id_label_missing" in str(a) for a in env.get("assumptions") or [])
