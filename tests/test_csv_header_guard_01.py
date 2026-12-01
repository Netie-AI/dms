"""CSV-HEADER-01 (dms#541): a headerless CSV's first row does not land as column names.

Column names reach the model even with value samples off. A first-row cell
that is a personal value (email, phone, NRIC, account, passport) is never a
header, so that row lands as data under generic names. A real header is never
turned into data: "Customer Name", a year pivot and a date pivot keep theirs.
DuckDB's sniff verdict is a receipt note only, because it reads a year pivot
as headerless and every all-text file as headed.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from dms_executor.bronze import ingest_csv_bytes, personal_first_row
from dms_executor.demo_warehouse import connect_file


def _land(tmp_path: Path, name: str, data: bytes) -> tuple[list[str], list[tuple], list[str]]:
    wh = tmp_path / "wh.duckdb"
    receipt = ingest_csv_bytes(filename=name, data=data, path=wh)
    assert receipt.quarantined == 0, receipt.reasons
    table = str(receipt.table).split(".", 1)[1]
    con = connect_file(wh)
    try:
        cols = [
            str(r[0])
            for r in con.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'bronze' AND table_name = ? "
                "AND column_name NOT IN ('_src', '_ingest_id') ORDER BY ordinal_position",
                [table],
            ).fetchall()
        ]
        rows = con.execute(
            f"SELECT {', '.join(f'{chr(34)}{c}{chr(34)}' for c in cols)} "
            f'FROM bronze."{table}" ORDER BY 1'
        ).fetchall()
    finally:
        con.close()
    assert receipt.ingested == len(rows)
    return cols, rows, [str(r["reason"]) for r in receipt.reasons]


def test_a_first_row_of_contact_values_lands_as_data(tmp_path: Path) -> None:
    data = (
        b"Siti,canary.zeta@example.test,+60198877665\n"
        b"Ali,ali@example.test,+60123456789\n"
        b"Mei,mei@example.test,+60111111111\n"
    )
    cols, rows, reasons = _land(tmp_path, "contacts.csv", data)

    assert cols == ["column0", "column1", "column2"]
    assert len(rows) == 3
    assert ("Siti", "canary.zeta@example.test", "+60198877665") in rows
    assert reasons == ["csv_header_personal"]
    assert not any("@" in c or "+60" in c or c == "Siti" for c in cols)


def test_a_typed_header_is_kept_with_no_note(tmp_path: Path) -> None:
    cols, rows, reasons = _land(
        tmp_path, "people.csv", b"Customer Name,age,email\nSiti,42,s@example.test\n"
    )
    assert cols == ["Customer Name", "age", "email"]
    assert rows == [("Siti", 42, "s@example.test")]
    assert reasons == []


@pytest.mark.parametrize(
    ("name", "data", "header"),
    [
        ("pivot.csv", b"region,2023,2024\nNorth,10,20\nSouth,30,40\n", ["region", "2023", "2024"]),
        (
            "dates.csv",
            b"region,2024-01-01,2024-02-01\nNorth,10,20\nSouth,30,40\n",
            ["region", "2024-01-01", "2024-02-01"],
        ),
    ],
)
def test_a_pivot_header_stays_a_header(
    tmp_path: Path, name: str, data: bytes, header: list[str]
) -> None:
    cols, rows, reasons = _land(tmp_path, name, data)
    assert cols == header
    assert rows == [("North", 10, 20), ("South", 30, 40)]
    assert "csv_header_personal" not in reasons


def test_a_year_pivot_carries_the_sniff_note(tmp_path: Path) -> None:
    _cols, _rows, reasons = _land(tmp_path, "pivot.csv", b"region,2023,2024\nNorth,10,20\n")
    assert reasons == ["csv_header_unconfirmed"]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Residual, named: an all-text headerless file of plain given names reads as "
        "headed to both DuckDB and the content detectors. Closing it needs a header "
        "confirm step, not a name list (routed via prd-agent)."
    ),
)
def test_plain_given_names_in_the_first_row_are_not_names(tmp_path: Path) -> None:
    cols, _rows, _reasons = _land(tmp_path, "names.csv", b"Siti,Ahmad\nAli,Abu\nMei,Ling\n")
    assert "Siti" not in cols


def test_personal_first_row_reads_content_not_words() -> None:
    assert personal_first_row("a@example.test,b\n1,2\n") == "email"
    assert personal_first_row("x,900101-14-5678\n") == "nric"
    for header in (
        "Customer Name,City\n",
        "customer_name,email,phone\n",
        "region,2023,2024\n",
        "region,2024-01-01\n",
        "Total Sales RM,Kuala Lumpur\n",
        "",
    ):
        assert personal_first_row(header) is None, header
