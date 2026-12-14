# Plain-path DuckDB serving-lease leak

Keywords: ServingLeaseCap, schema_unavailable, plain_path, _build_map, _execute, DuckDB, lease_refs, BIRD 98, gender_id, 519, 203

Main idea: `_build_map` and `_execute` closed the `Db` handle only when `dialect == sqlite`. On DuckDB every schema build and every `run_sql` kept a serving lease. After 32 the next ask raised `ServingLeaseCap`, which `schema_map` rendered as `schema_unavailable` while the process was idle. Close every dialect in `finally` / `Db` as a context manager. 100 sequential DuckDB asks, including raises, end at `lease_refs == 0`. The 519 vs 203 female-hero count is the SQL the model wrote (the other `gender_id`), not a race and not a harness rewrite. Not PASS.

PREFLIGHT: HIT `docs/subagents_findings/2026-12-12_plain-path-default.md`. No prior finding for this leak.

## Leak

`Db` for DuckDB calls `open_lake` (one serving lease, cap 32). `Db.close()` always gives it back. `plain_path.py` skipped that close unless sqlite, in `_build_map` and `_execute`. The tool loop only executes through `_execute`. `_measure_catalog_join` already closed. `stated_values.vet` already closes `connect_serving`.

2026-12-14 merge of main: main had already landed the always-close in `_build_map` and `_execute` (see `2026-12-12_nas-lease-deadlock.md`) and `Db.__enter__`/`__exit__`. Main's code is kept as is. This PR now adds only the per-dialect exit coverage below.

## 519 vs 203

A COUNT that joins the gender label table on `Female` is the asked count. A COUNT that filters `gender_id = 1` is the other label (Male in that lookup). Both are deterministic. The figure check serves whichever number the statement returned. No keyword guard (DR-0012). Test uses a tiny invented warehouse, not pack gold.

## Tests

`tests/test_plain_path_lease_01.py`: `_build_map` / `_execute` release on ok and raise; 100 sequential `run_plain` asks; gender-label SQL shapes. Parametrised over DuckDB and SQLite: every `Db` the plain path opens is closed on success, on a SQL error, on a raise (sample read, model call) and on `statement_timeout` (timer shortened, a long query interrupted), both through `_build_map`/`_execute` and through `run_plain`. With the old sqlite-only close restored, the DuckDB cases fail. No live key. Not PASS.
