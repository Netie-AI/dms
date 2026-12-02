# Branch and issue maintenance 2026-12-02

**Status:** Maintenance snapshot only. Not a product change. Not PASS. Nothing was merged, closed, deleted, or force-pushed. Product code, `PARKING_LOT.md`, `STATUS.md`, and `CHANGELOG.md` were not edited.

Read on 2026-12-02 after `git fetch origin`. `origin/main` is `f26d9b0a` (`feat(executor): AI floor runs TOTAL-GUARD-01 before submit (F-TBD-104 check 1) (#836)`). Mergeable state is the GraphQL refresh after `gh pr list` (the list left many as UNKNOWN; the second read left none UNKNOWN). Check counts are that same `statusCheckRollup`: fail = conclusion FAILURE, pending = QUEUED or IN_PROGRESS, success = SUCCESS. Skipped and cancelled are not failures. A skipped check here is `eval-armed`, and on many newer heads also `push`.

## 1. Remote branches

Remote-tracking refs after fetch: 210. That is 119 `origin/backup/laptop-2026-12-02/**`, 90 live heads, and 1 `origin/HEAD`. No other `origin/backup/` prefix.

Live heads (90), classified with `git merge-base --is-ancestor <branch> origin/main`:

| Class | Count | Rule |
|-------|------:|------|
| Trunk | 1 | `origin/main` `f26d9b0a` |
| Open PR head | 49 | `headRefName` of an open PR. None of these tips is an ancestor of `origin/main`. One open PR per head. |
| Already in `origin/main` | 0 | Ancestor of `origin/main`, and not an open PR head. |
| Orphaned | 40 | Not an open PR head, and not an ancestor of `origin/main`. |

The 49 open-PR heads are the `head=` names in section 2. Backup names are not listed.

Fetch saw names origin had already removed: 15 detached refs under `origin/backup/laptop-2026-12-02/` (not listed) and 4 live names: `claude/askback-card-lake-01`, `claude/f-tbd-104-floor-total-guard`, `claude/handoff-catalog-route-01`, `cursor/ux-state-steady-01-09b1`. New live names on this fetch: `claude/library-wh-lake-01` (open PR #878) and `wip/laptop-2026-12-02` (orphan below). Origin had already force-updated these tips; this check did not force-push: `claude/f-tbd-104-floor-currency`, `cursor/rebase-816-judge-1d1b`, `cursor/rebase-821-heldout-1d1b`, `cursor/rebase-825-plain-1d1b`, `cursor/rebase-833-create-1d1b`, `cursor/rebase-834-bakeoff-1d1b`, `cursor/rebase-839-dsh-1d1b`, `cursor/rebase-park-docs-1d1b`, `cursor/ux-live-progress-01-e92b`, `cursor/ux-onboard-tour-01-984a`.

### Orphans (40)

Not an open PR head. Not contained in `origin/main`. Left in place.

- `origin/claude/bank02-stall-warmup` `7fcd5dce`
- `origin/claude/catalog-schema-01-518` `7392a270`
- `origin/claude/connect-ask-05-528` `3d972da8`
- `origin/claude/duckdb-pin-below-2` `77c3bbfc`
- `origin/claude/insights-proof-ins-proof-03` `6054a8ca`
- `origin/claude/integration-epic-178` `1fdc548b`
- `origin/claude/measure-lane-283` `099e1fd8`
- `origin/claude/onto-profile-01-514` `a8b9c316`
- `origin/claude/onto-profile-03-516` `e9136d1b`
- `origin/claude/onto-scope-01-523` `056908af`
- `origin/claude/safe-01` `e63cd84f`
- `origin/claude/supersede-409-intent-spec` `e246cbba`
- `origin/claude/supersede-419-ask-clarify` `3d2d6478`
- `origin/claude/supersede-433-compile-fallback` `77ea7630`
- `origin/claude/supersede-434-checker-fanout` `e0b425dd`
- `origin/claude/track-answer-fidelity` `0b292401`
- `origin/claude/track-fde-onboard` `b7059751`
- `origin/claude/wire-01c-attach` `b68d7576`
- `origin/connect-ask-03-no-ontology-gate` `70fb535a`
- `origin/cursor/364-studio-select-af61` `5b79e33a`
- `origin/cursor/ai-ladder-plan-01-9784` `82ddf161`
- `origin/cursor/ask-guide-01-229c` `81090c5a`
- `origin/cursor/connect-01-read-only-connectors-8f80` `5c1109e1`
- `origin/cursor/gold-leak-01-6b9f` `3902002a`
- `origin/cursor/grant-key-01` `af271892`
- `origin/cursor/nl19-no-sql-generate-06b0` `1c1de82c`
- `origin/cursor/r1-clarify-01-8a68` `0c08c59e`
- `origin/cursor/ux-chart-01-6909` `cd620c54`
- `origin/cursor/ux-clarify-card-01-6d1d` `d85a4171`
- `origin/cursor/word-rules-out-01-c29d` `05539dbc`
- `origin/feat/vq-synonym-how-full` `4891318e`
- `origin/fix/ui-p0-audit` `33d9bcf9`
- `origin/fix/ui-p0-insights` `dae6a863`
- `origin/fix/ui-p0-library` `45e8fd33`
- `origin/fix/ui-p0-runs` `eeecc3ef`
- `origin/fix/ui-p0-sign` `89a2046f`
- `origin/fix/ui-p0-spaces` `799de20b`
- `origin/fix/ui-p0-studio-entry` `a87d5513`
- `origin/join-hole-01-relation-count` `6c0014d1`
- `origin/wip/laptop-2026-12-02` `23f3a78a` (tip subject: wip snapshot 2026-12-02, secrets and files over 10MB excluded)

## 2. Open PRs

49 open. 44 draft, 5 not draft (#690, #739, #838, #847, #878). 24 CONFLICTING (state DIRTY). 25 MERGEABLE. The only conclusion=FAILURE is #852.

`draft` below means `isDraft=true`. `open` means the PR is not a draft.

- #601 draft mergeable=CONFLICTING state=DIRTY head=cursor/ux-signin-01-964b tip=f84b3ec0 checks fail=0 pending=0 success=13 skipped=1. UX-SIGNIN-01: in-app sign-in behind DMS_APP_LOGIN (default off)
- #672 draft mergeable=CONFLICTING state=DIRTY head=cursor/scim-01-db48 tip=dc00a0ba checks fail=0 pending=0 success=13 skipped=1. SCIM-01: SCIM 2.0 user and group provisioning behind DMS_SCIM
- #690 open mergeable=MERGEABLE state=UNSTABLE head=claude/create-deck-engine tip=526b0f6e checks fail=0 pending=10 success=0 skipped=2. CREATE-DECK-ENGINE-01: a model designs the deck, DMS and the engine govern it
- #713 draft mergeable=MERGEABLE state=CLEAN head=claude/forecast-tool-01 tip=f012d30c checks fail=0 pending=0 success=13 skipped=1. FORECAST-TOOL-01: a backtested forecast from governed history, or it says naive wins
- #739 open mergeable=MERGEABLE state=UNSTABLE head=handoff/state-refresh tip=d52d59da checks fail=0 pending=6 success=5 skipped=2. handoff: state refresh
- #805 draft mergeable=MERGEABLE state=CLEAN head=docs/agent-handoff-contract-20261202 tip=fe7f7e35 checks fail=0 pending=0 success=14 skipped=1. docs(handoff): north star, Grok/Claude contract, auto-dispatch design (HANDOFF-CONTRACT-01)
- #806 draft mergeable=MERGEABLE state=CLEAN head=docs/fde-2week-playbook tip=f473b871 checks fail=0 pending=0 success=14 skipped=1. docs(fde): two-week deployment playbook, must-fix list, access letter, sensor guide, customer setup (FDE-PLAYBOOK-2W-01)
- #808 draft mergeable=CONFLICTING state=DIRTY head=grok/scale-11-demo-seed-guard tip=4c598b35 checks fail=0 pending=0 success=0. No checks reported. SCALE-11: guard ensure_demo_warehouse against unmarked operator DuckDB files
- #812 draft mergeable=CONFLICTING state=DIRTY head=grok/nl61-sql-rca-routing tip=cd089e8f checks fail=0 pending=0 success=0. No checks reported. fix(join): a granted CTE is a read, and extra columns are projected
- #813 draft mergeable=CONFLICTING state=DIRTY head=grok/nl61-ontology-confirm-sg tip=cd2eb199 checks fail=0 pending=0 success=0. No checks reported. NL61: customer ontology confirm and Singapore compliance region
- #815 draft mergeable=MERGEABLE state=CLEAN head=grok/flags-digit-one tip=06d69a29 checks fail=0 pending=0 success=18 skipped=1. fix(flags): DMS env flags accept only digit 1
- #816 draft mergeable=CONFLICTING state=DIRTY head=grok/nl62-judge-loop tip=e80f491e checks fail=0 pending=0 success=14 skipped=1. feat(verify): judge loop answers ask-backs and grades rows
- #819 draft mergeable=CONFLICTING state=DIRTY head=grok/aud-leak-gate-provenance tip=5a04ed77 checks fail=0 pending=0 success=14 skipped=1. AUD-02/AUD-03: eval leak gate and result provenance
- #821 draft mergeable=CONFLICTING state=DIRTY head=grok/eval-heldout-vault tip=d80e4f81 checks fail=0 pending=0 success=0. No checks reported. Held-out vault: OpenVault arms scored on gold the runtime cannot import
- #825 draft mergeable=CONFLICTING state=DIRTY head=cursor/dms-plain-path-d841 tip=454c426f checks fail=0 pending=0 success=0. No checks reported. feat(ask): DMS_PLAIN_PATH, off unless the value is 1
- #826 draft mergeable=CONFLICTING state=DIRTY head=cursor/dms-images-pg18-7448 tip=153b0d4c checks fail=0 pending=6 success=15 skipped=2. Publish dms-api and dms-ui images and pin Postgres 18
- #827 draft mergeable=MERGEABLE state=UNSTABLE head=cursor/ux-onboard-tour-01-984a tip=b8234aef checks fail=0 pending=10 success=1 skipped=2. feat(ui): first-run tour for Chat, Library, Trust, and Create
- #830 draft mergeable=MERGEABLE state=UNSTABLE head=cursor/ux-live-progress-01-e92b tip=31007e58 checks fail=0 pending=4 success=7 skipped=2. feat(ui): never a silent wait on Ask or Create (UX-LIVE-PROGRESS-01)
- #833 draft mergeable=CONFLICTING state=DIRTY head=cursor/ux-create-premium-01-5514 tip=9ca2c934 checks fail=0 pending=0 success=0. No checks reported. UX-CREATE-PREMIUM-01: Cursor v1 Create, live progress, premium Studio preview
- #834 draft mergeable=CONFLICTING state=DIRTY head=cursor/harness-bakeoff-rca-2daa tip=860f8ca7 checks fail=0 pending=0 success=14 skipped=1. Harness bake-off: Wilson ranges, --max-wrong abort, per-question RCA
- #838 open mergeable=MERGEABLE state=UNSTABLE head=claude/f-tbd-104-floor-currency tip=fd5d8cc3 checks fail=0 pending=11 success=0 skipped=2. feat(executor): AI floor refuses a figure in an unasked currency (F-TBD-104 check 2)
- #839 draft mergeable=MERGEABLE state=CLEAN head=cursor/dsh-bakeoff-arm-c2e9 tip=46d47880 checks fail=0 pending=0 success=14 skipped=2 cancelled=11. feat(eval): add official DeepSeek Harness as bake-off dsh arm
- #845 draft mergeable=CONFLICTING state=DIRTY head=grok/join-verifier-cte-scope tip=e403ee4b checks fail=0 pending=0 success=14 skipped=1. fix(executor): check join safety per CTE and set-operation scope
- #847 open mergeable=MERGEABLE state=UNSTABLE head=claude/cards-deadline-test-bound tip=2f73fbaf checks fail=0 pending=5 success=10 skipped=2. fix(askback-cards): the readings call ends inside the ask deadline exactly (no second clock read)
- #849 draft mergeable=MERGEABLE state=CLEAN head=claude/insight-rubric-653 tip=b7b850e8 checks fail=0 pending=0 success=14 skipped=1. feat(verify): insight scorer for #653 - planted-problem recall, false alarms, WRONG figures
- #851 draft mergeable=MERGEABLE state=CLEAN head=cursor/deploy-day1-checklist-0f9e tip=2306aca7 checks fail=0 pending=0 success=14 skipped=1. docs(fde): Monday 7 Dec ServerOne deploy-day checklist
- #852 draft mergeable=CONFLICTING state=DIRTY head=cursor/lane10-figure-drill-0d32 tip=55eebb11 checks fail=1 pending=1 success=12 skipped=1. feat(api): paged figure drill-through behind DMS_FIGURE_DRILL
- #853 draft mergeable=MERGEABLE state=UNSTABLE head=cursor/rebase-816-judge-1d1b tip=ce1de667 checks fail=0 pending=11 success=0 skipped=2. feat(verify): judge loop answers ask-backs and grades rows (rebase of #816)
- #854 draft mergeable=MERGEABLE state=UNSTABLE head=cursor/rebase-821-heldout-1d1b tip=1ffab83a checks fail=0 pending=11 success=0 skipped=2. Held-out vault: OpenVault arms scored on gold the runtime cannot import (rebase of #821)
- #855 draft mergeable=MERGEABLE state=UNSTABLE head=cursor/rebase-825-plain-1d1b tip=074b0b02 checks fail=0 pending=11 success=0 skipped=2. feat(ask): DMS_PLAIN_PATH, off unless the value is 1 (rebase of #825)
- #856 draft mergeable=MERGEABLE state=UNSTABLE head=cursor/rebase-833-create-1d1b tip=7341397d checks fail=0 pending=11 success=0 skipped=2. UX-CREATE-PREMIUM-01: Cursor v1 Create, live progress, premium Studio preview (rebase of #833)
- #857 draft mergeable=MERGEABLE state=UNSTABLE head=cursor/rebase-834-bakeoff-1d1b tip=72373e7d checks fail=0 pending=11 success=0 skipped=2. Harness bake-off: Wilson ranges, --max-wrong abort, per-question RCA (rebase of #834)
- #858 draft mergeable=CONFLICTING state=DIRTY head=cursor/proof-answer-surface-3a08 tip=c892ae0a checks fail=0 pending=1 success=13 skipped=1. feat(ui): proof panel behind DMS_PROOF_PANEL
- #859 draft mergeable=MERGEABLE state=UNSTABLE head=cursor/rebase-park-docs-1d1b tip=99570ca9 checks fail=0 pending=11 success=0 skipped=2. docs: park stale PRs and refresh the two-week FDE playbook statuses
- #860 draft mergeable=MERGEABLE state=UNSTABLE head=cursor/rebase-839-dsh-1d1b tip=1b2e66f3 checks fail=0 pending=11 success=0 skipped=2. feat(eval): add official DeepSeek Harness as bake-off dsh arm (rebase of #839)
- #862 draft mergeable=MERGEABLE state=UNSTABLE head=cursor/lane4-815-digit-flags-863a tip=3f4cd36a checks fail=0 pending=2 success=18 skipped=2. fix(flags): leftover strip readers use env_flag_on (follow-up #815)
- #863 draft mergeable=MERGEABLE state=UNSTABLE head=cursor/lane4-823-c7-mustfail-863a tip=90987f3c checks fail=0 pending=2 success=13 skipped=2. test(ask): C7 mapping must-fail without AskResponse or E9-03 (follow-up #823)
- #864 draft mergeable=CONFLICTING state=DIRTY head=cursor/lane4-808-demo-schema-863a tip=43bc48d0 checks fail=0 pending=1 success=14 skipped=2. fix(executor): demo seed marker in reserved schema dms_internal (follow-up #808)
- #865 draft mergeable=MERGEABLE state=UNSTABLE head=claude/deploy-anthropic-line tip=35902b03 checks fail=0 pending=4 success=12 skipped=2. docs(deploy): the CCA proposer no longer reads ANTHROPIC_API_KEY (F-TBD-109)
- #866 draft mergeable=CONFLICTING state=DIRTY head=claude/f-tbd-104-floor-grant-retry tip=c76aa54e checks fail=0 pending=5 success=10 skipped=2. feat(executor): AI floor gives an ungranted statement one named retry (F-TBD-104 N3)
- #867 draft mergeable=CONFLICTING state=DIRTY head=cursor/proof-refusal-path-ui-22bc tip=c213e215 checks fail=0 pending=4 success=11 skipped=2. feat(ui): figure-to-rows, refusal evidence, and a compact path (LANE 11)
- #868 draft mergeable=CONFLICTING state=DIRTY head=cursor/studio-ui-04-no-404-e454 tip=eed01a6f checks fail=0 pending=3 success=13 skipped=2. fix(ui): skip 404 feature probes until GET /v1/features says on (STUDIO-UI-04)
- #869 draft mergeable=CONFLICTING state=DIRTY head=cursor/studio-ui-01-nav-icons-e454 tip=8877bf58 checks fail=0 pending=2 success=14 skipped=2. fix(ui): collapsed rail uses icons and names, not letters (STUDIO-UI-01)
- #870 draft mergeable=CONFLICTING state=DIRTY head=cursor/studio-ui-02-hit-targets-e454 tip=39794ce3 checks fail=0 pending=5 success=11 skipped=2. fix(ui): Studio tree, radios, and pager meet 32px (STUDIO-UI-02)
- #871 draft mergeable=CONFLICTING state=DIRTY head=cursor/studio-ui-03-create-panel-e454 tip=9da02cdd checks fail=0 pending=5 success=11 skipped=2. fix(ui): Create opens a panel; Spaces drops Mock wording (STUDIO-UI-03)
- #872 draft mergeable=CONFLICTING state=DIRTY head=cursor/steward-approval-636-ccdd tip=86ac8ff1 checks fail=0 pending=4 success=11 skipped=2. feat(studio): steward approval screen (ONBOARD-WIZARD-01 slice)
- #873 draft mergeable=CONFLICTING state=DIRTY head=claude/f-tbd-104-floor-stated-values tip=cddff4e7 checks fail=0 pending=5 success=10 skipped=2. feat(executor): AI floor refuses SQL that leaves a stated qualifier open (F-TBD-104 check 3)
- #877 draft mergeable=MERGEABLE state=UNSTABLE head=claude/bronze-space-name-01 tip=24530601 checks fail=0 pending=11 success=4 skipped=2. fix(bronze): one file name in two Spaces keeps two tables (BRONZE-SPACE-NAME-01)
- #878 open mergeable=MERGEABLE state=UNSTABLE head=claude/library-wh-lake-01 tip=9efed5d5 checks fail=0 pending=8 success=3 skipped=2. fix(library): the warehouse listing and preview show the Space's own lake (LIBRARY-WH-LAKE-01, F-TBD-112)

### CONFLICTING (24)

#601, #672, #808, #812, #813, #816, #819, #821, #825, #826, #833, #834, #845, #852, #858, #864, #866, #867, #868, #869, #870, #871, #872, #873. All state=DIRTY.

No checks reported on #808, #812, #813, #821, #825, #833 (`gh pr checks` returned no checks). All six are in the CONFLICTING set.

### conclusion=FAILURE

#852 only. `pytest (shard 2 of 4)` failed on the figure-drill PR (`cursor/lane10-figure-drill-0d32`, run 46864775426). Shards 1, 3, and 4 passed. `lint-type-test` was still pending. The PR is also CONFLICTING. Not a merge candidate from this check.

#839 is MERGEABLE and CLEAN with fail=0, and its rollup also carries 11 CANCELLED rows from earlier runs (protected-paths, eval-stub, contract-pin, connect jobs). Those cancels are not FAILURE. #839 is still inside the bake-off duplicate stack below, so it is not on the shortlist.

### Duplicate stacks

A later merger must not land both sides of a stack. Rebase heads can be MERGEABLE while the older head is CONFLICTING. Landing both repeats the same change.

- Judge loop: #816 (`grok/nl62-judge-loop`, CONFLICTING) and #853 (`cursor/rebase-816-judge-1d1b`, MERGEABLE, 11 pending).
- Held-out vault: #821 (`grok/eval-heldout-vault`, CONFLICTING, no checks) and #854 (`cursor/rebase-821-heldout-1d1b`, MERGEABLE, 11 pending).
- Plain path: #825 (`cursor/dms-plain-path-d841`, CONFLICTING, no checks) and #855 (`cursor/rebase-825-plain-1d1b`, MERGEABLE, 11 pending).
- Create premium: #833 (`cursor/ux-create-premium-01-5514`, CONFLICTING, no checks) and #856 (`cursor/rebase-833-create-1d1b`, MERGEABLE, 11 pending).
- Bake-off: #834 (`cursor/harness-bakeoff-rca-2daa`, CONFLICTING) and #857 (`cursor/rebase-834-bakeoff-1d1b`, MERGEABLE, 11 pending) and #839 (`cursor/dsh-bakeoff-arm-c2e9`, MERGEABLE, CLEAN) and #860 (`cursor/rebase-839-dsh-1d1b`, MERGEABLE, 11 pending).
- Scale-11 demo guard: #808 (`grok/scale-11-demo-seed-guard`, CONFLICTING, no checks) and #864 (`cursor/lane4-808-demo-schema-863a`, CONFLICTING, 1 pending).

### Parked, do not merge

#672 (SCIM) and #601 (in-app sign-in) stay parked behind PARKING_LOT unlocks. Both are draft and CONFLICTING. This check does not recommend merging them.

The written SAML 2.0 and SCIM unlock is PARKING_LOT section "READY-02 leftover: SAML 2.0 and SCIM (#634)": a buyer names the SAML identity provider or asks for SCIM deprovision, and the founder GO for auth is still in force. Do not store an IdP secret in the repo. #672 is the SCIM 2.0 draft (`DMS_SCIM` default off). #601 is the in-app sign-in draft (`DMS_APP_LOGIN` default off). Leave both parked.

## 3. Open issues

141 open. None closed by this check.

Label mix (occurrences, not a partition): 101 issues have no label. 40 have at least one label. Occurrences: enhancement 28, epic 7, bug 5, tier:full 1, founder-decision 1. Two issues carry two labels: #38 enhancement+epic, #389 tier:full+founder-decision.

### Titles that are P0

- #508 FIG-FIDELITY-01 (P0): PII masker corrupts a rendered figure under a green badge; add envelope check E14
- #526 VQ-PROVENANCE-01 (P0, reproduced, parked): a model-saved yes:* row replays as L0_CERTIFIED and can replace a steward's verified query
- #527 JOIN-HOLE-01 (P0): a CTE joined to itself passes the join allowlist, and a fanned-out total is served as L2_VALIDATED
- #531 TOTAL-GUARD-01 (P0): a one-table total is served as L2_VALIDATED after the query multiplied its own rows
- #590 ENVELOPE-GATE-01 (P0): assert_envelope_valid passes a green badge on abstention prose and figures in abstained text
- #874 BRONZE-SPACE-NAME-01: a second Space's file upload with the same name DROPs the first Space's bronze table (P0, F-TBD-111). Label bug. Open draft PR #877 (MERGEABLE, checks still pending).
- #876 IMPOSSIBLE-FILTER-ZERO-01: a string filter that matches nothing must not serve a confident 0 (F-TBD-110, P0)

### Titles that say parked

#526 is the only open title that says parked (it is also a P0).

#634 does not say parked in the title. It is parked in PARKING_LOT as SAML/SCIM: ENT-IDP-01, SAML 2.0 and OIDC single sign-on with SCIM group-to-role mapping. Unlock as in section 2. Do not merge #672 ahead of that unlock.

### BUILD_NOW

#755 SCHEMA-SCALE-01: one ask costs O(tables x grants) grant parses; 746 s at 301 tables. The issue body marks it BUILD_NOW (prd-agent lane C on 2026-12-02, provisional ledger row F-TBD-72), ahead of SILENT-CAPS-01 (#762). Another session owns the code. This check does not implement it and does not close it.

`origin/main` `f26d9b0a` is the TOTAL-GUARD-01 check 1 merge (#836). Issue #531 is still open. This check does not close it.

## 4. Merger shortlist

Draft, MERGEABLE, no conclusion=FAILURE, and not in a duplicate stack in section 2. This check does not merge them.

They still need the CLAUDE.md tier rule. `tier:full` stays draft until DMS Check R-0003 CLEAR on that exact head SHA. A head move voids CLEAR. Pending rows below are not green yet; wait until pending is 0 and nothing has failed.

### Checks finished (fail=0, pending=0)

- #713 CLEAN `claude/forecast-tool-01` `f012d30c`. FORECAST-TOOL-01.
- #805 CLEAN `docs/agent-handoff-contract-20261202` `fe7f7e35`. Handoff contract docs.
- #806 CLEAN `docs/fde-2week-playbook` `f473b871`. Two-week FDE playbook docs.
- #815 CLEAN `grok/flags-digit-one` `06d69a29`. Env flags accept only digit 1.
- #849 CLEAN `claude/insight-rubric-653` `b7b850e8`. Insight scorer for #653.
- #851 CLEAN `cursor/deploy-day1-checklist-0f9e` `2306aca7`. Deploy-day checklist docs.

### MERGEABLE, no failures, checks still pending

- #827 UNSTABLE pending=10 `cursor/ux-onboard-tour-01-984a` `b8234aef`. First-run tour.
- #830 UNSTABLE pending=4 `cursor/ux-live-progress-01-e92b` `31007e58`. Ask and Create progress.
- #859 UNSTABLE pending=11 `cursor/rebase-park-docs-1d1b` `99570ca9`. Park-docs and FDE playbook status refresh. Read beside #806 before landing both; they are not a named duplicate stack.
- #862 UNSTABLE pending=2 `cursor/lane4-815-digit-flags-863a` `3f4cd36a`. Follow-up of #815. Read #815 first.
- #863 UNSTABLE pending=2 `cursor/lane4-823-c7-mustfail-863a` `90987f3c`. C7 must-fail follow-up of #823 (that PR is not open).
- #865 UNSTABLE pending=4 `claude/deploy-anthropic-line` `35902b03`. Deploy doc, CCA proposer no longer reads ANTHROPIC_API_KEY.
- #877 UNSTABLE pending=11 `claude/bronze-space-name-01` `24530601`. Code for open P0 #874. Checks were still running.

Not on this shortlist: every PR in the six duplicate stacks, every CONFLICTING PR, #852, and the five PRs that are not draft (#690, #739, #838, #847, #878). Those five are MERGEABLE with no failing checks and with checks still pending. #672 and #601 stay parked.
