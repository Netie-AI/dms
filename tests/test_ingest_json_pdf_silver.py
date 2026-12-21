"""FM-05/06/07 — JSON/NDJSON + PDF/PNG triage and the automated silver cleaner.

Both features are default off (``DMS_INGEST_JSON_PDF`` / ``DMS_AUTO_SILVER_CLEAN``);
each section asserts the flag-off behaviour is unchanged and the flag-on fix.
Assertions are on landed rows and column types, not only on intermediate artifacts.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import duckdb
import pytest
from dms_core.triage import SheetClass
from dms_executor.batch_ingest import ingest_batch
from dms_executor.silver_cleaner import (
    clean_csv_file,
    clean_rows,
    parse_currency,
    unwrap_dynamo,
)
from dms_executor.triage import classify_bytes, classify_path


@pytest.fixture(autouse=True)
def _flags_off(monkeypatch):
    monkeypatch.delenv("DMS_INGEST_JSON_PDF", raising=False)
    monkeypatch.delenv("DMS_AUTO_SILVER_CLEAN", raising=False)


def _json_rows(n: int = 6) -> list[dict]:
    return [
        {"Id": f"006{i:03d}", "Name": f"Deal {i}", "Amount": 1000 + i, "Stage": "Won"}
        for i in range(n)
    ]


def _land(tmp_path: Path, files):
    db = tmp_path / "w.duckdb"
    receipt = ingest_batch(files, path=db)
    return receipt, db


def _table_rows(db: Path, table: str):
    con = duckdb.connect(str(db), read_only=True)
    try:
        cols = [r[0] for r in con.execute(f"DESCRIBE {table}").fetchall()]
        rows = con.execute(f"SELECT * FROM {table}").fetchall()
        types = {r[0]: r[1] for r in con.execute(f"DESCRIBE {table}").fetchall()}
        return cols, rows, types
    finally:
        con.close()


# ------------------------------------------------------------------ triage: flag off


def test_json_flag_off_unchanged(tmp_path):
    p = tmp_path / "opp.json"
    p.write_text(json.dumps(_json_rows(), indent=2))
    res = classify_path(filename="opp.json", path=p)[0]
    assert res.classification != SheetClass.TABULAR_CLEAN


@pytest.mark.parametrize("name", ["scan.pdf", "page.png"])
def test_documents_flag_off_unchanged(tmp_path, name):
    p = tmp_path / name
    p.write_bytes(b"%PDF-1.3\n\x89PNG\r\n\x00\x01binary")
    res = classify_path(filename=name, path=p)[0]
    assert not res.reason.startswith("document_")


# ------------------------------------------------------------------ triage: flag on


def test_json_array_is_tabular(monkeypatch, tmp_path):
    monkeypatch.setenv("DMS_INGEST_JSON_PDF", "1")
    p = tmp_path / "opp.json"
    p.write_text(json.dumps(_json_rows()))
    res = classify_path(filename="opp.json", path=p)[0]
    assert res.classification == SheetClass.TABULAR_CLEAN
    assert res.header_row == 0
    assert res.reason != "no_header_row_scored"


def test_salesforce_wrapper_and_ndjson(monkeypatch, tmp_path):
    monkeypatch.setenv("DMS_INGEST_JSON_PDF", "1")
    wrapped = {"totalSize": 6, "done": True, "records": _json_rows()}
    a = tmp_path / "sf.json"
    a.write_text(json.dumps(wrapped))
    assert classify_path(filename="sf.json", path=a)[0].classification == SheetClass.TABULAR_CLEAN
    b = tmp_path / "x.ndjson"
    b.write_text("\n".join(json.dumps(r) for r in _json_rows()) + "\n")
    assert classify_path(filename="x.ndjson", path=b)[0].classification == SheetClass.TABULAR_CLEAN


def test_scalar_json_is_unstructured_not_crash(monkeypatch, tmp_path):
    monkeypatch.setenv("DMS_INGEST_JSON_PDF", "1")
    p = tmp_path / "bad.json"
    p.write_text("{not json at all")
    res = classify_path(filename="bad.json", path=p)[0]
    assert res.classification == SheetClass.UNSTRUCTURED
    assert res.reason.startswith("json_not_tabular")


@pytest.mark.parametrize(
    ("name", "kind"), [("memo.pdf", "pdf"), ("ledger.png", "png"), ("card.JPG", "jpg")]
)
def test_documents_route_to_chunking(monkeypatch, tmp_path, name, kind):
    monkeypatch.setenv("DMS_INGEST_JSON_PDF", "1")
    p = tmp_path / name
    p.write_bytes(b"%PDF-1.3\n1 0 obj\n\n\nbinary\x00\x01")
    res = classify_path(filename=name, path=p)[0]
    assert res.classification == SheetClass.UNSTRUCTURED
    assert res.reason == f"document_{kind}_routed_to_chunking"
    assert classify_bytes(filename=name, data=p.read_bytes())[0].reason == res.reason


def test_prose_txt_is_unstructured(monkeypatch, tmp_path):
    monkeypatch.setenv("DMS_INGEST_JSON_PDF", "1")
    p = tmp_path / "notes.txt"
    p.write_text("Handover notes\nThe branch closed in 1998\nCall the landlord about the lease\n")
    assert classify_path(filename="notes.txt", path=p)[0].classification == SheetClass.UNSTRUCTURED


# ------------------------------------------------------------------ batch landing


def test_batch_lands_json_as_bronze_table(monkeypatch, tmp_path):
    monkeypatch.setenv("DMS_INGEST_JSON_PDF", "1")
    rows = _json_rows(6)
    receipt, db = _land(tmp_path, [("opp.json", json.dumps(rows).encode())])
    f = receipt.files[0]
    assert f.ingested and f.table, f.reason
    cols, got, _ = _table_rows(db, f.table)
    assert {"Id", "Name", "Amount", "Stage"} <= set(cols)
    assert len(got) == 6
    amounts = sorted(r[cols.index("Amount")] for r in got)
    assert [int(a) for a in amounts] == [1000 + i for i in range(6)]


def test_batch_json_flag_off_not_landed(tmp_path):
    receipt, _ = _land(tmp_path, [("opp.json", json.dumps(_json_rows()).encode())])
    assert not receipt.files[0].ingested


def test_batch_routes_documents_without_table(monkeypatch, tmp_path):
    monkeypatch.setenv("DMS_INGEST_JSON_PDF", "1")
    files = [
        ("memo.pdf", b"%PDF-1.3\n%binary\x00\x01\x02" * 10),
        ("scan.png", b"\x89PNG\r\n\x1a\n\x00\x00binary" * 10),
    ]
    receipt, _ = _land(tmp_path, files)
    assert receipt.files_seen == 2
    for f in receipt.files:
        assert f.classification == SheetClass.UNSTRUCTURED
        assert f.reason.startswith("document_")
        assert f.table is None and not f.ingested
        assert f.blob_key  # bytes kept for the document index / OCR
        assert f.document_index == "pending"


# ------------------------------------------------------------------ silver cleaner units


def test_45_rows_5_exact_dups_become_40():
    header = ["order_id", "customer", "total"]
    base = [[f"O{i:03d}", f"Cust {i % 7}", f"{100 + i}.00"] for i in range(40)]
    rows = base + [list(base[i]) for i in (0, 3, 9, 20, 39)]
    assert len(rows) == 45
    out, rep = clean_rows(header, rows)
    assert len(out) == 40
    assert rep.duplicates_removed == 5
    assert [r[0] for r in out] == [f"O{i:03d}" for i in range(40)]  # first occurrence order kept


def test_dedup_is_whitespace_and_case_insensitive_on_key_columns():
    header = ["k", "v"]
    rows = [["A1", "x"], [" a1 ", "y"], ["B2", "z"]]
    out, rep = clean_rows(header, rows, key_columns=["k"])
    assert [r[0] for r in out] == ["A1", "B2"]
    assert rep.duplicates_removed == 1
    # without a key, only fully identical rows collapse
    out2, _ = clean_rows(header, rows)
    assert len(out2) == 3


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("RM 1,234.50", "1234.50"),
        ("$1,200.00", "1200.00"),
        ("USD 12", "12"),
        ("1200 RM", "1200"),
        ("(45.00)", "-45.00"),
        ("-$3.50", "-3.50"),
        ("1.234,50", "1234.50"),
        ("€ 9,99", "9.99"),
        ("1,234", "1234"),
    ],
)
def test_parse_currency(text, expected):
    got = parse_currency(text)
    assert got is not None and got[0] == expected


@pytest.mark.parametrize("text", ["ID001", "AB12", "SKU-12", "5 Jan 2024", "hello", "", "1,2,3x"])
def test_parse_currency_rejects_non_money(text):
    assert parse_currency(text) is None


def test_currency_column_rewritten_but_identifier_column_untouched():
    header = ["code", "amt"]
    rows = [[f"ID{i:03d}", f"RM {1000 + i:,}.50"] for i in range(10)]
    out, rep = clean_rows(header, rows)
    assert rep.currency_columns == ["amt"]
    assert out[0] == ["ID000", "1000.50"]
    assert out[1][1] == "1001.50"


def test_plain_numeric_column_not_flagged():
    _, rep = clean_rows(["n"], [["1"], ["2"], ["3.5"]])
    assert rep.currency_columns == []


def test_mixed_dates_normalised_with_day_evidence():
    header = ["id", "d"]
    rows = [
        ["1", "2024-01-05"],
        ["2", "15/02/2024"],
        ["3", "5 Jan 2024"],
        ["4", "March 3, 2024"],
        ["5", "03/04/2024"],
    ]
    out, rep = clean_rows(header, rows)
    assert rep.date_columns == ["d"]
    # 15/02 proves day-first, so 03/04 is 3 April
    assert [r[1] for r in out] == [
        "2024-01-05",
        "2024-02-15",
        "2024-01-05",
        "2024-03-03",
        "2024-04-03",
    ]


def test_ambiguous_slash_dates_left_alone():
    rows = [["01/02/2024"], ["03/04/2024"], ["05/06/2024"]]
    out, rep = clean_rows(["d"], rows)
    assert [r[0] for r in out] == [r[0] for r in rows]
    assert rep.ambiguous_date_columns == ["d"]
    assert rep.date_columns == []


def test_unparseable_column_untouched():
    rows = [["alpha"], ["beta"], ["2024-01-01"]]
    out, _ = clean_rows(["x"], rows)
    assert [r[0] for r in out] == ["alpha", "beta", "2024-01-01"]


def test_dynamo_unwrap_values_and_cells():
    assert unwrap_dynamo({"S": "abc"}) == "abc"
    assert unwrap_dynamo({"N": "42.5"}) == "42.5"
    assert unwrap_dynamo({"BOOL": True}) is True
    assert unwrap_dynamo({"NULL": True}) is None
    assert unwrap_dynamo({"M": {"a": {"S": "x"}, "b": {"N": "1"}}}) == {"a": "x", "b": "1"}
    assert unwrap_dynamo({"L": [{"S": "p"}, {"N": "2"}]}) == ["p", "2"]
    assert unwrap_dynamo({"S": "a", "N": "1"}) == {"S": "a", "N": "1"}  # not a typed attr
    rows = [['{"S": "evt-1"}', '{"N": "7"}', '{"foo": 1}', '{"NULL": true}']]
    out, rep = clean_rows(["a", "b", "c", "d"], rows)
    assert out[0] == ["evt-1", "7", '{"foo": 1}', ""]
    assert rep.unwrapped_cells == 3


# ------------------------------------------------------------------ end to end landing


def _write_erp_csv(path: Path) -> None:
    base = [
        [f"O{i:03d}", f"2024-01-{(i % 28) + 1:02d}" if i % 2 else f"{(i % 28) + 1}/01/2024",
         f"RM {1000 + i * 10:,}.50"]
        for i in range(40)
    ]
    rows = base + [list(base[i]) for i in (1, 5, 8, 22, 30)]
    assert len(rows) == 45
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["ord_id", "ord_date", "tot_amt"])
        w.writerows(rows)


def test_batch_silver_off_keeps_dups_and_strings(tmp_path):
    src = tmp_path / "erp.csv"
    _write_erp_csv(src)
    receipt, db = _land(tmp_path, [("erp.csv", src.read_bytes())])
    cols, rows, types = _table_rows(db, receipt.files[0].table)
    assert len(rows) == 45
    assert "VARCHAR" in types["tot_amt"]


def test_batch_silver_on_lands_40_numeric_rows(monkeypatch, tmp_path):
    monkeypatch.setenv("DMS_AUTO_SILVER_CLEAN", "1")
    src = tmp_path / "erp.csv"
    _write_erp_csv(src)
    receipt, db = _land(tmp_path, [("erp.csv", src.read_bytes())])
    f = receipt.files[0]
    assert f.ingested, f.reason
    assert "silver_clean:" in f.reason and "dups_removed=5" in f.reason
    cols, rows, types = _table_rows(db, f.table)
    assert len(rows) == 40
    assert "VARCHAR" not in types["tot_amt"]
    assert "VARCHAR" not in types["ord_date"]
    total = sum(float(r[cols.index("tot_amt")]) for r in rows)
    assert total == pytest.approx(sum(1000 + i * 10 + 0.5 for i in range(40)))


def test_batch_json_dynamo_typed_with_both_flags(monkeypatch, tmp_path):
    monkeypatch.setenv("DMS_INGEST_JSON_PDF", "1")
    monkeypatch.setenv("DMS_AUTO_SILVER_CLEAN", "1")
    lines = [
        json.dumps(
            {"Item": {"event_id": {"S": f"e{i}"}, "qty": {"N": str(i + 1)}, "site": {"S": "north"}}}
        )
        for i in range(8)
    ]
    receipt, db = _land(tmp_path, [("events.json", ("\n".join(lines) + "\n").encode())])
    f = receipt.files[0]
    assert f.ingested, f.reason
    cols, rows, types = _table_rows(db, f.table)
    assert {"event_id", "qty", "site"} <= set(cols)
    assert sorted(r[cols.index("event_id")] for r in rows) == [f"e{i}" for i in range(8)]
    assert sorted(int(r[cols.index("qty")]) for r in rows) == list(range(1, 9))


def test_clean_csv_file_roundtrip(tmp_path):
    src = tmp_path / "in.csv"
    dst = tmp_path / "out.csv"
    src.write_text('a,b\nx,$1.00\nx,$1.00\ny,"$2,000.00"\n')
    rep = clean_csv_file(src, dst)
    assert rep.rows_in == 3 and rep.rows_out == 2
    assert dst.read_text().splitlines() == ["a,b", "x,1.00", "y,2000.00"]
