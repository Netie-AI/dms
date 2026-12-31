# COMPANY-RULES-01 (job 2)

Keywords: DMS_COMPANY_RULES, e2f5b84a, sqlite3, clause-1, SEND_MAX, Word, PDF

Main idea: Land the company-rules feature alone from `e2f5b84a` onto current main, plus the SQLite clause-1 probe. Flag off unless digit `1`. Off is byte-identical. Live accuracy unmeasured. Not PASS.

PREFLIGHT: PARTIAL. Hits BIRD/harness findings. No prior company-rules retrieval fix. #1148 must not merge as is (conflicts with main; also date/spelling/signed-tool).

## What landed

- Steward uploads PDF/DOCX, approves whole passages, live rules go in `<company_rules>`.
- Cite only a rule the executed SQL applies. Unreadable store: no figure.
- SQLite warehouses: stdlib `sqlite3` URI `file:{path}?mode=ro` for the value probe. DuckDB serving has `enable_external_access=false` and the image cannot INSTALL sqlite into `/.duckdb`.
- `company_rules_unreadable` in `plain_reasons` and `reasonCopy.ts`.

## Left out (job 3)

`SEND_MAX = 12` still ranks with exact English tokens. A Chinese question gets 0 overlap. "revenues" misses "revenue".
