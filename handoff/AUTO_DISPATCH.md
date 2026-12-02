# handoff/AUTO_DISPATCH.md

Design only. Nothing in this file is built, enabled or scheduled. It answers the founder's request of 2026-12-02 14:18 SGT: no manual handoff between Netie Lead (Grok Bot) and Claude, one queue that both pull from, and every result written back.

GOAL (restated, founder 2026-12-02 14:15 SGT): **GOAL = build connectors and a harness shell so the FDE and the customer together reach correct business insights, then generate apps, decks, docs and research on top. Correct SQL fetch is the core: correctness first. Keep improving the harness by learning from DeepSeek and from the founder's existing harness files.** This design serves the GOAL by keeping the build lanes running when one agent is out of usage. It adds no product logic.

The shared brain stays as it is: [NORTHSTAR.md](NORTHSTAR.md), [CONTRACT.md](CONTRACT.md), [RULES.md](RULES.md), [STATE.md](STATE.md), [LOG.md](LOG.md). This file automates the takeover protocol in CONTRACT.md section 2. The rules in NORTHSTAR (both reviewers on critical PRs, no secrets, no closing branches, flags default off, never merge on a head move) bind every dispatched run.

## 1. What exists today (researched 2026-12-02)

| Thing | What I found | Use for this design |
|---|---|---|
| Netie Control (`netie-control` repo, plane 4) | An operator shell. By its own law it "holds no key material", "owns no route decision", "decides no work shape", is "display and launch only", and answers 405 on `/v1/run`, `/v1/goal`, `/v1/route`, `/v1/secrets`, with a test that fails if that changes. It reads GitHub Issues (the source of truth) and a local `CLAIMS.json`, shows a pickup tray and a 15 second ops board, and says "Control does not assign". Launchers are declared but clicking one does nothing, parked because the estate has no authentication, so a wired launcher would be remote code execution (its PARKING_LOT item P-CTL-2). | A **display** for the queue, never the dispatcher. Putting dispatch in Control would break its constitution (no keys, no work shape, no launch of founder software). |
| Cortex Crew (`CortexOS/crew`) | Already has a `TicketLeaseLedger` (claim, refresh, release, TTL default 900 s, other worker gets a conflict) and a FIFO `JobQueue` with lease, ack and nack. Both are **in-process, not durable**, and the claim record `CLAIMS.json` is a file on the founder's Windows drive. Crew can fetch open GitHub issues and bind one to a goal. | The lease **semantics** to copy (holder, TTL, conflict on a held ticket, release only by the holder). Not the storage: it dies with the process and lives on one machine. |
| GitHub Issues and labels in `dms` | The pinned issue "Handoff: Claude take over" (#679), labels `tier:fast`, `tier:full`, `blocked`, `parked`, `founder-decision`. Issues are what CLAUDE.md calls the live ticket source of truth. | The queue. |
| `handoff-state.yml` and `scripts/handoff/update_state.py` | A six-hourly workflow that renders open PRs and CI; the script now also has `--check-takeover`. | Reuse the script as the read side of the dispatcher. |
| Cursor Cloud Agents API v1 (public beta) | `POST /v1/agents` launches an agent and its first run, `GET /v1/agents/{id}/runs/{runId}` polls (statuses CREATING, RUNNING, WAITING_FOR_BACKGROUND_WORK, then FINISHED, ERROR, CANCELLED, EXPIRED), `POST /v1/agents/{id}/runs` steers, a busy agent answers 409. Basic or Bearer auth. No webhooks in v1 yet, so poll. `env.type` can be `cloud`, `pool` or `machine`, so work can also route to workers we host. | The **Grok writer adapter**. Already how `packages/core/dms_core/create_generator.py` and CLAUDE_CONTINUE.md launch writers. |
| Claude headless | `claude -p "<prompt>" --output-format json --allowedTools ... --max-turns N` runs Claude Code non-interactively, exits non-zero on failure, returns a session id for `--resume`. The Agent SDK (Python and TypeScript) is the same loop as a library with structured output and approval callbacks. `--bare` skips local config and needs an API key. | The **Claude adapter**. |
| `anthropics/claude-code-action` | A GitHub Action that runs Claude Code from issue, PR and comment events. It supports `label_trigger` and `assignee_trigger`, a `prompt` input for automation mode, `--max-turns`, and authenticates with `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN` (made locally with `claude setup-token`). It checks that the trigger actor has write access and rejects bot actors unless allowed. | The **simplest Claude runner**: no machine of ours needed. |
| GitHub Actions | `issues: [labeled]` and `workflow_dispatch` and `schedule` triggers, and `concurrency` groups, which queue runs one at a time. | The trigger, and the mutex. |
| Superapp | Only a parked draft in OpenVault (a "superapp planner", marked founder decision) and old inventory notes. No dispatch code. | Not a dependency. |

Two facts that shape the choice, both from public sources and both worth the founder knowing:

- Anthropic's consumer terms forbid reaching claude.ai through bots or scripts unless via an API key or explicit permission. A Playwright driver on claude.ai is therefore a terms risk to the founder's account, besides being brittle.
- Headless and SDK runs on a subscription draw on the same plan limits, and public reports say they use the five-hour window faster than interactive use (one report says about 1.8 times per token; unconfirmed by Anthropic). Anthropic announced then paused a change that would have put programmatic use on a separate metered credit. Treat the billing mode as unsettled and make it a switch, not a design assumption.

## 2. Recommendation (most effective, least fragile)

**Phase 1 is a GitHub-native dispatcher. The queue is GitHub Issues with labels. The mutex is one GitHub Actions workflow with a concurrency group. Both agents are launched by API from that workflow. Netie Control only displays it.**

| Choice | Why this and not the alternative |
|---|---|
| Queue = GitHub Issues + labels, not a new table in Control | Issues are already the declared source of truth, already carry the PR links, are visible on the founder's phone, survive box loss, and Control already reads them. A table in Control would make Control a store of work and a decider of work shape, which its law forbids, and it would be a second source of truth. |
| Dispatcher = Actions workflow, not a daemon on the box or the Windows machine | Nothing of ours has to stay up. GitHub keeps it alive, so it survives box loss and a laptop that is asleep. A `concurrency` group makes the claim step one-at-a-time with no extra database, which removes the double-claim race. |
| Single writer for claims, agents never self-claim | Two agents racing on issue comments cannot be made atomic. If only the dispatcher writes claims, there is nothing to race. |
| Grok adapter = Cursor Cloud Agents API v1 | It is the existing, tested path. One call launches a writer on its own branch, one poll reads the result. v1 has no webhooks, so poll from the heartbeat tick. |
| Claude adapter = `anthropics/claude-code-action` (or `claude -p` in the same job) on a GitHub-hosted runner | Same trigger, same permissions model, no Windows machine needed, write-access and bot checks built in. The Windows machine stays an optional worker for jobs that need it (phase 7), not the backbone. |
| Playwright on claude.ai = last resort, off by default, and I recommend not building it | Terms risk, breaks when the page changes, needs a signed-in session (login, captcha, 2FA that only the founder can complete), no exit code, no structured result, and nothing to lease. If the founder still wants it, it only ever drafts or answers; it never writes to a repo. A safer fallback with the same effect: the dispatcher posts a ready-to-paste prompt file as an issue comment, and the founder pastes it on his phone. |
| Usage routing from observed signals, not a dashboard scrape | I found no documented public API that returns the remaining subscription usage for Cursor or Claude. Reading it by scraping a signed-in page is the kind of workaround we must not use. So the router uses three honest signals: the agent's own report, a counter the dispatcher keeps, and a circuit breaker that opens when a run fails with a rate or usage error. |
| Write-back to a single state branch, not main | The handoff folder is governance and needs the founder. A bot pushing straight to main would bypass that. A long-lived branch `handoff/state-auto` carries the machine-written state. CLAUDE_CONTINUE.md already reads STATE from a `handoff/*` branch, so there is precedent. |
| Netie Control gets a read-only panel | Matches its law. The "press" the founder wants is applying the `q:ready` label, from the GitHub site or phone. A real Control button needs an amendment to the Control constitution (founder decision, section 8). |

## 3. The queue

One issue is one task. Labels (the founder creates them, see section 8):

| Label | Meaning |
|---|---|
| `q:ready` | The founder or Lead has approved this for dispatch. The press. Only a user with write access can set it, and the dispatcher ignores anyone else's label event. |
| `q:claimed` | The dispatcher holds a lease and has launched an agent. |
| `q:review` | A PR exists and waits for reviewers. |
| `q:blocked` | Waiting on a person or a founder item. Never dispatched. |
| `q:done` | Merged or answered. Set by the dispatcher only after the merge is seen on main. |
| `agent:grok`, `agent:claude`, `agent:any` | Who may take it. Default `any`. |
| `kind:build`, `kind:test`, `kind:review`, `kind:research`, `kind:docs` | What it is. Drives routing. |
| `risk:critical` | Needs both reviewers and, when it touches auth, keys, routing, pins or scoring, a founder objection window. |
| `founder-only` | Never dispatched. Keys, rotations, pin moves, redeploys, outreach, deletes. |

The issue body carries a small machine block the dispatcher reads: ticket text, files in scope, acceptance command, flag name (default off, digit `1`), the rules that apply (NORTHSTAR and RULES by reference, never copied), and a maximum number of turns and minutes. An issue form enforces the fields so a half-specified ticket cannot be `q:ready`.

Guards the dispatcher enforces, taken from the founder's rules:

- **Work in progress limit:** no new start while a claimed ticket is more than 24 hours old without a STATE line ("no task overnight"). A default cap of three concurrent runs.
- **Finish before new:** an older `q:review` ticket with a green, approved head is merged first (by Lead, or Claude only where RULES.md allows) before a new `kind:build` is started.
- **One writer per branch, a new branch name per ticket**, draft PR first, `Writer:` line in the body, a `Refs #N` link.
- **Never** merges `tier:full`, closes or deletes a branch or PR, touches a secret, moves a pin, or redeploys. Those stay founder or Lead actions and the dispatcher only reports them.
- **Prompt injection:** text from anyone without write access is never put into an agent prompt. Only the issue body and comments of users with write access are used. The repo is public today, so this is a hard requirement.
- Everything is off unless the repository variable `DISPATCH_ENABLED` is exactly `1`, and a `DISPATCH_DRY_RUN` of `1` makes it print decisions and do nothing.

## 4. Claim, lease and heartbeat

The lease is a JSON block in one dispatcher-owned comment on the issue, edited in place (so there is one record, not a trail), plus the `q:claimed` label:

```text
holder: grok-writer-<agent id> | claude-run-<run id>
claimed_at, expires_at, last_heartbeat
branch: <new branch name>
attempt: N
```

- **Claim:** only the dispatch workflow, inside the `dispatch-queue` concurrency group, picks the next ticket, writes the lease, then launches the agent. If it crashes between the two, the lease expires with no agent and the reaper (below) frees the ticket. Nobody else may write a lease, so two agents cannot hold one ticket.
- **Heartbeat:** every 5 minutes the same workflow, on a schedule, polls each live run (Cursor run status, or the Actions run state for Claude) and refreshes `last_heartbeat` while the run is alive. A run that reports itself finished stops the heartbeat.
- **Expiry:** a lease is stale after two missed heartbeats (10 minutes) or when `expires_at` passes (default TTL 60 minutes, renewable up to a ticket maximum). This borrows Crew's lease behaviour, with the record in GitHub so it survives a restart.
- **Reaper:** the schedule also frees stale leases: cancel the run if still running, add the attempt count, comment, set the ticket back to `q:ready` for one retry on the other agent family when allowed, then to `q:blocked` with the reason after two failures. It never deletes the branch the run made.
- **Release:** only the holder's result handler releases a lease normally. The founder can force-release by removing `q:claimed`.
- **Idempotence:** every step is safe to repeat, because the dispatcher recomputes from the issue and the run state each tick.

## 5. Usage-aware routing

Inputs per agent family (`grok`, `claude`):

1. **Self-report:** a number 0 to 100 and a reset time. Grok Bot can read its own usage and writes it to a repository variable `USAGE_GROK` each hour (the hourly alert in LOG.md is the same idea). Claude's side writes `USAGE_CLAUDE` at the end of a session if it can read its usage. Both are hints.
2. **Counter:** the dispatcher counts its own runs and turns per family per day and week against founder-set budgets.
3. **Circuit breaker (authoritative):** a run that fails with a rate, quota or usage error opens the breaker for that family until its stated reset time, or for one hour if none is given. An open breaker overrides any self-report.

Rule, in order:

1. `founder-only` or `q:blocked`: never dispatched.
2. Preferred agent by kind: `build` to Grok writers, `test`, `research`, serve-and-answer and `review of a Grok-written PR` to Claude, `docs` to either. (This matches CONTRACT.md section 1.)
3. If the preferred family is at or above 90 percent, or its breaker is open, and the ticket is `agent:any`, route to the other family, if that family is allowed to do the kind of work:
   - Claude never AGREEs a Claude-written PR and never merges `tier:full`.
   - A Claude-written PR is reviewed by a Grok reviewer, and a critical one needs both reviewers.
   - Auth, keys, routing, pins, scoring, `/ask` and `contract/` work is **draft only** from Claude, as CLAUDE_CONTINUE.md says.
4. If neither family can take it, leave it `q:ready`, comment once with the reason and the earliest reset time, and stop. No retry storm.
5. When a family's usage resets and its breaker closes, the dispatcher resumes it on its own. No manual handoff in either direction.

Every routing decision is a one-line comment (`routed to claude: grok breaker open until 13:45 SGT`) so the founder can audit it.

## 6. Dispatch adapters

All adapters implement one small contract: `start(ticket) -> run_ref`, `status(run_ref) -> running | done | failed(reason) | rate_limited(reset)`, `result(run_ref) -> {pr_url, head_sha, summary}`, `cancel(run_ref)`. The dispatcher knows nothing else about them.

| Adapter | How | Auth | Notes |
|---|---|---|---|
| A. Grok writer (primary) | Cursor Cloud Agents API v1. `POST /v1/agents` with the ticket prompt (passed as a file, never an inline JSON string with newlines: LESSONS.md 2026-11-27), model `grok-4.7`, reasoning effort high, fast false, repo `Netie-AI/dms`, starting ref main, no auto PR. Poll the run. Follow-ups use `POST /v1/agents/{id}/runs`. A 409 means busy. | `CURSOR_API_KEY` as an Actions secret, set by the founder | Optional later: `env.type: pool` to run on a worker we host. |
| B. Claude, GitHub-hosted (primary for Claude) | `anthropics/claude-code-action` in automation mode with the ticket prompt, `--max-turns`, an `--allowedTools` list (read, edit, bash for the CI recipe, no network tools beyond `gh`), pinned to a commit SHA. | `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN` as an Actions secret | Check the billing mode first (section 1). |
| C. Claude, Windows machine or server worker (phase 7, optional) | A small outbound-only poller runs `claude -p ... --output-format json` or the Agent SDK in a clean checkout and reports to the issue. It polls GitHub, so no inbound port, no tunnel. The server option is the new `<DMS_HOST>` VM. | A login on that machine (subscription) or an API key in its environment | Needed only for work that must see a private network or the founder's files. Never the Playwright path. |
| D. Browser fallback (off, founder opt-in) | Playwright opens claude.ai and pastes the prompt. | A signed-in session that only the founder can create | Terms risk and brittle. Drafting and answering only. Never repo writes. Behind a flag that is off and accepts only `1`. Build last, or never. |
| E. Paste fallback (no code) | The dispatcher comments a ready-to-paste prompt file when no adapter can run. | none | The honest floor when everything else is down. |

## 7. Write-back

Every run, whatever the adapter, ends in the same place:

1. **Issue:** one result comment (PR link, head sha8, CI state, what changed, what is next, which family wrote it, which reviewers are needed) and the label moves to `q:review` or `q:blocked`.
2. **STATE.md:** the machine block gains a Queue section (claims, leases, breaker state, last results). It is written to the branch `handoff/state-auto`, force-updated by one workflow, never deleted. The hand part still follows STATE_TEMPLATE.md and the GOAL line, which the lint checks. A reviewed, squashed PR to main happens on the founder's go.
3. **LOG.md:** one line per transition on that branch through `update_state.py --append-log`, with identical lines skipped.
4. **PR:** `Refs #N`, `Writer:` family line, the AI-vs-rules counts or "not run", a draft until the gates in NORTHSTAR are met.
5. **Netie Control:** the same issues and labels, shown on its ops board. Nothing extra to build beyond one GET reader.

A run that produces no PR and no clear result is `q:blocked` with the run log link, never silently dropped.

## 8. Phased build plan (tickets)

Each ticket is one draft PR, flag default off, and carries `Refs`. Order matters; finish each before the next.

| # | Ticket | Delivers | Done when |
|---|---|---|---|
| P0 | DISPATCH-DESIGN-01 | This file, approved by the founder | The founder answers the section 9 list |
| P1 | DISPATCH-QUEUE-01 | Labels, an issue form with required fields, `scripts/handoff/dispatch.py --dry-run` that lists `q:ready` tickets and prints who it would route each to and why. No launching. | Dry-run output matches the rules on ten sample issues, with tests |
| P2 | DISPATCH-LEASE-01 | The lease comment, the dispatch workflow with its concurrency group, the reaper schedule, `DISPATCH_ENABLED` and dry-run switches | Two simultaneous triggers claim one ticket once; a killed run is freed within 10 minutes (tested on a scratch issue) |
| P3 | DISPATCH-GROK-01 | Adapter A: launch, poll, steer, map statuses to the contract | A real writer opens a draft PR from a test ticket; a 409 and an ERROR are handled |
| P4 | DISPATCH-CLAUDE-01 | Adapter B on a GitHub-hosted runner with the tool allowlist and turn cap | A test ticket gets a draft PR labelled `Writer: Claude family (Claude Code)`; write-access and bot checks verified |
| P5 | DISPATCH-ROUTE-01 | Usage inputs, counters, circuit breaker, the routing rule and family restrictions | Simulated breaker on each family reroutes correctly; a Claude-written PR is never assigned a Claude reviewer |
| P6 | DISPATCH-WRITEBACK-01 | Result comments, labels, the `handoff/state-auto` branch, LOG lines; a read-only Queue panel in `netie-control` | One end-to-end ticket shows in the issue, the branch STATE.md, LOG.md and the Control board |
| P7 | DISPATCH-WORKER-01 (optional) | Adapter C outbound poller for the Windows machine or the VM | A ticket that needs a private path runs there and reports back |
| P8 | DISPATCH-BROWSER-01 (optional, founder opt-in) | Adapter D, draft-only, flag off | Only if the founder accepts the terms risk in writing |

Measure for the whole system: time from `q:ready` to draft PR, takeovers without a human, double claims (target 0), tickets older than 24 hours without a STATE line (target 0), runs that burned usage with no PR.

## 9. What only the founder must provide

1. **Decide the billing mode for Claude automation:** metered API key (spend, with a hard monthly cap set in the Anthropic console), or a subscription token (uses plan limits, possibly faster, and the policy was paused, not settled). I have not enabled anything that bills.
2. **Secrets in the repository settings (Actions secrets), entered by him, never in chat or the repo:** `CURSOR_API_KEY` (a service account key is better than a personal one) and one of `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN` (made by running `claude setup-token` on his own machine while signed in).
3. **Install the Claude GitHub App** on `dms` (and `Cortex`, `OpenVault` later). Repository admin only.
4. **Create the labels** in section 3 and the `takeover` label from CONTRACT.md, and turn on `DISPATCH_ENABLED` and `DISPATCH_DRY_RUN` himself. Nothing here creates a label, variable or workflow by itself.
5. **Which machine runs what:** my recommendation is none for phases 1 to 6, because GitHub-hosted runners do the work. For the optional phase 7, either the Windows machine (polling, awake only) or the `<DMS_HOST>` VM (always on, preferred). A self-hosted GitHub runner on a public repository is unsafe because fork code can run on it, so do not register one without changing the repository to private first.
6. **Repository visibility and Actions policy:** `dms` shows as public on GitHub, while CLAUDE.md calls it private. Confirm which is intended. Then set "require approval for outside contributors' workflow runs" and confirm the `main` branch protection or ruleset, because the branch-protection API reports none and the merge rules currently live in process, not in settings.
7. **Budgets and limits:** the work-in-progress cap (proposed 3), the silent-hours N (proposed 6), the 90 percent usage line, and the daily turn budget per family.
8. **Netie Control:** accept display-only (recommended), or amend its constitution and give it authentication first if he wants a real dispatch button there.
9. **Approve the `handoff/state-auto` branch** and say whether the periodic squash to main needs him each time (proposed: yes).
10. **Playwright stance:** confirm he does not want adapter D, or accept the terms risk in writing. Any claude.ai session or password stays his to create; nobody scrapes a cookie or token.
11. **Cursor and Grok accounts:** confirm the Cursor plan allows the API volume, and which usage figure Grok Bot may write to `USAGE_GROK`.
12. **The E: drive and the VM access** items already in CONTRACT.md section 7 still stand.

## 10. Risks, said plainly

- Cursor v1 is a public beta. Statuses and fields may change. The adapter contract isolates it.
- Unattended agents spend usage fast. The caps in section 9 item 7 and the breaker are required, not optional.
- A bad ticket dispatched automatically is worse than a bad ticket waiting. The issue form, the `q:ready` press and the dry-run phase exist for that reason.
- Usage inference is imperfect without an official usage API. The breaker is reliable only after the first failure; expect one wasted run per limit hit.
- Auto-dispatch must not turn "finish before new" into "more branches". The cap and the 24 hour rule are what keep the branch count down.
