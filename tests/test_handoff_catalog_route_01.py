"""F-TBD-108 (dms#284 CONNECT-ASK-02): the handoff ask-back reads the approved items.

A2's FDE arm (c) at 109bab5b: 15 ask-backs said "This Space has no approved
measure" on Spaces with 26 and 61 approved items. The Space catalog was read
from the derived source catalog only, never the steward-approved onto_data
items, and a database landing has no derived catalog. #792 (F-TBD-92) fixed
the read. #831's route test stubs the catalog builder, and #792's test calls
``live_ask`` directly, so nothing drove the real read through the route.

Here the real store, the real loader and the real catalog builder run behind
POST /v1/chat/ask. Only the derived catalog is set (none, or one without the
approved measure). Asserted on the envelope with ``assert_envelope_valid``
and on the rendered text (rules 10/10a). No model call, no figure.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_connect_ask_03 as ca3
from dms_core.control_plane.onto_data import (
    ontology_data_store,
    reset_ontology_data_store,
    store_proposal,
)
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from dms_executor.ontology import ObjectType, Ontology
from test_insights_no_sql_01 import _rig
from test_onto_derive_01 import _oracle, make_minter

MEASURE = "order_total"
OTHER_SPACE = "5a0f7c3e-0000-4000-8000-0000000000c1"
OTHER_MEASURE = "other_space_secret_total"


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return make_minter(monkeypatch)


@pytest.fixture(autouse=True)
def _store(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DMS_ONTO_FROM_DATA", "1")
    monkeypatch.setenv("DMS_ONTO_SPACE_SCOPE", "1")
    monkeypatch.delenv("DMS_ONTO_PG", raising=False)
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


def _approve(space_id: str, relation: str, key: str, measure: str) -> None:
    """One object and one measure on it, stored and approved as ``onto_propose`` drafts them."""
    body = {
        "status": "proposed",
        "served": False,
        "source": "onto_propose",
        "vendor_sha": "onto-propose-02/v1",
        "import_items": [
            {
                "kind": "object",
                "payload": {
                    "name": relation,
                    "relation": relation,
                    "key": [key],
                    "label": relation.split(".")[-1],
                    "attributes": [],
                },
            },
            {
                "kind": "measure",
                "payload": {
                    "name": measure,
                    "grain": relation,
                    "expression": "SUM(amount)",
                    "description": f"{measure}, drafted",
                },
            },
        ],
    }
    stored = store_proposal(body, created_by="steward", space_id=space_id, tenant_id="")
    assert stored["status"] == "proposed", stored
    assert ontology_data_store().approve_version(stored["version_id"], "steward") > 0


def _derived_without_the_measure() -> Ontology:
    """A derived source catalog for the Space: the table, no approved measure."""
    return Ontology(objects={ca3.ORDERS: ObjectType(ca3.ORDERS, ca3.ORDERS, ("order_id",))})


@pytest.mark.parametrize("one_view", ["1", None])
@pytest.mark.parametrize("landing", ["database", "derived_without_measure"])
def test_handoff_ask_back_offers_the_approved_measure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    one_view: str | None,
    landing: str,
) -> None:
    if one_view is None:
        monkeypatch.delenv("DMS_ONTO_ONE_VIEW", raising=False)
    else:
        monkeypatch.setenv("DMS_ONTO_ONE_VIEW", one_view)
    rig = _rig(tmp_path, monkeypatch, minter)
    assert rig.space_id
    derived = None if landing == "database" else _derived_without_the_measure()
    for target in (
        "dms_executor.space_ontology.load_space_ontology",
        "dms_executor.load_space_ontology",
    ):
        monkeypatch.setattr(target, lambda _s, store=None, _d=derived: _d)
    _approve(rig.space_id, ca3.ORDERS, "order_id", MEASURE)
    _approve(OTHER_SPACE, "bronze.ledger", "entry_id", OTHER_MEASURE)
    monkeypatch.setattr("dms_executor.maybe_generative_ask", lambda *_a, **_k: None)

    env: dict[str, Any] = rig.ask(ca3.ONE_TABLE_Q, {})

    assert_envelope_valid(env)
    assert env["abstained"] is True, (env.get("badge"), env.get("text"))
    assert env["rows"] == [] and env["values"] == []
    text = str(env.get("text") or "")
    assert "no approved measure" not in text, text
    assert "no_declared_measure" not in text, text
    assert env.get("abstain_reason") == "space_catalog", (env.get("abstain_reason"), text)
    assert text.startswith("space_catalog."), text
    assert MEASURE in text, text
    assert env.get("suggestions") == [MEASURE]
    assert OTHER_MEASURE not in text and OTHER_MEASURE not in str(env.get("suggestions"))
    truth = _oracle(rig.lake, ca3.ONE_TABLE_SQL)[0]["total"]
    assert not re.search(rf"\b{truth}\b", text), text
