"""ONTO-DRIFT-01: an approved item whose table or column is gone is stale.

PROVIDER: none. No model call. A small DuckDB lake and hand-written approved
items; the lake is then changed under them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import onto_drift
from dms_executor.generative_ask import cached_verify_violations, load_verified_ontology
from dms_executor.onto_drift import stale_items, stale_of


def _row(
    item_id: str, kind: str, payload: dict[str, Any], status: str = "approved"
) -> dict[str, Any]:
    return {"id": item_id, "version_id": "v1", "kind": kind, "payload": payload, "status": status}


def _items() -> list[dict[str, Any]]:
    return [
        _row(
            "o-cust",
            "object",
            {"name": "customer", "relation": "customers", "key": ["customer_id"]},
        ),
        _row(
            "o-ord",
            "object",
            {
                "name": "order",
                "relation": "orders",
                "key": ["order_id"],
                "attributes": [{"name": "amount"}],
            },
        ),
        _row("o-reg", "object", {"name": "region", "relation": "regions", "key": ["region_id"]}),
        _row(
            "l-ord-cust",
            "link",
            {
                "name": "order_customer",
                "from_object": "order",
                "from_columns": ["customer_id"],
                "to_object": "customer",
                "to_columns": ["customer_id"],
            },
        ),
        _row(
            "l-cust-reg",
            "link",
            {
                "name": "customer_region",
                "from_object": "customer",
                "from_columns": ["region_id"],
                "to_object": "region",
                "to_columns": ["region_id"],
            },
        ),
        _row(
            "m-rev", "measure", {"name": "revenue", "grain": "order", "expression": "SUM(amount)"}
        ),
        _row("m-regs", "measure", {"name": "regions", "grain": "region", "expression": "COUNT(*)"}),
    ]


def _lake(tmp_path: Path) -> Path:
    path = tmp_path / "lake.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE regions (region_id INTEGER)")
    con.execute("INSERT INTO regions VALUES (1), (2)")
    con.execute("CREATE TABLE customers (customer_id INTEGER, region_id INTEGER)")
    con.execute("INSERT INTO customers VALUES (10, 1), (11, 2)")
    con.execute("CREATE TABLE orders (order_id INTEGER, customer_id INTEGER, amount DOUBLE)")
    con.execute("INSERT INTO orders VALUES (100, 10, 5.0), (101, 11, 7.0)")
    con.close()
    return path


def _sql(path: Path, statement: str) -> None:
    con = duckdb.connect(str(path))
    con.execute(statement)
    con.close()


LIVE = {
    "regions": {"region_id"},
    "customers": {"customer_id", "region_id"},
    "orders": {"order_id", "customer_id", "amount"},
}


def _by_id(found: list[onto_drift.StaleItem]) -> dict[str, str]:
    return {s.item_id: s.reason for s in found}


def test_nothing_is_stale_when_the_lake_matches() -> None:
    assert stale_items(_items(), LIVE) == []


def test_a_dropped_table_stales_its_object_and_what_hangs_off_it() -> None:
    live = {k: v for k, v in LIVE.items() if k != "regions"}
    found = _by_id(stale_items(_items(), live))
    assert found == {
        "o-reg": "table regions is gone",
        "l-cust-reg": "object region is stale: table regions is gone",
        "m-regs": "object region is stale: table regions is gone",
    }


def test_a_dropped_link_column_stales_the_link_only() -> None:
    live = dict(LIVE, customers={"customer_id"})
    assert _by_id(stale_items(_items(), live)) == {
        "l-cust-reg": "column customers.region_id is gone"
    }


def test_a_dropped_key_or_attribute_column_stales_the_object() -> None:
    live = dict(LIVE, orders={"order_id", "customer_id"})
    found = _by_id(stale_items(_items(), live))
    assert found["o-ord"] == "column orders.amount is gone"
    assert found["l-ord-cust"].startswith("object order is stale")
    assert found["m-rev"].startswith("object order is stale")
    assert "o-cust" not in found


def test_case_of_table_and_column_names_is_not_drift() -> None:
    live = {
        "REGIONS": {"Region_ID"},
        "Customers": {"CUSTOMER_ID", "REGION_ID"},
        "orders": LIVE["orders"],
    }
    assert stale_items(_items(), live) == []


def test_an_unreadable_lake_calls_nothing_stale() -> None:
    assert stale_items(_items(), {}) == []


def test_a_relation_that_is_not_one_plain_table_is_left_to_verify() -> None:
    items = [
        _row("o-q", "object", {"name": "q", "relation": "(SELECT 1 AS id)", "key": ["id"]}),
        _row("o-s", "object", {"name": "s", "relation": "other.things", "key": ["id"]}),
    ]
    assert stale_items(items, LIVE) == []


def test_revoked_and_proposed_items_are_not_reported() -> None:
    items = [
        _row(
            "o-x", "object", {"name": "x", "relation": "nowhere", "key": ["id"]}, status="revoked"
        ),
        _row(
            "o-y", "object", {"name": "y", "relation": "nowhere", "key": ["id"]}, status="proposed"
        ),
    ]
    assert stale_items(items, LIVE) == []


@pytest.fixture()
def _from_data(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_ONTO_FROM_DATA", "1")
    monkeypatch.delenv("DMS_ONTO_VERIFY_MEMO", raising=False)
    monkeypatch.setattr(onto_drift, "_approved_for_ask", _items)
    from dms_executor.ontology import Ontology

    real = Ontology.from_store.__func__  # type: ignore[attr-defined]

    def _from_store(cls: type, items: Any = None, **kwargs: Any) -> Any:
        return real(cls, _items() if items is None else items, **kwargs)

    monkeypatch.setattr(Ontology, "from_store", classmethod(_from_store))


def test_ask_path_serves_the_rest_and_names_the_stale_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _from_data: None
) -> None:
    lake = _lake(tmp_path)
    _sql(lake, "DROP TABLE regions")

    # Without the check the whole ontology fails to measure and nothing says why.
    monkeypatch.delenv("DMS_ONTO_DRIFT", raising=False)
    off = load_verified_ontology(lake, space_id="space-1")
    assert off is not None
    assert stale_of(off) == ()
    assert "region" in off.objects
    assert not (off.verified and cached_verify_violations(off) == [])

    monkeypatch.setenv("DMS_ONTO_DRIFT", "1")
    on = load_verified_ontology(lake, space_id="space-1")
    assert on is not None
    assert {s.item_id for s in stale_of(on)} == {"o-reg", "l-cust-reg", "m-regs"}
    assert {s.reason for s in stale_of(on)} == {
        "table regions is gone",
        "object region is stale: table regions is gone",
    }
    assert "region" not in on.objects
    assert set(on.objects) == {"customer", "order"}
    assert "revenue" in on.measures and "regions" not in on.measures
    assert on.verified and cached_verify_violations(on) == []
    # The figure the kept part gives is still the lake's figure.
    compiled = on.compile("revenue")
    assert compiled
    con = duckdb.connect(str(lake), read_only=True)
    assert con.execute(compiled.sql).fetchall() == [(12.0,)]
    con.close()


def test_ask_path_with_no_drift_is_the_same_ontology(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _from_data: None
) -> None:
    lake = _lake(tmp_path)
    monkeypatch.delenv("DMS_ONTO_DRIFT", raising=False)
    off = load_verified_ontology(lake, space_id="space-1")
    monkeypatch.setenv("DMS_ONTO_DRIFT", "1")
    on = load_verified_ontology(lake, space_id="space-1")
    assert off is not None and on is not None
    assert stale_of(on) == ()
    assert on.describe() == off.describe()
    assert on.verified and off.verified
