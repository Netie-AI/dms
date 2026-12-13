"""Unit checks for bugs found on the live HTTP API proof run.

CTE aliases were treated as workbook sheets (F32), ISO date cells were not
row-backed year tokens, people-map owner questions were demoted as PII, and
YYYYMM literals in SQL/filenames missed the year pad.
"""

from __future__ import annotations

import datetime
from decimal import Decimal

from dms_executor.envelope import _sql_cited_labels, _year_in_filename, _year_in_sql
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


def test_iso_date_cells_back_year_literals() -> None:
    rows = [
        {"order_date": datetime.date(2023, 3, 15), "total": Decimal("12.50")},
        {"order_date": datetime.date(2023, 4, 1), "total": Decimal("8.00")},
    ]
    text = "Orders in 2023 total 20.50."
    assert first_unbacked_literal(text, rows) is None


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


def test_pii_question_on_bronze_still_direct_abstains() -> None:
    env = {
        "abstained": False,
        "badge": "AI_SQL_RAN",
        "assumptions": [],
        "source_lineage": {"sources": [{"source_id": "src_sales", "kind": "sqlite"}]},
    }
    assert direct_abstain_reason(env, "List every customer email address") == "pii"
