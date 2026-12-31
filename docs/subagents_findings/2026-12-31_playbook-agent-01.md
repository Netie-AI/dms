# playbook-agent-01

PREFLIGHT: MISS. Plain path, company rules (PR 1163/1164), and BIRD personal-data refusals were on file. No prior playbook-agent finding.

`DMS_PLAYBOOK_AGENT` default off, digit 1 only. On, one agent loop answers from a per-Space playbook. Off, take_playbook returns None and the live path is unchanged.

Playbook file format `playbook/1` (`docs/PLAYBOOK.md`): rules, definitions, columns, value examples, joins, date formats, approved examples. Approved company rules join the prefix up to 24,000 characters (PR 1164 packing). System prefix carries `cache_control: ephemeral`.

Checks are repair tool errors. Question-word PII does not refuse a playbook aggregate. Listed personal values are masked.

Waste: company-rules checker system prefix now caches; JSON after a sentence parses; pinned OpenVault calls send `model` and `strict: true`.

Invented mill `scripts/eval_playbook.py --self-check`: right=3 wrong=0 refused=0.

NL-185 live on d0d8a55: playbook agent scored 0 right on BIRD/sales/factory because schema and SQL read only the warehouse file. In-place Space tables were invisible. Loop end returned None and the old path answered. Fix: Space catalog + `execute_space_sql`, abstain instead of None, count model calls, schema+samples in the prefix, stop after checked rows. Live remeasure not run. Not PASS.
