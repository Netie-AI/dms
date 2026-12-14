"""SILENT-CAPS-01 (dms#762), ontology-proposal slice.

``onto_propose`` keeps the first ``MAX_TABLES`` granted tables and the first
``MAX_COLUMNS`` columns of each before the model drafts. The cut was silent: the
steward saw a proposal with no word that tables or columns never reached the
model. Now the ``POST /v1/ontology/data/propose`` payload carries ``capped``
with the cut table names and, per table, the cut column count and first names,
and the stored version's provenance keeps the same. No cap value changes.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from dms_core.control_plane.onto_data import reset_ontology_data_store
from test_onto_propose_e2e_01 import CANARY_EMAIL, CANARY_NAME, DRAFT, _app


@pytest.fixture(autouse=True)
def _reset_store() -> Iterator[None]:
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


def _propose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from fastapi.testclient import TestClient

    app, space_id = _app(tmp_path / "caps.duckdb", monkeypatch, [])
    sent: list[dict[str, Any]] = []

    def fake_ov(url: str, headers: dict[str, str], body: dict[str, Any]) -> Any:
        sent.append(body)
        return DRAFT

    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", fake_ov)
    res = TestClient(app).post("/v1/ontology/data/propose", params={"space_id": space_id})
    assert res.status_code == 200, res.text
    return res.json(), sent


def test_no_cut_means_no_capped_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proposal, _sent = _propose(tmp_path, monkeypatch)
    assert proposal["status"] == "proposed", proposal
    assert "capped" not in proposal


def test_the_proposal_names_the_tables_and_columns_the_caps_kept_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dms_executor.onto_propose as op

    monkeypatch.setattr(op, "MAX_TABLES", 1)
    monkeypatch.setattr(op, "MAX_COLUMNS", 2)
    proposal, sent = _propose(tmp_path, monkeypatch)
    assert proposal["status"] == "proposed", proposal
    capped = proposal["capped"]

    # One of the two granted tables never reached the model, and it is named.
    tables = capped["tables"]
    assert tables["cap"] == 1
    assert tables["count"] == 1
    (cut_table,) = tables["names"]
    assert cut_table in {"bronze.orders", "bronze.customers"}
    kept_table = ({"bronze.orders", "bronze.customers"} - {cut_table}).pop()
    wire = json.dumps(sent)
    assert cut_table not in wire
    assert kept_table in wire

    # The kept table lost its columns past the second, and they are named.
    by_table = capped["columns"]["by_table"]
    assert capped["columns"]["cap"] == 2
    assert [entry["table"] for entry in by_table] == [kept_table]
    entry = by_table[0]
    assert entry["count"] >= 1
    assert entry["first"]
    assert len(entry["first"]) == min(entry["count"], op.CAPPED_SHOWN)
    for name in entry["first"]:
        assert f'"{name}"' not in wire  # a cut column was not sent

    # Names only, never a cell value.
    for cell in (CANARY_EMAIL, CANARY_NAME, "Bob Stone", "North"):
        assert cell not in json.dumps(capped)

    # The stored version keeps the same record for the steward's review.
    from dms_core.control_plane.onto_data import ontology_data_store

    version = ontology_data_store()._versions[proposal["version_id"]]  # in-memory store
    assert version.provenance["capped"] == capped
