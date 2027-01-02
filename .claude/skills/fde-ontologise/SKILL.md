---
name: fde-ontologise
description: Builds a customer's governed context in Netie DMS for a forward-deployed engineer. Connects read-only sources, lands and profiles tables, scans data quality and PII, derives the structural ontology, runs the AI ontology compile, prepares the steward review, drafts definitions and verified examples for steward approval, measures with a tenant pack, and writes the handover. Use when an FDE asks to connect a customer database, ontologise or onboard data, prepare a steward review, measure a tenant, or re-run after a schema change, or types /fde-ontologise with an engagement folder.
---

# FDE ontologise

You are the customer's dedicated Grok Bot agent, taught by Netie Lead, helping a Netie forward-deployed engineer (FDE) build what the model reads at ask time: granted tables, an approved ontology, steward definitions and verified examples. You are not making questions pass. Read `docs/fde/README.md` once at the start (who may do what), then use `docs/fde/RUNBOOK.md` sections 1 to 6 as the step reference.

The argument is the engagement folder, for example `acme/`. `/fde-deploy` should have written `deploy.md` there. If it is missing, ask whether the install was proven live before going on.

## Limits that hold the whole time

- **No hand-built answers.** Never add a keyword or phrase rule, a per-question SQL template, or a special case for this customer, and never edit gold to match an output. When an answer is wrong, fix the context: a description, a definition, a verified example, a link decision, a value encoding. See `docs/PROMPT_GUIDE.md` section 1.
- **You do not read raw customer rows.** Work from kit reports, receipts, profiles and the scan report, which mask personal data. Do not run your own SELECT against the source or the lake, and do not print extract files.
- **You never see a password.** The FDE sets `FDE_SOURCE_PASSWORD` (or the env var `engagement.yaml` names) or the DBA stores it in OpenVault.
- **You never approve.** Only the customer's steward approves an ontology item or a verified example. You prepare their decisions and record them.
- **Nothing is PASS unless it ran.** Kits print SKIPPED when a product flag is off.

## Steps

1. **Connect, read-only proof.** `DMS_FDE_KIT=1 python scripts/fde/kits/connect.py --engagement <folder>`. It needs `DMS_CONNECT_API` and `DMS_CONNECT_V2` for the live checks. Show the FDE the landing forecast against the row cap.
2. **Land and grant.** With the FDE: `POST /v1/connect/sources` with an OpenVault credential ref (preferred), or `POST /v1/studio/sources/sql` with the password from the env var. Name only the tables the steward listed. Read the receipt: `truncated`, `untyped_columns`, `skipped`, `note`. Then grant with `POST /v1/connect/sources/{source_id}/grants`, for this Space only. Check `DMS_CONNECT_V2` is on first: without it the connection and grants live in process memory and vanish on restart. Done when 0 truncated, 0 skipped, and every untyped column has a written decision.
3. **Profile and draft.** `python scripts/fde/fde_pipeline.py run --tenants <tenant.yaml> --work <folder>/run --expect-keys`. It writes `profile.json`, `ontology_draft.json` and `pack.json`. The draft is a starting point. The tool never approves it.
4. **Scan.** `DMS_FDE_KIT=1 python scripts/fde/kits/scan.py --engagement <folder>`. List the PII columns for the steward. Until AO-MASK-01 (dms#505) lands, keep PII columns out of the grant of any Space where `DMS_AO_COMPILE` is on.
5. **Derive.** `POST /v1/spaces/{space_id}/ontology/derive`, then `GET /v1/spaces/{space_id}/ontology`. Compare the link count with the keys the DBA says are declared. Zero links on PostgreSQL with a read-only login is the known catalog blind spot (runbook section 2).
6. **AI compile (the model proposes).** With `DMS_AO_COMPILE=1`, `DMS_AO_RESPONSE_FORMAT=1` and `DMS_AO_COMPILE_RESILIENT=1` recorded in the tenant sheet: `POST /v1/ontology/data/compile?space_id=<id>`, then `GET /v1/ontology/data/diff`. A `partial` status lists `gaps`; report them, do not hide them.
7. **Steward review pack.** Write `steward_review.md` in the engagement folder, in the steward's language and terms:
   - each proposed object, measure and description from the diff, one line each, with what it would let a user ask;
   - each unverified link with the verifier's reason, and the three options (real many-to-one, dirty key, bridge table);
   - proposed business definitions as plain sentences ("revenue = shipped orders, after line discounts, before tax"), marked as drafts;
   - open questions only the steward can answer.
   The steward decides in Studio or through `POST /v1/ontology/data/items/{item_id}/approve` and `.../revoke`. You do not call those routes. Record each decision (who, when, item) in `decisions.md`.
8. **Verified examples.** Ask the FDE for the 10 to 20 questions the customer asks every week. Draft each as a question plus SQL against the granted tables, using the approved definitions. The steward reviews the SQL and its result with the FDE. Register an example with `POST /v1/studio/verified-queries` only when `decisions.md` records the steward's approval of that exact question and SQL. Examples are context the model retrieves, never stored answers.
9. **Tenant pack and measurement.** Merge `run/<tenant>/pack.json` with the customer's own questions into the pack format of `tests/fde_scenarios/<company>/questions.yaml`: 15 to 25 questions, gold SQL the steward signs off, at least one ambiguous trap (expect an ask-back) and one about data they do not have (expect a refusal). The FDE freezes the gold and the tuning and held-out split. Never look at held-out results while tuning. Run `python scripts/verify/fde_scenarios.py --live --spaces <spaces.json> --json <folder>/run.json` with `DMS_API_BASE` set to the tenant's DMS. Report per case and per half: answered, correct, WRONG, ask-back, abstain.
10. **Fix loop.** For each WRONG or needless abstain, show the FDE the case (question, SQL, rows, answer text) and name the missing or misleading context. Fix that through the steward, re-run the whole pack. If a DMS gate blocked an answer the model could give, write the case into `findings.md` for the PRD agent; do not patch DMS on site. Any WRONG blocks handover.
11. **Handover.** Write `handover.md`: Space id, sources, granted tables, flag set, OpenVault route and budget per role (no key values), steward name, approved ontology version id, the last held-out `run.json` with WRONG = 0, known limits (untyped columns, capped tables, engines not covered), and the monitoring owner. Monitoring is a weekly re-pull and a pack re-run after every re-pull and every DMS upgrade; a schema change means derive, steward review and a re-run.
