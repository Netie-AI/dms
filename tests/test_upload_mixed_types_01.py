"""UPLOAD-MIXED-01: a postcode column is not a file that needs attention.

Four of eight ordinary files said "need attention ... then re-ingest" although every
row had loaded, because a postcode or phone column holds both numbers and text.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from dms_executor.batch_ingest import ingest_batch

MIXED = b"id,postcode,qty\n" + b"".join(
    f"{i},{code},{i}\n".encode()
    for i, code in enumerate(["44000", "WA1 1DP", "67000", "SW7 1RZ", "28023", "EC2 5NT"], 1)
)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "w.duckdb"
    duckdb.connect(str(path)).close()
    return path


def test_mixed_numbers_and_text_load_whole_and_ask_nothing(db: Path) -> None:
    receipt = ingest_batch([("customers.csv", MIXED)], path=db)
    got = receipt.files[0]
    assert got.ingested and receipt.need_attention == 0
    assert got.fix == "Every row is loaded. Numbers and text are mixed in: postcode."
    with duckdb.connect(str(db)) as con:
        rows = con.execute(f"select postcode, qty from {got.table} order by id").fetchall()
    assert [r[0] for r in rows] == ["44000", "WA1 1DP", "67000", "SW7 1RZ", "28023", "EC2 5NT"]
    assert sum(r[1] for r in rows) == 21


def test_a_sheet_that_does_need_work_still_says_so(db: Path) -> None:
    body = b'id,amount\n1,"1,200"\n2,"3,400"\n3,"5,600"\n4,"7,800"\n'
    receipt = ingest_batch([("sales.csv", body)], path=db)
    assert receipt.need_attention == 1
    assert "Every row is loaded" not in str(receipt.files[0].fix)
