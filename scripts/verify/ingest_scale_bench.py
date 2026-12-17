#!/usr/bin/env python3
"""Benchmark DMS batch ingest throughput (MB/s) and Peak RSS before vs after.

Generates:
  1. A ~100 MiB multi-file CSV set (default 25 files x 4 MiB).
  2. A single ~1 GiB CSV file (default 1024 MiB).
  3. A calibrated legacy sample (default 10 MiB across 5 files) running the
     pre-fix in-memory grid + DuckDB ``executemany`` per-row log path, so
     before-vs-after MB/s and memory scaling are measured on the same machine
     without waiting hours for 13M ``executemany`` round-trips.

Each arm runs in an isolated child process so ``ru_maxrss`` reports the true,
uncontaminated Peak RSS of that arm.

Usage:
  python scripts/verify/ingest_scale_bench.py
  python scripts/verify/ingest_scale_bench.py --self-check
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import resource
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
for rel in (
    "apps/api",
    "packages/core",
    "packages/cortex_client",
    "packages/executor",
    "packages/ledger",
    "packages/ao_vendor",
    "packages/create_docs",
):
    entry = str(ROOT / rel)
    if entry not in sys.path:
        sys.path.insert(0, entry)

HEADER = "order_id,sku,category,city,order_date,revenue,units,warehouse\n"
_CATEGORIES = ("ELECTRONICS", "PACKAGING", "CHEMICALS", "RAW")
_CITIES = ("Kuala Lumpur", "Singapore", "Penang", "Johor Bahru")
_WAREHOUSES = ("WH-NORTH-01", "WH-SOUTH-02", "WH-EAST-03", "WH-WEST-04")


def _peak_rss_bytes() -> int:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    rss = int(ru.ru_maxrss)
    if sys.platform == "darwin":
        return rss
    return rss * 1024


def _current_rss_bytes() -> int:
    status = Path("/proc/self/status")
    if status.is_file():
        for line in status.read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return int(parts[1]) * 1024
    return _peak_rss_bytes()


def generate_csv(path: Path, target_bytes: int, *, file_seed: int = 0) -> tuple[int, int]:
    """Stream-generate a CSV of approximately ``target_bytes`` in bounded RAM.

    Returns ``(actual_bytes, data_rows)``.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    block_rows = 4096
    template_lines = [
        (
            f"{file_seed * 100_000_000 + i},"
            f"SKU-{(i % 5000):05d},"
            f"{_CATEGORIES[i % 4]},"
            f"{_CITIES[i % 4]},"
            f"2026-07-{(i % 28) + 1:02d},"
            f"{((i % 997) + 10) * 1.25:.2f},"
            f"{(i % 50) + 1},"
            f"{_WAREHOUSES[i % 4]}\n"
        )
        for i in range(1, block_rows + 1)
    ]
    block_text = "".join(template_lines)
    block_bytes = len(block_text.encode("utf-8"))

    rows_written = 0
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(HEADER)
        written = len(HEADER)
        full_blocks = max(0, (target_bytes - written) // block_bytes)
        for b_idx in range(full_blocks):
            if b_idx == 0:
                handle.write(block_text)
            else:
                # Vary leading order_id slightly per block while staying fast.
                offset = file_seed * 100_000_000 + b_idx * block_rows
                chunk = "".join(
                    f"{offset + j},"
                    f"SKU-{(j % 5000):05d},"
                    f"{_CATEGORIES[j % 4]},"
                    f"{_CITIES[j % 4]},"
                    f"2026-07-{(j % 28) + 1:02d},"
                    f"{((j % 997) + 10) * 1.25:.2f},"
                    f"{(j % 50) + 1},"
                    f"{_WAREHOUSES[j % 4]}\n"
                    for j in range(1, block_rows + 1)
                )
                handle.write(chunk)
            written += block_bytes
            rows_written += block_rows

        while written < target_bytes:
            rows_written += 1
            j = rows_written
            line = (
                f"{file_seed * 100_000_000 + j},"
                f"SKU-{(j % 5000):05d},"
                f"{_CATEGORIES[j % 4]},"
                f"{_CITIES[j % 4]},"
                f"2026-07-{(j % 28) + 1:02d},"
                f"{((j % 997) + 10) * 1.25:.2f},"
                f"{(j % 50) + 1},"
                f"{_WAREHOUSES[j % 4]}\n"
            )
            handle.write(line)
            written += len(line)

    return path.stat().st_size, rows_written


def _run_legacy_arm(csv_paths: list[Path], expected_rows: int, wh_path: Path) -> dict[str, Any]:
    """Reproduce the pre-fix in-memory upload + per-row executemany row log."""
    from dms_executor.bronze import ingest_csv_bytes
    from dms_executor.demo_warehouse import connect_file, ensure_demo_warehouse
    from dms_executor.lake_schema import ensure_lake_schemas
    from dms_executor.triage import classify_bytes, parse_csv_grid

    rss_start = _current_rss_bytes()
    t0 = time.perf_counter()

    # Pre-fix studio.py read every uploaded file into memory up front.
    payloads: list[tuple[str, bytes]] = [(p.name, p.read_bytes()) for p in csv_paths]
    ingest_id = str(uuid.uuid4())
    db = ensure_demo_warehouse(wh_path)
    log_rows: list[tuple[int, str, str, str]] = []
    total_landed = 0

    for filename, raw in payloads:
        _ = classify_bytes(filename=filename, data=raw)
        grid = parse_csv_grid(raw)
        fates = [(i + 1, "accepted", "landed") for i in range(1, len(grid))]
        # Pre-fix bronze.py decoded the whole bytes, replaced newlines, wrote temp text,
        # and ran ALTER TABLE per float column.
        text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
        if not text.endswith("\n"):
            text += "\n"
        receipt = ingest_csv_bytes(filename=filename, data=text.encode("utf-8"), path=db)
        total_landed += receipt.ingested
        for row_id, status, reason in fates:
            log_rows.append((row_id, filename, status, reason))

    con = connect_file(db, write=True)
    try:
        ensure_lake_schemas(con)
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS bronze._land_row_log_legacy (
              ingest_id VARCHAR,
              id INTEGER,
              source VARCHAR,
              status VARCHAR,
              reason VARCHAR
            )
            """
        )
        con.executemany(
            "INSERT INTO bronze._land_row_log_legacy "
            "(ingest_id, id, source, status, reason) VALUES (?, ?, ?, ?, ?)",
            [(ingest_id, r_id, src, st, rsn) for r_id, src, st, rsn in log_rows],
        )
    finally:
        con.close()

    elapsed_s = time.perf_counter() - t0
    peak_rss = _peak_rss_bytes()
    total_bytes = sum(p.stat().st_size for p in csv_paths)
    if total_landed != expected_rows:
        raise RuntimeError(f"legacy landed {total_landed} rows, expected {expected_rows}")
    return {
        "arm": "before_legacy",
        "files": len(csv_paths),
        "bytes": total_bytes,
        "mib": round(total_bytes / (1024 * 1024), 2),
        "mb_decimal": round(total_bytes / 1_000_000, 2),
        "rows": total_landed,
        "elapsed_s": round(elapsed_s, 3),
        "mib_per_s": round((total_bytes / (1024 * 1024)) / elapsed_s, 3),
        "mb_per_s": round((total_bytes / 1_000_000) / elapsed_s, 3),
        "rss_start_mib": round(rss_start / (1024 * 1024), 1),
        "peak_rss_mib": round(peak_rss / (1024 * 1024), 1),
    }


def _run_after_arm(
    arm_name: str, csv_paths: list[Path], expected_rows: int, wh_path: Path
) -> dict[str, Any]:
    """Run the streaming disk-staged + bulk row-log ``ingest_batch`` path."""
    import duckdb
    from dms_executor.batch_ingest import ingest_batch

    os.environ.setdefault("DMS_LAKE_MEMORY_LIMIT", "512MB")
    rss_start = _current_rss_bytes()
    t0 = time.perf_counter()

    items: list[tuple[str, Path]] = [(p.name, p) for p in csv_paths]
    receipt = ingest_batch(items, path=wh_path)

    elapsed_s = time.perf_counter() - t0
    peak_rss = _peak_rss_bytes()
    total_bytes = sum(p.stat().st_size for p in csv_paths)

    if receipt.ingested != len(csv_paths):
        raise RuntimeError(
            f"{arm_name}: ingested {receipt.ingested}/{len(csv_paths)}: "
            f"{[f.reason for f in receipt.files]}"
        )

    # Verify landed rows, _src provenance, and _land_row_log lineage from a new RO handle.
    con = duckdb.connect(str(wh_path), read_only=True)
    try:
        landed_sum = 0
        tables_checked: set[str] = set()
        for entry in receipt.files:
            if not entry.ingested or not entry.table:
                continue
            schema, tbl = entry.table.split(".", 1)
            qual = f'{schema}."{tbl}"'
            has_source_file = bool(
                con.execute(
                    """
                    SELECT 1 FROM information_schema.columns
                     WHERE table_schema = ? AND table_name = ? AND column_name = '_source_file'
                     LIMIT 1
                    """,
                    [schema, tbl],
                ).fetchone()
            )
            if has_source_file and entry.file:
                src_label = f"{entry.file}#{entry.sheet}" if entry.sheet else entry.file
                row = con.execute(
                    f"SELECT COUNT(*), MIN(_src[1].row), MAX(_src[1].row) FROM {qual} "
                    "WHERE _source_file = ?",
                    [src_label],
                ).fetchone()
                if (row is None or int(row[0] or 0) == 0) and src_label != entry.file:
                    row = con.execute(
                        f"SELECT COUNT(*), MIN(_src[1].row), MAX(_src[1].row) FROM {qual} "
                        "WHERE _source_file = ?",
                        [entry.file],
                    ).fetchone()
            else:
                if qual in tables_checked:
                    continue
                tables_checked.add(qual)
                row = con.execute(
                    f"SELECT COUNT(*), MIN(_src[1].row), MAX(_src[1].row) FROM {qual}"
                ).fetchone()
            cnt, min_r, max_r = row  # type: ignore[misc]
            if int(cnt) > 0 and (int(min_r) != 1 or int(max_r) != int(cnt)):
                detail = f"file={entry.file}" if has_source_file and entry.file else "whole_table"
                raise RuntimeError(
                    f"{arm_name}: _src row provenance mismatch on {entry.table} ({detail}): "
                    f"cnt={cnt}, min={min_r}, max={max_r}"
                )
            landed_sum += int(cnt)
        if landed_sum != expected_rows:
            raise RuntimeError(f"{arm_name}: landed {landed_sum} rows, expected {expected_rows}")

        range_sum_row = con.execute(
            """
            SELECT COALESCE(SUM(id_end - id_start + 1), 0), COUNT(*)
              FROM bronze._land_row_ranges
             WHERE ingest_id = ? AND status = 'accepted'
            """,
            [receipt.ingest_id],
        ).fetchone()
        logged_accepted = int(range_sum_row[0]) if range_sum_row else 0
        span_count = int(range_sum_row[1]) if range_sum_row else 0
        if logged_accepted != expected_rows:
            raise RuntimeError(
                f"{arm_name}: row log recorded {logged_accepted} accepted, expected {expected_rows}"
            )
        # Spot-check _land_row_log view resolution on first and last row of the first file.
        first_src = csv_paths[0].name
        first_hit = con.execute(
            "SELECT status, reason FROM bronze._land_row_log "
            "WHERE ingest_id = ? AND source = ? AND id = 2",
            [receipt.ingest_id, first_src],
        ).fetchone()
        if first_hit != ("accepted", "landed"):
            raise RuntimeError(f"{arm_name}: _land_row_log view check failed: {first_hit}")
    finally:
        con.close()

    return {
        "arm": arm_name,
        "files": len(csv_paths),
        "bytes": total_bytes,
        "mib": round(total_bytes / (1024 * 1024), 2),
        "mb_decimal": round(total_bytes / 1_000_000, 2),
        "rows": landed_sum,
        "log_spans": span_count,
        "elapsed_s": round(elapsed_s, 3),
        "mib_per_s": round((total_bytes / (1024 * 1024)) / elapsed_s, 3),
        "mb_per_s": round((total_bytes / 1_000_000) / elapsed_s, 3),
        "rss_start_mib": round(rss_start / (1024 * 1024), 1),
        "peak_rss_mib": round(peak_rss / (1024 * 1024), 1),
    }


def _worker_main(spec_path: Path) -> int:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    mode = spec["mode"]
    paths = [Path(p) for p in spec["paths"]]
    expected_rows = int(spec["expected_rows"])
    wh = Path(spec["wh"])
    if mode == "legacy":
        res = _run_legacy_arm(paths, expected_rows, wh)
    else:
        res = _run_after_arm(spec["arm"], paths, expected_rows, wh)
    Path(spec["out"]).write_text(json.dumps(res), encoding="utf-8")
    return 0


def _spawn_arm(
    scratch: Path,
    *,
    mode: str,
    arm: str,
    paths: list[Path],
    expected_rows: int,
) -> dict[str, Any]:
    wh = scratch / f"{arm}.duckdb"
    spec_file = scratch / f"{arm}_spec.json"
    out_file = scratch / f"{arm}_out.json"
    spec_file.write_text(
        json.dumps(
            {
                "mode": mode,
                "arm": arm,
                "paths": [str(p) for p in paths],
                "expected_rows": expected_rows,
                "wh": str(wh),
                "out": str(out_file),
            }
        ),
        encoding="utf-8",
    )
    try:
        subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--worker-spec", str(spec_file)],
            check=True,
            env={**os.environ, "DMS_PLAIN_PATH": "0"},
        )
        return json.loads(out_file.read_text(encoding="utf-8"))
    finally:
        wh.unlink(missing_ok=True)
        Path(f"{wh}.wal").unlink(missing_ok=True)


def run_benchmark(
    *,
    multi_mib: float,
    multi_files: int,
    single_mib: float,
    legacy_sample_mib: float,
    self_check: bool = False,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="dms-ingest-bench-") as tmp_str:
        tmp = Path(tmp_str)
        report: dict[str, Any] = {"arms": {}}

        if legacy_sample_mib > 0:
            leg_files_n = min(5, max(1, multi_files))
            per_file_bytes = max(1024, int((legacy_sample_mib * 1024 * 1024) / leg_files_n))
            leg_dir = tmp / "legacy_set"
            leg_paths: list[Path] = []
            leg_rows = 0
            for idx in range(leg_files_n):
                p = leg_dir / f"leg_{idx:02d}.csv"
                _b, r = generate_csv(p, per_file_bytes, file_seed=idx + 1)
                leg_paths.append(p)
                leg_rows += r
            leg_res = _spawn_arm(
                tmp,
                mode="legacy",
                arm="before_legacy_sample",
                paths=leg_paths,
                expected_rows=leg_rows,
            )
            for p in leg_paths:
                p.unlink(missing_ok=True)
            leg_mib_s = max(leg_res["mib_per_s"], 1e-6)
            leg_res["projected_100mib_s"] = round(multi_mib / leg_mib_s, 1)
            leg_res["projected_1gib_s"] = round(single_mib / leg_mib_s, 1)
            report["arms"]["before_legacy_sample"] = leg_res

        # Arm 1: ~100 MiB multi-file CSV batch
        multi_dir = tmp / "multi_set"
        per_multi_bytes = max(1024, int((multi_mib * 1024 * 1024) / multi_files))
        multi_paths: list[Path] = []
        multi_rows = 0
        for idx in range(multi_files):
            p = multi_dir / f"batch_{idx:03d}.csv"
            _b, r = generate_csv(p, per_multi_bytes, file_seed=100 + idx)
            multi_paths.append(p)
            multi_rows += r
        multi_res = _spawn_arm(
            tmp,
            mode="after",
            arm="after_multi_csv",
            paths=multi_paths,
            expected_rows=multi_rows,
        )
        for p in multi_paths:
            p.unlink(missing_ok=True)
        report["arms"]["after_multi_csv"] = multi_res

        # Arm 2: ~1 GiB single CSV
        single_path = tmp / "single_large.csv"
        _b, single_rows = generate_csv(
            single_path, max(1024, int(single_mib * 1024 * 1024)), file_seed=999
        )
        single_res = _spawn_arm(
            tmp,
            mode="after",
            arm="after_single_csv",
            paths=[single_path],
            expected_rows=single_rows,
        )
        single_path.unlink(missing_ok=True)
        report["arms"]["after_single_csv"] = single_res

        if "before_legacy_sample" in report["arms"]:
            before_rate = report["arms"]["before_legacy_sample"]["mib_per_s"]
            report["speedup_multi_x"] = round(multi_res["mib_per_s"] / max(before_rate, 1e-6), 1)
            report["speedup_single_x"] = round(
                single_res["mib_per_s"] / max(before_rate, 1e-6), 1
            )

        if self_check:
            assert multi_res["rows"] == multi_rows
            assert single_res["rows"] == single_rows
            assert multi_res["log_spans"] == multi_files
            assert single_res["log_spans"] == 1
            if "before_legacy_sample" in report["arms"]:
                assert multi_res["mib_per_s"] > report["arms"]["before_legacy_sample"]["mib_per_s"]

        return report


def main(argv: list[str] | None = None) -> int:
    # Keep csv module referenced for lint cleanliness when imported by callers.
    _ = csv.QUOTE_MINIMAL
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--multi-mb", type=float, default=100.0, help="Multi-file total MiB")
    parser.add_argument("--multi-files", type=int, default=25, help="File count in multi-file set")
    parser.add_argument("--single-mb", type=float, default=1024.0, help="Single CSV MiB")
    parser.add_argument(
        "--legacy-sample-mb",
        type=float,
        default=10.0,
        help="Sample MiB for live pre-fix legacy arm (0 to skip)",
    )
    parser.add_argument("--self-check", action="store_true", help="Fast smoke verification")
    parser.add_argument("--json-out", type=str, default="", help="Optional JSON output path")
    parser.add_argument("--worker-spec", type=str, default="", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.worker_spec:
        return _worker_main(Path(args.worker_spec))

    if args.self_check:
        res = run_benchmark(
            multi_mib=2.5,
            multi_files=5,
            single_mib=3.0,
            legacy_sample_mib=1.0,
            self_check=True,
        )
    else:
        res = run_benchmark(
            multi_mib=args.multi_mb,
            multi_files=args.multi_files,
            single_mib=args.single_mb,
            legacy_sample_mib=args.legacy_sample_mb,
        )

    text = json.dumps(res, indent=2)
    print(text)
    if args.json_out:
        Path(args.json_out).write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
