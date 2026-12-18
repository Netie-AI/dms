"""Distributor sell demo misses (NL-105 lane 93). One test per fix."""

from __future__ import annotations

from dms_core.pii import classify_column, mask_payload
from fixtures.my_pharma_distributor import DIST_DEMO_QUESTIONS, WAREHOUSES_ROWS


def test_warehouse_names_are_not_masked_as_personal_data() -> None:
    """Miss 1: "Penang DC" matched the core "City XX" place-code rule (address PII),
    so the on-time answer lost its warehouse names and abstained. A warehouse name
    is a place of business, not personal data: every seeded name must pass through
    classify_column and mask_payload untouched, in the rows and in the answer text.
    """
    for _wid, name, _city, _state in WAREHOUSES_ROWS:
        assert classify_column("warehouse_name", [name], table="warehouses") is None, name
        got = mask_payload(
            text=f"{name} delivered 46 of 50 on time.",
            rows=[{"warehouse_name": name, "deliveries": 50}],
            values=[{"warehouse_name": name}],
        )
        blob = repr(got)
        assert name in blob, name
        assert "DMSMASK" not in blob, name


def test_multi_row_questions_are_not_read_as_one_total() -> None:
    """Miss 3 (grain): the E12 gate abstains "scalar ask answered by a grouped
    ranking" when a question carries a total marker (count, how many) and no
    per-group marker. q03 asked for an "on-time count" per warehouse with no
    per-group marker, so a correct three-row answer was refused. Every demo
    question whose answer has several rows must read as multi-row to the gate
    the envelope runs, so a correct grouped answer is shown.
    """
    from dms_executor.envelope import _requests_single_total

    multi = [q for q in DIST_DEMO_QUESTIONS if q.min_rows > 1 and not q.expect_abstain_reason]
    assert len(multi) >= 5
    for q in multi:
        assert not _requests_single_total(q.question), q.qid


def test_central_november_file_lands_in_a_table_whose_name_is_whole() -> None:
    """Miss 2: the November file landed as
    bronze.central_territory_sales_november_2026_No (ingest cuts {stem}_{sheet}
    at 40 characters, so the sheet name was halved). A model reading the schema
    could not name the table the question points at. The sheet name must survive
    in the table name, and the file must still carry its year for the year check.
    """
    from dms_executor.bronze import bronze_table_for_sheet
    from dms_executor.envelope import _year_in_filename
    from fixtures.my_pharma_distributor import CENTRAL_SALES_FILENAME, CENTRAL_SALES_SHEET

    table = bronze_table_for_sheet(CENTRAL_SALES_FILENAME, CENTRAL_SALES_SHEET)
    assert table.lower().endswith(f"_{CENTRAL_SALES_SHEET}".lower())
    assert "november" in table.lower() and "2026" in table
    assert _year_in_filename(CENTRAL_SALES_FILENAME, "2026")
