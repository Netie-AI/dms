# Must fix before the customer (ship next week)

Checked 2 Dec 2026 about 14:30 MYT against dms `main` `ab66c6c`, OpenVault and Cortex open work, and the armed run in dms#638. Ordered by what blocks day 1 first. Each item names an owner (a lane, or the founder) and the smallest fix. "Lane" names follow Claude's 2 Dec report: A1 serving, A2 measuring, B auto-ontology and FDE kit, C connectors, G OpenVault.

## Ordered list

| # | Item | Why it blocks | Owner | Smallest fix | Evidence |
|---|---|---|---|---|---|
| 1 | OpenVault#209: any `ov_` app key can read `/api/accounts*` and `/api/cloud/*` (account names, emails, operator bundle) | A customer key would leak other accounts. No customer key until fixed | Lane G; founder for the auth-change window and the unseal | Put both path prefixes behind the admin-token check the operator routes already use; one test that an app key gets 403 and the admin token gets 200. Then deploy to the hosted VM (the vault locks once on upgrade, so an operator unseals) | OpenVault#209 open, no PR yet; the live VM runs OpenVault `ceab7c77` (Claude report) |
| 2 | The join verifier refuses whole SQL shapes: any CTE over a join, any set operation, any filter inside a LEFT JOIN `ON` | 13 of the 28 new-data ask-backs (8 `cte_over_join`, 4 `left_join_filter`, 1 `set_operation`); the 5 `fan_trap` ask-backs are a real check and stay. These are hand-built gates blocking SQL the model wrote correctly | Lane A1 (executor), both reviewers (critical path) | Run the same join checks on each CTE's own scope instead of refusing on `exp.With`; send a LEFT JOIN `ON` filter to reconfirm with the SQL shown instead of refusing. No new rule, only removing a blanket refusal. Prove WRONG = 0 on the stub 52 and the new-data pack | `packages/executor/dms_executor/space_ontology.py:1485-1488`, `:1521-1524`; dms#638 ask-back table |
| 3 | 6 strict WRONG on new data with right values: extra columns (5) and ids instead of names (1) | WRONG > 0 fails the bar, and a warehouse id is not readable | Founder (grading policy); Lane A1 (answer shape) | Founder rules whether extra columns are WRONG. Either way, add to the ask context that the answer returns only the asked columns and labels entities by name, measured on the held-out half. That is context, not a rule | dms#638 "The 6 WRONG"; grader `scripts/fde/eval_pack.py:678` |
| 4 | The draft misses links that the data shows (retail: products to sales_order_lines) | 4 ask-backs `has no declared link` | Lane B | Feed the FK candidates already in `profile.json` (fde_pipeline value overlap) into the AI compile as proposed links for the steward; nothing is auto-approved | `packages/executor/dms_executor/space_ontology.py:1315`; dms#638 |
| 5 | Cortex#497: a reasoning preamble hides the model's SQL | 3 `ai_first_no_model_sql` ask-backs | Cortex lane; reviewers | Rebase (it is DIRTY), re-run CI, merge on both AGREEs | Cortex#497 open, mergeStateStatus DIRTY |
| 6 | Cortex cuts Claude's query at 600 tokens, in founder-protected files | Long correct SQL is cut | Founder decision (Claude report, question 1), then the Cortex lane | Founder says yes for this one change; raise the limit, reviewed before merge | Claude report, "What I need from you", question 1 |
| 7 | New-data rerun passes | The only evidence that DMS works on a customer's data. Today 3/37, 6 WRONG, 28 ask-back | Lane A2 | After 2 to 5 merge, rerun arm (c) with the FDE tables on the grading Cortex (about 4 to 6 USD). Bar: WRONG = 0 and a correct count we can show the customer | dms#638 |
| 8 | dms#772: Postgres and MySQL landing does not verify TLS by default | Customer data over an unverified channel | Lane C; reviewers | Review and merge (CLEAN now) | dms#772 open |
| 9 | dms#798 demo double-count | Was a wrong certified total | Lane A1 | **Done**: merged 2 Dec 13:29 MYT and in the live build `6762eead`. Keep one live smoke of the demo total in the day-1 health check | dms#798 merged; `git merge-base --is-ancestor` confirms it is in `6762eead` |
| 10 | Per-tenant spend cap | One customer could use the whole daily backstop | Lane G | Until OpenVault#148 lands, a separate OpenVault key per customer with its own daily cap | OpenVault#148 open |
| 11 | Connect flags accept `true/yes/on` as well as `1` | Breaks the "digit 1 only" flag rule | Lane C | A settings validator that accepts only `1` for `DMS_CONNECT_API` and `DMS_CONNECT_V2` | `apps/api/dms_api/settings.py:82-88` |
| 12 | Steward approval is API only | The steward cannot approve on their own | Lane E (UX), later | Not for next week: the FDE drives the approve routes in a screen-share. Track under ONBOARD-WIZARD-01 (#636) | `apps/ui/src/lib/api.ts:409`; `apps/api/dms_api/routes/ontology.py:257` |
| 13 | OpenVault restart locks the vault | Studio stops answering until unsealed | Founder or the named operator | No code change: name the operator and a response time for the two weeks | `docs/DEPLOY.md:334`; Claude report |

## Top 5 for next week

1. OpenVault#209 merged and deployed (item 1).
2. Join-verifier blanket refusals removed with WRONG = 0 kept (item 2).
3. Founder ruling on extra columns, plus answer-shape context (item 3).
4. Cortex#497 rebased and merged, and the 600-token decision (items 5, 6).
5. The new-data rerun at WRONG = 0 (item 7), after 2 to 6.

## Founder-only

- Approve the OpenVault#209 auth change (1-hour objection window) and unseal the vault after the VM upgrade.
- Decide the grading policy for extra columns.
- Yes or no on raising the 600-token limit in the protected Cortex files.
- Name the OpenVault operator for the two deployment weeks.
- Sign the customer contract terms: AI-agent consent, data residency (Malaysia), exit and removal.
- Issue or approve the customer's key and sign-in (key and auth changes).
- Decide whether the `dms` repo stays public now that customer-facing docs live in it (no customer data may ever be committed).
