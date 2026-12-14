# NAS ask-path write lease deadlock

Keywords: IngestWaitTimeout, unverified_join, check_unavailable, connect_file, connect_serving, serving lease, 1997, busy retrying, Warehouse Ops, #1007, #1003

Main idea: `check_sql_against_space` opened a write `connect_file` while the ask already held a serving read, so every join hit `IngestWaitTimeout` and abstained `unverified_join:check_unavailable`. Ingest after those asks 500ed. DuckDB `_build_map`/`_execute` also skipped `db.close()`. Join check is `connect_serving`. Ingest waits for readers with backoff and returns 409 `busy, retrying`. Recover restates a How many question so 1997 stays in the sentence. Not PASS.

PREFLIGHT: HIT `docs/subagents_findings/2026-12-12_nas-shim-join-figures.md` and PR #1003 lease close.
