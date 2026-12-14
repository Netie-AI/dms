"""DMS-INGEST-01: folder and zip landing to a Parquet lake, with receipts.

The accept test generates a seeded 1,000-file Excel dump, lands it in a child
process under a DuckDB memory_limit and an RSS limit, and checks:

* every row is conserved: landed plus named drops equals the rows written,
  per sheet and in total, against the generator's own truth;
* every landed row is re-counted from the Parquet files;
* each entity's measure column re-sums to the generator's total, so the
  rows that landed are the right rows, not only the right count;
* the child's peak RSS stayed under the set limit, and the time is recorded.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest
from dms_core.xlsx_ooxml import xlsx_workbook_bytes
from dms_executor.batch_ingest import iter_row_fates
from dms_executor.folder_land import (
    LINEAGE_COLUMNS,
    LandAborted,
    LandLimits,
    column_names,
    land_folder,
)

ROOT = Path(__file__).resolve().parents[1]
LAND_SCRIPT = ROOT / "scripts" / "land_folder.py"

_spec = importlib.util.spec_from_file_location(
    "gen_excel_dump", ROOT / "scripts" / "gen_excel_dump.py"
)
assert _spec and _spec.loader
gen = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("gen_excel_dump", gen)
_spec.loader.exec_module(gen)

MEMORY_LIMIT = "256MB"
RSS_LIMIT_MB = 512


def _receipts(out: Path) -> list[dict]:
    lines = (out / "receipts.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(x) for x in lines]


def _manifest(out: Path) -> list[dict]:
    lines = (out / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(x) for x in lines]


def _table(out: Path, name: str):
    return pq.ParquetDataset(str(out / "lake" / name)).read()


# ---------------------------------------------------------------- unit


def test_column_names_are_safe_unique_identifiers() -> None:
    names = column_names(
        ["Order ID", "order-id", "", 'x"; DROP TABLE t; --', "2024 Sales", "_sheet", "", ""]
    )
    assert names == ["order_id", "order_id_2", "col_3", "x_drop_table_t", "c_2024_sales", "sheet"]
    for n in names:
        assert n.replace("_", "").isalnum() and n not in LINEAGE_COLUMNS


def test_row_fates_stream_without_reading_ahead() -> None:
    """A sheet is pulled row by row: fate k needs at most a few rows read."""
    pulled = 0

    def rows():
        nonlocal pulled
        pulled += 1
        yield ["sku", "units"]
        for i in range(1_000_000):
            pulled += 1
            yield [f"A{i}", i]

    fates = iter_row_fates(rows(), 0)
    for k in range(1, 1001):
        row_id, status, reason, cells = next(fates)
        assert (row_id, status, reason) == (k + 1, "accepted", "landed")
        assert pulled <= k + 2
    assert pulled < 1100


def _write_small_folder(src: Path) -> None:
    src.mkdir(parents=True)
    # Two same-shape sheets with different header spelling and column order,
    # plus a CSV of the same shape, must land as one table.
    book = xlsx_workbook_bytes(
        [
            ("Jan", [["SKU", "Units", "Region Name"], ["A-1", 3, "North"], ["A-2", 4, "South"]]),
            ("Feb", [["region name", "sku", "UNITS"], ["East", "A-3", 5], ["Total", None, 5]]),
            ("Notes", [["This tab only explains how the export was produced, nothing else."]] * 3),
        ]
    )
    (src / "sales.xlsx").write_bytes(book)
    (src / "sub").mkdir()
    (src / "sub" / "mar.csv").write_text("sku,units,region name\nA-4,6,West\n", encoding="utf-8")
    (src / "sub" / "sales_again.xlsx").write_bytes(book)  # byte-identical duplicate
    (src / "readme.txt").write_text("hello", encoding="utf-8")
    (src / "old.xls").write_bytes(b"\xd0\xcf\x11\xe0legacy")


def test_same_shape_union_lineage_and_receipts(tmp_path: Path) -> None:
    src, out = tmp_path / "src", tmp_path / "out"
    _write_small_folder(src)
    report = land_folder(src, out, LandLimits(memory_limit="128MB", threads=1))

    assert report.ok, report.to_dict()
    assert report.conserved
    assert report.duckdb_settings["threads"] == "1"
    assert report.duckdb_settings["memory_limit"]  # read back from DuckDB
    assert len(report.tables) == 1
    table = report.tables[0]
    assert table["columns"] == ["sku", "units", "region_name"]
    data = _table(out, table["table"])
    assert data.column_names == ["sku", "units", "region_name", *LINEAGE_COLUMNS]
    rows = sorted(
        zip(
            *(
                data.column(c).to_pylist()
                for c in ("sku", "units", "region_name", "_source_file", "_sheet", "_source_row")
            ),
            strict=True,
        )
    )
    assert rows == [
        ("A-1", "3", "North", "sales.xlsx", "Jan", 2),
        ("A-2", "4", "South", "sales.xlsx", "Jan", 3),
        ("A-3", "5", "East", "sales.xlsx", "Feb", 2),
        ("A-4", "6", "West", "sub/mar.csv", None, 2),
    ]

    by = {(r["source_file"], r["sheet"]): r for r in _receipts(out)}
    feb = by[("sales.xlsx", "Feb")]
    assert (feb["rows_in"], feb["rows_landed"]) == (3, 1)
    assert feb["rows_dropped"] == {"header_row": 1, "total_row": 1}
    notes = by[("sales.xlsx", "Notes")]
    assert notes["status"] == "refused" and notes["table"] is None
    assert notes["rows_dropped"] == {"unstructured:prose_or_notes_not_tabular": 3}
    for sheet in ("Jan", "Feb", "Notes"):
        dup = by[("sub/sales_again.xlsx", sheet)]
        assert dup["status"] == "duplicate" and dup["rows_landed"] == 0
        assert dup["rows_dropped"] == {"duplicate_file": by[("sales.xlsx", sheet)]["rows_in"]}
    assert by[("readme.txt", None)]["triage_reason"] == "not_tabular_file_type"
    assert by[("old.xls", None)]["triage_reason"] == "xls_legacy_unsupported"
    assert all(r["conserved"] for r in by.values())

    manifest = {m["source_file"]: m for m in _manifest(out)}
    assert set(manifest) == {
        "sales.xlsx",
        "sub/mar.csv",
        "sub/sales_again.xlsx",
        "readme.txt",
        "old.xls",
    }
    for rel, m in manifest.items():
        assert m["sha256"] == hashlib.sha256((src / rel).read_bytes()).hexdigest()
        assert (out / m["raw_path"]).read_bytes() == (src / rel).read_bytes()
    assert manifest["sub/sales_again.xlsx"]["duplicate_of"] == "sales.xlsx"
    for part in table["parts"]:
        assert part["sha256"] == hashlib.sha256((out / part["path"]).read_bytes()).hexdigest()


def test_zip_members_are_labels_never_paths(tmp_path: Path) -> None:
    sheet = xlsx_workbook_bytes([("S", [["sku", "units"], ["A", 1], ["B", 2]])])
    inner = tmp_path / "inner.zip"
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("deep.zip", b"PK nested twice")
        z.writestr("c.csv", "sku,units\nC,3\n")
    archive = tmp_path / "dump.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("../../escape.xlsx", sheet)
        z.writestr("dir/", b"")
        z.write(inner, "inner.zip")
    out = tmp_path / "out"
    report = land_folder(archive, out, LandLimits(memory_limit="128MB"))

    assert report.ok, report.to_dict()
    assert not (tmp_path / "escape.xlsx").exists()
    assert not any(p.name == "escape.xlsx" for p in tmp_path.rglob("*"))
    by = {(r["source_file"], r["sheet"]): r for r in _receipts(out)}
    assert by[("dump.zip!../../escape.xlsx", "S")]["rows_landed"] == 2
    assert by[("dump.zip!inner.zip!c.csv", None)]["rows_landed"] == 1
    nested = by[("dump.zip!inner.zip!deep.zip", None)]
    assert nested["status"] == "refused"
    assert nested["triage_reason"] == "nested_archive_not_expanded"
    assert report.rows_landed == 3
    files = {m["source_file"] for m in _manifest(out)}
    assert {"dump.zip", "dump.zip!inner.zip", "dump.zip!../../escape.xlsx"} <= files


def test_zip_member_over_size_limit_is_refused_by_name(tmp_path: Path) -> None:
    archive = tmp_path / "big.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("big.csv", "sku,units\n" + "A,1\n" * 5000)
        z.writestr("small.csv", "sku,units\nB,2\n")
    out = tmp_path / "out"
    report = land_folder(archive, out, LandLimits(memory_limit="128MB", max_member_bytes=1000))
    by = {r["source_file"]: r for r in _receipts(out)}
    assert by["big.zip!big.csv"]["triage_reason"] == "member_too_large"
    assert by["big.zip!small.csv"]["rows_landed"] == 1
    assert report.ok


def test_rss_limit_stops_the_land_with_a_named_reason(tmp_path: Path) -> None:
    src, out = tmp_path / "src", tmp_path / "out"
    _write_small_folder(src)
    with pytest.raises(LandAborted, match="rss_limit_exceeded"):
        land_folder(src, out, LandLimits(memory_limit="128MB", rss_limit_bytes=1))
    report = json.loads((out / "land_report.json").read_text(encoding="utf-8"))
    assert report["status"] == "aborted"
    assert report["status_detail"].startswith("rss_limit_exceeded")
    assert report["ok"] is False
    # What did land before the stop is still conserved and re-counted.
    assert report["conserved"] is True
    assert report["rows_verified"] == report["rows_landed"]


def test_child_rss_is_its_own_not_the_parents(tmp_path: Path) -> None:
    """A land started by a big parent measures its own peak, not the parent's.

    CI run 48982463794: the accept test's child reported the pytest shard's
    RSS (Linux folds the parent's high-water mark into ``ru_maxrss`` across
    fork and exec), went over its 512 MB limit with every row conserved, and
    exited non-zero. Here the parent holds a ballast over the child's limit.
    """
    src, out = tmp_path / "src", tmp_path / "out"
    _write_small_folder(src)
    limit_mb = 256
    ballast = bytearray((limit_mb + 128) * 1024 * 1024)
    for i in range(0, len(ballast), 4096):
        ballast[i] = 1
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    proc = subprocess.run(
        [
            sys.executable,
            str(LAND_SCRIPT),
            str(src),
            "--out",
            str(out),
            "--memory-limit",
            "128MB",
            "--threads",
            "1",
            "--rss-limit-mb",
            str(limit_mb),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
        check=False,
    )
    del ballast
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads((out / "land_report.json").read_text(encoding="utf-8"))
    assert report["ok"] is True and report["conserved"] is True
    assert report["rows_landed"] == 4
    assert report["rows_verified"] == report["rows_landed"]
    assert 0 < report["peak_rss_bytes"] < limit_mb * 1024 * 1024
    assert report["rss_within_limit"] is True


def test_refuses_non_empty_or_nested_out_dir_and_bad_memory_limit(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write_small_folder(src)
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "keep.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="not empty"):
        land_folder(src, busy)
    with pytest.raises(ValueError, match="inside the source"):
        land_folder(src, src / "out")
    with pytest.raises(ValueError, match="not a size"):
        land_folder(src, tmp_path / "o", LandLimits(memory_limit="1GB; DROP"))
    assert (busy / "keep.txt").read_text(encoding="utf-8") == "x"


# ---------------------------------------------------------------- accept


@pytest.fixture(scope="module")
def dump(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict]:
    root = tmp_path_factory.mktemp("excel_dump")
    src = root / "dump"
    # big_every=100: ten 20,000-row sheets, so row groups and parts roll over.
    truth = gen.generate_dump(src, n_files=1000, seed=gen.DEFAULT_SEED, big_every=100)
    return src, truth


def test_generator_is_deterministic(tmp_path: Path) -> None:
    a = gen.generate_dump(tmp_path / "a", n_files=40, seed=7)
    b = gen.generate_dump(tmp_path / "b", n_files=40, seed=7)
    assert a == b
    for f in sorted(p.relative_to(tmp_path / "a") for p in (tmp_path / "a").rglob("*.*")):
        assert _content(tmp_path / "a" / f) == _content(tmp_path / "b" / f), f


def _content(path: Path) -> object:
    """Bytes for CSV; member names and bytes for a workbook (zip entries carry a clock)."""
    if path.suffix != ".xlsx" or not zipfile.is_zipfile(path):
        return path.read_bytes()
    with zipfile.ZipFile(path) as z:
        return [(i.filename, z.read(i)) for i in z.infolist()]


def test_accept_1000_excel_dump_conserves_every_row_under_limits(
    dump: tuple[Path, dict], tmp_path: Path
) -> None:
    src, truth = dump
    files_on_disk = sorted(p for p in src.rglob("*") if p.is_file())
    assert len(files_on_disk) == 1000
    out = tmp_path / "lake_out"
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    proc = subprocess.run(
        [
            sys.executable,
            str(LAND_SCRIPT),
            str(src),
            "--out",
            str(out),
            "--memory-limit",
            MEMORY_LIMIT,
            "--threads",
            "2",
            "--rss-limit-mb",
            str(RSS_LIMIT_MB),
            "--batch-rows",
            "5000",
            "--rows-per-part",
            "50000",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=900,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads((out / "land_report.json").read_text(encoding="utf-8"))

    # Row conservation: landed plus named drops equals the rows written.
    assert report["status"] == "landed" and report["ok"] is True
    assert report["files_seen"] == 1000
    assert report["rows_in"] == truth["rows_total"]
    assert report["rows_landed"] + report["rows_dropped_total"] == truth["rows_total"]
    assert report["rows_landed"] == truth["data_rows"]
    assert report["rows_verified"] == report["rows_landed"]
    assert report["receipts_conserved"] == report["receipts_total"]
    assert report["receipts_verified"] == report["receipts_landing"]
    assert all(reason for reason in report["rows_dropped"])

    # Per sheet, the receipt equals the generator's truth row for row.
    by = {(r["source_file"], r["sheet"]): r for r in _receipts(out)}
    assert len(by) == len(truth["sheets"])
    kind_tables: dict[str, set[str]] = {}
    for t in truth["sheets"]:
        r = by[(t["file"], t["sheet"])]
        assert r["rows_in"] == t["rows_total"], (t, r)
        assert r["rows_landed"] == t["data_rows"], (t, r)
        assert r["rows_dropped"] == t["drops"], (t, r)
        if t["kind"] == "corrupt":
            assert r["status"] == "unreadable"
        if r["rows_landed"]:
            kind_tables.setdefault(t["kind"], set()).add(r["table"])
    assert set(kind_tables) == set(gen.ENTITIES)
    assert all(len(v) == 1 for v in kind_tables.values()), kind_tables
    assert len({next(iter(v)) for v in kind_tables.values()}) == len(gen.ENTITIES)

    # The right rows, not only the right count: each measure re-sums.
    for kind, tables in kind_tables.items():
        name = next(iter(tables))
        col = _table(out, name).column(gen.ENTITIES[kind]["measure"])
        total = pc.sum(pc.cast(col, "float64")).as_py()
        assert total == pytest.approx(truth["measure_sum"][kind], rel=1e-9), kind

    # Manifest: one line per file, sha256 of the bytes on disk.
    manifest = {m["source_file"]: m for m in _manifest(out)}
    assert len(manifest) == 1000
    for p in files_on_disk:
        rel = p.relative_to(src).as_posix()
        assert manifest[rel]["sha256"] == hashlib.sha256(p.read_bytes()).hexdigest()
    dups = [t for t in truth["sheets"] if t["duplicate_of"]]
    assert dups and all(manifest[t["file"]]["duplicate_of"] == t["duplicate_of"] for t in dups)
    assert sum(len(t["parts"]) for t in report["tables"]) > len(report["tables"])

    # Limits held and time is recorded.
    assert report["duckdb_settings"]["threads"] == "2"
    assert report["duckdb_settings"]["memory_limit"].endswith("MiB")
    assert report["rss_limit_bytes"] == RSS_LIMIT_MB * 1024 * 1024
    assert 0 < report["peak_rss_bytes"] < report["rss_limit_bytes"]
    assert report["rss_within_limit"] is True
    assert report["elapsed_s"] > 0 and report["land_s"] > 0
    print(
        f"\nDMS-INGEST-01 accept: files=1000 rows_in={report['rows_in']} "
        f"landed={report['rows_landed']} dropped={report['rows_dropped_total']} "
        f"tables={len(report['tables'])} peak_rss_mib={report['peak_rss_bytes'] / 2**20:.1f} "
        f"limit_mib={RSS_LIMIT_MB} land_s={report['land_s']} verify_s={report['verify_s']} "
        f"elapsed_s={report['elapsed_s']}"
    )
