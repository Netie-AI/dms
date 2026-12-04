# PARKING_LOT.md — DMS

**Deferred until condition is met.**

## DMS-GOV-01: OpenVault has no per-user cap write

`GET /api/usage` and `GET /api/keys/quota` are read-only. `PUT /api/ship/budget` is one install cap, not a person. DMS stores the assignment and reads usage back. A USD-only budget stops the request when those events have no `est_cost_usd`.

**Unlock:** OpenVault ships a per-user or per-key cap write API. Call that, and stop keeping a second cap in DMS.

## DMS-ML-01 leftover: reinforcement learning

`register_task` stores a note. `fit_frame` refuses `reinforcement` and any name outside forecast, classification, regression, and clustering. Nothing is trained.

**Unlock:** a runner that returns held-out metrics and a baseline, passes the leakage, split, row, and time gates, and has a synthetic test where it beats that baseline. Do not train on the future. Do not report a training-set score.

## READY-02 leftover: SAML 2.0 and SCIM (#634)

`DMS_SSO` (default off, digit 1 only) covers password login, roles, and OIDC for Google, Microsoft Entra, and a generic Okta issuer. SAML 2.0 and SCIM group sync, including IdP deprovision, are not in that change.

**Unlock:** a buyer names the SAML identity provider or asks for SCIM deprovision, and the founder GO for auth is still in force. Do not store an IdP secret in the repo. Use an OpenVault `cred_ref`.

**Ledger updated:** 2026-08-05 afternoon — F29 NEEDS-YOU closed **A** (thin EPIC-023 deferred SURFACE; B/H6 rejected; P-DMS-30 stays parked). Accuracy RUN NOW = residual EPIC-017/018 completeness (#33/#35), then EPIC-019. EPIC-023 not ticketed.

## WORD-RULES-OUT-01 - keyword measure locks behind DMS_NO_WORD_RULES

The keyword branches live in `keyword_routes.py`. `DMS_NO_WORD_RULES` defaults to 0 and still calls them, so the prompt, envelope, and route stay the same. On, measure linking ranks the ontology name, description, and steward synonyms (`rank_texts`, floor 0.5, top 3). A tie or a score that does not clear the floor reconfirms `measure_tie` or `measure_unranked`.

**Unlock to delete `keyword_routes.py`:** armed grade52, `DMS_NO_WORD_RULES` on vs off, same SHA, the 52 and pack H, 2 runs each. WRONG stays 0 and correct does not drop beyond run-to-run noise. Do not replace the module with a new word list.

## R1-RULES-OUT-01 - delete the question-word lanes after the armed A/B

`DMS_RULES_OFF` (default off) makes the demo regex router, the predictive regex, the exact-match trap list, and the bronze sheet lane return None or False. It implies `DMS_NO_WORD_RULES`. The code stays until the armed run.

**Unlock to delete those lanes:** two clean armed A/B runs, `DMS_RULES_OFF` on vs off, same SHA, the 52 and pack H, with `DMS_AI_ARBITER`, `DMS_SHAPE_CHECK`, and `DMS_AI_CLARIFY` on. WRONG stays 0 and correct does not drop by more than 1. Then archive the lanes. Do not add a phrase list in their place.

## HARNESS-SEC-01 leftovers (#663)

Demo bearers: with `DMS_HARNESS_SEC` off, `dms-demo-` bearers still authenticate. Founder decision 2026-11-30: no friction for local dev until a customer deploy. With the flag on they always fail closed, and no second variable reopens them.

**Unlock:** the first customer deploy. That deploy sets `DMS_HARNESS_SEC=1`. Then decide whether demo refusal becomes the flag-off default.

Direct Cursor: `DMS_CREATE_GENERATOR=cursor_api` reads `CURSOR_API_KEY` and calls Cursor from DMS. That is model routing outside OpenVault. It stays an explicit opt-in, and `DMS_HARNESS_SEC=1` refuses it with `cursor_direct_refused` before the key is read.

**Unlock:** OpenVault serves a Cursor agents route. Then Create calls that route and the direct path and its key are deleted.

Artifact helpers: `seal_artifact`, `artifact_headers`, `wrap_data`, `accept_tool`, and `note_secret` in `dms_core/harness_sec.py` are not called by Create. Generated apps are not sealed by them yet.

**Unlock:** Create's served app HTML goes through `seal_artifact` with `artifact_headers`, and a test asserts on the served bytes.

---

## Done this pass (not parked)

| Item | Evidence |
|------|----------|
| Launcher ASCII fix | `Start-DMSStack.ps1` / `Start-DMS.bat` — no em-dash/ellipsis |
| C7-min EXPLAIN gate | `CortexOS/dms/sql_validate_gate.py` + submit wire + `test_sql_validate_gate.py` |
| C10 adversarial harness | `bench/adversarial.py` + `dms_adversarial_v1.yaml` (11 cats) + CI tests |
| P-DMS-24 Power BI double-count | `docs/POWERBI_DUCKLAKE.md` + `test_powerbi_ducklake_export.py` |
| P-DMS-25 contract wheel | `Build-CortexContractWheel.ps1` + release.yml + DMS `>=1.2,<2` + CI wheel install |
| Live ask smoke / desktop / Library | prior |

## Strike when claimed

~~P-DMS-10 — Live Cortex accuracy (JWKS)~~ — cleared 2026-07-30.  
~~P-DMS-24 — Power BI DuckLake double-count~~ — cleared 2026-07-31 (orphan snapshots; use export/catalog).  
~~P-DMS-25 — cortex-contract wheel~~ — cleared 2026-07-31 locally (publish on next Cortex `v*` tag).  
~~P-DMS-26 — uploaded table grantable from any Space~~ — cleared 2026-08-25: `ba5c195` + `tests/test_studio_space_ingest.py`.

---

## Why warehouses need a DMS (product thesis — not a feature ticket)

Generic warehouses (Snowflake / Databricks / Oracle) give **storage + SQL**. They do **not** give SME operators:

1. **Provenance** — every number clickable back to Excel/PDF cell (`_src[]`)
2. **Dual-confirm amend** — human says yes twice before truth changes
3. **0 confidently wrong** — abstain over invent; signed session manifests + F5 gate
4. **Office ACL** — Spaces / departments without hiring a platform team
5. **Ingest honesty** — triage receipts, quarantine reasons, never silent partial Excel success

DMS sits **on top of** the warehouse (today DuckDB+Parquet; later Iceberg/MinIO at scale), not as a second warehouse engine.

### Sources ≠ “4 PDFs”

| “4 sources” means | Examples |
|-------------------|----------|
| 4 **registered** inputs in a Space | Excel workbook, CSV folder, Postgres connector, SharePoint library |
| One source can be **many files** | One “KL sales” source → 40 monthly xlsx |
| PDFs | Blob tier + doc index (quote); **sums only after extract → silver** |

**~100 GB PDFs:** yes as **blobs** (content-addressed, not loaded into RAM). Do **not** put 100 GB of PDF bytes into DuckDB. Extract facts → silver rows; RAG quotes chunks via Cortex `[rag]` later. Appliance target disk is NVMe TBs; working set for answers stays warm Parquet facts (see architecture §3).

---

## PII-01 leftover — live both-maskers run with Cortex #268

DMS placeholders are `DMSMASK_<kind>_<nn>` so a regex PII masker will not rewrite them. A unit test (`test_placeholders_are_stable_and_not_pii_shaped`) is the stand-in. Cortex #268 is not merged on this SHA.

**Condition:** Cortex #268 merged, then a Platform seeded-question run with both maskers on. Same answer or abstain as a run without personal data; no seeded raw values leave DMS. Do not claim that run passed from this ticket.

## P-DMS-21 — C7-full generation (schema retrieval + model)

**C7-min done** (EXPLAIN + retry structure + L2 abstain stub). Remaining: `schema_retrieval.py` + FreeRoute `sql_generator.is_configured()→True` + plausibility (needs C8).  
**Condition:** working FreeRoute keys + C8 `query_run`.

## P-DMS-22 — C10 corpus growth to 150–300

Harness + 11 categories + value_normalization golden shipped. Still grow paraphrases and raise `robustness_floor` only when earned.  
**Condition:** overnight paraphrase runs green; ratchet floor upward.

## P-DMS-23 — Push / commit hygiene (third scare)

Cortex + OpenVault + DMS still have large uncommitted trees. Push before any drive risk.  
**Condition:** you push (this session — agent does not push).

## P-DMS-1 — Full D1 remaining extras

T14 signed receipts, U5–U6, Runs durability, C10.  
**Condition:** personal stress-test of T3–T8 + T12–T13 install + **G1–G13 rehearsal**.

## P-DMS-4 — F5 gate catalog tasks

Soft-allow on `gate_task_unknown` until Cortex catalogs DMS mutation tasks.  
**Condition:** Cortex packs task definitions.

## P-DMS-5 — Sellable hardening

C10, backup/restore, usage caps. **Condition:** first paying conversation.

## P-DMS-7 — Do not grow demo_ask

No new demo intents.

## P-DMS-8 — C6 scope-tagged memory

Unblocked for Cortex kickoff (live smoke green).

## P-DMS-9 — Next lane (plan only)

T14, T13b, T15, T9–T11 (external tables / multi-pool / MinIO).

## P-DMS-11 — ChatGPT-class streaming + history

SSE + durable threads. Partial: queue + pause pills.

## P-DMS-12 — Interactive warehouse UX (next product lane)

Studio classify / infer / promote / Library browse exist. Still need: steward overrides, Runs timeline, allowlisted SQL runner, mock-data generator UI, ETL action confirm.  
**Condition:** after desktop demo used once by steward.

## P-DMS-13 — Caddy appliance hardening

TLS, rate limit, internal Cortex/OV, worker.

## P-DMS-14 — Ingest steward customization

Editable classify, join keys, connectors, folder watches.

## P-DMS-15 — FreeRoute provider quality

Add working Claude/OpenAI/DeepSeek/Groq in OpenVault; re-run bake-off.

**Condition:** for measurement, the F-TBD-105 S1 DeepSeek arm report is posted on #638. For any serving use, the founder gives the F-TBD-105 S3 words that reopen the 2026-08-22 DeepSeek exclusion for serving.

## P-DMS-16 — Snowflake / Databricks exceed (north star)

Governed SQL + provenance + abstain + amend — not Instant RAG clone.  
**Condition:** paying install + C10.

## P-DMS-17 — Iceberg / Spark lakehouse

**Do not wire now.** Product path = DuckDB + Parquet medallion. Iceberg/Spark only when concurrent writers / multi-engine readers demand it (near T11).  
**Condition:** measured writer contention or customer multi-engine mandate.

## P-DMS-18 — Grafana live insights

**Do not embed Grafana as product chrome.** Product “insights” = Chat answers + Library + Audit.  
**Condition:** appliance ops monitoring demand post-D1.

## P-DMS-19 — CRAG / open_ragbench / “100% RAG accuracy”

**DMS D1 accuracy path is not CRAG.** Warehouse → SQL + manifest + L0/L1 + abstain.  
**Condition:** thin doc-index + Cortex rag route green; then CRAG-like scoring for **document** questions only.

## P-DMS-20 — Scale stress (mock warehouse, not 4 TB in git)

Generate configurable mock Parquet/DuckDB; measure ask latency. Do **not** commit multi-TB binaries.  
**Condition:** after interactive Studio lane (P-DMS-12); script `scripts/gen_mock_warehouse.py` TBD.

## P-DMS-27 - mypy and import-linter debt that CI never surfaced

CI-02 kept Ruff, Mypy, import-linter and the test suite from ever running. With
the checkout step reached, mypy reports 19 errors (mostly `fetchone()` returning
`tuple | None` and being indexed) and import-linter reports one broken contract:
`dms_api.routes.chat -> dms_executor.envelope` and `dms_api.wiring ->
dms_executor.{library_tree,warehouse_browse}`. Both pre-date this pass and are
unrelated to the demo path.
**Condition:** CI-02 credential resolved, so the gates run and stay green.

## P-DMS-28 - Cassandra/Scylla or MCP-into-customer-DB as serving plane (declined)

Founder/architecture ask (PRD F27): replace DuckDB with Cassandra/Scylla, or
MCP-write into customer DynamoDB/MSSQL for ontology/inference/outputs.
**Declined as product path.** DMS sits on top of a lake warehouse (DuckDB+Parquet
today; Iceberg/MinIO later via P-DMS-17), not as a second OLTP/wide-column engine.
Postgres stays control plane only. Customer DBs enter via extract-to-bronze
(EPIC-020), never live federation. Ontology/inference stay in Cortex over HTTP.
Lawful future warehouse swap = `serving_engine` port only, after measured need.
**F27 NEEDS-YOU closed 2026-08-05:** founder YES on both declines; EPIC-020
extract-only confirmed.
**Condition:** measured DuckDB writer contention or multi-engine reader mandate
(same unlock as P-DMS-17) - and still not Cassandra; pick an analytics lake
engine. MCP-into-customer-DB write path stays forbidden unless a PRD amendment
explicitly reopens live federation + Cortex ownership of ontology.

## P-DMS-29 - Accuracy / orchestration research paper backlog (F28)

Research-ingest: DeepMind-class agent papers, Genie/AI-BI writeups, MNC DB
systems notes, and Bigtable 20-year paper (DOI 10.1145/3788853.3803095).
**Not a build queue.** Bigtable = storage ops only (does not lift precision).
Product levers already mapped to Wave 7 (EPIC-017/018/019/020 + EPIC-015 L3)
and Cortex orchestrator depth; no parallel epic.
**Condition:** EPIC-018 instrument green OR founder names specific papers to
promote into epic acceptance / Cortex golden rules. Until then: read only;
do not spawn tickets from paper titles.

## P-DMS-30 - Build-with-AIP gallery / Workshop-class product clones (F29)

Founder ask: copy Palantir Build-with-AIP examples catalog (Agent Studio,
Workshop, Contour, Quiver, Pipeline Builder, OSDK, Cipher, writeback, media)
as perfect UI + wired backends; also ontology docs "best practices" structural
guidance as product inspiration.
**Parked under H6 / PRD section 3.** Not a ticket queue. Thin adjacent work
that *is* in product: deferred **EPIC-023** (What's New + guided tour over
existing DMS surfaces only — Spaces/Chat/Studio/Library/Ontology + E9 honesty;
UI-only, no fake backends). Generative apps remain **EPIC-022**
(precision-gated). Ontology stays Cortex-authored; DMS renders.
**Condition:** founder amends H6 / section 3 to unlock either (a) a docs-only
Build-examples gallery with no backend clones, or (b) named product surfaces
as new PRD epics with stated swap scenarios. Until then: inspiration reading
only; do not file Workshop/Contour/Quiver/Cipher/OSDK/Agent Studio tickets.

## P-DMS-31 - Palantir SuperRepo / Foundry CLI / Marketplace clone (F30)

Founder paste (2026-08-05): Palantir SuperRepo beta (2026-08-04) — pro-code
monorepo of Ontology + functions + React as one versioned artifact; Foundry CLI
local preview (TS Ontology-as-code, embedded Ontology, auto-gen OSDK, seed);
Marketplace signed-bundle deploy (`env.yml`); Ontology Manager type import.
**Not a DMS tour.** Maps internally to **EPIC-022** (precision-gated) + Cortex
**P14** dual-brain / ENGINE_SDK + **P17** packaging + packs YAML ontology + O4
Agent SDK. External SuperRepo/Foundry-CLI/Marketplace clone stays **H6**.
**Do not clone this sprint.** Do not file SuperRepo / Foundry CLI / Marketplace
tickets. Netie already has: `packs/dms/ontology/*.yaml`, O4 `agent_sdk`, O7
`new_pack.py`, DMS as separate React consumer, compose + cortex-contract pins.
Missing: monorepo single artifact, CLI preview+TS OSDK codegen, Marketplace
signed bundle.
**Condition:** EPIC-018 precision gate green **and** founder amends H6 if any
external SuperRepo-parity claim is wanted; else internal dual-brain work stays
on Cortex P14/P17 under EPIC-022 unlock only. F29 closed **A** (independent).

## P-DMS-32 - Architecture selector on ask path (F31)

Founder ask: meta-chooser so the orchestrator itself picks Gen / C / JEPA / FSM /
DAG vs linear FreeRoute verify loop ("AI smart" architecture-level thinking).
**Not a DMS epic. Not a sixth port.** Lives in Cortex (gen-cFSM G1.0/G1.1 shipped;
enterprise loop = Cortex **P21** / `ENTERPRISE_GEN_CFSM_LOOP_PLAN.md`). DMS ask
path stays linear verify until unlock. Honesty: never claim trained JEPA shipped.
Chooser must not bypass envelope E1–E9, abstain-over-invent, or five ports.
**Condition:** EPIC-018 instrument green **and** measured linear-refine bottleneck
**OR** founder names an ask-path policy switch. Until then: research/continue
Cortex P21 only; do not file gen-cFSM / JEPA / DAG-chooser tickets in DMS.
Hostile/adversarial use cases meant to fail green land under EPIC-018 eval pack
(not a parallel epic).

## P-DMS-33 - L4/L5 answer badges (founder playground ask)

Founder wants "L3 to L5 automation like best" (Genie-class). Product ladder today
stops at **L3** (doc-RAG prose only). Playground labels L4/L5 as **aspirations**
only (`playground/questions.yaml`), not badges.
**L4 candidate meaning:** multi-step / synonym / encoding automation that stays
precise (EPIC-019 trusted assets + value-norm + linear verify).
**L5 candidate meaning:** steward registers trusted metrics; system answers from
them (EPIC-019 VQ-02 + EPIC-021 semantic).
**Condition:** founder confirms L4/L5 definitions (or declines new badges). Until
then: no L4/L5 badge in envelope; build via 019/021; playground is the probe.

## P-DMS-34 - The TB-tier loader ceiling, and the concurrency floor under it

Two measured limits, parked together because the second is the one that bites first.
**Loader ceiling:** `scripts/load_adventureworks.py:402` does `pd.read_sql('SELECT *
FROM ...')`, materialising a whole table in pandas at a measured 19.1x RAM amplification
over on-disk Parquet - roughly 700 MB of Parquet per table on a 13.67 GB host, with no
chunk size to raise. Query speed is not the constraint: a 3-table join over 121,317 x
31,465 rows ran in 0.260s. The fix is a streaming extract; `scripts/stream_ingest.py`
already exists on `feat/ontology-grain-guard` and is routed to EPIC-020 under PRD-001 F43.
**Concurrency floor:** one DuckDB writer excludes all readers, reproduced in-process
(ConnectionException) and cross-process (IOException). This breaks at **91 rows**, not at
a terabyte - one Studio upload overlapping one chat ask is enough. It has no PRD clause,
which is why it parks rather than becoming an epic, but it should be said out loud before
anyone demos two browser tabs.
**Condition:** a named customer table above the ceiling (loader half), **or** a demo or
pilot with two concurrent users (concurrency half). Until then: EPIC-020 owns the extract
lane and stays blocked on F36; do not open a scale epic. Origin: PRD-001 F58.

## P-DMS-35 - A governed record over someone else's scheduler

The jobs half of the 2026-08-24 platform ask. Building a scheduler is declined outright
(PRD-001 F63): Airflow, Prefect, Dagster and Temporal are funded, free or low three
figures a month, and have hiring pools. The only differentiated sliver is the thin
record - "this scheduled answer is governed, cited, and in the ledger" - written over
whatever cron the customer already runs. It has no PRD clause and no customer asking.
It is also worth nothing before authentication exists: a scheduled write with no
principal is an unattributed write on a timer (`DR-0004`).
**Condition:** a customer names a recurring answer they need to land in the ledger,
**and** `DR-0004` is accepted. Until then: no scheduler, no DAG engine, no jobs page.

## P-DMS-36 - Pointer paste into Excel Copilot (EPIC-016 remainder)

DMS now cross-checks the AirGPT pack, stores a posted result xlsx, and goldens
Analysis/Export numbers. It does not open Excel and does not paste.
**Unlock:** Pointer pastes the validated pack into Excel Copilot on the correct
FRTR 00027-class workbook, then POSTs the resulting xlsx to
`POST /v1/studio/xlsx-orch/extract` with `producer=pointer_copilot`. Then #32
live golden can run on that artifact (avg ~300.27, ~184005/200000, Export row
count agrees). Until then: `awaiting_pointer_receipt` is the honest status.

## ONTOLOGY-AUDIT-01 steward inspect (#235 leftover)

Envelope `audit_receipt` is asserted in pytest (happy path + invent-total
demote). Live Studio steward inspect of >=3 asks is not this seat.
**Unlock:** Platform walk of Studio/ask after deploy of the #235 SHA, three
asks showing include/exclude/unsure (or N/A with why). Until then: do not
stamp #235 COMPLETE from CI green alone. #178 stays OPEN.

## P-DMS-37 - A customer badge of its own for Cortex document answers

WIRE-19 maps contract `document` onto the doc-RAG lane's amber `L2_VALIDATED`
("generated - check sources") with route `document`, and the Details copy says
the documents answered and no query ran. The chip text still reads "generated".
A sixth badge kind touches `ALLOWED_BADGES`, xlsx export, BI export, the red-team
grader and every UI badge map, so it is a PRD vocabulary decision.
**Unlock:** the PRD Agent rules on a document badge (name, tone, export rules).

## P-DMS-38 - Send 1.9.0 `schema_context` and `AskPayloadColumn.masked` on the contract ask

The 1.9.0 client carries both fields. DMS's contract ask sends neither, and does
not send `dms_payload` yet, so Cortex's plan+SQL path is not armed from DMS.
**Unlock:** WIRE-01b (#452) merges `dms_payload` on the ask; then `masked` comes
from the PII column classification, fail closed (absent is masked).

## F-TBD-119 JOIN-KEY-VARIANT-01 - offer the trimmed join (#896)

A padded join key (`'WH-A '`) fails `fk_intact`, so the link is unverified and the
generative door abstains (red team D-032). That is safe, but a dead end. When every
orphan child key matches exactly one parent key under F-TBD-116's shared key, the
abstain could become an ask-back: "match keys ignoring case and spacing" (L2 only if
`verify()` passes on the folded join) or "exact keys only" (amber, with a line).
P1. Owner when unlocked: lane C (unstaffed); A1 reviews.
**Unlock (all three):** #890 merged; F-TBD-116 (#893) merged; an A2 count of at least
one padded-key orphan on a non-demo Space (an `fk_intact` violation whose orphans all
match under the shared key).

## General value synonyms (`KL` vs `Kuala Lumpur`) - #38 item 4, later rung

No fold finds a synonym, and founder law forbids word rules, so nothing detects it.
**Residual risk, stated plainly:** a synonym literal that matches some rows
(`city = 'KL'` where `Kuala Lumpur` is also stored) serves a green figure today with
no hint. On a miss, F-TBD-110 lists the stored values; under `DMS_QUALIFIER_AI=1`,
STATED-VALUE-01 leaves a note for the judge. Flag columns (`N`, `No`, `false`, `0`)
are not this entry: F-TBD-120 (#897) builds those. P1.
**Unlock (both):** a per-column synonym store under #38 item 4 whose entries a steward
confirms (ONTO-CONFIRM-UX-01), and an A2 count of synonym splits on a real or bench
Space. Then a confirmed synonym joins the value's class as an equivalence, ask-back
only.

## PII-MASK-02 (#318) - close the dms#303 three-path FAILs

dms#303's three-path table (PR #309, `cdd3ae2a`) shows 116 FAIL of 285 cells on
the generate context, the export and the payload bound for Cortex: name-shaped
values, Malaysian landlines in free text, passports, addresses and locations, and
account numbers in URLs. Parked by the north star's staffing call (option B,
2026-12-03). The BIRD block and dms#284's live block on customer tables stay in
force. F-TBD-124's side gaps (`manager_name` matches no name pattern; address-shaped
values get no PII kind) wait here with it. P1 once unlocked.
**Unlock:** the first customer Space on the new connectors, or with steward
`non_personal` tags armed, serves an answer. The ServerOne deploy (#851, Mon 7 Dec)
could trip it: its day-1 checklist serves no answer (the test call is connect-auth
401, no `POST /v1/chat/ask`, no live model without founder GO item 7), and customer
databases are connected through RUNBOOK.md, not on day 1. A founder GO for a live
ask on a connected Space trips it.

## Move out of parking lot

Claim in STATUS, then strike here.
