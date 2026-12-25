"""F-TBD-56 (dms#523): a pii mark approved in one Space still guards every Space.

#610 scoped ``approved_items(space_id)`` to the asking Space plus tenant-wide
items (``DMS_ONTO_SPACE_SCOPE=1``). That also dropped a ``pii`` item approved
in another Space. A pii mark names a physical ``relation.column`` - the data,
not a Space's view of it - so with the mark gone, Space A's generated SQL could
select a column a steward in Space B marked personal, and no pii abstain fired.

Asserted on the ask envelope (rule 10a): Space A's question over the marked
column abstains, submits nothing, and the value is not in the answer.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.envelope import assert_envelope_valid
from dms_executor.generative_ask import maybe_generative_ask
from dms_executor.ontology import Ontology

SPACE_A = "11111111-1111-4111-8111-111111111111"
SPACE_B = "22222222-2222-4222-8222-222222222222"
EMAIL = "ada@example.com"
SQL = "SELECT email FROM customers"


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


def _objects() -> dict[str, Any]:
    return {
        "status": "proposed",
        "served": False,
        "terms": [
            {
                "name": "Customer",
                "table": "customers",
                "description": "customer",
                "key": ["id"],
                "attributes": [{"source_column": "id"}, {"source_column": "email"}],
            }
        ],
    }


def _pii() -> dict[str, Any]:
    return {
        "status": "proposed",
        "served": False,
        "pii": [{"name": "customer_email", "relation": "customers", "column": "email"}],
    }


def _approve(store: Any, body: dict[str, Any], space: str, **kw: Any) -> None:
    stored = store.store_proposal(body, created_by="steward", space_id=space, **kw)
    assert store.approve_version(stored["version_id"], "steward") == len(stored["items"])


def _ask(tmp_path: Path, space: str) -> tuple[dict[str, Any] | None, list[str]]:
    path = tmp_path / "pii.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE customers (id INTEGER, email VARCHAR)")
    con.execute("INSERT INTO customers VALUES (1, ?)", [EMAIL])
    con.close()
    submitted: list[str] = []

    def submit(statement: str) -> Any:
        submitted.append(statement)
        handle = duckdb.connect(str(path))
        try:
            cur = handle.execute(statement)
            cols = [str(c[0]) for c in (cur.description or [])]
            rows = [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
        finally:
            handle.close()
        return SimpleNamespace(ok=True, status="ok", run_id="run_pii", output={"rows": rows})

    onto = Ontology()
    onto.verified = True
    env = maybe_generative_ask(
        "What is the customer's email?",
        warehouse=path,
        grantable={"customers"},
        compute=lambda _ctx: {"query_sql": SQL},
        submit=submit,
        ledger_append=lambda _payload: SimpleNamespace(entry_id="led", hash="h"),
        ontology=onto,
        dialect=SERVING_DIALECT,
        demo_gate=False,
        space_id=space,
        session_id="ses_pii_scope",
    )
    return env, submitted


def test_a_pii_mark_from_another_space_still_abstains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_ONTO_SPACE_SCOPE", "1")
    monkeypatch.setenv("DMS_DEF_VALIDATE", "1")
    monkeypatch.delenv("DMS_ONTO_PG", raising=False)
    monkeypatch.delenv("DMS_CLOOP_B", raising=False)
    store = ontology_data_store()
    _approve(store, _objects(), SPACE_A)  # Space A owns the object
    _approve(store, _pii(), SPACE_B)  # a steward in Space B marked the column

    kinds = {row["kind"] for row in store.approved_items(SPACE_A)}
    assert "pii" in kinds  # main dropped it here

    env, submitted = _ask(tmp_path, SPACE_A)
    assert env is not None
    assert_envelope_valid(env)
    assert env["abstained"] is True
    assert env["badge"] == "ABSTAIN"
    assert submitted == []
    assert EMAIL not in str(env.get("text") or "")
    assert not env.get("rows")


def test_other_kinds_stay_scoped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_ONTO_SPACE_SCOPE", "1")
    monkeypatch.delenv("DMS_ONTO_PG", raising=False)
    store = ontology_data_store()
    _approve(store, _objects(), SPACE_B)
    _approve(store, _pii(), SPACE_B)
    kinds = [row["kind"] for row in store.approved_items(SPACE_A)]
    assert kinds == ["pii"]  # Space B's object is still not Space A's
