"""Land a folder or a .zip of spreadsheets into a Parquet lake (DMS-INGEST-01).

  python scripts/land_folder.py SOURCE --out NEW_DIR [--memory-limit 512MB]
      [--threads 2] [--temp-dir DIR] [--rss-limit-mb 1024] [--batch-rows 20000]
      [--rows-per-part 2000000] [--no-raw-copy]

Writes NEW_DIR/manifest.jsonl (sha256 per input), receipts.jsonl (rows in,
landed, dropped by reason, per sheet), land_report.json (totals, DuckDB
settings read back, peak RSS, times) and lake/<table>/part-*.parquet.
NEW_DIR must be new or empty, so a slip of the shell cannot overwrite a lake.

Prints the report summary as JSON. Exit 0 only when every row is conserved,
every landed row is re-counted from Parquet, and peak RSS stayed under the
limit. Exit 1 otherwise, 2 when a limit stopped the land.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _pkg in (
    "apps/api",
    "packages/core",
    "packages/cortex_client",
    "packages/executor",
    "packages/ledger",
):
    _p = str(ROOT / _pkg)
    if _p not in sys.path:
        sys.path.insert(0, _p)

from dms_executor.folder_land import LandAborted, LandLimits, land_folder  # noqa: E402

_SUMMARY_KEYS = (
    "status",
    "status_detail",
    "ok",
    "files_seen",
    "duplicate_files",
    "sheets_seen",
    "rows_in",
    "rows_landed",
    "rows_dropped",
    "rows_dropped_total",
    "rows_verified",
    "conserved",
    "receipts_total",
    "receipts_conserved",
    "receipts_landing",
    "receipts_verified",
    "duckdb_settings",
    "rss_limit_bytes",
    "peak_rss_bytes",
    "rss_within_limit",
    "land_s",
    "verify_s",
    "elapsed_s",
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("source", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--memory-limit", default=None, help="DuckDB memory_limit, e.g. 512MB")
    ap.add_argument("--threads", type=int, default=2)
    ap.add_argument("--temp-dir", type=Path, default=None)
    ap.add_argument("--rss-limit-mb", type=int, default=None)
    ap.add_argument("--batch-rows", type=int, default=20_000)
    ap.add_argument("--rows-per-part", type=int, default=2_000_000)
    ap.add_argument("--no-raw-copy", action="store_true")
    args = ap.parse_args(argv)

    limits = LandLimits(
        threads=args.threads,
        temp_directory=args.temp_dir,
        rss_limit_bytes=args.rss_limit_mb * 1024 * 1024 if args.rss_limit_mb else None,
        batch_rows=args.batch_rows,
        rows_per_part=args.rows_per_part,
        keep_raw=not args.no_raw_copy,
    )
    if args.memory_limit:
        limits.memory_limit = args.memory_limit
    code = 0
    try:
        land_folder(args.source, args.out, limits)
    except LandAborted:
        code = 2
    except ValueError as exc:  # bad source, non-empty out dir, bad memory_limit
        print(f"error: {exc}", file=sys.stderr)
        return 2
    report = json.loads((args.out / "land_report.json").read_text(encoding="utf-8"))
    print(json.dumps({k: report.get(k) for k in _SUMMARY_KEYS}, sort_keys=True))
    if code == 0 and not report.get("ok"):
        code = 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
