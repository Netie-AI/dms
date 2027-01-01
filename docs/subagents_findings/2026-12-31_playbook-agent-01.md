# playbook-agent-01

PREFLIGHT: MISS. Plain path, company rules (PR 1163/1164), and BIRD personal-data refusals were on file. No prior playbook-agent finding.

`DMS_PLAYBOOK_AGENT` default off, digit 1 only. On, one agent loop answers from a per-Space playbook. Off, take_playbook returns None and the live path is unchanged.

Playbook file format `playbook/1` (`docs/PLAYBOOK.md`): rules, definitions, columns, value examples, joins, date formats, approved examples. Approved company rules join the prefix up to 24,000 characters (PR 1164 packing). System prefix carries `cache_control: ephemeral`.

Checks are repair tool errors. Question-word PII does not refuse a playbook aggregate. Listed personal values are masked.

Waste: company-rules checker system prefix now caches; JSON after a sentence parses; pinned OpenVault calls send `model` and `strict: true`.

Invented mill `scripts/eval_playbook.py --self-check`: right=3 wrong=0 refused=0.

NL-185 live on d0d8a55: playbook agent scored 0 right on BIRD/sales/factory because schema and SQL read only the warehouse file. In-place Space tables were invisible. Loop end returned None and the old path answered. Fix: Space catalog + `execute_space_sql`, abstain instead of None, count model calls, schema+samples in the prefix, stop after checked rows.

NL-185 rerun on 6b54bcc: 17 sales answers, 0 right, before credit ran out. Causes: prefix never named the SQL dialect; first successful query was served with no review; approved rules omitted company-document sentences; single-source rewrite left schema-qualified columns; database errors escaped as a generic abstain; provider credit/5xx looked like missing data. Fix is generic: dialect notes, one review turn, document passages in the prefix, column rewrite, DB error back to the model, status `provider_failed`. Live remeasure not run. Not PASS.

Live probe on c77d0e49 still served reduced totals: the model still wrote DuckDB `~` as a prefix match. Follow-up is generic: sqlglot rewrite of a leading-`^` full match to `regexp_matches`, free review turn, row-backed fallback sentence, `provider_failed` / `usage_limited`, `served_model` stamp, and a steward flag when a complement rule drops a document exception. Approved rule text is not rewritten. Live remeasure not run. Not PASS.

Live eval on 7897d8c8 against pinned claude-sonnet-5-6 lost mostly to provider_failed, wide final SQL, legacy shape gates, per-cell masking, and currency grouping treated as conversion. Follow-up is generic: same-model retry, model timeout distinct from provider failure, one review in the SQL tool result, retained earlier results, shape checks as repairable tool errors, column-level masking, currency grouping allowed, shim repair and no failover when the model is pinned. Live remeasure not run. Not PASS.

Review of 7897d8c8: the shim labelled a reply with the requested model when the CLI named none; `served_model` was a process global; plain text skipped the figure check; harness crashes used the missing-data abstain; a TypeError retried without tools; the DuckDB rewrite contradicted the prompt; the filter-share nudge pushed valid filters open; a catalog failure fell back to the warehouse. Sales and factory playbooks are not in this repo. This VM cannot open the NAS copies. NL-185 REPORT.md and REPORT2.md say those files were generated for the live measurement from the approved company rules and schema, and that question-to-SQL examples were empty. Live remeasure not run. Not PASS.
