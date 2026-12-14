# Bulk row-log spans, streaming uploads, and off-lake staged ingest

Keywords: _write_land_row_log, _land_row_ranges, batch_ingest, UploadFile, streaming, openpyxl, off-lake staging, IngestWaitTimeout, 409, #1007

Main idea: `_write_land_row_log` replaced per-row `executemany` with contiguous spans in `bronze._land_row_ranges` loaded via DuckDB `read_csv` and projected through `VIEW bronze._land_row_log` (migrating legacy base tables automatically). Studio uploads stream 1 MiB chunks to disk, run `batch_ingest` in the threadpool, stream-triage CSV/Excel without full grids in RAM, and stage >=1 MiB CSVs off-lake with sliced publish so concurrent readers stay non-blocking and `IngestWaitTimeout` propagates cleanly to HTTP 409. Bench: legacy 0.062 MiB/s vs 100 MiB (25 files) in 20.84s (4.80 MiB/s, 176.5 MiB RSS) and 1 GiB CSV in 60.01s (17.07 MiB/s, 1053.1 MiB RSS). Not PASS.

PREFLIGHT: HIT `docs/subagents_findings/2026-12-12_nas-lease-deadlock.md` and `tests/test_land_row_log.py`.
