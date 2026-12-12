# Uncap AI rows, multi-row summary-stats compose, user/export unmask, and CLI shim scale

Keywords: plain_path, plain_figures, summary_stats, 214 rows, DMSMASK_name, xlsx_export, bi_export, AnswerRowsTable, DMS_PLAIN_SKIP_COMPOSE, DMS_SHIM_CONCURRENCY, plan_limit_backoff, DMS_LLM_DIRECT_HOPS, least-busy

Main idea: AI path returns full rows (no 200 cap, no capped prose). Multi-row answers compose from full rows (up to 500 inline) plus `<summary_stats>` over 100% of rows; `plain_figures` accepts full-result category/distinct counts and embedded date/code literals (`2026-10-05`, `SUP-214`, `sales_2023`) and never falls back to `"Here are the query results."` on placeholder misses. Default unmask reverses `DMSMASK_*` in user-facing text, rows, chart, xlsx, and BI exports while keeping the LLM wire masked (`per-ask cloned Masker`). Scalar 1x1 answers skip compose on `DMS_LLM_DIRECT=1`. CLI shim defaults concurrency 6 with AIMD plan-limit backoff, scoped `--resume`, single-tool JSON parsing, stdin for >90 KB prompts, and least-busy hop pools. Not PASS.

PREFLIGHT: HIT `docs/subagents_findings/2026-12-12_llm-direct-01.md` and `2026-12-12_nas-summary-format.md`.
