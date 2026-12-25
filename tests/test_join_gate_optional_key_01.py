"""A key that need not hold is no join key, on both join gates.

The contract-ask gate (``space_ontology.unverified_join_reason``) already refused
these; this pins it. The plain gate read through ``COALESCE``, so
``coalesce(child.k, parent.k) = parent.k`` passed as the key and every child row
with no key matched every parent row.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.ontology import LinkType, Ontology
from dms_executor.plain_path import run_plain
from dms_executor.space_ontology import unverified_join_reason

_KEY = "credit_note.inv_ref = invoice.invoice_no"
_SQL = "SELECT SUM(credit_note.amount) AS total FROM credit_note JOIN invoice ON {on}"
_COLUMNS = {
    "credit_note": {"cn_no", "inv_ref", "amount"},
    "invoice": {"invoice_no", "amount"},
}


def _onto() -> Ontology:
    onto = Ontology()
    onto.add_object("invoice", "invoice", ["invoice_no"])
    onto.add_object("credit_note", "credit_note", ["cn_no"])
    onto.add_link("cn_inv", "credit_note", ["inv_ref"], "invoice", ["invoice_no"])
    link = onto.links["cn_inv"]
    onto.links["cn_inv"] = LinkType(
        link.name,
        link.from_object,
        link.from_columns,
        link.to_object,
        link.to_columns,
        "many_to_one",
        1,
        False,
    )
    return onto


def test_the_plain_key_passes_the_contract_gate() -> None:
    assert unverified_join_reason(_SQL.format(on=_KEY), _onto(), [], columns_of=_COLUMNS) is None


@pytest.mark.parametrize(
    "on",
    [
        f"{_KEY} OR 1 = 1",
        f"{_KEY} OR credit_note.amount > 0",
        f"NOT ({_KEY})",
        f"NOT NOT ({_KEY})",
        f"({_KEY}) = FALSE",
        f"({_KEY}) IS FALSE",
        f"CASE WHEN {_KEY} THEN TRUE ELSE TRUE END",
        f"COALESCE({_KEY}, TRUE)",
        "COALESCE(credit_note.inv_ref, invoice.invoice_no) = invoice.invoice_no",
        f"{_KEY} AND (credit_note.amount > 0 OR invoice.amount > 0)",
    ],
)
def test_the_contract_gate_refuses_a_key_that_need_not_hold(on: str) -> None:
    why = unverified_join_reason(_SQL.format(on=on), _onto(), [], columns_of=_COLUMNS)
    assert why is not None and why.startswith("unverified_join:"), (on, why)


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE invoice (invoice_no VARCHAR, amount INTEGER)")
    con.execute("CREATE TABLE credit_note (cn_no VARCHAR, inv_ref VARCHAR, amount INTEGER)")
    con.execute("INSERT INTO invoice VALUES ('i1', 100), ('i2', 200), ('i3', 300)")
    con.execute("INSERT INTO credit_note VALUES ('c1','i1',5), ('c2',NULL,7)")
    con.close()
    link = SimpleNamespace(
        from_object="credit_note",
        from_columns=["inv_ref"],
        to_object="invoice",
        to_columns=["invoice_no"],
    )
    monkeypatch.setattr(
        "dms_executor.space_ontology.load_space_ontology",
        lambda *_a, **_k: SimpleNamespace(links={"cn_inv": link}),
    )
    yield db


def _run(db: Path, sql: str) -> dict[str, Any]:
    def chat(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        call = {"name": "run_sql", "arguments": json.dumps({"sql": sql})}
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "1", "type": "function", "function": call}],
        }
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}

    result = run_plain(
        "What do the credit notes total?",
        warehouse=db,
        grantable={"invoice", "credit_note"},
        dialect="duckdb",
        space_id="sp-cn",
        chat=chat,
    )
    assert_envelope_valid(result["envelope"])
    return result


def test_the_plain_key_is_served(lake: Path) -> None:
    result = _run(lake, _SQL.format(on=_KEY))
    assert result["rows"] == [{"total": 5}], result["text"]


@pytest.mark.parametrize(
    "on",
    [
        "COALESCE(credit_note.inv_ref, invoice.invoice_no) = invoice.invoice_no",
        "invoice.invoice_no = COALESCE(credit_note.inv_ref, invoice.invoice_no)",
    ],
)
def test_a_key_with_a_column_fallback_serves_no_figure(lake: Path, on: str) -> None:
    result = _run(lake, _SQL.format(on=on))
    assert result["abstained"] is True, (on, result["rows"])
    assert result["rows"] == []
    assert result["envelope"]["badge"] == "ABSTAIN"
