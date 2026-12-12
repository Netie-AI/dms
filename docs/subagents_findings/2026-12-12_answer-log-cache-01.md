# DMS-ANSWERLOG-01 + DMS-CACHE-01

Keywords: DMS_ANSWER_LOG, DMS_SIM_CACHE, answer_log, result_id, data_version, sql_fingerprint, embedding, grants_hash, parquet, DMS-MEM-01

Main idea: Per-Space DuckDB answer log plus daily Parquet, full results behind result_id, no raw rows in the log. Similarity cache lookup is exact question, SQL fingerprint, then local hashing embedding plus an equivalence check (else ask-back). Identical grants only. Eval-pack questions excluded. Unchanged data_version serves the stored full result; an ingest bump re-runs saved SQL live. Store Protocol is four methods so DMS-MEM-01 can share it. Flags default off, digit 1 only. Not PASS.

PREFLIGHT: MISS. No prior finding for ANSWERLOG or SIM_CACHE.

## What

- `packages/executor/dms_executor/answer_store.py`: `AnswerStore` Protocol (`put_result`, `get_result`, `append`, `records`). DuckDB index, daily Parquet under `parquet/dt=YYYY-MM-DD/`, full results as JSON by `result_id`.
- `packages/executor/dms_executor/answer_log.py`: local hashing embedding (no API key), SQL fingerprint via `normalize_sql`, grants hash, per-table `data_version` bumped on ingest.
- `packages/executor/dms_executor/sim_cache.py`: lookup order, SQL-literal equivalence check, serve or live re-run, ask-back on near-miss.
- Ingest bump in `bronze.ingest_csv_bytes` and `write_bronze_rows`. Ask hook in `Executor._live_ask` / `live_ask`. Fingerprint reuse in `sql_loop.run_readonly` and `plain_path._execute`.
- Fixtures: 100 paraphrase pairs, 100 near-miss pairs.

## Numbers (this PR)

`tests/test_answer_log_cache_01.py`: 13 passed in 38.90s.

- 1,000 asks logged with result_id and data_version; daily Parquet row count 1,000.
- Replay: stored result_sha256 matches live `item_result_hash` when data is unchanged.
- Paraphrase pairs: n=100 hits=100 hit_rate=1.000 p50_ms=5.851 wrong_serves=0.
- Near-miss pairs: n=100 hits=0 askbacks=100 hit_rate=0.000 p50_ms=8.248 wrong_serves=0.
- Ingest of a changed table bumps data_version and cache_action=rerun (count 1 -> 3).
- Stub 52 not remeasured (flags off). Not PASS.

## Not done

Live ask-path p50 on a customer Space. Stub 52 not remeasured (flags off). DMS-MEM-01 is another branch; this store stays four methods.
