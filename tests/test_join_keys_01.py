"""ASKBACK-FIX-04: a join is served only on a key that must hold, all of it.

Two faults. A key equality inside ``OR`` or ``NOT`` passed the join gate, so a
cross join could be served as a figure. And a verified two-column key (currency
and month) could not be used at all. Assertions are on the rows and the envelope.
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
from dms_executor.plain_path import run_plain

_JOINED = "SELECT SUM(invoice.amount * fx.rate) AS total FROM invoice JOIN fx ON {on}"
_FULL = "invoice.cur = fx.cur AND invoice.mon = fx.mon"


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE invoice (inv VARCHAR, cur VARCHAR, mon VARCHAR, amount INTEGER)")
    con.execute("CREATE TABLE fx (cur VARCHAR, mon VARCHAR, rate INTEGER)")
    con.execute(
        "INSERT INTO invoice VALUES ('a','USD','01',10), ('b','USD','02',10), ('c','SGD','01',10)"
    )
    con.execute("INSERT INTO fx VALUES ('USD','01',4), ('USD','02',5), ('SGD','01',3)")
    con.close()
    link = SimpleNamespace(
        from_object="invoice",
        from_columns=["cur", "mon"],
        to_object="fx",
        to_columns=["cur", "mon"],
    )
    monkeypatch.setattr(
        "dms_executor.space_ontology.load_space_ontology",
        lambda *_a, **_k: SimpleNamespace(links={"invoice_fx": link}),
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
        "What is the total in ringgit?",
        warehouse=db,
        grantable={"invoice", "fx"},
        dialect="duckdb",
        space_id="sp-fx",
        chat=chat,
    )
    assert_envelope_valid(result["envelope"])
    return result


def test_every_column_of_a_two_column_key_joins(lake: Path) -> None:
    result = _run(lake, _JOINED.format(on=_FULL))
    assert result["abstained"] is False, result["text"]
    assert result["rows"] == [{"total": 120}]


@pytest.mark.parametrize(
    "on",
    [
        "invoice.cur = fx.cur",
        "invoice.mon = fx.mon",
        "invoice.cur = fx.cur OR invoice.mon = fx.mon",
        f"{_FULL} OR 1 = 1",
        f"NOT ({_FULL})",
        f"CASE WHEN {_FULL} THEN 1 ELSE 1 END = 1",
    ],
)
def test_part_of_a_key_or_an_optional_key_serves_no_figure(lake: Path, on: str) -> None:
    result = _run(lake, _JOINED.format(on=on))
    assert result["abstained"] is True, (on, result["rows"])
    assert result["rows"] == []
    assert result["envelope"]["badge"] == "ABSTAIN"


def test_a_key_that_is_not_unique_in_the_data_is_not_used(lake: Path) -> None:
    con = duckdb.connect(str(lake))
    con.execute("INSERT INTO fx VALUES ('USD','01',9)")
    con.close()
    result = _run(lake, _JOINED.format(on=_FULL))
    assert result["abstained"] is True, result["rows"]
    assert result["rows"] == []


@pytest.mark.parametrize(
    "on",
    [
        "fx.cur = invoice.cur OR 1 = 1",
        "NOT (fx.cur = invoice.cur)",
        "fx.cur = invoice.cur OR invoice.amount > 0",
    ],
)
def test_one_column_key_inside_or_or_not_serves_no_figure(
    lake: Path, monkeypatch: pytest.MonkeyPatch, on: str
) -> None:
    con = duckdb.connect(str(lake))
    con.execute("CREATE OR REPLACE TABLE fx (cur VARCHAR, rate INTEGER)")
    con.execute("INSERT INTO fx VALUES ('USD', 4), ('SGD', 3)")
    con.close()
    link = SimpleNamespace(
        from_object="invoice", from_columns=["cur"], to_object="fx", to_columns=["cur"]
    )
    monkeypatch.setattr(
        "dms_executor.space_ontology.load_space_ontology",
        lambda *_a, **_k: SimpleNamespace(links={"invoice_fx": link}),
    )
    assert _run(lake, _JOINED.format(on="fx.cur = invoice.cur"))["rows"] == [{"total": 110}]
    result = _run(lake, _JOINED.format(on=on))
    assert result["abstained"] is True, (on, result["rows"])
    assert result["rows"] == []
