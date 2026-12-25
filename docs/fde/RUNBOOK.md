# Forward-deployed engineer runbook: land DMS at a new company

Audience: the Netie forward-deployed team. Goal: take a company from "here is our database" to measured, governed answers, and hand over a monitored tenant. Every step names the route or script it uses on main and what "done" means. Where main has no route yet, this page says so instead of inventing one.

Start with [README.md](README.md): what the engagement builds, the agent you open (Claude Code with `/fde-deploy` and `/fde-ontologise`), and who may do what. This page is the step reference those skills follow.

Companion pieces:
- `scripts/verify/fde_scenarios.py` and `tests/fde_scenarios/` (FDE-SCENARIOS-01): five practice companies on four engines. Rehearse here before touching a customer.
- `scripts/verify/fde_land.py` (FDE-LAND-01, #506): walks connect, ontology and ask with receipts against one warehouse. On the host install (`DMS_CONNECT_AUTH=1` or `DMS_HARNESS_SEC=1`, no SSO) set `FDE_DMS_BEARER` to the DMS service bearer, or the connect stops 401 `connect_auth_required`.
- `docs/NEXT_COMPANY_ONTOLOGY_SCALE.md`: what to copy from the demo and what not to.

House rules that apply on every engagement:
- **WRONG = 0.** A confident wrong number is the only unrecoverable failure. Abstain, or reconfirm-by-Yes, is fine.
- **Build context, never answers** (DR-0012). No hand-written word or phrase rules, SQL templates or special cases to make a question pass. Tune with data: verified examples, ontology descriptions, steward definitions, and the model choice in OpenVault.
- **What the customer gets today.** Main still serves from rule lanes by default (`DMS_RULES_LEGACY` on, AI floor off; DR-0012). Measure the tenant pack on the flag set you actually ship, and record it.
- **Never claim a PASS you did not measure.** Every number in a handover comes from a run artifact.
- **Flags default off.** Turn on per tenant and write down which flags you turned on.
- **Model routing lives only in OpenVault.**

---

## 0. Before the first call (one day ahead)

1. Rehearse on the practice packs. Pick the company closest to the customer's domain (retail, manufacturing, finance_ar, hr or saas) and the engine closest to theirs:
   ```bash
   python scripts/verify/fde_scenarios.py --self-test
   FDE_SOURCE_PASSWORD=... python scripts/verify/fde_scenarios.py --load postgresql --user <loader> --grant-readonly <ro_role> --company retail
   FDE_SOURCE_PASSWORD=... python scripts/verify/fde_scenarios.py --fidelity postgresql --user <ro_role> --expect-keys --company retail
   ```
   Done when fidelity prints `gold 17 ok / 0 mismatch / 0 error` and the PK/FK counts match.
   With no database server, use SQLite files (no password needed, any value will do):
   ```bash
   python scripts/verify/fde_scenarios.py --load sqlite --out-dir /tmp/fde
   DMS_SQLITE_SOURCE_ROOT=/tmp/fde FDE_SOURCE_PASSWORD=x python scripts/verify/fde_scenarios.py --fidelity sqlite --out-dir /tmp/fde --expect-keys
   ```
   To land one through the API, start DMS with `DMS_SQLITE_SOURCE_ROOT` set and send `{"kind":"sqlite","host":"localhost","database":"fde_retail.sqlite","user":"x","password":"x","space_id":"<id>"}` to `POST /v1/studio/sources/sql`. With `DMS_CONNECT_AUTH=1`, sign in first (DEPLOY step 5) and send the session as a bearer.
2. Confirm their engine is supported (see the table below). If it is not, stop and raise it now, not on site.
3. Send the access request in the security section (read-only login, network path, PII list).
4. Provision this company's tenant row before anyone creates a Space. See "Provision the tenant" below. A second company that skips this step and keeps the default `DMS_TENANT_ID` lands in the live Studio list of that default tenant.

### Provision the tenant

A process whose `DMS_TENANT_ID` is not a row in `dms.tenants` answers every tenant-scoped write, including `POST /v1/spaces`, with HTTP 409 `tenant_not_provisioned`. The body is that code only. The route does not create the tenant, and it does not echo the database error.

Provisioning is an operator command. It is never automatic. It does not create a key, a grant, a user, a membership, or a credential. Auth, grant, and key changes stay on the founder 1-hour objection window and are not this step.

```bash
DMS_TENANT_PROVISION=1 DATABASE_URL=postgresql://... \
  python scripts/ops/provision_tenant.py --tenant-id <uuid> --name "<company>"
```

On the compose appliance, run it inside the api container. Postgres is not
published on the host, and `DATABASE_URL` is already set there, so no password
is typed:

```bash
cd deploy/compose
docker compose exec -e DMS_TENANT_PROVISION=1 api \
  python scripts/ops/provision_tenant.py --tenant-id <uuid> --name "<company>"
```

Then put `DMS_TENANT_ID=<uuid>` in `deploy/compose/.env`, with the flags you will
record (`DMS_CONNECT_API`, `DMS_CONNECT_V2`, `DMS_AO_COMPILE`,
`DMS_AO_RESPONSE_FORMAT`, `DMS_AO_COMPILE_RESILIENT`, `DMS_VQ_RAG`,
`DMS_SQL_SOURCE_BIND`, `DMS_ONTO_PROPOSE_AI`, `DMS_ONTO_PROPOSE_HINTS`), and run
`docker compose up -d`.

Every write, `POST /v1/spaces` included, asks Cortex first. The compose file
starts neither Cortex nor OpenVault: both must be running and reachable at
`CORTEX_URL` and `OPENVAULT_URL` before section 1, or each write is refused with
`gate_unavailable`. Cortex must run with `PACK=dms` (its image
sets it). Without the pack each write is refused with `gate_task_unknown`.

One ask makes several model calls inside `DMS_SERVING_DEADLINE_S` seconds
(default 24.55, ceiling 120). If `ask` abstains with
`serving_deadline_exceeded`, the model lane is slower than that: raise it in
`.env` and record the value. A slow lane can also need
`DMS_PLAIN_FIRST_CALL_S` (first call, default 3).

Landed tables stay proposed until a steward grants them with
`POST /v1/studio/sources/{source_id}/grants`. A later pull of the same table
proposes it again.

`DMS_TENANT_PROVISION` defaults off. Off, the command refuses and writes nothing. On, it inserts the tenant row and a default compute pool. The pool write uses the steward role. It never sets the admin role. Run the same command again and it is a no-op.

Then start DMS with `DMS_TENANT_ID` set to that uuid, and create the Space in section 1.
To rehearse this whole page on a Docker host with a made-up client, run
`sh scripts/fde/rehearsal.sh`.

### Engine support on main

Generated from the driver modules by `scripts/fde/kits/matrix.py`. A kind that is not in this table has no connector. PostgreSQL key discovery for a SELECT-only login reads `pg_catalog` (FDE-PG-KEYS-01). MariaDB uses the MySQL driver. Do not promise a kind this table marks as not a connector.

<!-- fde-engine-matrix:start -->
| Engine | `kind` | Flag | Port | Accepted when |
|---|---|---|---|---|
| `sqlserver` | `sqlserver` | (none) | 1433 | built in; encrypt defaults on (ODBC Driver 18 for SQL Server) |
| `mysql` | `mysql` | (none) | 3306 | built in; connect book kind `mariadb` uses this driver |
| `postgresql` | `postgresql` | (none) | 5432 | built in |
| `sqlite` | `sqlite` | `DMS_SQLITE_SOURCE_ROOT` | file | the env names the directory that holds the file |
| `gauss` | `gauss` | `DMS_CONNECT_GAUSS` | 5432 | digit 1 only |
| `oracle` | `oracle` | `DMS_CONNECT_ORACLE` | 1521 | digit 1 only |
| not a connector | `snowflake`, `bigquery`, `databricks`, `redshift` | (none) |  | no driver module and not in the connect book |
<!-- fde-engine-matrix:end -->

CSV and Excel stay a Studio upload (`POST /v1/studio/ingest`, `/ingest-batch`), not a SQL kind.

All engines land in DuckDB bronze and every answer runs there (extract-only, DR-0005). The model writes one dialect, DuckDB, whatever the source.

## 1. Connect (day 1, morning)

1. **Create the tenant Space** only after the tenant row from section 0 exists. `POST /v1/spaces` with the company name. A missing tenant is HTTP 409 `tenant_not_provisioned`, not a 500, and nothing is written. Record the `space_id` in the tenant sheet.
2. **Credential custody**:
   - Preferred: the customer's DBA puts the read-only password into the tenant's OpenVault. DMS receives an OpenVault credential reference through `POST /v1/connect/sources` (flag `DMS_CONNECT_API`; with `DMS_CONNECT_V2` on, the connection and its grants persist in Postgres; without it they are process memory and you re-connect after a restart). A raw secret in that body is rejected.
   - Fallback: `POST /v1/studio/sources/sql` with `{kind, host, port, database, user, password, tables?, max_rows?, space_id}`. The password is used once and is not stored. Type it through a secure prompt or `FDE_SOURCE_PASSWORD`, never in chat, a ticket or a shell history.
   - On the host install (`docs/DEPLOY.md` step 5: `DMS_CONNECT_AUTH=1` or `DMS_HARNESS_SEC=1`, no `DMS_SSO`, no `DMS_CONNECT_API`) the fallback is the only connect route, and an anonymous call is refused 401 `connect_auth_required` before any connection. Send the DMS service bearer from the file `DMS_OV_SERVICE_TOKEN_FILE` names, read from the file so the token never sits on the command line: `-H @<(printf 'Authorization: Bearer %s\n' "$(sudo cat /etc/netie/dms_ov_service_token)")`. With `DMS_SSO=1`, a signed-in steward or admin can use the Studio form instead. The tables land in the Space named by `space_id`, and that Space answers from them with no grant call: step 4 is for the `/v1/connect` path only (`tests/test_deploy_connect_path_01.py`).
   - The fallback registers nothing to grant unless `DMS_SQL_SOURCE_BIND=1`. With
     it on, the receipt has a `source_id` and the grant is
     `POST /v1/studio/sources/{source_id}/grants` with `{"tables": [...]}` (the
     bronze names in the receipt). With no grant, the AI compile in section 2
     answers `refused` / `ao_no_granted_tables`.
3. **Pull**: name the tables the steward wants (`tables`). Leave `max_rows` at the default (500k) unless you have sized it. Read the receipt:
   - `truncated: true`: the lake is not the source. Raise `max_rows` for that table, or agree a filtered extract, before any accuracy claim.
   - `untyped_columns`: numeric columns that stayed text are refused at ask time. Fix the source type, or accept that the column is not measurable.
   - `skipped`: tables the login cannot see. That is a grant problem on their side.
   - `note`: renames, such as a bronze-name suffix or a duplicate column.
4. **Grant** (the `/v1/connect` path only): `POST /v1/connect/sources/{source_id}/grants` (CONNECT-GRANT-01). Grant only the tables this Space should answer from. With the fallback, name only those tables in `tables`.

Done when the receipt has 0 truncated tables and 0 skipped tables, and the untyped columns are listed in the tenant sheet with a decision for each.

## 2. Auto-ontology compile (day 1, midday)

1. Derive from the connected data: `POST /v1/spaces/{space_id}/ontology/derive`, then read `GET /v1/spaces/{space_id}/ontology`.
   - Objects come from tables and keys. Links come from declared FKs. Each link starts `unverified` and is measured against the landed rows; only verified links are used to join.
   - Many ERPs declare few keys or none. Set `DMS_ONTO_PROPOSE_AI=1` and
     `DMS_ONTO_PROPOSE_HINTS=1`, then `POST /v1/ontology/data/propose?space_id=...`:
     the model drafts objects, links and measures, DMS measures each one against
     the rows, and none is used until the steward approves it (section 3).
     `DMS_ONTO_LINK_PROPOSE=1` only offers links onto a single integer primary
     key, so it finds nothing for text keys such as account codes or invoice
     numbers.
   - Check that the link count matches what the DBA says they declared. If it is zero on PostgreSQL with a read-only login, you are hitting the INFORMATION_SCHEMA blind spot that #545 fixes.
2. AI-assisted compile (flag `DMS_AO_COMPILE`, needs an OpenVault-issued key for DMS): `POST /v1/ontology/data/compile?space_id=...`, then `GET /v1/ontology/data/diff`. This proposes grains, measures and descriptions. See the PII note in the security section before turning it on.
   - FDE setting: `DMS_AO_RESPONSE_FORMAT=1`. That sends a JSON schema on the ontology role. The product default stays off. Do not flip it in a tenant sheet unless you meant to. Record it with the other flags.
   - `DMS_AO_COMPILE_RESILIENT=1` (default off) keeps one bad table call from failing the POST. The route returns 200 with `status` `partial` or `refused` and a `gaps` list, or a typed 4xx/503. It compiles only that Space's granted tables. `DMS_AO_COMPILE_DEADLINE_S` is the caller budget in seconds. Unset means no fixed client timeout. A timeout is `ao_ov_timeout`.

### Confirmed sends (FDE-ONBOARD-01, dms#541)

Use this when a named person must say yes before anything about the customer's data goes to a model. Set `DMS_FDE_ONBOARD=1` on the server, in `deploy/compose/.env`. With it on, the model draft on the propose routes and the AI compile (`/data/compile`) are refused, and what normally goes to a model after a file or source lands is held, `DMS_ONTO_LINK_PROPOSE` included. The server also needs `DMS_ONTO_PROPOSE_AI=1`, with `DMS_ONTO_PROPOSE_SAMPLES` and `DMS_LLM_DIRECT` off. Value mappings need `DMS_SPACE_KNOWLEDGE=1`.

```bash
export DMS_FDE_KIT=1 DMS_API_BASE=https://<tenant-dms>/api DMS_SERVICE_BEARER=...
# 1. ingest, then stop: writes pack/send_manifest.json, prints every table and column name and a sha256, exits 2
python scripts/fde/onboard.py --source ./customer_files --space <space id> --out pack
# 2. after a person has read it: nothing is ingested again
python scripts/fde/onboard.py --space <space id> --out pack --confirm-pack <sha256> [--only ontology,questions,values] [--measure]
```

- **The digest covers** every request body of the ontology, questions and values steps, byte for byte. The server refuses any other body. If the data or a setting moved, the answer is `pack_changed` and the new manifest is printed.
- **It does not cover** where the bytes go (the server's `OPENVAULT_URL`, the request headers, the provider OpenVault picks), the `--measure` asks, `--advice`, or any other DMS model call (asks, review "need", estate drafts). The manifest says the same under `not_covered`. It is a plain sha256, not a signature. A table or column name can itself be a customer value, so read the names before confirming.
- **Two-table questions need approved links** (`DMS_ONTO_FROM_DATA=1` and `DMS_ONTO_SPACE_SCOPE=1`). On the first confirmed run they are dropped as `unverified_join`. The steward approves the ontology draft (the whole version with `DMS_ONTO_CONFIRM=1`, else item by item), then you run step 2 again with `--only questions`. A repeat run rewrites `REVIEW.md` and `manifest.json` for the steps it ran and lists the other files as `earlier_files`. The confirmed manifest is copied to `send_manifest.<sha>.json` before its first body leaves, and stays in the pack.
- **Nothing is approved by the command.** `REVIEW.md` names the steward route for each question and value note. An approved question is used only while `DMS_SEMANTIC_IMPORT=1` and the answer path reads examples: `DMS_PLAIN_VQ=1` on the default path, `DMS_VQ_RAG=1` when `DMS_PLAIN_PATH=0`. The approve reply says it as `used_in_answers`. An approved note is used only while `DMS_SPACE_KNOWLEDGE=1` and `DMS_PLAIN_PATH=0`: the default path does not read notes yet, so on the standard install they are stored for later.
- **Revoke before you turn the flag off.** The decision route needs `DMS_FDE_ONBOARD=1`. With it off, an approved question stays in use and no route revokes it.
- **Some questions are dropped on purpose.** `tie_at_limit`: two rows tie at the cutoff, so there is no single top answer. `personal_output`: the answer would show a person, or a date under a name that does not say date (`posted`, `shipped_on`), which could be a birth date. `Order Date`, `InvoiceDate`, `order_dt` and `created_at` are read as dates. `computed_comparison`, `unsupported_function` and `literal_value`: the SQL holds a constant or a call the model could not know was right. `REVIEW.md` counts each code.
- **`--measure`** needs the DMS packages of this repo installed where you run it. It asks each kept, still pending question once through `POST /v1/chat/ask`. These are real asks and write audit rows. `agrees` means the served rows match, with numbers within 0.005, the rows of the proposed SQL that no steward has reviewed. It is not accuracy, and `measure.json` keeps `correct` and `wrong` null.

## 3. Steward review (day 1, afternoon, with the customer)

Sit with their data owner, not just IT.

1. Walk the diff item by item. Approve with `POST /v1/ontology/data/items/{item_id}/approve`. Revoke with `.../revoke`. **Only the customer's steward approves.** The FDE never approves on their behalf; the approval reference names the person and the time.
2. For every unverified link the verifier names (for example "parent not unique on these columns"), decide with the steward: is it a real many-to-one, a dirty key, or a bridge table?
3. Capture their business definitions in plain sentences ("revenue = shipped orders, after line discounts, before tax"). These become verified examples in step 4. Main has no separate glossary route yet; put the definitions in the tenant sheet and in verified-example questions.

Done when there is an approved ontology version, and every unverified link has a written decision.

## 4. Tune (day 2)

The levers, in the order to try them. Measure after each one (step 5); keep a change only if the numbers say so.

1. **Verified examples (RAG)**: `POST /v1/studio/verified-queries` with `{space_id, question, sql, synonyms}`, steward-approved. Start with the 10-20 questions the customer asks every week, written with their definitions. With `DMS_VQ_RAG` on, the closest verified examples go into the model's context. They are examples, not answer lookups.
2. **Ontology descriptions**: better column and measure descriptions from the steward session. Fix them in the approved version rather than with prompt hacks.
3. **Model choice per tenant (OpenVault only)**:
   - Set the tenant's route and budget in OpenVault (role routing and hard spend caps: OpenVault ROUTE-ROLE-BUDGET-01, #148, in progress). Never put a model name in DMS config or code.
   - Compare models on the tenant's held-out pack, not on the questions you tuned with.
4. **Flags**: turn on only what you measured helps. Record the exact flag set in the tenant sheet:
   - `DMS_AI_FIRST`
   - `DMS_GRAIN_AI`
   - `DMS_AO_RESPONSE_FORMAT` (FDE compile: send a JSON schema)
   - `DMS_AO_COMPILE_RESILIENT`
   - `DMS_ONTO_FROM_DATA`
   - `DMS_DEF_VALIDATE`
   - `DMS_VQ_RAG`
   - `DMS_RECONFIRM_RUN_HELD`

Not allowed: adding keyword or phrase rules, editing gold answers to match output, or tuning on the held-out questions.

## 5. Evaluate with a company pack (day 2, then every change)

1. **Write the tenant pack** with the steward, in the format of `tests/fde_scenarios/<company>/questions.yaml`:
   - 15-25 real questions in their words, each with gold SQL that the steward signs off.
   - At least 2 traps: one ambiguous ("who are our best customers?", expect clarify) and one about something they do not have (expect refuse).
   - Freeze the gold answers before tuning starts.
   - Split the questions into a tuning half and a **held-out** half. Never tune on the held-out half.
2. **Run**:
   ```bash
   DMS_API_BASE=https://<tenant-dms>/api python scripts/verify/fde_scenarios.py --live --spaces spaces.json --json run.json
   ```
3. **Read the result**:
   - Report per pack: n, answered, correct, WRONG, abstain and reconfirm, on the tuning half and on the held-out half separately.
   - **Any WRONG blocks handover.** Find the cause (ontology, data or model), fix it, and re-run the whole pack.
   - Abstain is acceptable. A confident answer on a trap counts as WRONG.
4. Keep the `run.json` artifact. It, and not a screenshot, is the evidence for the handover.

## 6. Handover and monitor (day 3)

1. **Handover pack**:
   - tenant sheet: Space id, sources, granted tables, flag set, OpenVault route and budget, steward name;
   - approved ontology version id;
   - the last held-out run artifact, with WRONG = 0;
   - known limits: untyped columns, capped tables, engines not covered.
2. **Monitor**:
   - Weekly re-pull. Today every connect is a full pull; there is no incremental SQL-source refresh yet.
   - Re-run the tenant pack after every re-pull and every DMS upgrade. A new WRONG pages the FDE owner.
   - Watch the OpenVault usage ledger for spend per role against the tenant cap.
3. **Drift**: when the source schema changes (new column, renamed table), re-derive the ontology, review the diff with the steward, and re-run the pack.

---

## Automated path (FDE-PIPELINE-01, #549)

Steps 1, 2 (structural draft), 5 and the report run as a single command. Use it first at every tenant, then do the human steps (3, 4, 6) on what it finds.

```
# tenant.yaml: tenant, source {kind, host, port, database, user, password_env}, optional glossary
FDE_RO_PASSWORD=... python scripts/fde/fde_pipeline.py run --tenants tenant.yaml --work run/ --expect-keys
# with the OpenVault-issued Cortex key on the box, ask every generated question on the real ask path:
python scripts/fde/fde_pipeline.py run --tenants tenant.yaml --work run/ --dms armed
```

- `run/<tenant>/profile.json` holds types, nulls, distinct counts, key candidates and FK candidates. A source that declares no keys still gets entities and joins, marked `inferred` for the steward.
- `ontology_draft.json` holds facts, dimensions, line tables, measures, time columns and joins. It is a starting point for step 3 and is never approved by the tool.
- `pack.json` holds generated questions with gold from the landed copy, plus drop reasons and one refuse trap and one clarify trap. Add the customer's own questions to this in step 5.
- `report.json` and `FLEET.md` carry the numbers for the handover. DMS shows SKIPPED until `--dms armed` runs, never a pass.

At fleet scale, `factory` makes seeded tenants (8 domains x 4 naming styles, any row scale) on any engine. CI runs them on every connector change (`fde-fleet.yml`, `fde-engines.yml`).

## Per-tenant onboarding checklist

- [ ] Tenant provisioned with the operator CLI (`DMS_TENANT_PROVISION=1`), `tenant_id` recorded, rerun was a no-op
- [ ] Engine and version confirmed supported (table in section 0)
- [ ] Practice-pack rehearsal on the same engine passed fidelity (80/80 style, keys counted)
- [ ] Read-only login created by the customer's DBA (not by us), SELECT on the agreed tables only
- [ ] Network path agreed (VPN, allow-listed IP or bastion), with no inbound access to DMS internals
- [ ] Credential custody: in the tenant's OpenVault; never pasted into chat, tickets or logs
- [ ] Space created, `space_id` recorded
- [ ] Extract receipt: 0 truncated, 0 skipped, untyped columns decided
- [ ] Grants applied for this Space only
- [ ] Ontology derived; link count matches declared FKs
- [ ] Steward review done; approved version id recorded; unverified links decided
- [ ] PII columns listed and masking confirmed (below)
- [ ] Verified examples registered and steward-approved
- [ ] OpenVault route and budget set for the tenant
- [ ] Flag set recorded
- [ ] Tenant pack written, gold frozen, held-out split recorded
- [ ] Held-out run: WRONG = 0, artifact saved
- [ ] Handover pack delivered; monitoring owner named

## Security notes

- **Read-only credentials only.**
  - Ask for a dedicated login with SELECT on named tables. Never use an owner, DBA or application account.
  - On PostgreSQL, `GRANT USAGE ON SCHEMA` plus `GRANT SELECT ON <tables>`.
  - On MySQL/MariaDB, `GRANT SELECT ON db.*` or per table.
  - On SQL Server, `db_datareader`, or SELECT per table.
  - DMS opens SQL Server connections with `readonly=True`.
- **Extract-only.**
  - DMS reads rows out and never sends model-written SQL to the source (`tests/invariants/test_extract_only.py`).
  - Answers run on the DuckDB copy inside the tenant's DMS.
  - Tell the customer this plainly: their database sees only `SELECT * FROM <granted table>` and catalog reads.
- **Secrets.**
  - Passwords live in the tenant's OpenVault, or are typed once into `/v1/studio/sources/sql` and not stored.
  - They are never printed, never in receipts, and never in run artifacts (`fde_scenarios.py` and `fde_land.py` read them only from `FDE_SOURCE_PASSWORD`).
  - Rotating, minting or changing keys and auth is a founder-approved change with a 1-hour objection window.
- **PII.**
  - Before connecting, ask the steward to list personal-data columns (names, emails, phone numbers, national IDs, salaries).
  - AO-MASK-01 (#505, still open) makes AI compile prompts carry only masked or non-personal sample values. Until it lands, keep PII columns out of the grant for any Space where `DMS_AO_COMPILE` is on.
  - Where a question does not need a PII column, leave it out of the grant.
  - The practice HR pack has `full_name` and `email` on purpose, so the team rehearses this.
- **Tenant isolation.** One tenant per company, then one Space per company, with grants scoped to that Space. Never point a second company at the default tenant, and never reuse a Space or a bronze lake across customers.
- **Data residency.** The bronze copy lives where the tenant's DMS runs. Agree the region before the first pull.
- **Exit.** On contract end, the customer revokes the login. The tenant lake is removed only with the customer's written request and the founder's approval (no silent deletes).
