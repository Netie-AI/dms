"""F-TBD-79 (#541): the Space catalog Cortex receives holds the steward-approved draft.

A2, arm (c) at 328cdfa4, hr16: 28 drafted items were approved, and the
ask still said "This Space has no approved measure". With
``DMS_SPACE_CATALOG`` on, the catalog signed onto the session at bind was
read from the derived source catalogs only. The approved onto_data objects
and measures, which the ask path itself reads, never reached it, and a
database landing has no derived catalog at all.

These tests run the real catalog loader. The ask goes through
``Executor.live_ask`` with a fake Cortex that hands off, and they assert the
wire catalog and the envelope the asker sees: the approved measure is
offered, "no approved measure" is not said, and another Space's approved
measure is in neither.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from cortex_client.models import AskResponse
from dms_core.control_plane.onto_data import (
    ontology_data_store,
    reset_ontology_data_store,
    store_proposal,
)
from dms_executor import Executor
from dms_executor.space_catalog_manifest import (
    catalog_prompt,
    load_space_catalog_ontology,
)
from test_space_catalog_01 import _Fake, _minter, _wire

SPACE = "5a0f7c3e-0000-4000-8000-0000000000b1"
OTHER = "5a0f7c3e-0000-4000-8000-0000000000a1"
EMP, DEPT = "bronze.main_employees", "bronze.main_departments"
MEASURE = "headcount"
OTHER_MEASURE = "other_space_secret_total"


def _draft(objects: list[tuple[str, str]], measure: str, grain: str) -> dict[str, Any]:
    """A version shaped as ``onto_propose`` stores it (``import_items``)."""
    items: list[dict[str, Any]] = [
        {
            "kind": "object",
            "payload": {"name": t, "relation": t, "key": [k], "label": t[12:], "attributes": []},
        }
        for t, k in objects
    ]
    if len(objects) == 2:
        (child, _), (parent, pkey) = objects
        items.append(
            {
                "kind": "link",
                "payload": {
                    "name": f"ai:{child}.{pkey}->{parent}.{pkey}",
                    "from_object": child,
                    "from_columns": [pkey],
                    "to_object": parent,
                    "to_columns": [pkey],
                    "one_to_one": False,
                },
            }
        )
    items.append(
        {
            "kind": "measure",
            "payload": {
                "name": measure,
                "grain": grain,
                "expression": "COUNT(*)",
                "description": f"{measure}, drafted",
            },
        }
    )
    return {
        "status": "proposed",
        "served": False,
        "source": "onto_propose",
        "vendor_sha": "onto-propose-02/v1",
        "import_items": items,
    }


def _approve(space_id: str, body: dict[str, Any]) -> None:
    stored = store_proposal(body, created_by="steward", space_id=space_id, tenant_id="")
    assert stored["status"] == "proposed", stored
    assert ontology_data_store().approve_version(stored["version_id"], "steward") > 0


@pytest.fixture(autouse=True)
def _flags(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in (
        "DMS_SPACE_CATALOG",
        "DMS_ONTO_FROM_DATA",
        "DMS_ONTO_ONE_VIEW",
        "DMS_ONTO_SPACE_SCOPE",
    ):
        monkeypatch.setenv(name, "1")
    monkeypatch.delenv("DMS_ONTO_PG", raising=False)
    # A database landing: no derived catalog is stored for the Space.
    monkeypatch.setattr(
        "dms_executor.space_ontology.load_space_ontology", lambda _s, store=None: None
    )
    monkeypatch.setattr("dms_executor.load_space_ontology", lambda _s, store=None: None)
    reset_ontology_data_store()
    _approve(SPACE, _draft([(EMP, "emp_id"), (DEPT, "dept_id")], MEASURE, EMP))
    ledger = "bronze.main_ledger"
    _approve(OTHER, _draft([(ledger, "entry_id")], OTHER_MEASURE, ledger))
    yield
    reset_ontology_data_store()


def test_an_approved_draft_reaches_cortex_and_the_asker(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Fake()

    def _ask(_req: Any) -> AskResponse:
        return AskResponse(
            answer="the metric chooser is not armed, so it cannot be served directly",
            abstained=True,
            badge="reconfirm",
            route="reconfirm",
            space_catalog_handoff="generative",
            audit_id="aud-f79",
        )

    fake.ask = _ask  # type: ignore[attr-defined]
    exe = Executor(cortex=fake, minter=_minter(monkeypatch))  # type: ignore[arg-type]
    monkeypatch.setattr(exe, "grantable_tables", lambda space_id=None: [EMP, DEPT])
    monkeypatch.setattr("dms_executor.maybe_generative_ask", lambda *_a, **_k: None)

    env = exe.live_ask("What is Engineering's attrition?", space_id=SPACE, session_id="ses_f79")

    wire = _wire(fake.submits[0])["space_catalog"]
    assert [m["name"] for m in wire["measures"]] == [MEASURE]
    assert {o["name"] for o in wire["objects"]} == {EMP, DEPT}
    assert [link["from_object"] for link in wire["links"]] == [EMP]
    assert OTHER_MEASURE not in catalog_prompt(wire)

    text = str(env.get("text") or "")
    assert "no approved measure" not in text, text
    assert "no_declared_measure" not in text, text
    assert MEASURE in text, text
    assert env["suggestions"] == [MEASURE]
    assert env["values"] == [] and env["rows"] == []
    assert OTHER_MEASURE not in text and OTHER_MEASURE not in str(env["suggestions"])


def test_the_loader_reads_the_approved_items_of_this_space_only() -> None:
    onto = load_space_catalog_ontology(SPACE)
    assert onto is not None
    assert set(onto.objects) == {EMP, DEPT}
    assert set(onto.measures) == {MEASURE}
    other = load_space_catalog_ontology(OTHER)
    assert other is not None and set(other.measures) == {OTHER_MEASURE}


def test_one_view_off_still_reads_the_approved_items(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_ONTO_ONE_VIEW", raising=False)
    onto = load_space_catalog_ontology(SPACE)
    assert onto is not None and set(onto.measures) == {MEASURE}


def test_from_data_off_reads_the_derived_catalog_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DMS_ONTO_FROM_DATA", raising=False)
    assert load_space_catalog_ontology(SPACE) is None  # no derived catalog stored
