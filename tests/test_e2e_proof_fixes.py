"""Unit checks for bugs found on the live HTTP API proof run.

CTE aliases were treated as workbook sheets (F32), ISO date cells were not
row-backed year tokens, people-map owner questions were demoted as PII, and
YYYYMM literals in SQL/filenames missed the year pad.

E2E-LAND-01 gates: a year taken from a date cell must not back a measure
figure; YYYYMM/YYYYMMDD in a non-date column is not a year filter; a strict
unverified join must not pass because plausible_links is non-empty and
``_evaluate_join_and_union`` returned no error from fewer than two physical
tables.
"""

from __future__ import annotations

import datetime
from decimal import Decimal
from typing import Any

import pytest
from dms_executor.envelope import (
    _all_time_year_pad,
    _sql_cited_labels,
    _year_in_filename,
    _year_in_sql,
)
from dms_executor.plain_figures import first_unbacked_literal
from dms_executor.reconfirm import direct_abstain_reason


def test_cte_alias_is_not_a_cited_sheet_label() -> None:
    sql = (
        "WITH johor_sales AS ("
        "  SELECT sku, SUM(units) AS units FROM sales_db.orders WHERE region = 'Johor' GROUP BY sku"
        ") "
        "SELECT s.sku, i.on_hand, s.units "
        "FROM johor_sales s "
        "JOIN bronze.johor_inventory i ON i.sku = s.sku"
    )
    cited = [c.lower() for c in _sql_cited_labels(sql)]
    assert "johor_sales" not in cited
    assert any(c.endswith("orders") or c == "sales_db.orders" for c in cited)
    assert any("johor_inventory" in c for c in cited)


def test_year_in_sql_accepts_yyyymm_literal() -> None:
    assert _year_in_sql("SELECT * FROM bronze.orders WHERE yyyymm = 202303", "2023")
    assert _year_in_sql(
        "WHERE order_date BETWEEN DATE '2023-03-01' AND DATE '2023-03-31'", "2023"
    )
    assert not _year_in_sql("WHERE yyyymm = 202403", "2023")


def test_year_in_filename_accepts_date_suffixes() -> None:
    assert _year_in_filename("orders_202303.csv", "2023")
    assert _year_in_filename("orders_2023-03.csv", "2023")
    assert _year_in_filename("orders_apr2023.xlsx", "2023")
    assert _year_in_filename("orders_2023_q1.csv", "2023")
    assert not _year_in_filename("orders_202403.csv", "2023")


_DATE_ROWS = [
    {"order_date": datetime.date(2023, 3, 15), "total": Decimal("12.50")},
    {"order_date": datetime.date(2023, 4, 1), "total": Decimal("8.00")},
]


def test_iso_date_cells_back_year_literals() -> None:
    text = "Orders in 2023 total 20.50."
    assert first_unbacked_literal(text, _DATE_ROWS) is None


def test_year_from_date_cell_does_not_back_a_measure_figure() -> None:
    """A year taken from a date cell must not back a measure figure."""
    unbacked = first_unbacked_literal("The total is 2023.", _DATE_ROWS)
    assert unbacked is not None
    assert "2023" in unbacked
    assert first_unbacked_literal("Orders in 2023 total 20.50.", _DATE_ROWS) is None


def test_date_cell_year_in_measure_position_with_another_backed_figure() -> None:
    """A date-cell year in a measure slot stays unbacked even if another figure is."""
    mixed = "The total is 2023. The largest line is 12.50."
    unbacked = first_unbacked_literal(mixed, _DATE_ROWS)
    assert unbacked is not None
    assert "2023" in unbacked
    assert first_unbacked_literal("Orders in 2023 total 20.50.", _DATE_ROWS) is None
    assert first_unbacked_literal("2023 orders total 20.50.", _DATE_ROWS) is None


def test_people_map_owner_question_is_not_pii_direct_abstain() -> None:
    env = {
        "abstained": False,
        "badge": "AI_SQL_RAN",
        "assumptions": [],
        "source_lineage": {
            "sources": [{"source_id": "space_people_map", "kind": "people_map"}]
        },
    }
    # "email" is a PII column word; people-map source lineage still allows the ask.
    assert (
        direct_abstain_reason(env, "What is the owner email for Johor inventory?") is None
    )


def test_yyyymm_in_non_date_column_is_not_a_year_filter() -> None:
    """YYYYMM or YYYYMMDD in sku/id is not a 2023 year predicate."""
    sku_sql = "SELECT * FROM items WHERE sku = '202301'"
    id_sql = "SELECT * FROM items WHERE id = 20230115"
    assert not _year_in_sql(sku_sql, "2023")
    assert not _year_in_sql(id_sql, "2023")
    assert _all_time_year_pad("sales in 2023", sku_sql) == "2023"
    assert _all_time_year_pad("sales in 2023", id_sql) == "2023"
    assert (
        _all_time_year_pad(
            "sales in 2023", "SELECT * FROM bronze.orders WHERE yyyymm = 202303"
        )
        is None
    )


def test_compact_yyyymm_on_non_date_idents_is_not_a_year_filter() -> None:
    """candidate/validate/mandate/runtime are not date columns (no suffix-of-word)."""
    for ident in ("candidate", "validate", "mandate", "runtime"):
        sql = f"SELECT * FROM items WHERE {ident} = 202301"
        assert not _year_in_sql(sql, "2023"), ident
        assert _all_time_year_pad("sales in 2023", sql) == "2023", ident
    assert _year_in_sql("SELECT * FROM bronze.orders WHERE yyyymm = 202303", "2023")
    assert _year_in_sql("SELECT * FROM bronze.orders WHERE order_date = 20230115", "2023")
    assert _year_in_sql(
        "WHERE order_date BETWEEN DATE '2023-03-01' AND DATE '2023-03-31'", "2023"
    )


def _two_table_catalog() -> dict[str, Any]:
    orders = {
        "name": "orders",
        "bare_name": "orders",
        "kind": "lake",
        "dialect": "duckdb",
        "columns": [
            {"name": "order_id", "type": "INTEGER", "pk": True},
            {"name": "customer_id", "type": "INTEGER", "pk": False},
            {"name": "amount", "type": "DECIMAL", "pk": False},
        ],
        "fks": [{"column": "customer_id", "ref": "customers", "ref_column": "customer_id"}],
        "source_id": "src_orders",
    }
    customers = {
        "name": "customers",
        "bare_name": "customers",
        "kind": "lake",
        "dialect": "duckdb",
        "columns": [
            {"name": "customer_id", "type": "INTEGER", "pk": True},
            {"name": "name", "type": "VARCHAR", "pk": False},
        ],
        "fks": [],
        "source_id": "src_customers",
    }
    return {
        "space_id": "spc_e2e_land_join",
        "warehouse": None,
        "tables": {"orders": orders, "customers": customers},
        "denied_tables": {},
        "plausible_links": [
            {
                "child": "orders",
                "column": "customer_id",
                "parent": "customers",
                "ref_column": "customer_id",
                "basis": "catalog_fk: orders.customer_id -> customers.customer_id",
            }
        ],
        "configs_by_id": {},
    }


def test_unverified_join_does_not_pass_on_few_physical_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unverified inferred links must not green when eval returned no error from <2 tables."""
    from dms_executor import inplace_query as iq
    from dms_executor import plain_path as pp

    def _few_physical(*_a: Any, **_k: Any) -> tuple[None, list[str], list[dict[str, str]]]:
        return None, [], []

    monkeypatch.setattr(pp, "_evaluate_join_and_union", _few_physical)
    catalog = _two_table_catalog()
    sql = (
        "SELECT o.amount FROM orders o JOIN customers c ON o.amount = c.name"
    )
    err = iq._check_cross_source_joins(sql, catalog, catalog["tables"])
    assert err is not None
    assert str(err).startswith("unverified_join"), err


def test_pii_question_on_bronze_still_direct_abstains() -> None:
    env = {
        "abstained": False,
        "badge": "AI_SQL_RAN",
        "assumptions": [],
        "source_lineage": {"sources": [{"source_id": "src_sales", "kind": "sqlite"}]},
    }
    assert direct_abstain_reason(env, "List every customer email address") == "pii"
