# handoff/STATE.md

Netie Lead and Claude Code share this file. Read RULES.md and LESSONS.md first, then this file, then CLAUDE_CONTINUE.md.
The block between the MACHINE markers is generated: `python scripts/handoff/update_state.py`. Run it before you write.
Everything else is hand-kept. Update it in the same PR as the work. No secret values anywhere in this file.

**Hand part last updated:** 2026-11-27 17:51 SGT by lead (founder decisions on t1846u, plus t1847u-t1850u facts)

## Goal

DMS is a fully AI-driven alternative to DB-GPT, Cortex Analyst and Genie. WRONG=0, and reconfirm-with-Yes instead of abstaining.
Ship DMS, Cortex and the existing apps end to end. The 52-question pack in `scripts/verify/` is the number of record.
Fix every known defect until the product is usable and correct for real users, then connect it to AirGPT for skills, agents and slides.
Palantir-style solutions and the three-agent app generator stay deferred until there are clients.
The Constructor drag-and-drop canvas already exists: reuse and improve it. Do not build a second graph.

## Mains (hand-kept pointers; the machine block below is the live truth)

| Repo | Merged today (SGT) | Squash |
|------|--------------------|--------|
| OpenVault | #193 fix(freeroute): skip a per-hop 402 and try the next hop | `729be72a` |
| OpenVault | #194 fix(freeroute): service tier and persist limiter limited_by (merged 17:39 SGT) | `1d7595fb` |
| Cortex | #490 FreeRoute: drop the urllib lock, send OpenVault role behind a flag | `30463b00` |
| DMS | #569 COMPILE-CHECK-01: do not serve compile SQL the AI checker rejects | `2f61927f` |

OpenVault main `1d7595fb` is #194 and is live on the box (verified: process SHA, see box stack). DMS main is `2f61927f`.

## Box stack (Netie Lead's box, as of 2026-11-27 17:51 SGT, verify live before relying)

| Part | Port | Notes |
|------|------|-------|
| Postgres 17 | 5432 | |
| OpenVault | 5000 | live at `1d7595fb` (worker 2022340, started 17:44 SGT). Starts sealed after a restart: unseal with `ovctl.py unseal`. Started via `/home/box/netie-run/bin/ov-api.sh` with the Claude role policy file (`route_policy.claude.json`, local, backed up in `/home/box/netie-run/backups/`) |
| Cortex | 8010, 8011 | live at `30463b00` with `CORTEX_CALL_DEADLINE=1` and `CORTEX_FREEROUTE_ROLE=1` |
| DMS | 8090 | at `497d1bf`. DMS main is `2f61927f` |
| nginx | 3080 | basic auth |

Studio hosting: the netie-studio VM runs cloudflared under systemd. The box reaches it through a reverse SSH link
(`/workspace/studio-host/revtunnel.sh`) to box nginx :3080. The revtunnel is UNSUPERVISED: if the box restarts, studio.netie.ai goes dark until someone restarts the script. A keepalive is in flight after a one-minute drop at 17:37 SGT. The VM firewall allows only port 22.

## OV routing facts

- Role policy starts every role on Anthropic: Sonnet for sql, tool, summarize; Opus for reason, grain, ontology. Fallback order: groq, openrouter, google, nvidia. Cortex sends `model = chosen.requested`; OpenVault ignores it on a role walk.
- The 429s came from the TokenBudgetLimiter, not a provider. The `box:dms-cortex` key was on the free tier (20 rpm, 40k tpm). It rejects in `app.py` before any hop, which is why `hop_attempts` shows no 429. The per-hop 402 fall-through (#193) does not cover this case. hp2-569 recorded 0 limiter 429s after the box moved to #194. Earlier parallel runs had 340 limiter 429s.
- OpenVault [#194](https://github.com/Netie-AI/OpenVault/pull/194) MERGED `1d7595fb` and is live on box :5000. A test call from the DMS key was answered by Claude.
- Retier of the `box:dms-cortex` key to the service tier is set for 18:21 SGT today unless the founder objects. It is a key and limit change: the founder 1-hour objection window applies, and Netie Lead never raises limits on its own.

## hp2-569 measured results (not PASS)

Source: `/workspace/dms-demo-20261127/par/summary-hp2-569.md`. The summary header says the run used DMS `04ade63` and a Cortex eval hot-patch, not Cortex main. All flags off, Claude serving. 0 limiter 429s. Run cost $2.89 in Claude. Not a live score of current main alone. Not PASS.

| Arm | n | correct | WRONG | AI | rule |
|-----|---|--------:|------:|---:|-----:|
| off-c52 | 52 | 41 | 1 | 14 | 19 |
| off-packH | 32 | 13 | 2 | 12 | 3 |

Known faults from that run:

- Compile lane serves wrong-grain SQL on `h_stock_value_by_location` and `h_below_reorder_all` (WRONG:ontology_compile, 2).
- AI `cq_sales_top3_volume` has no ORDER BY (WRONG:model, 1).
- Studio ask timed out at `DMS_INSIGHTS_TIMEOUT_S=8` (Cortex generate is about 14s). Timeout raise to 60 is in flight.
- Two rule answers were still wrong even though the AI had better SQL next to them. Direction: when rule SQL and AI SQL disagree, the AI wins after a shape check that the answer fits the question. The AI also gets a self-check for missing ORDER BY / LIMIT on a top-N ask.

## Done today (2026-11-27 SGT)

- OpenVault [#193](https://github.com/Netie-AI/OpenVault/pull/193) merged `729be72a`
- OpenVault [#194](https://github.com/Netie-AI/OpenVault/pull/194) merged `1d7595fb` (17:39 SGT) and is live on box :5000 (worker 2022340, 17:44 SGT)
- Cortex [#490](https://github.com/Netie-AI/Cortex/pull/490) merged `30463b00` and is live on :8010/:8011
- DMS [#569](https://github.com/Netie-AI/dms/pull/569) merged `2f61927f`
- DMS [#567](https://github.com/Netie-AI/dms/pull/567) ADJUST-SQL-VQ-01 and [#565](https://github.com/Netie-AI/dms/pull/565) UNICODE-IDENT-01 are the two merges before it on main
- Founder decisions recorded: Claude Code may write product code while Lead is down (RULES, CLAUDE_CONTINUE); `handoff/` is DR-0007; LESSONS.md seeded from today's failures

## In flight

Live list: the machine block. Hand notes only:

- DMS [#570](https://github.com/Netie-AI/dms/pull/570) DMS-AI-ABSTAIN-01, draft, published head still `8ad10a13` as of 17:51 SGT. Flag `DMS_ASK_LADDER`, default off. Touches `/ask`, so tier:full. A reviewer found a banned phrase regex for vague questions and a clash with #569. The writer was sent back to rebase onto #569 and replace the phrase rule with an AI clarify step (ask back with 1 to 3 interpretations). That new head is not up yet. Stub counts in the current body are not a live 52. Not PASS.
- DMS [#571](https://github.com/Netie-AI/dms/pull/571) this handoff, draft, `tier:fast`.
- Retier of `box:dms-cortex` to the service tier at 18:21 SGT unless the founder objects (Lead or founder only).
- `DMS_INSIGHTS_TIMEOUT_S` raise 8 to 60, and Cortex switched to the DMS service token file (no token in this file). Then re-test Studio with real questions. Lead committed a working Studio demo and a step-by-step guide tonight, by 21:00 SGT, honest about remaining wrongs.
- Studio revtunnel keepalive, after the 17:37 SGT drop.
- Rebuild plan and defect list landing in `/workspace/dms-rebuild-20261127` (tickets dir still empty at 17:51 SGT). Copy into `handoff/` later. Do not invent tickets from it until files exist.
- DMS has many long-lived draft PRs (see the machine block). Do not close, rebase or delete any of them without the founder.

## Next steps per lane

Claude Code takes the top NEXT item of a lane only when it is concrete, or after the founder names the item in an issue.

### NL-13 Cortex / A-B

- State: box Cortex :8010/:8011 are on `30463b00` with `CORTEX_CALL_DEADLINE=1` and `CORTEX_FREEROUTE_ROLE=1`.
- NEXT 1: after the Insights timeout raise and the service-token switch, smoke Studio asks against this Cortex and record live SHA, latency and outcome. A merge is not a smoke.
- NEXT 2: keep the Cortex prove pin `279cbd85` where it is. No pin move without the founder.

### NL-14 OpenVault

- State: #194 merged `1d7595fb` and is live on box :5000 (worker 2022340, started 17:44 SGT).
- NEXT 1: retier the `box:dms-cortex` key to the service tier at 18:21 SGT unless the founder objects. Key and limit change: 1-hour objection window. Lead or founder only. After the retier, confirm a test call and that limiter 429s stay at 0. Never print the key.
- NEXT 2: leave prove-host OpenVault redeploys for the founder GO.

### NL-17 handoff

- State: this PR, dms#571, branch `handoff/lead-claude-sync`. DR-0007, RULES, STATE, CLAUDE_CONTINUE, LOG, LESSONS.
- NEXT 1: after merge, start the 90 percent usage routine and the GitHub-watch routine (wording is in the #571 body; nothing is created until the founder or Lead adopts them).
- NEXT 2: copy the rebuild plan from `/workspace/dms-rebuild-20261127` into `handoff/` once it exists as markdown. Do not copy constructor source or secrets.

### NL-18 DMS rebuild

- Standing bar (t1847u, t1848u, t1849u, t1850u): usable, correct for real users first. Understand ordinary language, ask back when a question is vague, check data access on every question, AI-written SQL that is checked, every button works, one-click connectors, Constructor canvas reused for the ontology graph (not a second drag-and-drop). Compete with Databricks Genie and Snowflake Cortex Analyst on a trusted semantic model, clarifying questions, verified-query retrieval, and a public score. AirGPT skills, agents and slides come after the defect list passes. Slides get a design review before they ship. Lead will send a Studio demo and guide by 21:00 SGT tonight, honest about remaining wrongs.
- #570 is the abstain-ladder and AI-clarify PR (see In flight).
- NEXT 1: land the timeout raise and the Cortex service-token switch, then re-test Studio with real questions and write the 21:00 SGT demo guide (Lead on the box).
- NEXT 2: #570 rebase: remove the phrase regex, add the AI clarify step, rebase onto #569, label tier:full, wait for CI on the new exact head, one different-model reviewer, then a pre-merge Check (it touches `/ask`).
- NEXT 3: when rule SQL and AI SQL disagree, the AI wins after a shape check; add an AI self-check for missing ORDER BY / LIMIT on a top-N ask (`cq_sales_top3_volume`).
- NEXT 4: stop the compile lane serving wrong-grain SQL on `h_stock_value_by_location` and `h_below_reorder_all`.
- Every DMS PR in this lane reports AI-vs-rules counts on the 52. Not PASS until an armed live run says so.

## Blockers and standing limits

1. Claude Code and building: decided (t1846u). Claude may write product code and open PRs when Lead is down or out of quota, following RULES.md. Claude may merge only `tier:fast` or docs PRs on green CI with a different-model AGREE. Claude never merges `tier:full`, including its own.
2. File law: decided (t1846u). `handoff/` is DR-0007.
3. Prove-host redeploys need the founder GO. Prove pins (DMS `cbf7de87`, Cortex `279cbd85`) do not move without the founder.
4. The 18:21 SGT service-tier retier is inside the founder objection window. Do not raise the limit early and do not print the key.

## Machine block

<!-- MACHINE:BEGIN -->
Generated 2026-12-03 17:04 SGT by scripts/handoff/update_state.py. Do not hand-edit.

### Netie-AI/dms

main: `591f30a4` test(insights): pin the three DMS reads the Cortex insight run depends on (INSIGHT-ASKER-SURFACE-01)

open PRs: 60 (cap 60)

| PR | draft | head | tier | CI on head | title |
|---|---|---|---|---|---|
| #942 | y | `66eee352` | tier:full | 4 ok, 9 running | fix(big-schema): a wide table's prompt names the columns it left out (SILENT-CAP |
| #941 | y | `de1ea86b` | tier:full | 7 ok, 6 running | fix(executor): a plain-path abstain after a query serves no rows (PLAIN-ABSTAIN- |
| #938 | y | `250be756` | tier:fast | 12 ok, 6 running | test(executor): pin the hostile-model limits that hold on the plain path and the |
| #936 | y | `0f66a81b` | tier:full | 17 ok, 1 running | fix(ask): a Space ontology cut to fit Cortex names what it left out (SILENT-CAPS |
| #935 | y | `d730b1dc` | tier:full | 17 ok, 1 running | fix(executor): the AI floor DIRECT prompt withholds personal-data values (FLOOR- |
| #934 | y | `84345e40` | tier:full | 15 ok, 3 running | feat(ops): lint dms.env against DEPLOY.md step 5 before the first start (DMS-ENV |
| #933 | y | `bd1b4671` | tier:full | 14 ok, 4 running | docs(deploy): HARNESS_SEC budget trap blocks /v1/insights, not chat; connect fal |
| #932 | y | `64dd4a5f` | tier:fast | 18 ok, 1 running | docs(deploy): name the serving file so DMS starts on a host install (dms#904 par |
| #930 | y | `975b0689` | tier:full | 19 ok | fix(loop): an intent or plan call on a cut schema names what it never saw (SILEN |
| #929 | y | `de6d5a99` | tier:fast | 19 ok | fix(ontology): the AI proposal names the tables and columns its caps kept out (S |
| #928 | y | `334256f5` | tier:full | 19 ok | fix(executor): a bare grant covers the default schema only on the plain path (PL |
| #927 | y | `05209a91` | tier:full | 19 ok | fix(executor): a flag column's spellings of false ask back instead of counting o |
| #925 | y | `a8b5dcbf` | tier:full | 19 ok | fix(executor): plain-path masking follows source columns, not the model's alias  |
| #923 | y | `d1508f0c` | tier:full | 19 ok | fix(executor): plain path and AI floor grant check runs the structural grant che |
| #920 | y | `f7273ff9` | tier:full | 19 ok | fix(schema): a value index cut by its budget names the columns it never read (SI |
| #915 | y | `0562ac7f` | - | 17 ok, 2 FAIL | feat(ontology): 124c TAG-PREVIEW - the steward sees every value before tagging |
| #914 | y | `a785ff74` | tier:fast | 19 ok | docs(parking): park PII-MASK-02 #318 until a connected Space serves an answer |
| #912 | n | `5da9a830` | - | 19 ok | fix(executor): spellings that split a GROUP BY or COUNT(DISTINCT) are not served |
| #890 | y | `0c7eb99c` | - | 19 ok | feat(executor): the floor measures a join's keys on a Space with no declared lin |
| #889 | n | `424aae62` | - | 19 ok | Add the AI work-replication proposal and research notes |
| #888 | y | `7b4815ee` | - | 19 ok | feat(ui): Studio live explain steps and How I got here (EXPL-09) |
| #887 | y | `afa77a5e` | - | 19 ok | feat(core): replay provider so the agent can play the model |
| #886 | y | `81116748` | - | 1 ok | EXPL-01/05/02: explain block on every answer and abstain (`DMS_EXPLAIN`) |
| #885 | y | `5ce18078` | - | 19 ok | feat(executor): AI floor runs rule 16; an unlinked join is served amber, never g |
| #883 | n | `41b07bb8` | - | 19 ok | Add the FDE AI wave workbook and generic scaffolding |
| #882 | n | `7a842a9a` | - | 19 ok | docs: strike P-DMS-27 and record parking-lot locks |
| #881 | y | `1423c7d0` | - | 19 ok | fix(executor): refuse unmarked operator DuckDB in ensure_demo_warehouse (SCALE-1 |
| #880 | n | `d3377ca5` | - | 19 ok | docs: branch and issue maintenance snapshot 2026-12-02 |
| #873 | n | `b5aef1f4` | - | 19 ok | feat(executor): AI floor refuses SQL that leaves a stated qualifier open (F-TBD- |
| #872 | y | `86ac8ff1` | tier:full | 17 ok, 1 FAIL | feat(studio): steward approval screen (ONBOARD-WIZARD-01 slice) |
| #871 | y | `9da02cdd` | tier:full | 18 ok, 1 FAIL | fix(ui): Create opens a panel; Spaces drops Mock wording (STUDIO-UI-03) |
| #870 | y | `39794ce3` | tier:full | 19 ok | fix(ui): Studio tree, radios, and pager meet 32px (STUDIO-UI-02) |
| #869 | y | `8877bf58` | tier:full | 19 ok | fix(ui): collapsed rail uses icons and names, not letters (STUDIO-UI-01) |
| #868 | y | `eed01a6f` | tier:full | 18 ok, 1 FAIL | fix(ui): skip 404 feature probes until GET /v1/features says on (STUDIO-UI-04) |
| #867 | y | `11b4d608` | - | 19 ok | feat(ui): figure-to-rows, refusal evidence, and a compact path (LANE 11) |
| #864 | y | `43bc48d0` | tier:full | 18 ok | fix(executor): demo seed marker in reserved schema dms_internal (follow-up #808) |
| #863 | y | `90987f3c` | tier:full | 18 ok | test(ask): C7 mapping must-fail without AskResponse or E9-03 (follow-up #823) |
| #862 | y | `db9a2a2b` | tier:full | 23 ok | fix(flags): leftover strip readers use env_flag_on (follow-up #815) |
| #860 | y | `1b2e66f3` | tier:full | 19 ok | feat(eval): add official DeepSeek Harness as bake-off dsh arm (rebase of #839) |
| #859 | y | `99570ca9` | tier:fast | 19 ok | docs: park stale PRs and refresh the two-week FDE playbook statuses |
| #858 | y | `aaba0b7a` | tier:full | 19 ok | feat(ui): proof panel behind DMS_PROOF_PANEL |
| #857 | y | `72373e7d` | tier:full | 19 ok | Harness bake-off: Wilson ranges, --max-wrong abort, per-question RCA (rebase of  |
| #856 | y | `7341397d` | tier:full | 19 ok | UX-CREATE-PREMIUM-01: Cursor v1 Create, live progress, premium Studio preview (r |
| #855 | y | `074b0b02` | tier:full | 17 ok, 2 FAIL | feat(ask): DMS_PLAIN_PATH, off unless the value is 1 (rebase of #825) |
| #854 | y | `1ffab83a` | tier:full | 19 ok | Held-out vault: OpenVault arms scored on gold the runtime cannot import (rebase  |
| #853 | y | `ce1de667` | tier:full | 19 ok | feat(verify): judge loop answers ask-backs and grades rows (rebase of #816) |
| #849 | y | `b7b850e8` | - | 15 ok | feat(verify): insight scorer for #653 - planted-problem recall, false alarms, WR |
| #845 | y | `df2a313b` | - | 19 ok | fix(executor): check join safety per CTE and set-operation scope |
| #839 | y | `46d47880` | - | 16 ok, 11 FAIL | feat(eval): add official DeepSeek Harness as bake-off dsh arm |
| #834 | y | `860f8ca7` | - | 15 ok | Harness bake-off: Wilson ranges, --max-wrong abort, per-question RCA |
| #833 | y | `9ca2c934` | - | no checks | UX-CREATE-PREMIUM-01: Cursor v1 Create, live progress, premium Studio preview |
| #827 | y | `e63a41b3` | - | 19 ok | feat(ui): first-run tour for Chat, Library, Trust, and Create |
| #826 | y | `821c7043` | - | 26 ok | Publish dms-api and dms-ui images and pin Postgres 18 |
| #821 | y | `d80e4f81` | - | no checks | Held-out vault: OpenVault arms scored on gold the runtime cannot import |
| #819 | y | `5a04ed77` | - | 15 ok | AUD-02/AUD-03: eval leak gate and result provenance |
| #816 | y | `e80f491e` | - | 15 ok | feat(verify): judge loop answers ask-backs and grades rows |
| #815 | y | `06d69a29` | - | 19 ok | fix(flags): DMS env flags accept only digit 1 |
| #813 | y | `cd2eb199` | - | no checks | NL61: customer ontology confirm and Singapore compliance region |
| #812 | y | `cd089e8f` | - | no checks | fix(join): a granted CTE is a read, and extra columns are projected |
| #808 | y | `4c598b35` | - | no checks | SCALE-11: guard ensure_demo_warehouse against unmarked operator DuckDB files |

### Netie-AI/Cortex

main: `c37fef87` crew(unit): pin CREW_DATA_DIR past EnvironmentFile, StateDirectory for data, resource-limit test (S.

open PRs: 14 (cap 60)

| PR | draft | head | tier | CI on head | title |
|---|---|---|---|---|---|
| #553 | y | `9ff737b9` | - | 7 ok, 1 FAIL | crew: CREW_SERVICE_MODE keeps keys and routing in OpenVault only (ticket 1.3a, K |
| #543 | y | `c1a61299` | - | 8 ok | Add veto hooks and an optional context-pressure cap |
| #542 | y | `22705666` | - | 8 ok | Add the G3.0 system prompt compiler, unwired from the answer path |
| #541 | y | `fa0058e4` | - | 8 ok | Cap the step journal when CORTEX_STEP_JOURNAL_MAX is set |
| #540 | y | `49dedf39` | - | 8 ok | C4.follow: move lakehouse DuckDB opens under CortexOS/execution |
| #537 | y | `6a57bdcf` | - | no checks | CREW-UI-CLEANROOM: rewrite draft, search tray, and settings overlay |
| #536 | y | `41715a71` | - | no checks | CREW-UI-04: plain next-step text when Crew controls fail |
| #535 | y | `c6ebd751` | - | no checks | CREW-UI-03: plain labels for Crew controls |
| #534 | y | `652ebf2f` | - | no checks | CREW-UI-02: 32px desktop / 44px touch controls, 12px type floor |
| #533 | y | `7a8f0a1b` | - | no checks | contract 1.13.0: figure_drill and refusal_evidence (PROOF-CONTRACT-DRILL) |
| #531 | y | `afb834a4` | - | no checks | CREW-UI-01: phone drawers so chat stays at least 330px |
| #529 | y | `34f50096` | - | no checks | CREW-UI-05: Playwright catalog clicks every Crew control |
| #528 | y | `ed007ab7` | - | 8 ok | INSIGHT-AGENTS-01: slice-1 engine - code-decided spawn, cited claims, different- |
| #497 | y | `b5d1a176` | - | 6 ok | fix(insights): a reasoning preamble no longer hides the model's SQL (INSIGHTS-NO |

### Netie-AI/OpenVault

main: `070a102e` fix(proxy): a caller's top-level schema label never goes upstream (#224)

open PRs: 13 (cap 60)

| PR | draft | head | tier | CI on head | title |
|---|---|---|---|---|---|
| #228 | n | `5b89ec18` | - | 14 ok | Enumerate Win32 disks with cfgmgr32 before PowerShell |
| #227 | y | `7fe32377` | - | 14 ok | Cache exact temperature-0 chat replies per issued key |
| #226 | y | `1af99d2f` | - | 14 ok | Add a vps_ssh rollback onto the previous kept colour |
| #225 | y | `5b5c7223` | - | 14 ok | Cite published provider context windows |
| #223 | n | `e1cb5ef1` | - | 14 ok | Kill probe and inventory child processes on timeout |
| #222 | n | `faf4a6ed` | - | 14 ok | Read GPU utilization from nvidia-smi in the capability probe |
| #221 | n | `f4b76d4a` | - | 14 ok | Add a read-only PCIe link health probe |
| #220 | n | `ab433117` | - | 14 ok | Add collect --yes to skip the Windows elevate prompt |
| #217 | y | `74523882` | - | no checks | feat(vault): Cursor API as an opt-in OpenVault provider (NL-67b) |
| #214 | y | `2b228e8b` | - | 13 ok | Add the OpenVault deploy image |
| #213 | y | `2bf99ea9` | - | 12 ok | fix(auth): /api/accounts and /api/cloud need the admin token (OV-209) |
| #171 | y | `c5619981` | - | 3 ok, 1 FAIL | DRAFT (founder decision): superapp planner |
| #99 | y | `cf2383ed` | tier:full | no checks | Fork OmniRoute and Openship into OpenVault as FreeRoute and FreeBuild (DR-0018) |

<!-- MACHINE:END -->
