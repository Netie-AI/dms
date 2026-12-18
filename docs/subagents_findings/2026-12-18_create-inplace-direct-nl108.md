# Create in-place SQL + direct hops (NL108)

Keywords: DMS_CREATE_INPLACE, DMS_LLM_DIRECT, OPENVAULT_URL, create_generator.default_transport, create_app_run, build_space_catalog, execute_space_sql, ov_api_key_required, MySQL dialect, read-only SQL

Main idea: Default-off `DMS_CREATE_INPLACE=1` lets Create apps catalog and query a Space's connected in-place database (MySQL, Postgres, SQLite, DuckDB) through existing AST guards. Direct hops skip `OPENVAULT_URL` and a missing `ov_` key on a demo tenant only. Flag off is the warehouse path. Not PASS.

PREFLIGHT: HIT. llm-direct-01 and create-app-01 were on file.

## What

- `default_transport` requires `OPENVAULT_URL` only when `direct_enabled()` is false. On, it calls `post_chat(..., url='')`.
- Studio Create/apps/docs `_key` accepts a missing `ov_` key when `direct_enabled()` is true. A customer tenant still 401s.
- `generate_app` / `query_app` use `build_space_catalog` + `execute_space_sql` when the flag is `1` and the Space has a connected source. `space_id` was already stored on the app record.

## Tests

`tests/test_create_inplace_direct_nl108.py` plus `tests/test_create_app_01.py`: 36 passed.

## Remaining

Live Create against a real MySQL/Postgres host is unmeasured. Not PASS.
