# NAS shim follow-up (join, figures, attribution)

Keywords: unverified_join, catalog FK, name-match FK, OrderID, 1997, figure_not_in_rows, narrative_from_rows, served_provider, claude-code, empty_reply, IngestWaitTimeout, Northwind, #1007, #1004

Main idea: DuckDB bronze tables expose no PK/FK, so rule 16 refused Northwind `order_details x orders`. Catalog constraints plus high-confidence key-name/type matches are now verified links. Question literals stay in the answer. Recover writes a real summary. Shim stamps who answered and retries empty 200s. Not PASS.

PREFLIGHT: HIT `docs/subagents_findings/2026-12-12_plain-path-default.md`, `2026-12-12_llm-direct-01.md`

## Root causes

1. `_ontology_from_schema` skipped tables without a PK flag. DuckDB CSV ingest has none, so catalog links were empty and top-5 abstained `has no declared link`.
2. Stored links, when present, hid catalog FKs.
3. The figure check treated 1997 in "orders in 1997" as an invented quantity.
4. Recover's multi-row sentence was `Here are the query results.`
5. Shim 200s with empty content did not fail over. `served_provider` / `model_calls` were unset.
6. `act_as_user` warehouse questions and ingest 500 on `IngestWaitTimeout`.

## What this does

- Measure declared catalog FKs and unique `OrderID`/`CustomerID`-style name/type matches. Generic `id` still refuses.
- Allow numeric literals that already appear in the question.
- Recover a sentence that names every row and its top figures.
- Stamp `claude-code/<model>` (or `cursor-agent`) and count `model_calls`.
- Log `empty_reply` (no prompt body) and retry the next backend once.
- Northwind questions; ingest retries with `busy, retrying`.

## Tests

`tests/test_plain_path_01.py` Northwind name-match join, lookup-name check, question year 1997. `tests/test_cli_shim_01.py` empty-200 failover. `tests/test_llm_direct_01.py` attribution and empty hop walk. `tests/test_act_as_user_01.py` Northwind set and ingest backoff. Figure-words tests expect row-backed recover, not an abstain.

Live NAS remeasure pending. Not PASS.
