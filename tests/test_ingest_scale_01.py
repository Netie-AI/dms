"""Bulk row-log, streaming upload, chunked Excel, and non-blocking ingest scale checks."""

from __future__ import annotations

import io
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_api.app import create_app
from dms_api.settings import get_settings
from dms_executor import bronze as bronze_mod
from dms_executor import demo_warehouse as dw
from dms_executor.batch_ingest import ingest_batch
from dms_executor.demo_warehouse import connect_serving, ensure_demo_warehouse
from dms_executor.lake_registry import ingest_after_readers as real_wait
from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile as StarletteUploadFile

SPACE_ID = "dddddddd-dddd-dddd-dddd-dddddddddddd"
ROOT = Path(__file__).resolve().parents[1]


def _gate_allows(monkeypatch: pytest.MonkeyPatch) -> None:
    import dms_api.routes.studio as studio_routes
    from cortex_client.gate import ComplianceDecision

    monkeypatch.setattr(
        studio_routes,
        "compliance_gate",
        lambda *, action, **_: ComplianceDecision(
            allowed=True, reason="test_allow", action=action
        ),
    )


def _make_xlsx(sheets: dict[str, list[list[Any]]]) -> bytes:
    """Build an in-memory .xlsx test fixture (Excel stays source-only in product)."""
    from openpyxl import Workbook

    book = Workbook()
    first = True
    for name, rows in sheets.items():
        if first:
            ws = book.active
            assert ws is not None
            ws.title = name
            first = False
        else:
            ws = book.create_sheet(title=name)
        for row in rows:
            ws.append(list(row))
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


@pytest.fixture()
def warehouse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "ingest_scale.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(path))
    dw._SEEDED.clear()
    ensure_demo_warehouse(path)
    get_settings.cache_clear()
    return path


def test_bulk_row_log_uses_ranges_without_executemany_and_migrates_legacy_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wh = tmp_path / "legacy_migrate.duckdb"
    ensure_demo_warehouse(wh)

    # Seed a pre-upgrade physical BASE TABLE bronze._land_row_log with prior rows.
    con = duckdb.connect(str(wh))
    try:
        con.execute("CREATE SCHEMA IF NOT EXISTS bronze")
        con.execute(
            """
            CREATE TABLE bronze._land_row_log (
              ingest_id VARCHAR,
              id INTEGER,
              source VARCHAR,
              status VARCHAR,
              reason VARCHAR
            )
            """
        )
        con.execute(
            "INSERT INTO bronze._land_row_log VALUES "
            "('old-batch', 2, 'prior.csv', 'accepted', 'landed'), "
            "('old-batch', 3, 'prior.csv', 'dropped', 'blank_row')"
        )
    finally:
        con.close()

    # Forbid executemany on any lease during ingest_batch.
    from dms_executor.lake_registry import _Lease

    monkeypatch.setattr(
        _Lease,
        "executemany",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("executemany called")),
    )

    csv_file = tmp_path / "orders.csv"
    csv_file.write_text(
        "order_id,sku,amount\n" + "".join(f"{i},SKU-{i},{i}.25\n" for i in range(1, 501)),
        encoding="utf-8",
    )
    receipt = ingest_batch([("orders.csv", csv_file)], path=wh)
    assert receipt.ingested == 1

    ro = duckdb.connect(str(wh), read_only=True)
    try:
        t_type = ro.execute(
            "SELECT table_type FROM information_schema.tables "
            "WHERE table_schema = 'bronze' AND table_name = '_land_row_log'"
        ).fetchone()
        assert t_type == ("VIEW",)

        # Legacy rows survived migration.
        old_rows = ro.execute(
            "SELECT id, source, status, reason FROM bronze._land_row_log "
            "WHERE ingest_id = 'old-batch' ORDER BY id"
        ).fetchall()
        assert old_rows == [
            (2, "prior.csv", "accepted", "landed"),
            (3, "prior.csv", "dropped", "blank_row"),
        ]

        # 500 accepted rows stored as 1 contiguous span in _land_row_ranges.
        spans = ro.execute(
            "SELECT id_start, id_end, source, status, reason "
            "FROM bronze._land_row_ranges WHERE ingest_id = ?",
            [receipt.ingest_id],
        ).fetchall()
        assert spans == [(2, 501, "orders.csv", "accepted", "landed")]

        # View still expands per-row lineage accurately.
        logged = ro.execute(
            "SELECT COUNT(*), MIN(id), MAX(id) FROM bronze._land_row_log WHERE ingest_id = ?",
            [receipt.ingest_id],
        ).fetchone()
        assert logged == (500, 2, 501)

        # Landed table keeps exact _src row provenance and exact DECIMAL(38,2) typing.
        src_stats = ro.execute(
            "SELECT COUNT(*), MIN(_src[1].row), MAX(_src[1].row), SUM(amount) FROM bronze.orders"
        ).fetchone()
        assert src_stats is not None
        assert (int(src_stats[0]), int(src_stats[1]), int(src_stats[2])) == (500, 1, 500)
    finally:
        ro.close()


def test_upload_routes_stream_bounded_chunks_and_chunk_xlsx_without_grid_in_ram(
    warehouse: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _gate_allows(monkeypatch)
    read_sizes: list[int] = []
    real_read = StarletteUploadFile.read

    async def spy_read(self: StarletteUploadFile, size: int = -1) -> bytes:
        read_sizes.append(size)
        assert size > 0 and size <= 1024 * 1024, (
            f"UploadFile.read called with unbounded size={size}"
        )
        return await real_read(self, size)

    monkeypatch.setattr(StarletteUploadFile, "read", spy_read)
    monkeypatch.setattr(
        "dms_executor.triage.parse_xlsx_grids",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("parse_xlsx_grids materialized workbook in memory")
        ),
    )

    xlsx_bytes = _make_xlsx(
        {
            "Orders": [
                ["Q3 Export"],
                ["order_id", "sku", "revenue"],
                [1, "SKU-A", 10.5],
                [2, "SKU-B", 20.25],
                [None, None, None],
                ["Generated note: internal warehouse snapshot exceeding forty chars", None, None],
            ],
            "Stock": [
                ["sku", "qty"],
                ["SKU-A", 100],
                ["SKU-B", 250],
            ],
        }
    )

    client = TestClient(create_app())
    r = client.post(
        "/v1/studio/ingest-batch",
        data={"space_id": SPACE_ID},
        files=[
            (
                "files",
                (
                    "ops.xlsx",
                    xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
            ),
            ("files", ("extra.csv", b"sku,qty\nSKU-C,42\n", "text/csv")),
        ],
    )
    assert r.status_code == 200, r.text
    assert read_sizes and all(0 < s <= 1024 * 1024 for s in read_sizes)
    body = r.json()
    assert body["ingested"] == 3

    ro = duckdb.connect(str(warehouse), read_only=True)
    try:
        assert ro.execute("SELECT COUNT(*) FROM bronze.ops_Orders").fetchone() == (2,)
        assert ro.execute("SELECT COUNT(*) FROM bronze.ops_Stock").fetchone() == (2,)
        assert ro.execute("SELECT COUNT(*) FROM bronze.extra").fetchone() == (1,)
        orders_log = dict(
            ro.execute(
                "SELECT id, status || ':' || reason FROM bronze._land_row_log "
                "WHERE ingest_id = ? AND source = 'ops.xlsx#Orders' ORDER BY id",
                [body["ingest_id"]],
            ).fetchall()
        )
        assert orders_log == {
            1: "dropped:above_header",
            3: "accepted:landed",
            4: "accepted:landed",
            5: "dropped:blank_row",
            6: "dropped:trailing_note",
        }
    finally:
        ro.close()


def test_busy_lease_mid_batch_returns_409_not_partial_200(
    warehouse: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """IngestWaitTimeout inside ingest_batch must never be swallowed into ingest_error."""
    import dms_executor

    monkeypatch.setenv("DMS_LAKE_INGEST_WAIT_S", "0.05")
    monkeypatch.setattr(
        dms_executor,
        "ingest_after_readers",
        lambda run, **_k: real_wait(run, attempts=1),
    )
    _gate_allows(monkeypatch)
    client = TestClient(create_app())

    held = connect_serving(warehouse)
    try:
        busy = client.post(
            "/v1/studio/ingest-batch",
            data={"space_id": SPACE_ID},
            files=[
                ("files", ("f1.csv", b"sku,qty\nA,1\n", "text/csv")),
                ("files", ("f2.csv", b"sku,qty\nB,2\n", "text/csv")),
            ],
        )
        assert busy.status_code == 409, busy.text
        detail = busy.json().get("detail") or {}
        assert detail.get("status") == "busy, retrying"
        assert detail.get("code") == "ingest_wait_timeout"
    finally:
        held.close()

    ok = client.post(
        "/v1/studio/ingest-batch",
        data={"space_id": SPACE_ID},
        files=[
            ("files", ("f1.csv", b"sku,qty\nA,1\n", "text/csv")),
            ("files", ("f2.csv", b"sku,qty\nB,2\n", "text/csv")),
        ],
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["ingested"] == 2


def test_readers_stay_non_blocking_and_see_atomic_swap_during_staged_ingest(
    warehouse: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off-lake staging + sliced publish keeps concurrent readers unblocked and atomic."""
    # Force off-lake staging + multi-slice publish at small test row counts.
    monkeypatch.setattr(bronze_mod, "_OFF_LAKE_STAGE_BYTES", 1024)
    monkeypatch.setattr(bronze_mod, "_PUBLISH_SLICE_ROWS", 4000)

    initial_csv = tmp_path / "items_v1.csv"
    initial_csv.write_text(
        "id,sku,price\n" + "".join(f"{i},SKU-{i},1.50\n" for i in range(1, 2001)),
        encoding="utf-8",
    )
    first = ingest_batch([("items.csv", initial_csv)], path=warehouse, space_id=SPACE_ID)
    assert first.ingested == 1

    # Build v2 (> 12,000 rows => 4 publish slices of 4,000 rows).
    v2_csv = tmp_path / "items_v2.csv"
    v2_csv.write_text(
        "id,sku,price\n" + "".join(f"{i},SKU-{i},2.25\n" for i in range(1, 12001)),
        encoding="utf-8",
    )

    stop = threading.Event()
    observed_counts: set[int] = set()
    reader_errors: list[BaseException] = []

    def reader_loop() -> None:
        while not stop.is_set():
            try:
                cur = connect_serving(warehouse)
                try:
                    row = cur.execute("SELECT COUNT(*) FROM bronze.items").fetchone()
                    assert row is not None
                    observed_counts.add(int(row[0]))
                finally:
                    cur.close()
            except BaseException as exc:  # noqa: BLE001
                reader_errors.append(exc)
                break

    threads = [threading.Thread(target=reader_loop, daemon=True) for _ in range(3)]
    for t in threads:
        t.start()
    try:
        second = ingest_batch([("items.csv", v2_csv)], path=warehouse, space_id=SPACE_ID)
        assert second.ingested == 1
    finally:
        stop.set()
        for t in threads:
            t.join(timeout=5.0)

    assert not reader_errors, f"concurrent reader failed during ingest: {reader_errors}"
    # Readers may only ever observe complete v1 (2000) or complete v2 (12000), never 0 or partial.
    assert observed_counts <= {2000, 12000}, f"non-atomic row counts seen: {observed_counts}"

    cur = connect_serving(warehouse)
    try:
        assert cur.execute("SELECT COUNT(*) FROM bronze.items").fetchone() == (12000,)
    finally:
        cur.close()


def test_ingest_scale_bench_self_check() -> None:
    bench_script = ROOT / "scripts" / "verify" / "ingest_scale_bench.py"
    proc = subprocess.run(
        [sys.executable, str(bench_script), "--self-check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
