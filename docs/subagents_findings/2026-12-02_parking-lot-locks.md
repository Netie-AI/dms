# Parking-lot locks, 2026-12-02

Keywords: PARKING_LOT, P-DMS-27, unlock, declined, DMS-GOV-01, SAML, SCIM, WORD-RULES-OUT-01, R1-RULES-OUT-01, HARNESS-SEC, WIRE-01b, dms_payload

PREFLIGHT: HIT. PARKING_LOT.md is the deferral law. DR-0012 (harness, not the solution) is on file. Prior findings cover DMS-GOV-01, READY-02, WORD-RULES-OUT-01, and R1-RULES-OUT-01.

Main idea: A request to build every parking entry does not meet any Unlock or Condition. Each entry stays until its own condition is true. Declined entries stay declined. No product code was written. STATUS.md and CHANGELOG.md were not edited. Judged `origin/main` `f26d9b0a` on 2026-12-02. Not a build. Not PASS.

Law used: PARKING_LOT.md ("Deferred until condition is met") and DR-0012 decision 2 (no keyword lane, no clone, no special case that writes the answer). Already struck before this pass, and not reopened: P-DMS-10, P-DMS-24, P-DMS-25, P-DMS-26. P-DMS-2, P-DMS-3, and P-DMS-6 are not entries in the file.

## Counts

stayed parked: 38
struck: 1

## Table

| id | unlock | met | evidence | action |
|----|--------|-----|----------|--------|
| DMS-GOV-01 | OpenVault per-user or per-key cap write | no | `packages/core/dms_core/governance/enforce.py` (no cap write; usage and keys/quota are read-only); `2026-11-28_dms-gov-01.md` | stay parked |
| DMS-ML-01 | RL runner beats a held-out baseline | no | `packages/executor/dms_executor/ml_fit.py` refuses `reinforcement` (`task_out_of_scope`) | stay parked |
| READY-02 | named SAML or SCIM buyer, and founder GO | no | #634 OPEN; PR #672 OPEN, not merged | stay parked |
| WORD-RULES-OUT-01 | armed grade52 A/B, WRONG stays 0 | no | `keyword_routes.py` still on main; `2026-11-27_word-rules-out-01.md` (armed A/B not run) | stay parked |
| R1-RULES-OUT-01 | two armed A/B runs, correct drop at most 1 | no | lanes still present; `2026-11-27_r1-rules-out-01.md` (armed and pack H not run) | stay parked |
| HARNESS-SEC-01 | first customer deploy sets DMS_HARNESS_SEC=1 | no | `harness_sec.py` `demo_key_denied` is flag-on only; no `DMS_HARNESS_SEC` under `deploy/` or `docs/fde`. Cursor key still read in `create_generator.py`. `seal_artifact` has no caller | stay parked |
| PII-01 | Cortex #268 merged, then a both-maskers run | no | Netie-AI/Cortex#268 OPEN | stay parked |
| P-DMS-21 | working FreeRoute keys and C8 query_run | no | no `schema_retrieval.py` on origin/main | stay parked |
| P-DMS-22 | overnight paraphrase runs green | no | `robustness_floor` is named only in PARKING_LOT.md | stay parked |
| P-DMS-23 | founder pushes local Cortex, OpenVault, and DMS trees | no | the condition is those working trees; this seat only has origin/main | stay parked |
| P-DMS-1 | stress-test T3-T8, T12-T13, and a G1-G13 rehearsal | no | no rehearsal record on origin/main | stay parked |
| P-DMS-4 | Cortex catalogs DMS mutation tasks | no | `gate_task_unknown` is still a soft allow (`gatekeeping.py`, `routes/chat.py`) | stay parked |
| P-DMS-5 | first paying conversation | no | no paying-install record in the repo | stay parked |
| P-DMS-7 | do not add demo intents | no | standing ban; `demo_ask.py` is still the demo lane | stay parked |
| P-DMS-8 | C6 scope-tagged memory after live smoke | no | no scope-tagged memory module on origin/main | stay parked |
| P-DMS-9 | plan only (T14, T13b, T15, T9-T11) | no | still a plan line; no unlock event | stay parked |
| P-DMS-11 | SSE and durable threads | no | `DMS_ASK_STREAM` is a flag on `routes/studio_chat.py`; durable threads are not the product | stay parked |
| P-DMS-12 | a steward uses the desktop demo once | no | the condition is that use; the leftover UX list is still the parking text | stay parked |
| P-DMS-13 | TLS, rate limit, internal Cortex/OV, worker | no | `deploy/compose/Caddyfile` has TLS; the same file leaves rate-limit as pre-pay | stay parked |
| P-DMS-14 | editable classify, join keys, folder watches | no | no unlock event; the entry is still open | stay parked |
| P-DMS-15 | S1 DeepSeek report on #638, and founder S3 words for serving | no | #638 OPEN; no DeepSeek or F-TBD-105 comment; PR #837 only wrote the unlock | stay parked |
| P-DMS-16 | paying install and C10 | no | no paying install on record | stay parked |
| P-DMS-17 | measured writer contention or a multi-engine mandate | no | declined; DuckDB plus Parquet is still the path | stay parked |
| P-DMS-18 | appliance ops demand after D1 | no | declined; Grafana is not product chrome | stay parked |
| P-DMS-19 | thin doc-index and a Cortex rag route, documents only | no | declined; the D1 path is not CRAG | stay parked |
| P-DMS-20 | after P-DMS-12; `scripts/gen_mock_warehouse.py` | no | that script is absent | stay parked |
| P-DMS-27 | CI-02 resolved so mypy and import-linter run and stay green | yes | `0ce9a366`; api does not import `dms_executor.envelope`, `library_tree`, or `warehouse_browse` (routes use `wiring.build_validated_envelope`). CI run 46812602155, job lint-type-test, Mypy and Import linter success on `7f988e72` (2026-12-02). Tip `f26d9b0a` CI was queued, not red | strike as already shipped |
| P-DMS-28 | a lake engine after measured need; not Cassandra | no | declined 2026-08-05 (F27) | stay parked |
| P-DMS-29 | EPIC-018 instrument green, or the founder names papers | no | #35 closed 2026-09-05 on an oracle-only self-test, not a live precision gate; no paper list | stay parked |
| P-DMS-30 | founder amends H6 or section 3 | no | declined; no H6 amendment in this repo | stay parked |
| P-DMS-31 | EPIC-018 precision gate green and an H6 amendment | no | declined; H6 is not amended | stay parked |
| P-DMS-32 | EPIC-018 green and a measured bottleneck, or a named ask-path switch | no | declined; no architecture chooser on the ask path | stay parked |
| P-DMS-33 | founder confirms or declines L4 and L5 badges | no | `ALLOWED_BADGES` is L0, L1, L2, and ABSTAIN (`envelope.py`) | stay parked |
| P-DMS-34 | a named customer table, or a two-user pilot | no | `scripts/stream_ingest.py` exists; the unlock is the customer or the pilot | stay parked |
| P-DMS-35 | a customer names a recurring ledger answer, and DR-0004 is accepted | no | declined (F63). DR-0004 is accepted; no customer is named | stay parked |
| P-DMS-36 | Pointer pastes the pack and POSTs `producer=pointer_copilot` | no | `xlsx_orch.py` status is `awaiting_pointer_receipt` | stay parked |
| ONTOLOGY-AUDIT-01 | a Platform walk of three asks showing include, exclude, or unsure | no | #235 closed 2026-09-23; the close note keeps #178 OPEN and says not to invent PASS from CI | stay parked |
| P-DMS-37 | the PRD rules a document badge | no | no sixth badge; `generated` still maps to `L2_VALIDATED` | stay parked |
| P-DMS-38 | WIRE-01b merges `dms_payload` on the ask | no | PR #452 merged 2026-10-18 (`d1f8eeb3`) as a pure builder and says it is not on the wire. `build_dms_payload` callers are tests only | stay parked |

## P-DMS-27 note

The broken contract named in the entry is gone. `apps/api` does not import `dms_executor.envelope`, `dms_executor.library_tree`, or `dms_executor.warehouse_browse`. Chat builds envelopes through `dms_api.wiring.build_validated_envelope`. Wiring calls `dms_executor.build_library_tree` and `dms_executor.build_answer_envelope` on the package, which `.importlinter` allows. The fix commit is `0ce9a366` (2026-08-03), and it is an ancestor of `f26d9b0a`. The last completed CI on main, run 46812602155 at `7f988e72`, has Mypy and Import linter success inside `lint-type-test`. That is the CI-02 unlock: the gates run, and they were green.

## Left parked on purpose

DMS-GOV-01 stays until OpenVault has a per-user or per-key cap write. READY-02 stays until a buyer names SAML or SCIM and the founder GO still holds. WORD-RULES-OUT-01 and R1-RULES-OUT-01 stay until the armed grade52 A/B. The HARNESS-SEC demo-bearer default stays until the first customer deploy. P-DMS-38 stays until `dms_payload` is on the ask; the merged builder is not that. Declined, and not built: P-DMS-28 Cassandra, P-DMS-17 Iceberg now, P-DMS-18 Grafana, P-DMS-19 CRAG, P-DMS-30 Build-with-AIP clones, P-DMS-31 SuperRepo clone, P-DMS-32 architecture chooser, P-DMS-35 scheduler.
