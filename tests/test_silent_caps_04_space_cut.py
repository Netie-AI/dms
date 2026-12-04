"""SILENT-CAPS-01 (dms#762), Space-ontology slice.

``budget_space_block`` keeps a Space's ontology inside Cortex's caller-ontology
limits (``WIRE_MAX_BYTES``, ``WIRE_MAX_LINKS``). What it cuts is marked to
Cortex only as ``space_truncated: true``, which reached no envelope: the user
could not tell that objects or links never reached the model. Now the
``POST /v1/chat/ask`` envelope carries ``space_ontology_cut`` with the count and
the first names per kind. Cortex is sent exactly what it was sent before. The
DMS join rule still reads the whole ontology. No cap value changes.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor.manifest import ManifestMinter
from dms_executor.space_ontology import budget_space_block, space_block_cut
from test_onto_derive_01 import (
    DISTRICTS,
    ENROLL,
    GOOD_LINK,
    SCHOOLS,
    VERIFIED_Q,
    VERIFIED_SQL,
    _multiset,
    _oracle,
    _space,
    minter,  # noqa: F401 - fixture
    store,  # noqa: F401 - fixture
)

PAYLOAD = {"query_sql": VERIFIED_SQL, "plan_source": "ontology_plan"}


def test_cut_names_match_what_the_budget_dropped() -> None:
    space = {
        "objects": {f"bronze.t{i}": {"key": [f"id_{i}"]} for i in range(30)},
        "links": {
            f"fk_{i}": {"from": f"bronze.t{i}", "to": "bronze.t0", "cardinality": "many_to_one"}
            for i in range(30)
        },
        "measures": {},
        "verified": True,
    }
    whole = budget_space_block(space, used=0)
    assert "space_truncated" not in whole
    assert space_block_cut(space, whole) == {}

    import dms_executor.space_ontology as so

    small = dict(space)
    old = so.WIRE_MAX_LINKS
    so.WIRE_MAX_LINKS = 4
    try:
        sent = budget_space_block(small, used=0)
    finally:
        so.WIRE_MAX_LINKS = old
    assert sent["space_truncated"] is True
    cut = space_block_cut(space, sent)
    assert "objects" not in cut
    assert cut["links"]["count"] == 26
    assert cut["links"]["first"] == [f"fk_{i}" for i in range(4, 14)]
    assert not set(cut["links"]["first"]) & set(sent["links"])


def test_served_answer_names_the_link_cortex_never_saw(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,  # noqa: F811
    store: OntologyStore,  # noqa: F811
) -> None:
    rig = _space(tmp_path, monkeypatch, minter)
    whole = rig.ask(VERIFIED_Q, PAYLOAD)
    assert whole["badge"] == "L2_VALIDATED", whole.get("text")
    assert "space_ontology_cut" not in whole
    assert rig.cortex.insights[-1]["ontology"]["links"]
    assert "space_truncated" not in rig.cortex.insights[-1]["ontology"]

    monkeypatch.setattr("dms_executor.space_ontology.WIRE_MAX_LINKS", 0)
    env = rig.ask(VERIFIED_Q, PAYLOAD)
    sent = rig.cortex.insights[-1]["ontology"]
    assert sent["links"] == {}
    assert sent["space_truncated"] is True
    assert set(sent["objects"]) == {SCHOOLS, DISTRICTS, ENROLL}

    # The same served answer: the join rule still reads the whole ontology.
    oracle = _oracle(rig.lake, VERIFIED_SQL)
    assert env["badge"] == whole["badge"]
    assert env["abstained"] is False
    assert _multiset(env["rows"]) == _multiset(oracle)
    assert env.get("text") == whole.get("text")
    assert "school_count=3" in str(env.get("text") or "")

    # And it names what Cortex was not sent.
    assert env["space_ontology_cut"] == {"links": {"count": 1, "first": [GOOD_LINK]}}
