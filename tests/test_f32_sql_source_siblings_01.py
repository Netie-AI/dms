"""F-TBD-76 (dms#647): the ingest registry, not name shape, decides workbook siblings.

``envelope._sheet_siblings`` paired any two bronze labels sharing a leading
``_`` token, so ``bronze.main_orders`` and ``bronze.main_customers`` - two
tables of one SQLite source - looked like two sheets of a ``main`` workbook and
every ranked two-table answer in a database Space abstained as a scope
conflict. Where the registry knows a label, it now decides.
"""

from __future__ import annotations

from typing import Any

import pytest
from dms_executor import envelope


def _registry(monkeypatch: pytest.MonkeyPatch, marks: dict[str, dict[str, Any]]) -> None:
    monkeypatch.setattr("dms_executor.bronze.lookup_ingest_watermarks", lambda **_k: marks)


def test_tables_a_database_source_landed_are_not_sheets(monkeypatch: pytest.MonkeyPatch) -> None:
    _registry(
        monkeypatch,
        {
            "bronze.main_orders": {"source": "fde_shop.sqlite", "source_kind": "sql"},
            "bronze.main_customers": {"source": "fde_shop.sqlite", "source_kind": "sql"},
        },
    )
    assert envelope._sheet_siblings(["bronze.main_orders", "bronze.main_customers"]) == []


def test_two_sheets_of_one_uploaded_workbook_still_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _registry(
        monkeypatch,
        {
            "bronze.fy24_summary": {"source": "fy24.xlsx", "source_kind": "workbook"},
            "bronze.fy24_detail": {"source": "fy24.xlsx", "source_kind": "workbook"},
        },
    )
    got = envelope._sheet_siblings(["bronze.fy24_summary", "bronze.fy24_detail"])
    assert got == ["bronze.fy24_summary", "bronze.fy24_detail"]


def test_two_uploaded_files_are_not_one_workbook(monkeypatch: pytest.MonkeyPatch) -> None:
    _registry(
        monkeypatch,
        {
            "bronze.sales_orders": {"source": "sales_orders.csv", "source_kind": "csv"},
            "bronze.sales_customers": {"source": "sales_customers.csv", "source_kind": "csv"},
        },
    )
    assert envelope._sheet_siblings(["bronze.sales_orders", "bronze.sales_customers"]) == []


def test_labels_the_registry_does_not_know_keep_the_name_shape_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _registry(monkeypatch, {})
    got = envelope._sheet_siblings(["bronze.fy24_summary", "bronze.fy24_detail"])
    assert got == ["bronze.fy24_summary", "bronze.fy24_detail"]


def test_an_unreadable_registry_keeps_the_name_shape_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(**_k: Any) -> dict[str, Any]:
        raise RuntimeError("registry unreadable")

    monkeypatch.setattr("dms_executor.bronze.lookup_ingest_watermarks", boom)
    got = envelope._sheet_siblings(["bronze.main_orders", "bronze.main_customers"])
    assert got == ["bronze.main_orders", "bronze.main_customers"]


def test_a_database_table_called_sales_invents_no_wide_fill_rival(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEAM-SIM-01: ``sales`` of a connected database is not a sheet of a workbook."""
    _registry(monkeypatch, {"bronze.seri_sales": {"source": "seri", "source_kind": "sql"}})
    got = envelope._should_demote_ambiguous_ranking(
        question="sales amount per outlet in Q4 2026",
        grounded_tables=None,
        competing_scopes=None,
        source_labels=[],
        text="Bangi 1,000.50, Ipoh 800.25",
        values=[],
        rows=[{"outlet": "Bangi", "total": 1000.5}, {"outlet": "Ipoh", "total": 800.25}],
        sql_used="SELECT outlet_code, SUM(amount_myr) FROM bronze.seri_sales GROUP BY 1",
    )
    assert got == []


def test_an_uploaded_sales_sheet_keeps_its_rival(monkeypatch: pytest.MonkeyPatch) -> None:
    mark = {"source": "fy24.xlsx", "source_kind": "workbook"}
    _registry(monkeypatch, {"bronze.fy24_sales": mark})
    got = envelope._should_demote_ambiguous_ranking(
        question="sales amount per outlet",
        grounded_tables=None,
        competing_scopes=None,
        source_labels=[],
        text="Bangi 1,000.50, Ipoh 800.25",
        values=[],
        rows=[{"outlet": "Bangi", "total": 1000.5}, {"outlet": "Ipoh", "total": 800.25}],
        sql_used="SELECT outlet, SUM(amount) FROM bronze.fy24_sales GROUP BY 1",
    )
    assert got == ["bronze.fy24_sales", "bronze.fy24_Wide_Fill"]
