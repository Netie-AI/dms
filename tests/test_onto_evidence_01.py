"""ONTO-EVIDENCE-01: proposed keys and links from data. No wrong link is ever served."""

from __future__ import annotations

import sys
from pathlib import Path

import duckdb
import pytest
from dms_executor import link_evidence, space_ontology

sys.path.insert(0, str(Path(__file__).resolve().parent / "onto_lab"))


def _derive(tmp_path, tables: dict[str, str], keys=None, fks=(), flag="1", monkeypatch=None):
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA bronze")
    for name, select in tables.items():
        con.execute(f'CREATE TABLE bronze."{name}" AS {select}')
    con.close()
    catalog = {
        "source": "t",
        "tables": [
            {
                "schema": "bronze",
                "table": t,
                "path": f"bronze.{t}",
                "source_table": t,
                "truncated": False,
            }
            for t in tables
        ],
        "primary_keys": {f"bronze.{t}": k for t, k in (keys or {}).items()},
        "foreign_keys": [
            {
                "name": f"{a}_{b}_to_{c}",
                "from_table": f"bronze.{a}",
                "from_column": b,
                "to_table": f"bronze.{c}",
                "to_column": d,
            }
            for a, b, c, d in fks
        ],
    }
    monkeypatch.setenv(link_evidence.FLAG, flag)
    body, violations = space_ontology.derive_and_verify(catalog, warehouse=db)
    failed = {v.subject for v in violations}
    served = {
        (v["from"][7:], v["from_columns"][0], v["to"][7:], v["to_columns"][0])
        for n, v in body["links"].items()
        if v["cardinality"] == "many_to_one" and n not in failed
    }
    return body, served


SHOP = {
    "customers": "SELECT i AS customer_id, 'C' || i AS customer_name FROM range(1, 21) t(i)",
    "orders": "SELECT i AS order_id, 1 + i % 20 AS customer_id, DATE '2026-01-01' AS ordered_on "
    "FROM range(1, 101) t(i)",
}


def test_undeclared_keys_and_link_are_proven_from_the_rows(tmp_path, monkeypatch):
    body, served = _derive(tmp_path, SHOP, monkeypatch=monkeypatch)
    assert served == {("orders", "customer_id", "customers", "customer_id")}
    assert body["objects"]["bronze.orders"]["key"] == ["order_id"]
    assert body["links"]["orders_customer_id_to_customers"]["basis"] == "evidence"


def test_flag_off_leaves_the_declared_catalog_alone(tmp_path, monkeypatch):
    body, served = _derive(tmp_path, SHOP, flag="0", monkeypatch=monkeypatch)
    assert served == set() and body["objects"] == {}
    assert "steward_questions" not in body and "column_facts" not in body


def test_a_declared_link_on_coinciding_numbers_is_held_and_asked(tmp_path, monkeypatch):
    tables = dict(
        SHOP, parcels="SELECT i AS parcel_id, 1 + i % 50 AS order_id FROM range(1, 61) t(i)"
    )
    keys = {"customers": ["customer_id"], "orders": ["order_id"], "parcels": ["parcel_id"]}
    body, served = _derive(
        tmp_path,
        tables,
        keys,
        [("parcels", "order_id", "customers", "customer_id")],
        monkeypatch=monkeypatch,
    )
    # 1..50 is not inside 1..20, and the narrower lie below is.
    assert ("parcels", "order_id", "customers", "customer_id") not in served
    tables["parcels"] = "SELECT i AS parcel_id, 1 + i % 15 AS order_id FROM range(1, 61) t(i)"
    (tmp_path / "b").mkdir()
    body, served = _derive(
        tmp_path / "b",
        tables,
        keys,
        [("parcels", "order_id", "customers", "customer_id")],
        monkeypatch=monkeypatch,
    )
    assert ("parcels", "order_id", "customers", "customer_id") not in served
    assert any("parcels.order_id" in q["question"] for q in body["steward_questions"])


@pytest.mark.parametrize("column", ["seats", "seat_seq"])
def test_a_count_or_a_sequence_is_never_a_link(tmp_path, monkeypatch, column):
    """Held-out round 1: ``seats`` joined to ``seat_id`` and ``coupon_seq`` to its own table."""
    tables = {
        "seat_assignments": "SELECT i AS seat_id, 'u' || i AS holder FROM range(1, 201) t(i)",
        "plan_changes": f"SELECT i AS change_id, 3 + i % 30 AS {column} FROM range(1, 61) t(i)",
    }
    _, served = _derive(tmp_path, tables, monkeypatch=monkeypatch)
    assert served == set()


def test_a_table_is_never_linked_to_itself_on_a_guess(tmp_path, monkeypatch):
    tables = {"coupons": "SELECT i AS coupon_id, 1 + i % 3 AS coupon_ref FROM range(1, 41) t(i)"}
    _, served = _derive(tmp_path, tables, monkeypatch=monkeypatch)
    assert served == set()


def test_a_column_holding_two_kinds_of_key_is_asked_about(tmp_path, monkeypatch):
    tables = {
        "orders": "SELECT 'O' || i AS order_no FROM range(1, 51) t(i)",
        "invoices": "SELECT 'V' || i AS invoice_no FROM range(1, 51) t(i)",
        "payments": "SELECT i AS payment_id, CASE WHEN i % 2 = 0 THEN 'O' || i ELSE 'V' || i END "
        "AS ref FROM range(1, 41) t(i)",
    }
    body, served = _derive(tmp_path, tables, monkeypatch=monkeypatch)
    assert not [s for s in served if s[0] == "payments"]
    assert any("two things" in q["question"] for q in body["steward_questions"])


@pytest.mark.parametrize("company", ["warehouse", "saas", "startup", "fnb", "lcc", "fsc"])
def test_lab_companies_serve_no_wrong_link(company, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "verify"))
    import onto_lab

    for variant in ("declared", "nokeys", "lies"):
        result = onto_lab.score(company, variant, True)
        assert result["wrong_served"] == [], (company, variant)


def test_a_word_inside_a_glued_landed_name_is_not_a_link(tmp_path, monkeypatch):
    """A connector lands ``SalesVisits`` as ``public_salesvisits``: "sales" is not its name."""
    tables = {
        "public_salesvisits": "SELECT i AS visit_id, 'n' || i AS note FROM range(1, 41) t(i)",
        "public_orders": 'SELECT i AS order_id, 1 + i % 8 AS "salesRepId" FROM range(1, 61) t(i)',
    }
    _, served = _derive(tmp_path, tables, monkeypatch=monkeypatch)
    assert not [s for s in served if s[1] == "salesRepId"]
