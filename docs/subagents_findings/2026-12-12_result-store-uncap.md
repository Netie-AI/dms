# Result store; no injected LIMIT

Keywords: result_store, ROW_CAP, LIMIT, parquet, sha256, preview, paging, download, statement_timeout, E13

Main idea: DMS never injects LIMIT on executed SQL. Every result is Parquet with exact row_count and sha256. Chat and the model see a 50-row preview plus the count and schema. Page and download the store. Timeouts, not caps.

## What changed

Caps at `ai_floor_direct.py` (200), `big_schema.py` (200), `plain_path.py` (200), `harness_sql.py` (1000) no longer cut computed or returned rows. `prepare_sql` validates read-only and does not wrap. `fetch_capped` times out via `interrupt`. Connect ingest driver caps stay.

Envelope `rows` stay the full set so E13 (`include.row_count` equals `envelope.rows`) and E14 stay intact. The model payload is preview plus `row_count`, never a silent truncation.

## Store

`packages/executor/dms_executor/result_store.py` (duckdb.execute lives only here for this write). Sidecar json + parquet. Canonical sha256 over columns and every cell. File sha256 of the parquet bytes. Ids from `mint_id("res")`. `DMS_RESULT_STORE` directory, else `$TMPDIR/dms_results`.

Routes: `GET /v1/results/{id}` and `GET /v1/results/{id}/download?format=`. Both call `compliance_gate` then wiring. XLSX via `dms_core.xlsx_ooxml`, not openpyxl save.

## Tests

`tests/test_result_store_01.py`: 25,000-row list, parquet count 25000, canonical hash matches a re-run, no `_dms_bounded` / `_dms_cap`. Preview 50. Page and csv/xlsx/parquet. Timeout is `statement_timeout`. HTTP page and download. Index is an LRU of 32; sidecar JSON plus Parquet stay the source of truth.

`tests/test_scale_nightly_13.py` self-check runs `scale_nightly_gate.py` in a subprocess so Linux `ru_maxrss` is the 200-row smoke, not the pytest shard. `DEFAULT_RSS_BYTES` stays `1024**3`. Do not raise the nightly RSS cap.

Not PASS. Live pack unmeasured.
