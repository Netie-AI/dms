# handoff/STATE.md

Netie Lead and Claude Code share this file. Read RULES.md and LESSONS.md first, then this file, then CLAUDE_CONTINUE.md.
The block between the MACHINE markers is generated: `python scripts/handoff/update_state.py`. Run it before you write.
Everything else is hand-kept. Update it in the same PR as the work. No secret values anywhere in this file.

**Hand part last updated:** 2026-12-27 SGT by cursor (session-recall rule + live GitHub refresh; no box verify)

**Hand part previously:** 2026-12-13 UTC by cursor (HTTP API e2e proof runner). Before that: 2026-11-27 17:51 SGT by lead.

## Goal

DMS is a fully AI-driven alternative to DB-GPT, Cortex Analyst and Genie. WRONG=0, and reconfirm-with-Yes instead of abstaining.
Ship DMS, Cortex and the existing apps end to end. The 52-question pack in `scripts/verify/` is the number of record.
Fix every known defect until the product is usable and correct for real users, then connect it to AirGPT for skills, agents and slides.
Palantir-style solutions and the three-agent app generator stay deferred until there are clients.
The Constructor drag-and-drop canvas already exists: reuse and improve it. Do not build a second graph.

## Mains (hand-kept pointers; the machine block below is the live truth)

| Repo | Merged (GitHub, 2026-12-27 unless dated) | Squash |
|------|--------------------|--------|
| DMS | #1136 feat(ui): animated Studio pipeline intro and spotlight tour | `a4dbdfb7` |
| DMS | #1133 docs(rules): log a bug first, fix the cause once | `fdd6f9b6` |
| DMS | #1130 feat(api): ship pyodbc + msodbcsql18 for external SQL Server | `e737c0cc` |
| Cortex | #624 docs(rules): log a bug first, fix the cause once | `ffd956f5` |
| OpenVault | #253 Rule: log a bug, then fix the cause | `13262fa4` |
| OpenVault | #252 Allow verified service tokens to CRUD own tenant keys | `74fc0f9b` |

DMS main is `a4dbdfb7` (GitHub, 2026-12-27). Cortex main is `ffd956f5`. OpenVault main is `13262fa4`. Box stack below is 2026-11-27 and was not re-verified this refresh.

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

## Done today (2026-12-27 SGT, GitHub)

- DMS [#1136](https://github.com/Netie-AI/dms/pull/1136) merged `a4dbdfb7` (Studio pipeline intro)
- DMS [#1133](https://github.com/Netie-AI/dms/pull/1133) merged `fdd6f9b6` (DR-0005: log a bug first, fix the cause once)
- DMS [#1130](https://github.com/Netie-AI/dms/pull/1130) merged `e737c0cc` (SQL Server driver in the API image)
- Cortex [#624](https://github.com/Netie-AI/Cortex/pull/624) merged `ffd956f5` (same DR-0005 rule)
- OpenVault [#253](https://github.com/Netie-AI/OpenVault/pull/253) merged `13262fa4` (same DR-0005 rule)
- OpenVault [#252](https://github.com/Netie-AI/OpenVault/pull/252) merged `74fc0f9b`
- Session recall rule added to `handoff/RULES.md`, with one-line pointers in `AGENTS.md` and `CLAUDE.md`. Checkpoint comments live on [dms#679](https://github.com/Netie-AI/dms/issues/679)

## In flight

Live list: the machine block. Hand notes only (GitHub, 2026-12-27):

- DMS [#1137](https://github.com/Netie-AI/dms/pull/1137) RULES-IN-ANSWERS-01, draft, head `1656ed26`. Pytest shards still running; other checks already green. The 5 production-blocker PRs wait until this finishes.
- DMS [#1140](https://github.com/Netie-AI/dms/pull/1140) BUGS.md lines, draft, head `853eaad7`. Pytest shards green; `lint-type-test` still running. Not approved to merge.
- DMS [#1139](https://github.com/Netie-AI/dms/pull/1139) SIGNED-CALLS-01, draft, head `a69f2216`.
- DMS [#1135](https://github.com/Netie-AI/dms/pull/1135) OIDC PKCE and opt-in guest demo, draft, head `41cc86af`.
- DMS [#1131](https://github.com/Netie-AI/dms/pull/1131) JOIN-ALIAS-LIST-01, draft, head `ad5dbb47`.
- DMS [#739](https://github.com/Netie-AI/dms/pull/739) earlier handoff state refresh, open, not draft, head `c128b934`.
- `nas-claude/film-*` PRs are open. This lane does not touch them.
- Open PR counts (GitHub list, cap 100): DMS 83, Cortex 50, OpenVault 18. Do not close, rebase or delete any of them without the founder.

## Next steps per lane

Claude Code takes the top NEXT item of a lane only when it is concrete, or after the founder names the item in an issue.

### NL-13 Cortex / A-B

- State: Cortex main is `ffd956f5` on GitHub. The 2026-11-27 box pin was not re-verified this refresh.
- NEXT 1: wait. No Cortex merge or prove-pin move from this PR.
- NEXT 2: keep prove pins where they are. No pin move without the founder.

### NL-14 OpenVault

- State: OpenVault main is `13262fa4` on GitHub. The 2026-11-27 box pin was not re-verified this refresh.
- NEXT 1: wait. No key, limit, or prove-host change from this PR.
- NEXT 2: leave prove-host OpenVault redeploys for the founder GO.

### NL-17 handoff

- State: this PR, branch `cursor/session-recall-rules-43f4`. Session recall in RULES.md. STATE machine block regenerated; hand part rewritten from `gh pr list` / `gh pr view` / `gh pr checks` and main `a4dbdfb7`.
- NEXT 1: draft PR against main. Do not merge.
- NEXT 2: after this lands, later sessions read the newest `## Checkpoint` comment on dms#679 first (none posted yet; this refresh is the STATE file).

### NL-18 DMS rebuild

- Standing bar: usable, correct for real users first. The model writes the SQL and the answer (DR-0012).
- NEXT 1: wait for [#1137](https://github.com/Netie-AI/dms/pull/1137) to finish. The 5 production-blocker PRs wait until it does.
- NEXT 2: do not merge [#1140](https://github.com/Netie-AI/dms/pull/1140).
- NEXT 3: do not edit `packages/executor/dms_executor/generative_ask.py`, `lake_registry.py` or `verify_memo.py`.
- NEXT 4: keep clear of `nas-claude/film-*` PRs.
- Every DMS PR in this lane reports AI-vs-rules counts on the 52, or writes "not run". Not PASS until an armed live run says so.

## Blockers and standing limits

1. Merge tiers: decided (DR-0013, 2026-12-25). No merge waits for a second reviewer or a second model. Green CI on the exact head. `tier:full` merges one at a time.
2. File law: decided (t1846u). `handoff/` is DR-0007. Bugs outside the task: one line in `BUGS.md` (DR-0005 / dms#1133).
3. Prove-host redeploys need the founder GO. Prove pins do not move without the founder.
4. The 5 production-blocker PRs wait until the DMS rule-file build ([#1137](https://github.com/Netie-AI/dms/pull/1137)) finishes.
5. [#1140](https://github.com/Netie-AI/dms/pull/1140) is not approved to merge.
6. Do not touch `packages/executor/dms_executor/generative_ask.py`, `lake_registry.py` or `verify_memo.py`.
7. Keep clear of `nas-claude/film-*` PRs.

## Machine block

<!-- MACHINE:BEGIN -->
Generated 2026-12-27 16:14 SGT by scripts/handoff/update_state.py. Do not hand-edit.

### Netie-AI/dms

main: `a4dbdfb7` feat(ui): animated Studio pipeline intro and spotlight tour (#1136)

open PRs: 60 (cap 60)

| PR | draft | head | tier | CI on head | title |
|---|---|---|---|---|---|
| #1140 | y | `853eaad7` | - | 22 ok, 1 running | docs(bugs): log a slow-runner test and busy replies under three askers |
| #1139 | y | `a69f2216` | - | 22 ok, 1 running | fix(ov): a question that needs a query is answered on Gemini 3 too (SIGNED-CALLS |
| #1138 | y | `5fb3b093` | - | 21 ok, 2 FAIL | SPACE-CLEAN-01: see what is wrong in new data, apply with one press, undo with o |
| #1137 | y | `1656ed26` | - | 17 ok, 5 running | RULES-IN-ANSWERS-01: an answer uses an approved company rule and cites it |
| #1135 | y | `41cc86af` | - | 21 ok, 2 FAIL | feat(auth): OIDC PKCE, provider discovery, and opt-in guest demo |
| #1134 | y | `7ce5a305` | - | 17 ok, 5 running | FORECAST-CHAT-01: a forecast inside the answer, with its SQL, script, run and ch |
| #1132 | y | `bda3f624` | - | 22 ok | WAIT-VIEW-01: real steps while waiting, and a small Netie to play with |
| #1131 | y | `ad5dbb47` | - | 24 ok | fix(executor): a renamed column list may not hide a wrong join (JOIN-ALIAS-LIST- |
| #1123 | y | `4326bf4a` | - | 6 ok | feat(compose): pass DMS_SUITE_FILE through the appliance |
| #1122 | y | `92ed10d5` | - | 20 ok, 1 FAIL, 1 running | The Netie app switcher in DMS Studio |
| #1121 | y | `eeafb51a` | - | 26 ok | feat(fde): confirmed onboarding sends, checked starter questions and an honest m |
| #1117 | y | `a5705ed3` | tier:full | 23 ok | PERIOD-01: answers name their dates; CI in five shards; live_switch.sh |
| #1116 | y | `928278ec` | - | 26 ok | TEAM-2: Space owners manage access, own-ask progress, definition edit race |
| #1115 | y | `2d80f4d4` | - | 22 ok | test(provider): NETIE_PROVIDER stand-ins, replay fixtures and a visible test-pro |
| #1113 | y | `c62bc458` | - | 6 ok | fix(join-grain): a CAST, an UNNEST or a second grouping set proves no key (GRAIN |
| #1112 | y | `d7b1eacb` | - | 27 ok | ONTO-DRIFT-01: name the approved item whose table or column is gone (flag off) |
| #1110 | y | `7a7633d9` | - | 22 ok | test: mock users of an invented company over scattered data |
| #1105 | y | `bff05353` | - | 6 ok | HANDOVER-CHECK-01: compare an old database with its replacement, read-only (FDE  |
| #1094 | y | `540ec8d4` | - | 6 ok | feat(plain): DMS against raw: both figures instead of asking about void rows; se |
| #1085 | y | `b444947c` | - | 6 ok | feat(pii): DMS_PII_BY_OUTPUT (off by default) [owner decision] |
| #1081 | y | `9274a00b` | - | 6 ok | feat(ask): DMS_SECOND_DRAFT (off) [no gain, keep off] |
| #1079 | y | `723bc78f` | - | 6 ok | [no gain, do not merge] FAN-HELP-01: a rewrite hint for fan, chasm and parent-re |
| #1078 | y | `b74c4930` | - | 22 ok | BIRD-GATES: model-judged answer check and data-proven joins, both off by default |
| #1056 | y | `b5dfa629` | - | 4 ok | Check PR 1054: try to break the business and context views |
| #1053 | y | `a89355fa` | - | 17 ok, 2 FAIL | fix(harness): default-off SQL guard v2, PDF/image OCR, and direct-hop ontology p |
| #1046 | y | `49021077` | - | 21 ok, 2 FAIL | feat: generic governed action connectors behind DMS_ACTION_CONNECTORS |
| #1045 | y | `39da9ef1` | - | 1 ok | feat(studio): forecast action cards + one-click deck (DMS_STUDIO_WORKFLOWS, defa |
| #1033 | y | `00ff9275` | - | 4 ok | SELL-DEMO-02: fix the pharma distributor demo misses (stacked on #1023) |
| #1025 | y | `1bde852d` | - | 19 ok | docs(handoff): NL-105 overnight NAS Claude Code lanes |
| #1024 | y | `6a6b251c` | - | 19 ok | feat(llm): keyed direct hop so a Claude Sonnet API fallback follows the CLI shim |
| #1023 | y | `71552298` | - | 19 ok | feat(demo): pharmacy chain and pharma distributor sell demos, one-command seed ( |
| #1000 | y | `6cd3ffb4` | - | 19 ok | feat(graph): compose verified facts without the model (DMS-GRAPH-01) |
| #998 | n | `5b90d855` | - | 19 ok | feat(studio): Netie chart spec and ECharts renderer (VIZ-01) |
| #997 | y | `ea9c55b4` | - | 23 ok | feat(executor): per-Space answer log and similarity cache (flags off) |
| #995 | n | `7f19a5e1` | - | 19 ok | feat(memory): persist Yes-confirmed SQL on _verified_queries (DMS-MEM-01) |
| #994 | y | `18d05a97` | - | 19 ok | fix(join-check): verify the Space ontology on a serving cursor, not the ingest w |
| #993 | n | `e77030eb` | - | 19 ok | Tool-using agent loop on the direct AI path |
| #992 | n | `3aebd155` | - | 19 ok | EX suite: one-command BIRD 98 and Spider 2.0-Lite SQLite 135 |
| #988 | y | `827e910b` | tier:full | 19 ok | fix(plain): a figure in words that is in no row is not served (PLAIN-FIGURE-WORD |
| #987 | y | `a3b89797` | tier:full | 19 ok | fix(plain): the plain path runs the checks every other model-SQL door runs (refs |
| #952 | y | `d63a9565` | tier:full | 19 ok | fix(executor): an aggregate over a TRY_CAST that parsed no selected row is not s |
| #941 | y | `de1ea86b` | tier:full | 19 ok | fix(executor): a plain-path abstain after a query serves no rows (PLAIN-ABSTAIN- |
| #889 | n | `424aae62` | - | 19 ok | Add the AI work-replication proposal and research notes |
| #888 | y | `7b4815ee` | - | 19 ok | feat(ui): Studio live explain steps and How I got here (EXPL-09) |
| #887 | y | `afa77a5e` | - | 19 ok | feat(core): replay provider so the agent can play the model |
| #885 | y | `c4a9bbdf` | - | 19 ok | feat(executor): AI floor runs rule 16; an unlinked join is served amber, never g |
| #883 | n | `41b07bb8` | - | 19 ok | Add the FDE AI wave workbook and generic scaffolding |
| #882 | n | `7a842a9a` | - | 19 ok | docs: strike P-DMS-27 and record parking-lot locks |
| #881 | y | `1423c7d0` | - | 19 ok | fix(executor): refuse unmarked operator DuckDB in ensure_demo_warehouse (SCALE-1 |
| #880 | n | `d3377ca5` | - | 19 ok | docs: branch and issue maintenance snapshot 2026-12-02 |
| #873 | n | `a7c6ccc5` | - | 19 ok | feat(executor): AI floor refuses SQL that leaves a stated qualifier open (F-TBD- |
| #872 | y | `86ac8ff1` | tier:full | 17 ok, 1 FAIL | feat(studio): steward approval screen (ONBOARD-WIZARD-01 slice) |
| #871 | y | `9da02cdd` | tier:full | 18 ok, 1 FAIL | fix(ui): Create opens a panel; Spaces drops Mock wording (STUDIO-UI-03) |
| #870 | y | `39794ce3` | tier:full | 19 ok | fix(ui): Studio tree, radios, and pager meet 32px (STUDIO-UI-02) |
| #869 | y | `8877bf58` | tier:full | 19 ok | fix(ui): collapsed rail uses icons and names, not letters (STUDIO-UI-01) |
| #868 | y | `eed01a6f` | tier:full | 18 ok, 1 FAIL | fix(ui): skip 404 feature probes until GET /v1/features says on (STUDIO-UI-04) |
| #867 | y | `11b4d608` | - | 19 ok | feat(ui): figure-to-rows, refusal evidence, and a compact path (LANE 11) |
| #862 | y | `db9a2a2b` | tier:full | 23 ok | fix(flags): leftover strip readers use env_flag_on (follow-up #815) |
| #860 | y | `1b2e66f3` | tier:full | 19 ok | feat(eval): add official DeepSeek Harness as bake-off dsh arm (rebase of #839) |
| #859 | y | `99570ca9` | tier:fast | 19 ok | docs: park stale PRs and refresh the two-week FDE playbook statuses |

### Netie-AI/Cortex

main: `ffd956f5` docs(rules): log a bug first, fix the cause once (Netie DR-0005) (#624)

open PRs: 50 (cap 60)

| PR | draft | head | tier | CI on head | title |
|---|---|---|---|---|---|
| #627 | y | `715e57a6` | - | 0 ok, 20 running | docs(rules): session recall checkpoint on dms#679 |
| #626 | y | `e57544ee` | - | 22 ok, 1 running | Crew: OIDC SSO and an opt-in isolated guest demo |
| #625 | y | `69fcc93c` | - | 15 ok, 2 FAIL, 3 running | Crew: live first-time intro and a walk around the real controls |
| #623 | y | `9182c707` | - | 18 ok, 5 FAIL | CREW-CHANNELS-01: WhatsApp in, one inbox with mail and chat, an owner for each i |
| #622 | y | `c37bee52` | - | 4 ok, 16 running | Crew: a chat with a tool goes on when Gemini answers, what is typed is not lost, |
| #618 | y | `1d1c5f67` | - | no checks | Crew: the two bill checks say which is for what, another layout, a Viewer test |
| #614 | n | `df711e0d` | - | no checks | Crew on a phone and a tablet: walk with a finger, readable lanes, no cut buttons |
| #613 | y | `394fbf18` | - | no checks | Secure box lane B: computer fill bound to the live https host |
| #612 | y | `040d0b52` | - | no checks | Secure box lane E: attacker tests |
| #611 | y | `5a7375c2` | - | no checks | Secure box lane D: Crew card |
| #610 | y | `ed675dbf` | - | no checks | Secure box lane C: Crew backend |
| #609 | y | `fb6bfda5` | - | no checks | Crew: new look and shorter words, phone and laptop |
| #608 | y | `f8e6bf35` | - | 13 ok | security: bump filelock and transformers (with the litellm pin that capped them) |
| #605 | y | `afcff6c0` | - | 13 ok | test(crew): fix red crew-tests (2): a mail worker left by an earlier test sent t |
| #602 | y | `2b331e3f` | - | 13 ok | Plant: read every value once on a first visit, before installing |
| #601 | y | `b300785e` | - | 13 ok | Netie as one app: Personal and Business, files, meetings, billing check, access, |
| #600 | y | `1bf66831` | - | 13 ok, 1 FAIL | One Netie app: Ask, Files, bill matching and one install |
| #598 | y | `dff21057` | - | 12 ok, 1 FAIL | Crew: Meetings, and Today and steps in Tasks |
| #597 | y | `7918732e` | - | 11 ok, 2 FAIL | Crew: Billing check page |
| #596 | y | `5b61ab56` | - | 13 ok | Crew Files: send from a phone, look in place, make readable, use it |
| #594 | y | `54a8903a` | - | 13 ok | Crew: sign-in on beyond this machine, private data folder |
| #593 | y | `cc86cf03` | - | 13 ok | Refuse a statement that reaches a macro stored in the lake (STORED-MACRO-01) |
| #592 | y | `2738eb4a` | - | 13 ok | Stale-lake check scans the table the statement reads; pin the join grant (#410,  |
| #591 | y | `3a94dcba` | - | 13 ok | past_day keeps its jobs inside today, however early it is (#587) |
| #590 | y | `baff3525` | - | 13 ok | A word in another script is part of the exact question (#412) |
| #589 | y | `297f648e` | - | 13 ok | Crew: an honest eval, prompts v2, blank turn and cut result made visible |
| #575 | y | `b614106f` | - | 7 ok, 2 FAIL | Crew: sign-in, roles and a company key (needs a founder decision on rule 5) |
| #572 | y | `6a390dff` | - | no checks | Checker: attack PR 571, Crew uses Pointer |
| #569 | y | `358d61ea` | - | 13 ok | test(crew): a name in another space reads exactly like a name that belongs to no |
| #565 | n | `b85f677e` | - | 8 ok | App store reverse proxy at /apps/{id}/ |
| #561 | n | `c2e3bce8` | - | 13 ok | chore(deps-dev): bump @babel/runtime from 8.1.3 to 8.1.5 in /demo/dms-ui |
| #560 | n | `3ef8e360` | - | 13 ok | chore(deps-dev): bump @playwright/test from 1.65.1 to 1.65.2 in /demo/dms-ui |
| #559 | n | `d5c77f3a` | - | 12 ok, 1 FAIL | chore(deps-dev): bump @babel/core from 8.1.4 to 8.1.5 in /demo/dms-ui |
| #558 | n | `d0792b31` | - | 13 ok | chore(deps): bump next from 16.4.6 to 16.5.1 in /demo/dms-ui |
| #555 | n | `b8007992` | - | 8 ok | chore(deps): bump recharts from 2.15.4 to 3.11.3 in /demo/dms-ui |
| #554 | y | `05814838` | - | 8 ok | fix(image): core image carries the postgres extra (NAS start crash) |
| #553 | y | `9ff737b9` | - | 7 ok, 1 FAIL | crew: CREW_SERVICE_MODE keeps keys and routing in OpenVault only (ticket 1.3a, K |
| #543 | y | `871783b0` | - | 13 ok | Add veto hooks and an optional context-pressure cap |
| #542 | y | `895c5e8c` | - | 13 ok | Add the G3.0 system prompt compiler, unwired from the answer path |
| #541 | y | `de5d4126` | - | 13 ok | Cap the step journal when CORTEX_STEP_JOURNAL_MAX is set |
| #540 | y | `573e15ed` | - | 11 ok, 2 FAIL | C4.follow: move lakehouse DuckDB opens under CortexOS/execution |
| #537 | y | `6a57bdcf` | - | no checks | CREW-UI-CLEANROOM: rewrite draft, search tray, and settings overlay |
| #536 | y | `41715a71` | - | no checks | CREW-UI-04: plain next-step text when Crew controls fail |
| #535 | y | `c6ebd751` | - | no checks | CREW-UI-03: plain labels for Crew controls |
| #534 | y | `652ebf2f` | - | no checks | CREW-UI-02: 32px desktop / 44px touch controls, 12px type floor |
| #533 | y | `7a8f0a1b` | - | no checks | contract 1.13.0: figure_drill and refusal_evidence (PROOF-CONTRACT-DRILL) |
| #531 | y | `afb834a4` | - | no checks | CREW-UI-01: phone drawers so chat stays at least 330px |
| #529 | y | `34f50096` | - | no checks | CREW-UI-05: Playwright catalog clicks every Crew control |
| #528 | y | `f33484ab` | - | 13 ok | INSIGHT-AGENTS-01: slice-1 engine - code-decided spawn, cited claims, different- |
| #497 | y | `b5d1a176` | - | 6 ok | fix(insights): a reasoning preamble no longer hides the model's SQL (INSIGHTS-NO |

### Netie-AI/OpenVault

main: `13262fa4` Rule: log a bug, then fix the cause (Netie DR-0005) (#253)

open PRs: 18 (cap 60)

| PR | draft | head | tier | CI on head | title |
|---|---|---|---|---|---|
| #251 | y | `d6efb9c8` | - | 14 ok | Secure box lane A: bind a vault ticket to one site |
| #250 | y | `9a931f20` | - | 14 ok | feat(provider): NETIE_PROVIDER picks who answers the Anthropic hop |
| #248 | y | `83d70a80` | tier:full | 14 ok | feat(freeroute): DeepSeek's current models, and tool loops that work on them |
| #247 | y | `ce02d1ca` | - | 14 ok | feat(vault): the easy vault, one list, who may use it, and one use at a time |
| #234 | y | `362497fe` | - | 14 ok | Claude hop translates OpenAI tools and streams (Refs #230) |
| #233 | n | `9d10d209` | - | 14 ok | perf(gateway): pooled upstream client, WAL sqlite, cached policy |
| #232 | y | `94a02e4d` | tier:full | 14 ok | fix(proxy): honour walk deadline, skip slow hops, sticky auth_fail |
| #231 | y | `0209afe3` | - | 14 ok | feat(ops): readyz, drain, rotating logs, metrics, request ids |
| #229 | y | `c1069436` | - | 14 ok | docs: one vault per device (founder ruling 2026-12-04) |
| #228 | n | `5b89ec18` | - | 14 ok | Enumerate Win32 disks with cfgmgr32 before PowerShell |
| #227 | y | `7fe32377` | - | 14 ok | Cache exact temperature-0 chat replies per issued key |
| #226 | y | `66c3c7bc` | - | 14 ok | Add a vps_ssh rollback onto the previous kept colour |
| #225 | y | `3cf081bc` | - | 14 ok | Cite published provider context windows |
| #217 | y | `74523882` | - | no checks | feat(vault): Cursor API as an opt-in OpenVault provider (NL-67b) |
| #214 | y | `2b228e8b` | - | 13 ok | Add the OpenVault deploy image |
| #213 | y | `2bf99ea9` | - | 12 ok | fix(auth): /api/accounts and /api/cloud need the admin token (OV-209) |
| #171 | y | `c5619981` | - | 3 ok, 1 FAIL | DRAFT (founder decision): superapp planner |
| #99 | y | `cf2383ed` | tier:full | no checks | Fork OmniRoute and Openship into OpenVault as FreeRoute and FreeBuild (DR-0018) |

<!-- MACHINE:END -->
