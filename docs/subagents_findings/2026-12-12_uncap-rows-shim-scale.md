# Uncap AI rows, deterministic all-shape row summaries, figure rejection logging, unmask, and shim scale

Keywords: plain_path, plain_figures, narrative_from_rows, build_summary_stats, plain_figure_rejected, RM178,877,384.83, 214 rows, DMSMASK_name, xlsx_export, bi_export, DMS_SHIM_CONCURRENCY, least-busy

Main idea: AI path returns full rows (no 200 cap). Whenever compose or the figure check fails, `narrative_from_rows` builds a deterministic row-backed sentence for every shape (1x1, 1xN labelled values, 2..5 rows stated briefly, >5 rows with count, top items, and `build_summary_stats` totals), so `_TABLE_SENTENCE` never reaches the user while rows exist. `plain_figures` logs the exact rejected figure (`plain_figure_rejected`), normalizes attached currency prefixes (`RM178,877,384.83`), and accepts same-row differences, percentages, and complete additive column sums (`envelope.py` E4 aligned with E13) while keeping invented-figure gates intact. Default unmask reverses `DMSMASK_*` in text, rows, xlsx, and BI exports. CLI shim defaults concurrency 6 with AIMD backoff and least-busy pools. Not PASS.

PREFLIGHT: HIT `docs/subagents_findings/2026-12-12_llm-direct-01.md` and `2026-12-12_nas-summary-format.md`.
