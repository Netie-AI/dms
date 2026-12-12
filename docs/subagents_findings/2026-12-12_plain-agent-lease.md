# Plain-agent DuckDB serving-lease close

Keywords: ServingLeaseCap, schema_unavailable, plain_path, _sample_values, _build_map, _execute, DuckDB, lease_refs, PR 993, PR 1003

Main idea: PR 993 added `_sample_values` with the same sqlite-only `db.close()` as `_build_map` and `_execute`. DuckDB serving leases never returned. Close every dialect in `finally` / `with Db`. Same close as PR 1003 on the shared sites. Not PASS.

PREFLIGHT: HIT `docs/subagents_findings/2026-12-12_plain-agent-01.md`. PR 1003 covers `_build_map` and `_execute` on the default-on path.

## Leak

`Db` for DuckDB calls `open_lake` (one serving lease, cap 32). `Db.close()` always gives it back. The agent loop opens a handle in `_build_map`, `_sample_values`, and `_execute`. Skipping close except sqlite leaked one lease per hop. After 32 the next ask raised `ServingLeaseCap`.

## Tests

`tests/test_plain_agent_01.py`: `_sample_values` / `_build_map` / `_execute` release on ok and raise; 40 sequential DuckDB samples stay idle. No live key. Does not copy `tests/test_plain_path_lease_01.py` from PR 1003. Not PASS.
