"""A steward-approved link reaches the ask path, whatever proposed it.

Only ``link-propose`` items were applied, and only under its flag, so a link
drafted by ``onto-propose-ai`` and approved by a steward was never used:
``credit_note.inv_ref`` to ``ar_invoice.invoice_no`` stayed "no confirmed link".
It still passes the same join gate, on the data as it is now.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import reset_cache, run_plain
from dms_executor.space_ontology import check_sql_against_space, load_space_ontology

SPACE = "0b8f9a52-6c3e-4f0a-9d59-0f4f3a1c2d10"
OTHER = "7d1c2b3a-1111-4222-8333-944455556666"
CN, INV = "bronze.erp_credit_note", "bronze.erp_ar_invoice"
SQL = f"SELECT SUM(c.amount) AS total FROM {CN} c JOIN {INV} i ON c.inv_ref = i.invoice_no"
CATALOG = {
    "tables": [
        {"schema": "bronze", "table": "erp_credit_note", "path": "x"},
        {"schema": "bronze", "table": "erp_ar_invoice", "path": "x"},
    ],
    "primary_keys": {CN: ["cn_no"], INV: ["invoice_no"]},
    "foreign_keys": [],
}


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    for flag in ("DMS_ONTO_LINK_PROPOSE", "DMS_ONTO_SPACE_SCOPE", "DMS_ONTO_PG"):
        monkeypatch.delenv(flag, raising=False)
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA bronze")
    con.execute(f"CREATE TABLE {INV} (invoice_no VARCHAR, total INTEGER)")
    con.execute(f"CREATE TABLE {CN} (cn_no VARCHAR, inv_ref VARCHAR, amount INTEGER)")
    con.execute(f"INSERT INTO {INV} VALUES ('A-1',100), ('A-2',200), ('A-3',300)")
    con.execute(f"INSERT INTO {CN} VALUES ('C-1','A-1',5), ('C-2','A-2',7)")
    con.close()
    monkeypatch.setattr(
        "dms_executor.space_ontology.stored_catalogs", lambda *_a, **_k: [CATALOG]
    )
    reset_ontology_data_store()
    reset_cache()
    yield db
    reset_ontology_data_store()
    reset_cache()


def _propose(source: str, *, space: str = SPACE, one_to_one: bool = True, **extra: Any) -> str:
    payload = {
        "name": f"ai:{CN}.inv_ref->{INV}.invoice_no",
        "from_object": CN,
        "from_columns": ["inv_ref"],
        "to_object": INV,
        "to_columns": ["invoice_no"],
        # The draft saw each invoice used once and said one-to-one, on a non-key column.
        "one_to_one": one_to_one,
        **extra,
    }
    stored = ontology_data_store().store_proposal(
        {
            "status": "proposed",
            "source": source,
            "import_items": [{"kind": "link", "payload": payload}],
        },
        created_by="11111111-1111-4111-8111-111111111111",
        space_id=space,
    )
    return str(stored["items"][0]["id"])


def _approve(item_id: str) -> None:
    assert ontology_data_store().approve(item_id, actor="steward") is not None


def _ask(db: Path) -> dict[str, Any]:
    def chat(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        call = {"name": "run_sql", "arguments": json.dumps({"sql": SQL})}
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "1", "type": "function", "function": call}],
        }
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}

    result = run_plain(
        "What do the credit notes against invoices total?",
        warehouse=db,
        grantable={CN, INV},
        dialect="duckdb",
        space_id=SPACE,
        chat=chat,
    )
    assert_envelope_valid(result["envelope"])
    return result


def _gate(db: Path) -> str | None:
    onto = load_space_ontology(SPACE)
    assert onto is not None
    return check_sql_against_space(SQL, onto, db)


@pytest.mark.parametrize("source", ["onto-propose-ai", "link-propose", "ontology-compile"])
def test_an_approved_link_is_used_whoever_proposed_it(lake: Path, source: str) -> None:
    item = _propose(source)
    before = _ask(lake)
    assert before["abstained"] is True and before["rows"] == [], before["rows"]
    assert _gate(lake) is not None

    _approve(item)

    after = _ask(lake)
    assert after["abstained"] is False, after["text"]
    assert after["rows"] == [{"total": 12}]
    assert after["envelope"]["badge"] != "ABSTAIN"
    assert _gate(lake) is None


def test_another_spaces_approval_is_not_used(lake: Path) -> None:
    _approve(_propose("onto-propose-ai", space=OTHER))
    result = _ask(lake)
    assert result["abstained"] is True and result["rows"] == [], result["rows"]
    assert _gate(lake) is not None


def test_an_approved_link_the_data_refutes_is_not_used(lake: Path) -> None:
    _approve(_propose("onto-propose-ai"))
    con = duckdb.connect(str(lake))
    con.execute(f"INSERT INTO {INV} VALUES ('A-1',900)")
    con.close()
    reset_cache()
    result = _ask(lake)
    assert result["abstained"] is True and result["rows"] == [], result["rows"]
    assert _gate(lake) is not None


def test_an_approved_link_needs_no_stored_catalog_for_the_plain_path(
    lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("dms_executor.space_ontology.stored_catalogs", lambda *_a, **_k: [])
    _approve(_propose("onto-propose-ai"))
    result = _ask(lake)
    assert result["rows"] == [{"total": 12}], result["text"]
