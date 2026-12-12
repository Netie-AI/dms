# Uncap AI rows, skip scalar compose, scale CLI shim concurrency and hop pool

Keywords: plain_path, ROW_LIMIT, 214 rows, xlsx_export, AnswerRowsTable, DMS_PLAIN_SKIP_COMPOSE, DMS_SHIM_CONCURRENCY, plan_limit_backoff, DMS_LLM_DIRECT_HOPS, least-busy

Main idea: The AI path no longer caps results at 200 rows or tells the model the harness capped rows. Full results return on the envelope and export to CSV and Excel; AnswerRowsTable paginates past 25 rows. Scalar 1x1 answers on DMS_LLM_DIRECT skip compose (1 call instead of 3). CLI shim defaults to concurrency 6 with AIMD plan-limit detection/backoff and least-busy routing across comma-separated backend pools. Fake-claude 2.5s/call 10-user p50 drops from 32.89s to 12.74s (3-call), 8.01s (2-shim pool), and 2.74s (scalar). Not PASS.

PREFLIGHT: HIT `docs/subagents_findings/2026-12-12_llm-direct-01.md` and `2026-12-12_nas-summary-format.md`.
