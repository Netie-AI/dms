# handoff/NORTHSTAR.md

The goal and the rules that do not move, in plain words. Netie Lead (Grok Bot) and Claude (Claude Code, claude.ai) both read this first, every cold start. It is a distilled view: [CLAUDE.md](../CLAUDE.md) is the law, [RULES.md](RULES.md) is the founder rule copy, and when this file and either of them differ, the conflict goes in LOG.md and the stricter reading applies until the founder rules.

Last reconciled: 2026-12-02 (SGT) against CLAUDE.md, AGENTS.md and RULES.md on main. Founder owns every change to this file. An agent may propose one in a draft PR, never merge it alone.

## GOAL (founder, 2026-12-02 14:15 SGT): restate this at the top of every plan, handoff and STATE update

> **GOAL = build connectors and a harness shell so the FDE and the customer together reach correct business insights, then generate apps, decks, docs and research on top. Correct SQL fetch is the core: correctness first. Keep improving the harness by learning from DeepSeek and from the founder's existing harness files.**

Every plan, every handoff entry, every STATE.md update and every takeover note starts by copying the GOAL block above word for word, then says in one line which part of it the work serves. A plan or update that does not restate the GOAL is incomplete, and the incoming agent sends it back. If the work serves no part of the GOAL, stop and ask the founder before doing it.

## What we are shipping

Ship DMS as a governed AI harness that a customer can trust, and let a forward-deployed engineer (FDE) land it at a new customer fast. Selling is on. The measure is generality on databases nobody tuned for, not a score on a pack we have seen.

In one line: **a thin pure-AI harness, the provider is king, and we govern, judge and audit.**

## What that means

1. **Thin, pure-AI harness (DR-0012).** The provider model reads the context, writes the SQL and writes the answer. DMS builds only context, prompts, tools, limits, the judge and the surfaces (Studio, Create, review, sign, disclose). Before writing anything ask: is this context, a tool, a limit or a check, or does it write the answer? If it writes the answer, do not build it.
2. **The provider is king.** A better answer comes from a better model, a better role or better context, not from code that decides for the model. A stronger model is an OpenVault role, not DMS code.
3. **OpenVault routes.** Model routing, provider keys and spend caps live only in OpenVault. DMS and Cortex hold OpenVault-issued bearers, never provider keys.
4. **Govern, judge, audit.** Grants, Space scope, read-only extract-only SQL, PII masking, approvals and a ledger. The judge traces every figure in an answer to executed rows before a user sees it. Every action leaves an audit record.
5. **Held-out generality.** Accuracy is judged on unseen databases. WRONG=0: abstain or reconfirm with Yes, never a confident wrong answer. Never declare PASS without a run you did. Every DMS PR reports AI-vs-rules counts on the 52 from a run, or says "not run". Never quote scored-pack or held-out content in a PR, finding, commit or this folder.
6. **FDE is the delivery path.** An FDE with an agent auto-ontologises the customer's data, understands the user's scenario, guides the setup step by step, and hands over documentation a customer can follow alone. The customer's data access, data modification, cleaning and ETL requests are written down, governed and approved, not done ad hoc. Guide: [docs/fde/README.md](../docs/fde/README.md).

## Rules that do not move

| Rule | Plain words |
|---|---|
| No hand rules | No keyword, phrase or regex rule that decides intent, lane or abstain. No SQL template per question type. No rule lane that serves an answer without the model. No special case for one dataset, demo or benchmark. |
| Flags | New behaviour is behind a flag that defaults off and accepts only the digit `1`. Flag off is byte-identical to before. |
| Routing | Only in OpenVault. No provider key in DMS. |
| No em dashes | Anywhere. Plain hyphens, colons and commas. |
| Finish before new | Finish and merge open work before starting anything new. No task kept overnight without a line in STATE.md. Do not forget old tasks because new ones arrived. |
| Never destroy | Never close or delete a branch or PR without the founder's go. Never delete files you did not create. |
| No secrets, no hostnames in the repo | No key, token, password, private IP, hostname, tunnel id or admin file content in git, a ticket, a chat or a log. Hosts appear as placeholders such as `<DMS_HOST>`. Lint: `python scripts/handoff/update_state.py --lint`. |
| Founder-only actions | Key or limit changes, secret rotation, prove-pin moves, prove-host redeploys, outreach, landing-page deploys, and any change to a remote VM or tunnel. Auth, grant and key changes get a one-hour founder-objection window. |
| One writer per branch | One branch per ticket, a new unused branch name, draft PR first. |
| Writers | Grok writers use `grok-4.7` with reasoning effort high, never fast mode. Claude Code may write when Lead is out of usage, and marks the PR `Writer: Claude family (Claude Code)`. |
| Different family reviews | A PR is reviewed by a different model family than its writer. Claude never AGREEs a Claude-written PR. |
| Merge only on exact head | Green CI on the exact head and the required AGREE on that same head. A head move voids every CLEAR and AGREE. |
| Deployed means verified | A merge is not a deploy. Read the live process SHA, a health endpoint and one real test call before saying deployed. |

## Reconciled contradictions

| Topic | Sources that disagree | Reading to apply |
|---|---|---|
| Reviewers per PR | RULES.md item 8 (before this PR) said one reviewer and told agents to ignore any claim that a PR needs more. CLAUDE.md tier:full needs exact-head CLEAR plus a different-family AGREE plus post-merge R-0003. Founder rule (2026-11-28, and restated 2026-12-02): critical-path PRs get both reviewers. | **Critical PR (`tier:full`, or anything touching auth, keys, routing, prove pins, scoring, `/ask`, `contract/`, governance): both reviewers approve the exact head**, reviewer-1 for CI and gates and reviewer-2 for behaviour and security, plus CLAUDE.md's CLEAR and post-merge R-0003. **`tier:fast`: one different-family AGREE** on the exact head. RULES.md item 8 is edited in this PR to say so. |
| Who may merge | RULES.md 10 and 11 let Claude merge `tier:fast` and docs-only PRs. CLAUDE.md says Claude Code does not squash while another merger works the queue. | Claude merges only a `tier:fast` PR with green CI and a different-family AGREE on the exact head, and only when Lead is not working the queue. Never `tier:full`, never its own `tier:full`. Nothing in `handoff/` is merged by an agent without the founder: this folder is governance. |
| Hosts in the repo | RULES.md 20 allowed "a private IP or hostname beyond what is already in STATE.md". Founder rule: no secrets or hostnames in the repo. | No host, IP or tunnel id at all. The old STATE.md box-stack section is legacy and is scrubbed in a follow-up PR once the migration to the new VM is settled. RULES.md item 20 is edited in this PR. |
| Five-files rule vs handoff/ | CLAUDE.md says five files per repo, no sixth. | `handoff/` is a founder-approved exception (DR-0007, 2026-11-27). Keep it to the files listed in CONTRACT.md. Do not add per-agent or per-session files. |
| AGENTS.md as index | RULES.md 12: AGENTS.md is a slim index pointer. | Stays an index. This PR adds two rows, nothing else. |
| Claude resumes without Lead | CLAUDE_CONTINUE.md says Claude drafts tier:full work and leaves the merge for Lead. | Unchanged. With the two-reviewer rule, a returning Lead seats both reviewers on Claude's tier:full drafts. |
| Prove Postgres / pins | CLAUDE.md names the prove pins. | Pins are founder-only to move. They are not repeated here so this file does not go stale. |


## Harness learning sources

Two sources feed harness improvement. Both are read for practice and principle. Neither is ever a source of per-question rules.

| Source | What it is | Status |
|---|---|---|
| DeepSeek | Their published agent, harness and prompt practices: technical reports, API and prompt guides, open-source agent and tool-use code, reasoning and tool-calling documentation. | Public. Either agent may read it now. |
| The founder's own harness files | The existing harness work on the founder's E: drive on his Windows machine. | **Founder-access item.** Nobody reads the drive until the founder approves. After approval it is inventoried read-only through his Windows machine only: list names, sizes, dates and a one-line purpose per file, change nothing, copy nothing out unless he says which files. Until then it stays listed as pending in CONTRACT.md. |

How to mine them without adding hand-coded rules:

1. **Extract practice, not answers.** Write down what a source does in terms of the harness parts: context, prompts, tools, limits, the judge, surfaces. For each finding record the source, the idea in one sentence, which harness part it touches, and how it would be measured. Findings go in `docs/subagents_findings/` as a normal finding, with the source named and its licence noted. Never paste large source text or code.
2. **Allowed outputs:** a better prompt written to [docs/PROMPT_GUIDE.md](../docs/PROMPT_GUIDE.md), a clearer tool description or strict tool schema, a better context packing or retrieval of schema and verified examples, a tighter limit, a stronger judge check, a better surface. Each ships as one ticket, behind a flag that defaults off, with a measured before and after on a held-out source.
3. **Forbidden outputs:** a keyword, phrase or regex rule that decides intent, lane or abstain; a SQL template per question type; a rule lane that answers without the model; anything fitted to the 52 pack or a named dataset; copying scored or held-out content into a prompt. If an idea only works by deciding for the model, drop it.
4. **Prove it generalises.** The test is a database nobody tuned for. A gain on a pack we have seen does not count. Report AI-vs-rules counts from a run you did, or write "not run". WRONG=0 stays the gate. Never declare PASS.
5. **Correctness first.** Prefer ideas that make the SQL fetch more correct, such as schema linking, retry on executor error, self-check against returned rows, and asking back with a Yes button, over ideas that make answers faster or prettier.
6. **Division of work.** Claude (Claude Code or claude.ai) is well placed to read and summarise long public material and, once approved, to run the read-only inventory on the founder's Windows machine. Grok writers turn an approved finding into a ticket and code. Whoever reads a source logs one line in LOG.md saying which source and where the finding is filed, so the other side does not read it twice.
7. **No secrets from the E: drive.** If the inventory meets a key, token or password, record only the file name and tell the founder. Never print or copy the value.

## Open items for the founder

These are not decided by an agent. See the end of CONTRACT.md for the full list: the E: drive approval for the harness inventory, creating the `takeover` label, the private ops store, and the VM access for Claude.
