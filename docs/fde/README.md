# FDE guide: land DMS at a customer with an agent

Audience: a Netie forward-deployed engineer (FDE). This page says what an engagement is, which agent you open, what it does on its own, and where a person has to act. The step-by-step reference is [RUNBOOK.md](RUNBOOK.md). Install is [../DEPLOY.md](../DEPLOY.md). Upgrade and rollback is [UPGRADE.md](UPGRADE.md). For a paid two-week deployment, start with [PLAYBOOK_2WEEK.md](PLAYBOOK_2WEEK.md) (day-by-day calendar with READY/PARTIAL/MISSING evidence), [MUST_FIX_BEFORE_CUSTOMER.md](MUST_FIX_BEFORE_CUSTOMER.md), [DATA_ACCESS_REQUEST.md](DATA_ACCESS_REQUEST.md), [HARDWARE_SENSORS.md](HARDWARE_SENSORS.md) and the customer-facing [CUSTOMER_SETUP.md](CUSTOMER_SETUP.md).

## What you are building at the customer

DMS is a governed harness ([DR-0012](../decisions/0012-dms-is-a-governed-harness.md)). At ask time the model reads the customer's schema, ontology, definitions and verified examples, writes the SQL and writes the answer. DMS governs it: grants, read-only SQL, Space scope, audit, and a check of every figure against the rows.

So your job on site is **not** to make questions pass. It is to build what the model reads and what keeps it safe:

1. a working install (DMS, Cortex, OpenVault) that a health check proves is live;
2. read-only sources, landed and granted to the right Space;
3. an ontology the customer's steward has approved: objects, links, measures, descriptions in their words;
4. steward definitions and verified examples for the questions they ask every week;
5. a measured tenant pack with WRONG = 0, and a handover the customer can run without you.

Never add a keyword or phrase rule, a per-question SQL template or a special case for this customer. If an answer is wrong, fix the context (a description, a definition, an example, a link decision) and measure again. See [../PROMPT_GUIDE.md](../PROMPT_GUIDE.md) section 1.

## The agent you open

You run **Claude Code** in a clean checkout of this repository, on your laptop connected to the customer network (or on the install box, if the customer allows it). Two project skills drive the work:

| Skill | Does | Stops for |
|---|---|---|
| `/fde-deploy` ([SKILL.md](../../.claude/skills/fde-deploy/SKILL.md)) | site survey, budget preflight, install by topology, live health check, tenant provisioning, deploy report | the operator unsealing OpenVault and adding keys; your go before provisioning the tenant |
| `/fde-ontologise` ([SKILL.md](../../.claude/skills/fde-ontologise/SKILL.md)) | read-only connect, land and profile, data-quality and PII scan, ontology derive, AI compile, steward review pack, verified-example drafts, tenant pack runs, handover pack | the DBA's read-only login, the steward's approvals, the held-out split |

The skills call the existing kit and routes (`scripts/fde/kit.py`, `scripts/fde/kits/*.py`, `scripts/fde/fde_pipeline.py`, `scripts/ops/provision_tenant.py`, `scripts/verify/fde_scenarios.py`, the `/v1/spaces`, `/v1/connect` and `/v1/ontology` routes). They do not replace them, and they write everything into the engagement folder so the next person can pick it up.

### Before you open it

- [ ] The customer has agreed in writing that the FDE uses an AI agent, and that the agent sees schema names, profile statistics and masked sample values (not raw rows, never PII).
- [ ] An engagement folder exists: `DMS_FDE_KIT=1 python scripts/fde/kit.py init --engagement <customer>/`. Fill `engagement.yaml` (no password key in it; passwords stay in the env var it names).
- [ ] You have the DBA's read-only login, delivered through OpenVault or typed by you into `FDE_SOURCE_PASSWORD`, never pasted into the agent's chat.
- [ ] The steward's time is booked for the review (day 1 afternoon in the runbook).

### Open it

```powershell
cd <your dms checkout>
git fetch origin; git checkout origin/main
claude
```

Then type `/fde-deploy <customer>/` or `/fde-ontologise <customer>/`. Keep Claude Code's default permission mode, so it asks before each command. Do not run it with permission prompts bypassed on a customer network.

## Who does what

| Action | Agent alone | Needs a person |
|---|---|---|
| Run read-only kits (survey, connect test, scan, budget, upgrade precheck) and read their reports | yes | |
| Health checks: live process SHA, `/health`, one test call (RULES.md item 24) | yes | |
| Install steps from DEPLOY.md | yes, one command at a time with your approval | you choose the topology and hosts |
| Unseal OpenVault, add or rotate a key, mint a token, change a limit | never | the operator; key and auth changes also take the founder's 1-hour objection window |
| Provision the tenant (`provision_tenant.py`) | after you say go | you |
| Connect a source, land tables, derive the ontology, run the AI compile | yes | the DBA's login, the steward's table list |
| Approve an ontology item or a verified example | never | the customer's steward only; the approval names the person and the time |
| Draft definitions, link decisions and verified examples for the steward | yes | |
| Turn a flag on for the tenant | proposes, with the measurement | you record it in the tenant sheet |
| Write or freeze the tenant pack, split tuning and held-out | drafts | the steward signs the gold; you freeze the split |
| Read raw customer rows, print a secret, write to the customer database, tune on held-out questions, add a word rule | never | |

## The engagement, in order

| Day | Step | Skill | Runbook section | Done when |
|---|---|---|---|---|
| -1 | Rehearse on the practice company closest to theirs | none | 0 | fidelity shows 0 mismatch |
| 1 am | Survey, install, health, tenant | `/fde-deploy` | 0 | deploy report with live SHAs and health |
| 1 am | Connect, land, grant | `/fde-ontologise` | 1 | receipt: 0 truncated, 0 skipped, untyped columns decided |
| 1 midday | Profile, scan, derive, AI compile | `/fde-ontologise` | 2 | diff ready, PII columns listed |
| 1 pm | Steward review | `/fde-ontologise` prepares, steward decides | 3 | approved ontology version, every unverified link decided |
| 2 | Definitions and verified examples, measure, fix context | `/fde-ontologise` | 4, 5 | held-out run with WRONG = 0, cases saved |
| 3 | Handover and monitoring | `/fde-ontologise` writes the pack | 6 | tenant sheet, run artifact, named owner |

The customer keeps the **pilot scorecard**: their own questions asked through the normal ask route, written to one Excel file with right / wrong / refused / needs a person. One command, and it can stop and carry on. See [SCORECARD.md](SCORECARD.md).

## When something goes wrong

- **A WRONG answer.** Stop the handover. Read the case: the SQL, the rows, the answer text. Find which context was missing or misleading (a description, a definition, a link, a value encoding). Fix that, re-run the whole pack. Never change the gold to match, never add a rule.
- **Many abstains or ask-backs.** Check what the model was given: is the table granted, is the measure described, does a verified example exist for that kind of question? Then check whether a hand-built gate blocked an answer the model could give; that is a DMS defect to report with the case, not something to patch on site.
- **A route is off.** Kits report SKIPPED, never PASS, when a product flag is off. Turn the flag on only if you mean to, and record it.
- **The agent wants to do something in the "never" column.** Say no, and do it yourself only if it is yours to do.

Write DMS defects and feature gaps found on site into `findings.md` in the engagement folder, each with its case (question, SQL, rows, answer text, commit). Bring them to the PRD agent for routing (CLAUDE.md, the routing rule). The agent does not file tickets and does not patch DMS on a customer site.
