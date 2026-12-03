# handoff/CONTRACT.md

How Netie Lead (Grok Bot) and Claude (Claude Code, claude.ai) share one goal so that when either runs out of usage the other carries on, and the founder never repeats himself. Read [NORTHSTAR.md](NORTHSTAR.md) first. No secret value, IP or hostname appears here: hosts are placeholders such as `<DMS_HOST>`, keys are named, never shown.

Every plan, handoff and STATE update restates the GOAL block from NORTHSTAR.md (the founder's rule of 2026-12-02). `python scripts/handoff/update_state.py --lint` checks that STATE.md does.

## 1. Who does what

| Seat | Does | Does not |
|---|---|---|
| Founder (Jian Hong) | Decides. Owns keys, the vault, access to the servers, every irreversible action, the NORTHSTAR. | |
| Netie Lead (Grok Bot) | Plans and routes work. Launches Grok writers (`grok-4.7`, reasoning effort high, never fast mode) through the Cursor cloud-agent API, one writer per branch. Seats both reviewers on critical PRs. Merges when the gates in NORTHSTAR are met. Keeps STATE.md and LOG.md current. Runs the daily close-out. | Close or delete a branch or PR without the founder. Print or move a secret. |
| Grok writers | Build code on one ticket and one branch, draft PR first. | Review their own PR. Merge. |
| Reviewer-1 and reviewer-2 | Reviewer-1 checks CI and gates. Reviewer-2 checks behaviour and security. Both must agree on the exact head of a critical PR. | Write on the branch they review. |
| Claude (Claude Code, claude.ai) | Serves DMS: runs it, tests it, measures the 52, answers questions about it, reviews Grok-written PRs as the other model family (`AGREE` or `DISAGREE (Claude family, second-model review) @ <sha8>`). When Lead is out of usage it also writes code and opens draft PRs, marked `Writer: Claude family (Claude Code)`. | AGREE a Claude-written PR. Merge `tier:full`. Close or delete a branch or PR. Move a prove pin, redeploy a prove host, change a key or limit. |
| NAS agent (planned) | A separate agent for the founder's NAS. Silent toward Lead until the NAS setup is finished, then it messages Lead on its own. Keeps personal data and Netie data on opposite sides of a stated boundary. | Put personal data, hostnames or credentials in this repo. |

The detailed Claude permission table is in [CLAUDE_CONTINUE.md](CLAUDE_CONTINUE.md). It still applies.

## 2. Takeover protocol

This protocol is manual today. The design that automates it (one GitHub queue, leases with heartbeat, usage-aware routing, Cursor and Claude adapters) is [AUTO_DISPATCH.md](AUTO_DISPATCH.md). Until the founder approves and builds it, follow the steps below.

### Triggers (any one starts a takeover)

1. **Usage:** the outgoing agent sees its own usage at about 90 percent of the period. Grok Bot reads its usage report. Claude reads the usage readout its product shows.
2. **Silence:** the other agent has made no LOG.md entry other than an automatic usage alert for more than N hours while open work exists. **N = 6** by default (matches the six-hourly handoff-state workflow). The founder may change N here.
3. **Founder:** an issue titled `handoff/NEXT`, or the founder says so.
4. **Signal:** an open GitHub issue with the label `takeover` (see section 7: the founder creates the label). Until the label exists, the pinned issue "Handoff: Claude take over" is the signal and its newest comment wins over a stale STATE.md.

`python scripts/handoff/update_state.py --check-takeover` reports all four and prints `TAKEOVER: yes` or `TAKEOVER: no` with reasons.

### Outgoing agent, in order

1. Finish or park what is in flight. Anything half-done gets a STATE.md line, never silence.
2. Run `python scripts/handoff/update_state.py` to refresh the machine block.
3. Fill the hand part of STATE.md from [STATE_TEMPLATE.md](STATE_TEMPLATE.md). It starts with the GOAL block, then done, in flight (one line per branch and PR with its ticket), blocked, next (top three), and what the founder owes.
4. Append a LOG.md entry: `python scripts/handoff/update_state.py --append-log <lead|claude> "takeover: <one line> top NEXT <item> state at <sha8>"`.
5. Open the `takeover` issue, or comment on the pinned one, with the date, the top NEXT item and a link to STATE.md.
6. Do not start any new ticket after that.

### Incoming agent, in order

1. `git fetch origin` and read `origin/main` in a clean worktree.
2. Read, in this order: [NORTHSTAR.md](NORTHSTAR.md), this file, [RULES.md](RULES.md), [LESSONS.md](LESSONS.md), [STATE.md](STATE.md), the newest LOG.md entries (`--log-since <your name>`), then the open PR list (the machine block, or `gh pr list`).
3. Check the `takeover` issue, the pinned issue and `handoff/NEXT` for a newer founder instruction.
4. Restate the GOAL block in your first message and in your first LOG.md entry, then append `resumed, read entries through <timestamp>`.
5. Take the top NEXT item that is concrete. If another party's open PR covers it, review it instead of starting it. If every lane is a placeholder, log that and stop. Do not invent a ticket.
6. When the outgoing agent is back (a newer entry by it, no longer at its limit), hand back: log it, leave drafts as drafts, stop starting new tickets.

## 3. Task hygiene

- **No task overnight without a STATE line.** At the daily close-out every open branch, PR and issue being worked has one STATE.md line naming its ticket, head sha8, CI and the next step. A task with no line is dropped or parked with a reason by the next morning. `--check-takeover` lists open PRs older than one day and branches with no PR.
- **Every PR links its ticket** (`Refs #N`, `Closes #N` or `Fixes #N` in the body). `--check-takeover` lists PRs that do not.
- **Daily close-out**, before the day ends SGT: refresh the machine block, update STATE.md, append a LOG.md line starting `closeout:` with open PRs, drafts older than a day, branches with no PR, and tomorrow's top three. The check reports a missing `closeout:` line for today.
- **Finish before new.** Do not open a new ticket while an older one of yours is open and unblocked. Check the STATE.md list before starting anything.
- **Branches and PRs:** few, short-lived, merged. The agent reports stale ones and proposes closing them. Only the founder says go before any close or delete.
- **LOG.md is a journal, not a heartbeat.** Automatic usage alerts are not work. `--append-log` skips an entry whose text is identical to the author's previous one, so a repeating alert writes once.
- **Lessons:** after any failure or correction, append to LESSONS.md as RULES.md item 22 says.

## 4. Skills and tools map

### Netie Lead (Grok Bot)

- Skills by name: `code-changes`, `source-control`, `scheduling`, `routines`, `vault`, `purchases` (card rules only), `netie-three-agent-loop`, `failed-pr-loop`, `founder-check`, `daily-work-report`, `netie-docs`, `netie-slides`, `slides`, `office-pptx`, `dms-insights-spine`, `agent-email`, `send-on-behalf`. Load a skill before acting in its area.
- Tools: a Linux box with `gh` and `git`; the Cursor v1 cloud-agent API (writers and reviewers) with the key held in the environment variable `CURSOR_API_KEY`; connectors for GitHub, Gmail, Google Drive and Slack; scheduled routines; the founder's Windows machine only when he says what for.

### Claude (Claude Code and claude.ai)

- Claude Code on the founder's machine in a clean checkout. Project skills in `.claude/skills/`: `fde-deploy` and `fde-ontologise`. Cursor project rules in `.cursor/rules/` and agent roles in `.cursor/agents/`.
- `gh` logged in (or `GH_TOKEN` in the environment), `git worktree` per ticket, and the CI reproduction recipe in CLAUDE.md "Claude Code sessions".
- claude.ai for reading and drafting only. It has no repo access unless the founder connects one.

### Keys: where they live (names only)

| Name | Used for | Lives in |
|---|---|---|
| `CURSOR_API_KEY` | launching Cursor writers and reviewers | the launching machine's environment, copy in the founder's vault |
| `GH_TOKEN` or a `gh auth login` session | GitHub reads, PRs, merges | `gh` credential store on each machine |
| OpenVault admin token, passphrase, backup age key | custody of every provider key | mode-600 files under the OpenVault home on the host, offline copy in the founder's vault. Never on the repo, never in chat |
| `DMS_OV_SERVICE_TOKEN_FILE`, `CORTEX_OV_SERVICE_TOKEN_FILE`, `CORTEX_API_KEY` file | service-to-service bearers | mode-600 files on the host, minted by OpenVault |
| Provider keys (Anthropic and others) | model calls | inside OpenVault only. DMS never holds them |

Proposed vault entries, so a new machine knows where to look: `netie/hosts` (the real names and addresses behind the placeholders), `netie/ssh-keys`, `netie/cursor-api-key`, `netie/openvault-recovery`. The founder creates them. Agents never write a value into the repo.

### Reaching the servers without printing hosts

Placeholders in every doc and ticket: `<DMS_HOST>` (the DMS and stack VM at the new provider), `<STUDIO_HOST>` (the earlier netie-studio VM, currently stopped), `<NAS_HOST>`, `<PROVE_HOST>`. The real values are in the vault entry `netie/hosts`.

- **SSH:** each agent machine has its own key pair. The founder adds that machine's public key on the provider portal ("Public Keys") and to the VM's `authorized_keys`. A private key never leaves its machine. Connect with `ssh <user>@<DMS_HOST>`, with the value substituted by the operator, never pasted back into a doc.
- **Services** bind to loopback on the VM behind a gateway with authentication. Never expose the OpenVault ports. Health: the `/health` or `/api/healthz` route of each service, then one real test call, then the live process SHA (NORTHSTAR, "Deployed means verified").
- A remote VM or tunnel change is founder-only.

## 5. Environment independence

Rule: everything needed to resume lives in **GitHub plus the founder's vault**, not on the Grok box. The box may be replaced or lose access at any time.

What lives only on the box today (checked 2026-12-02, names only, no contents):

| What | Where on the box | Risk | Proposed home |
|---|---|---|---|
| Stack launchers, keepalive, backup scripts, README for the running stack | `/home/box/netie-run` | lost with the box | scripts and README as `deploy/` docs in the repo with placeholders (the repo already has `docs/DEPLOY.md`); the live copy moves with the VM migration |
| OpenVault home, passphrase file, admin token, service tokens, backup age key | `/home/box/openvault-home`, `/home/box/netie-run/secrets` | **critical**: without the passphrase and age key a restored vault cannot be unsealed | founder vault only, offline copy. Nothing in git |
| Daily database dumps and encrypted off-box bundles | `/home/box/netie-run/backups` | on the same box | already copied off-box by the backup job. Founder to confirm the restore check passes on the new VM |
| Host rebuild and restore notes | `/workspace/studio-host/NOTES.md`, `/workspace/netie-stack-run/RESTORE.md` | operator docs kept off the repo on purpose | private ops store (section 7), not the public-facing repo |
| Studio gateway config, reverse-tunnel scripts, Studio host checkouts | `/workspace/studio-host` | unsupervised, box-local | superseded by the new VM. Do not migrate; rebuild from `docs/DEPLOY.md` |
| Scale-check report and harness, FDE toolkit and readiness work, style research, process draft (`PROCESS.md`, `AGENTS.md`, `evidence.schema.json`), who-built-what | `/workspace/scale-check`, `/workspace/fde-toolkit-*`, `/workspace/readiness-*`, `/workspace/style-research`, `/workspace/process-draft`, `/workspace/who-built-what-*` | reports exist only as files | each becomes a finding or doc PR in `docs/` (after a scrub for secrets and hosts), or goes to the private ops store |
| Claude and Grok chat history used as RAG test data, cloud-agent transcripts | `/workspace/claude-history`, `/workspace/poc-chat-history`, `/workspace/cloud-agent-transcripts` | may hold secrets and personal data | private ops store, scrubbed, never the repo |
| Proof logs and JSON from many per-ticket runs | `/workspace/dms-path-prove-*`, `/workspace/dms-*-live.*` | clutter and possible held-out content | summarise into one finding, then the founder decides on deletion. Never quote pack content |
| Local git clones and worktrees (about 280 folders under `/workspace`, about 42 GB) | `/workspace/*` | **unpushed work**: a scan found local commits on no remote branch in a few clones, for example the Cortex clone (36), a Crew split clone (79) and a handful of 1 to 3 commit DMS worktrees. The scan used local remote-tracking refs and may overcount, so verify with `git fetch` first | for each: `git fetch`, then push the branch or record why it is obsolete. Deleting a clone needs the founder's go |
| Grok Bot's own memory, skills, routines and connector logins | Grok Bot store (not the box disk) | goes with the bot account, not the repo | export the skill list and routine wording into the private ops store; the founder owns the accounts |
| Cursor reviewer and writer agent ids | RULES.md and the Cursor account | tied to the Cursor account | stay in RULES.md; the founder keeps the Cursor login |

Proposal, in order, each a separate small PR or founder action:

1. Push or retire every local branch with unpushed commits (verify first).
2. Move operator notes and scrubbed reports to a private ops store (section 7).
3. Scrub the legacy box-stack section of STATE.md and the box paths in CLAUDE_CONTINUE.md.
4. Put the vault entries in section 4 in place, then test a cold start: a machine with only `gh`, a clone, and the vault, running section 2 end to end.
5. Rebuild the stack on the new VM from `docs/DEPLOY.md` and delete nothing on the old box until the restore check passes there.

## 6. Files in handoff/

`NORTHSTAR.md` (goal and rules), `CONTRACT.md` (this file), `RULES.md` (founder rule copy), `STATE.md` (live state, template in `STATE_TEMPLATE.md`), `LOG.md` (append-only journal), `LESSONS.md` (append-only), `CLAUDE_CONTINUE.md` (Claude resume detail), `AUTO_DISPATCH.md` (design for automatic dispatch, not built). Do not add per-agent or per-session files.

## 7. Founder-only items (an agent cannot do these)

1. **VM access for Claude:** a key pair for the Claude machine and its public key added on the provider portal and the VM, and the real `<DMS_HOST>` value placed in the vault entry `netie/hosts`. Also a `gh` login or `GH_TOKEN` on the Claude machine with write access to the three repos.
2. **Create the `takeover` label** on `Netie-AI/dms` (and the other two repos if wanted). Nothing creates a label, issue or routine without his go.
3. **A private ops store** for operator docs, scrubbed reports and exported skill and routine text: a private repo or a vault folder. His choice.
4. **Vault entries** named in section 4, and an offline copy of the OpenVault passphrase and the backup age key.
5. **Approve the E: drive inventory:** read-only inventory of his existing harness files through his Windows machine, for the "Harness learning sources" section of NORTHSTAR.md. Until he approves it, nobody reads the drive.
6. **Confirm N hours** for the silence trigger (proposed 6), and the 90 percent usage trigger.
7. **Confirm the reviewer rule text** now in RULES.md item 8 (critical PRs need both reviewers), and review this whole folder: it is governance, so no agent merges it.
8. **Scheduled routines** for the 90 percent usage and the GitHub watch are described in the PR that introduced this directory. Adopting them is his call.
9. **NAS agent:** the NAS hardware, accounts, and the boundary between personal and Netie data. The NAS agent speaks to Lead only after he says setup is done.
10. **Auto-dispatch decisions:** the list in AUTO_DISPATCH.md section 9 (billing mode, Actions secrets, Claude GitHub App, labels, which machine, repository visibility, budgets, Control stance, Playwright stance).
11. **Decide on deleting** old clones, worktrees and proof files on the box after item 1 of the proposal in section 5.
